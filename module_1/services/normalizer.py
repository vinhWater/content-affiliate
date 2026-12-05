"""
InputNormalizer — gộp 5 chế độ đầu vào về `research_request.v1`
===============================================================
Bước B2.3. Đây là mục tiêu **G1** của đề cương: *"Nhận đầu vào linh hoạt: URL,
văn bản, từ khoá, file dữ liệu hoặc kết hợp"*, đo bằng *"cả 5 chế độ đầu vào
(mục 4.2) chạy end-to-end"*.

Năm chế độ theo README mục 4.2
-------------------------------
=====  ====================================  =============================================
Chế độ  Người dùng đưa vào                    Normalizer làm gì
=====  ====================================  =============================================
A       URL (bài blog, trang sản phẩm)        Gắn `role`, khử trùng lặp, để Fact Collector cào
B       Văn bản dán vào                       Rút chủ đề, sản phẩm, claim, câu hỏi bỏ ngỏ
C       Từ khoá                               Chuyển thẳng, agent tự lập kế hoạch từ đầu
D       File CSV/JSON                         **Đọc thật** bằng `file_parser.py`
E       Kết hợp A–D                           Gộp, khử trùng lặp, xếp theo trọng số nguồn
=====  ====================================  =============================================

Bản trước chỉ làm được A và C. Chế độ D là một dòng gán cứng lấy **tên file**
làm nội dung mà không hề mở file; chế độ B chỉ chuyển văn bản sang nguyên văn; và
không có bước khử trùng lặp nào nên cùng một URL gửi hai lần thành hai nguồn,
ăn hai lần ngân sách.

Ba việc chế độ E phải làm, và cách làm
---------------------------------------
* **Gộp** — mọi chế độ đổ về cùng một danh sách `InputItem`.
* **Khử trùng lặp** — URL so sau khi chuẩn hoá (`normalize_url` bỏ `utm_*`,
  fragment, dấu `/` cuối), văn bản so theo dấu vân tay đã gộp khoảng trắng và hạ
  chữ thường, từ khoá so theo chữ thường.
* **Trọng số theo nguồn** — không thêm trường mới vào schema, mà **sắp xếp lại**
  danh sách theo `SOURCE_WEIGHTS` (`user_experience` 1.0 > `user_file` 0.9 >
  `product_page` 0.85 > `competitor_article` 0.6 > `keyword` 0.4). Thứ tự này có
  hệ quả thật: `new_research_state()` đăng ký nguồn theo đúng thứ tự trong danh
  sách, nên khi ngân sách nguồn cạn giữa đường thì nguồn giá trị cao đã được
  đăng ký trước. Trọng số số học vẫn do `EvidenceRegistry` gắn khi đăng ký.

Tự kiểm tra:  python -m module_1.services.normalizer
"""

from __future__ import annotations

import os
import re
import sys
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.core.state import SOURCE_WEIGHTS, normalize_url
from module_1.llm import safe_print
from module_1.prompts import text_extract as extract_prompt
from module_1.services.file_parser import FileParser, ParsedFile
from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

# Mã chế độ theo README mục 4.2
MODE_URL = "A"
MODE_TEXT = "B"
MODE_KEYWORD = "C"
MODE_FILE = "D"
MODE_COMBINED = "E"

MODE_LABELS = {
    MODE_URL: "A. URL",
    MODE_TEXT: "B. Văn bản",
    MODE_KEYWORD: "C. Từ khoá",
    MODE_FILE: "D. File dữ liệu",
    MODE_COMBINED: "E. Kết hợp",
}

# `role` hợp lệ cho từng loại input. Role lạ bị đưa về mặc định và ghi cảnh báo,
# vì role sai làm `EvidenceRegistry` gắn sai trọng số nguồn.
URL_ROLES = ("product_page", "competitor_article", "review", "url")
TEXT_ROLES = ("user_experience", "user_text", "review")

# Số sản phẩm / nhận xét tối đa lấy từ một file, để một file lớn không tự mình
# ăn hết ngân sách nguồn của cả phiên
MAX_URLS_PER_FILE = 10
MAX_REVIEWS_PER_FILE = 40


@dataclass
class NormalizeReport:
    """Số liệu của một lần chuẩn hoá — đi vào `request.notes["normalizer"]`."""

    modes: List[str] = field(default_factory=list)
    items_in: int = 0
    items_out: int = 0
    duplicates_removed: int = 0
    files_parsed: int = 0
    files_failed: int = 0
    products_from_files: int = 0
    reviews_from_files: int = 0
    urls_from_files: int = 0
    llm_calls: int = 0
    extracted: List[Dict[str, Any]] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def mode_label(self) -> str:
        if MODE_COMBINED in self.modes:
            inner = [MODE_LABELS[m] for m in self.modes if m != MODE_COMBINED]
            return f"{MODE_LABELS[MODE_COMBINED]} ({' + '.join(inner)})"
        return ", ".join(MODE_LABELS[m] for m in self.modes) or "(không có đầu vào)"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "modes": self.modes,
            "mode_label": self.mode_label,
            "items_in": self.items_in,
            "items_out": self.items_out,
            "duplicates_removed": self.duplicates_removed,
            "files_parsed": self.files_parsed,
            "files_failed": self.files_failed,
            "products_from_files": self.products_from_files,
            "reviews_from_files": self.reviews_from_files,
            "urls_from_files": self.urls_from_files,
            "llm_calls": self.llm_calls,
            "extracted": self.extracted,
            "warnings": self.warnings,
        }

    def summary(self) -> str:
        lines = [
            f"Chuẩn hoá đầu vào: {self.mode_label}",
            f"  {self.items_in} mục vào -> {self.items_out} mục ra"
            + (f", bỏ {self.duplicates_removed} mục trùng"
               if self.duplicates_removed else ""),
        ]
        if self.files_parsed or self.files_failed:
            lines.append(
                f"  File: {self.files_parsed} đọc được, {self.files_failed} lỗi · "
                f"{self.products_from_files} sản phẩm, {self.reviews_from_files} nhận xét, "
                f"{self.urls_from_files} URL"
            )
        if self.llm_calls:
            lines.append(f"  LLM: {self.llm_calls} lời gọi để rút thông tin văn bản dài")
        for warning in self.warnings:
            lines.append(f"  ! {warning}")
        return "\n".join(lines)


class InputNormalizer:
    """
    Chuẩn hoá đầu vào thô về `research_request.v1`.

        # cách gọi cũ vẫn chạy nguyên như trước
        request = InputNormalizer.normalize(raw_inputs)

        # cần số liệu thì dùng bản có báo cáo
        request, report = InputNormalizer.normalize_with_report(raw_inputs, llm=llm)
    """

    # ------------------------------------------------------------
    # API
    # ------------------------------------------------------------

    @classmethod
    def normalize(
        cls,
        raw_inputs: List[Dict[str, Any]],
        goal: str = "affiliate buying guide",
        max_sources: int = 15,
        max_cost_usd: float = 0.5,
        lang: str = "vi",
        *,
        llm: Any = None,
        request_id: Optional[str] = None,
        verbose: bool = True,
    ) -> ResearchRequest:
        """Giữ nguyên chữ ký cũ để `run_research.py` và API không phải sửa."""
        request, _ = cls.normalize_with_report(
            raw_inputs, goal=goal, max_sources=max_sources, max_cost_usd=max_cost_usd,
            lang=lang, llm=llm, request_id=request_id, verbose=verbose,
        )
        return request

    @classmethod
    def normalize_with_report(
        cls,
        raw_inputs: List[Dict[str, Any]],
        *,
        goal: str = "affiliate buying guide",
        max_sources: int = 15,
        max_cost_usd: float = 0.5,
        lang: str = "vi",
        llm: Any = None,
        request_id: Optional[str] = None,
        verbose: bool = True,
    ) -> Tuple[ResearchRequest, NormalizeReport]:
        """
        Chuẩn hoá và trả về cả `(request, report)`.

        `llm` là tuỳ chọn. Không có thì chế độ B chỉ chuyển văn bản sang nguyên
        văn (vẫn chạy, chỉ là không rút được chủ đề), còn bốn chế độ kia không
        cần LLM.
        """
        report = NormalizeReport(items_in=len(raw_inputs or []))
        items: List[InputItem] = []
        notes: Dict[str, Any] = {}

        for raw in raw_inputs or []:
            if not isinstance(raw, dict):
                report.warnings.append(f"bỏ qua mục đầu vào không phải object: {raw!r:.60}")
                continue
            kind = str(raw.get("type") or "").strip().lower()

            if kind == "url":
                cls._add_url(raw, items, report)
            elif kind == "text":
                cls._add_text(raw, items, report, llm, notes, verbose)
            elif kind == "keyword":
                cls._add_keyword(raw, items, report)
            elif kind == "file":
                cls._add_file(raw, items, report, verbose)
            else:
                report.warnings.append(f"bỏ qua mục có type không hợp lệ: '{kind}'")

        # Chế độ E: khử trùng lặp rồi xếp theo trọng số nguồn
        items, duplicates = cls._dedupe(items)
        report.duplicates_removed = duplicates
        items = cls._sort_by_weight(items)
        report.items_out = len(items)

        if len({m for m in report.modes}) > 1:
            report.modes.append(MODE_COMBINED)
        report.modes = cls._ordered_modes(report.modes)

        notes["normalizer"] = report.to_dict()
        request = ResearchRequest(
            request_id=request_id or f"rq_{uuid.uuid4().hex[:8]}",
            goal=goal,
            inputs=items,
            budget=BudgetConfig(max_sources=max_sources, max_llm_cost_usd=max_cost_usd),
            allow_web_research=True,
            lang=lang,
            notes=notes,
        )
        if verbose:
            safe_print("  " + report.summary().replace("\n", "\n  "))
        return request, report

    # ------------------------------------------------------------
    # Chế độ A — URL
    # ------------------------------------------------------------

    @classmethod
    def _add_url(cls, raw: Dict[str, Any], items: List[InputItem],
                 report: NormalizeReport) -> None:
        url = str(raw.get("url") or raw.get("value") or "").strip()
        if not url:
            report.warnings.append("bỏ qua mục url không có giá trị")
            return
        if not url.lower().startswith(("http://", "https://")):
            report.warnings.append(f"bỏ qua url không hợp lệ: {url[:60]}")
            return

        role = str(raw.get("role") or "product_page").strip()
        if role not in URL_ROLES:
            report.warnings.append(
                f"role '{role}' không hợp lệ cho url, dùng 'url' thay thế"
            )
            role = "url"

        items.append(InputItem(type="url", url=url, role=role))
        cls._mark(report, MODE_URL)

    # ------------------------------------------------------------
    # Chế độ B — văn bản
    # ------------------------------------------------------------

    @classmethod
    def _add_text(cls, raw: Dict[str, Any], items: List[InputItem],
                  report: NormalizeReport, llm: Any, notes: Dict[str, Any],
                  verbose: bool) -> None:
        content = str(raw.get("content") or raw.get("value") or "").strip()
        if not content:
            report.warnings.append("bỏ qua mục text không có nội dung")
            return

        role = str(raw.get("role") or "user_experience").strip()
        if role not in TEXT_ROLES:
            report.warnings.append(
                f"role '{role}' không hợp lệ cho text, dùng 'user_text' thay thế"
            )
            role = "user_text"

        items.append(InputItem(type="text", content=content, role=role))
        cls._mark(report, MODE_TEXT)

        # Văn bản ngắn thì không gọi LLM — xem lý do ở prompts/text_extract.py
        if llm is None or len(content) < extract_prompt.MIN_TEXT_FOR_LLM:
            return

        extracted = cls._extract_from_text(content, llm, report, verbose)
        if not extracted:
            return

        report.extracted.append(extracted)
        notes.setdefault("text_extraction", []).append(extracted)

        # Có chủ đề mà chưa có từ khoá nào -> thêm từ khoá. Đây là lý do chính
        # để gọi LLM ở đây: không có từ khoá thì đồ thị B2.1 bỏ qua SERP Analyst,
        # và brief mất hẳn phần phân tích đối thủ.
        topic = extracted.get("topic", "")
        if topic and not any(i.type == "keyword" for i in items):
            items.append(InputItem(type="keyword", value=topic, role="search_term"))
            cls._mark(report, MODE_KEYWORD)
            if verbose:
                safe_print(f"  [Chuẩn hoá] rút được chủ đề từ văn bản: \"{topic[:70]}\"")

        # LLM nhận ra đây là trải nghiệm thật mà người dùng khai sai role -> sửa lại.
        # `user_experience` là nguồn duy nhất cho chữ Experience của E-E-A-T nên
        # gán sai nhãn ở đây làm sai cả phần đánh giá E-E-A-T của brief.
        if extracted.get("is_personal_experience") and role == "user_text":
            for item in items:
                if item.type == "text" and item.content == content:
                    item.role = "user_experience"
                    report.warnings.append(
                        "đổi role 'user_text' thành 'user_experience': văn bản là "
                        "trải nghiệm thật của người viết"
                    )
                    break

    @classmethod
    def _extract_from_text(cls, content: str, llm: Any, report: NormalizeReport,
                           verbose: bool) -> Dict[str, Any]:
        """Gọi LLM tier cheap rút chủ đề, sản phẩm, claim, câu hỏi bỏ ngỏ."""
        try:
            data = llm.complete(
                extract_prompt.build_prompt(content),
                tier="cheap",
                system=extract_prompt.SYSTEM_PROMPT,
                json_schema=extract_prompt.SCHEMA,
                agent="normalizer",
                purpose="chế độ B: rút thông tin từ văn bản dài",
            ).json()
        except Exception as exc:                 # noqa: BLE001 - chuẩn hoá lỗi không được làm sập phiên
            report.warnings.append(
                f"không rút được thông tin từ văn bản: {type(exc).__name__}"
            )
            return {}

        report.llm_calls += 1
        if not isinstance(data, dict):
            return {}

        def strings(key: str, limit: int) -> List[str]:
            out = []
            for value in data.get(key) or []:
                text = str(value).strip()
                if text:
                    out.append(text[:200])
                if len(out) >= limit:
                    break
            return out

        return {
            "prompt_version": extract_prompt.VERSION,
            "topic": str(data.get("topic") or "").strip()[:160],
            "products_mentioned": strings("products_mentioned", 8),
            "claims": strings("claims", 8),
            "open_questions": strings("open_questions", 6),
            "is_personal_experience": bool(data.get("is_personal_experience")),
            "text_chars": len(content),
        }

    # ------------------------------------------------------------
    # Chế độ C — từ khoá
    # ------------------------------------------------------------

    @classmethod
    def _add_keyword(cls, raw: Dict[str, Any], items: List[InputItem],
                     report: NormalizeReport) -> None:
        value = str(raw.get("value") or raw.get("content") or "").strip()
        if not value:
            report.warnings.append("bỏ qua mục keyword không có giá trị")
            return
        items.append(InputItem(type="keyword", value=value[:200],
                               role=str(raw.get("role") or "search_term")))
        cls._mark(report, MODE_KEYWORD)

    # ------------------------------------------------------------
    # Chế độ D — file dữ liệu
    # ------------------------------------------------------------

    @classmethod
    def _add_file(cls, raw: Dict[str, Any], items: List[InputItem],
                  report: NormalizeReport, verbose: bool) -> None:
        """
        Đọc thật file CSV/JSON rồi mở nó ra thành nhiều nguồn dùng được.

        Một dòng CSV có URL sẽ thành một nguồn để Fact Collector cào, nên một
        file 10 dòng mở ra 10 trang sản phẩm. Nhận xét trong file đi vào dạng
        text với `role="review"` để Pain-point Analyst gom cụm được.
        """
        source = str(raw.get("content") or raw.get("path") or raw.get("filename")
                     or raw.get("value") or "").strip()
        if not source:
            report.warnings.append("bỏ qua mục file không có đường dẫn hay nội dung")
            return

        cls._mark(report, MODE_FILE)
        parsed: ParsedFile = FileParser(verbose=verbose).parse(
            source, fmt=raw.get("format")
        )

        if not parsed.ok:
            report.files_failed += 1
            report.warnings.append(f"không đọc được file '{parsed.source}': {parsed.error}")
            return

        report.files_parsed += 1
        report.products_from_files += len(parsed.products)
        report.reviews_from_files += len(parsed.reviews)
        report.warnings.extend(f"file '{parsed.source}': {w}" for w in parsed.warnings)

        # 1. Toàn bộ nội dung file thành một nguồn `user_file` có nhãn rõ ràng
        summary = parsed.summary_text()
        if summary.strip():
            items.append(InputItem(type="file", content=summary, role="user_file"))

        # 2. URL sản phẩm thành nguồn để cào
        urls = parsed.urls[:MAX_URLS_PER_FILE]
        if len(parsed.urls) > MAX_URLS_PER_FILE:
            report.warnings.append(
                f"file '{parsed.source}' có {len(parsed.urls)} URL, chỉ lấy "
                f"{MAX_URLS_PER_FILE} đầu để không ăn hết ngân sách nguồn"
            )
        for url in urls:
            items.append(InputItem(type="url", url=url, role="product_page"))
            report.urls_from_files += 1
        if urls:
            cls._mark(report, MODE_URL)

        # 3. Nhận xét thành nguồn text role="review"
        for review in parsed.reviews[:MAX_REVIEWS_PER_FILE]:
            text = review["text"]
            if review.get("rating"):
                text = f"[{review['rating']}] {text}"
            if review.get("product_ref"):
                text = f"{text} (về {review['product_ref']})"
            items.append(InputItem(type="text", content=text, role="review"))

    # ------------------------------------------------------------
    # Chế độ E — gộp, khử trùng lặp, xếp theo trọng số
    # ------------------------------------------------------------

    @staticmethod
    def _fingerprint(text: str) -> str:
        """Dấu vân tay của một khối văn bản: gộp khoảng trắng, hạ chữ thường."""
        return re.sub(r"\s+", " ", (text or "").strip().lower())[:400]

    @classmethod
    def _dedupe(cls, items: List[InputItem]) -> Tuple[List[InputItem], int]:
        """
        Khử trùng lặp trong cả ba loại nguồn.

        URL so sau khi chuẩn hoá nên `?utm_source=fb`, fragment và dấu `/` cuối
        không làm cùng một trang thành hai nguồn — mỗi nguồn trùng là một lần
        ngân sách bị tiêu vô ích.

        Khi hai mục cùng URL mà khác `role`, giữ mục có trọng số nguồn cao hơn:
        cùng một link vừa khai là `product_page` vừa khai là `url` thì
        `product_page` mang nhiều thông tin hơn.
        """
        kept: List[InputItem] = []
        url_index: Dict[str, int] = {}
        seen_text: set = set()
        seen_keyword: set = set()
        removed = 0

        for item in items:
            if item.type == "url":
                key = normalize_url(item.url or "")
                existing = url_index.get(key)
                if existing is not None:
                    removed += 1
                    current = kept[existing]
                    if cls._weight(item) > cls._weight(current):
                        kept[existing] = item
                    continue
                url_index[key] = len(kept)
                kept.append(item)

            elif item.type in ("text", "file"):
                key = cls._fingerprint(item.content or "")
                if not key or key in seen_text:
                    removed += 1
                    continue
                seen_text.add(key)
                kept.append(item)

            elif item.type == "keyword":
                key = (item.value or "").strip().lower()
                if not key or key in seen_keyword:
                    removed += 1
                    continue
                seen_keyword.add(key)
                kept.append(item)

            else:
                kept.append(item)

        return kept, removed

    @staticmethod
    def _weight(item: InputItem) -> float:
        """Trọng số nguồn, lấy đúng bảng mà `EvidenceRegistry` dùng."""
        if item.type == "keyword":
            return SOURCE_WEIGHTS.get("keyword", 0.4)
        if item.type == "file":
            return SOURCE_WEIGHTS.get("user_file", 0.9)
        role = item.role or ""
        if item.type == "text":
            return SOURCE_WEIGHTS.get(role, SOURCE_WEIGHTS["user_text"])
        return SOURCE_WEIGHTS.get(role, SOURCE_WEIGHTS["url"])

    @classmethod
    def _sort_by_weight(cls, items: List[InputItem]) -> List[InputItem]:
        """
        Xếp nguồn giá trị cao lên trước, giữ thứ tự tương đối trong cùng mức.

        Có hệ quả thật: `new_research_state()` đăng ký nguồn theo đúng thứ tự
        này, nên nếu `max_sources` cạn giữa đường thì nguồn bị bỏ là nguồn yếu
        nhất, không phải nguồn mà người dùng đưa vào sau cùng.
        """
        return sorted(items, key=lambda i: -cls._weight(i))

    # ------------------------------------------------------------

    @staticmethod
    def _mark(report: NormalizeReport, mode: str) -> None:
        if mode not in report.modes:
            report.modes.append(mode)

    @staticmethod
    def _ordered_modes(modes: List[str]) -> List[str]:
        order = (MODE_URL, MODE_TEXT, MODE_KEYWORD, MODE_FILE, MODE_COMBINED)
        return [m for m in order if m in modes]


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.services.normalizer
# ============================================================

def _self_test() -> int:  # noqa: C901
    import json
    import pathlib
    import tempfile

    from module_1.llm import LLMConfig, LLMProvider, enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("B2.3 — Kiểm tra InputNormalizer (5 chế độ đầu vào, mục tiêu G1)")
    print("=" * 70)

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_norm_"))
    csv_path = tmp / "san_pham.csv"
    csv_path.write_text(
        "Tên sản phẩm,Giá bán,Link,Nhận xét,Số sao\n"
        "Ghế ErgoMax Pro,4.890.000đ,https://shop.vn/ghe-ergomax,"
        "\"Ngồi 8 tiếng không mỏi nhưng tay vịn cứng\",4\n"
        "Ghế Basic,1.290.000đ,https://shop.vn/ghe-basic,"
        "\"Đệm xẹp sau 3 tháng dùng\",2\n",
        encoding="utf-8",
    )

    LONG_TEXT = (
        "Mình làm việc tại nhà từ năm 2024, mỗi ngày ngồi khoảng 9 đến 10 tiếng trước "
        "máy tính. Ban đầu mình dùng ghế xoay văn phòng loại rẻ khoảng 1 triệu, dùng "
        "được chừng 4 tháng thì đệm xẹp hẳn và lưng dưới bắt đầu đau âm ỉ mỗi buổi "
        "chiều. Sau đó mình đổi sang một chiếc ghế công thái học giá khoảng 4,9 triệu, "
        "có tựa đầu và tay vịn điều chỉnh được. Sau 7 tháng thì lưng đỡ hẳn, nhưng tay "
        "vịn khá cứng nên khuỷu tay vẫn mỏi khi đánh máy lâu. Mình chưa rõ loại đệm "
        "lưới này dùng được bao lâu trước khi võng, và cũng không biết chính sách bảo "
        "hành có bao gồm phần đệm hay chỉ khung ghế. Nếu ai đã dùng quá 2 năm thì cho "
        "mình biết thêm."
    )

    llm = LLMProvider(config=LLMConfig(mode="mock", provider="openai", verbose=False))

    # ---------- 1. Chế độ A ----------
    print("\n[1] Chế độ A — chỉ URL")
    req, rep = InputNormalizer.normalize_with_report([
        {"type": "url", "url": "https://shop.vn/ghe-x", "role": "product_page"},
        {"type": "url", "url": "https://doithu.vn/top-ghe", "role": "competitor_article"},
    ], verbose=False)
    print(f"    {rep.mode_label} | {rep.items_in} vào -> {rep.items_out} ra")
    for i in req.inputs:
        print(f"      {i.type:<8} {i.role:<20} {i.url}")
    assert rep.modes == [MODE_URL] and len(req.inputs) == 2
    # product_page (0.85) phải đứng trước competitor_article (0.6)
    assert req.inputs[0].role == "product_page"
    print("    -> OK")

    # ---------- 2. Chế độ B không có LLM ----------
    print("\n[2] Chế độ B — văn bản, không có LLM thì vẫn chạy")
    req2, rep2 = InputNormalizer.normalize_with_report(
        [{"type": "text", "content": LONG_TEXT, "role": "user_experience"}],
        verbose=False,
    )
    print(f"    {rep2.mode_label} | lời gọi LLM: {rep2.llm_calls}")
    assert rep2.modes == [MODE_TEXT] and rep2.llm_calls == 0
    assert len(req2.inputs) == 1 and req2.inputs[0].role == "user_experience"
    print("    -> OK (không có API key vẫn chuẩn hoá được)")

    # ---------- 3. Chế độ B có LLM -> rút chủ đề thành từ khoá ----------
    print("\n[3] Chế độ B có LLM — rút chủ đề, sản phẩm, claim, câu hỏi bỏ ngỏ")
    req3, rep3 = InputNormalizer.normalize_with_report(
        [{"type": "text", "content": LONG_TEXT, "role": "user_experience"}],
        llm=llm, verbose=False,
    )
    extracted = rep3.extracted[0]
    print(f"    lời gọi LLM : {rep3.llm_calls}")
    print(f"    chủ đề      : {extracted['topic'][:66]}")
    print(f"    sản phẩm    : {extracted['products_mentioned'][:3]}")
    print(f"    claim       : {extracted['claims'][:2]}")
    print(f"    câu hỏi mở  : {extracted['open_questions'][:2]}")
    print(f"    input sau   : {[(i.type, i.role) for i in req3.inputs]}")
    assert rep3.llm_calls == 1
    assert MODE_KEYWORD in rep3.modes, "chủ đề rút ra phải thành từ khoá"
    assert any(i.type == "keyword" for i in req3.inputs)
    assert req3.notes["text_extraction"][0]["prompt_version"] == extract_prompt.VERSION
    print("    -> OK (nhờ vậy SERP Analyst không bị bỏ qua, xem cạnh điều kiện B2.1)")

    # ---------- 4. Văn bản ngắn -> KHÔNG gọi LLM ----------
    print("\n[4] văn bản ngắn -> không gọi LLM (không trả tiền cho việc vô ích)")
    req4, rep4 = InputNormalizer.normalize_with_report(
        [{"type": "text", "content": "Mình bị đau lưng khi ngồi lâu.",
          "role": "user_experience"}],
        llm=llm, verbose=False,
    )
    print(f"    {len('Mình bị đau lưng khi ngồi lâu.')} ký tự "
          f"(ngưỡng {extract_prompt.MIN_TEXT_FOR_LLM}) -> {rep4.llm_calls} lời gọi")
    assert rep4.llm_calls == 0
    print("    -> OK")

    # ---------- 5. Chế độ C ----------
    print("\n[5] Chế độ C — chỉ từ khoá")
    req5, rep5 = InputNormalizer.normalize_with_report(
        [{"type": "keyword", "value": "ghế công thái học dưới 5 triệu"}], verbose=False,
    )
    print(f"    {rep5.mode_label} | {[i.value for i in req5.inputs]}")
    assert rep5.modes == [MODE_KEYWORD] and req5.inputs[0].type == "keyword"
    print("    -> OK")

    # ---------- 6. Chế độ D — ĐỌC THẬT file CSV ----------
    print("\n[6] Chế độ D — đọc THẬT file CSV, mở ra thành nhiều nguồn")
    req6, rep6 = InputNormalizer.normalize_with_report(
        [{"type": "file", "content": str(csv_path)}], verbose=False,
    )
    print(f"    {rep6.mode_label}")
    print(f"    file đọc được: {rep6.files_parsed} | sản phẩm {rep6.products_from_files} "
          f"| nhận xét {rep6.reviews_from_files} | URL {rep6.urls_from_files}")
    for i in req6.inputs:
        label = i.url or (i.content or "")[:56].replace("\n", " ⏎ ")
        print(f"      {i.type:<6} {str(i.role):<16} {label}")
    assert rep6.files_parsed == 1 and rep6.files_failed == 0
    assert rep6.products_from_files == 2 and rep6.reviews_from_files == 2
    assert rep6.urls_from_files == 2, "URL trong file phải thành nguồn để cào"
    kinds = [i.type for i in req6.inputs]
    assert kinds.count("url") == 2 and kinds.count("text") == 2
    assert any(i.type == "file" and i.role == "user_file" for i in req6.inputs)
    assert all(i.role == "review" for i in req6.inputs if i.type == "text")
    print("    -> OK (một file 2 dòng mở ra 5 nguồn: 1 user_file + 2 url + 2 review)")

    # ---------- 7. Chế độ D với JSON ----------
    print("\n[7] Chế độ D — JSON bọc ngoài (bản xuất của Chrome extension)")
    json_path = tmp / "export.json"
    json_path.write_text(json.dumps({
        "tool": "chrome-extension",
        "items": [{"title": "Bàn nâng hạ X", "gia": "3.990.000đ",
                   "link": "https://shop.vn/ban-x", "nhan xet": "Motor hơi ồn"}],
    }, ensure_ascii=False), encoding="utf-8")
    req7, rep7 = InputNormalizer.normalize_with_report(
        [{"type": "file", "content": str(json_path)}], verbose=False,
    )
    print(f"    sản phẩm {rep7.products_from_files} | URL {rep7.urls_from_files} "
          f"| nhận xét {rep7.reviews_from_files}")
    assert rep7.files_parsed == 1 and rep7.urls_from_files == 1
    print("    -> OK")

    # ---------- 8. File lỗi -> cảnh báo, phiên vẫn chạy ----------
    print("\n[8] file không đọc được -> cảnh báo rõ, phiên vẫn tiếp tục")
    req8, rep8 = InputNormalizer.normalize_with_report([
        {"type": "file", "content": str(tmp / "khong-co-that.csv")},
        {"type": "keyword", "value": "ghế công thái học"},
    ], verbose=False)
    print(f"    file lỗi: {rep8.files_failed} | cảnh báo: {rep8.warnings[0][:76]}")
    print(f"    vẫn còn {rep8.items_out} mục đầu vào dùng được")
    assert rep8.files_failed == 1 and rep8.items_out == 1
    assert any("không đọc được file" in w for w in rep8.warnings)
    print("    -> OK")

    # ---------- 9. Chế độ E — khử trùng lặp URL ----------
    print("\n[9] Chế độ E — khử trùng lặp URL (bỏ utm_*, fragment, dấu / cuối)")
    req9, rep9 = InputNormalizer.normalize_with_report([
        {"type": "url", "url": "https://shop.vn/ghe-x", "role": "product_page"},
        {"type": "url", "url": "https://shop.vn/ghe-x/", "role": "product_page"},
        {"type": "url", "url": "https://shop.vn/ghe-x?utm_source=facebook",
         "role": "product_page"},
        {"type": "url", "url": "https://shop.vn/ghe-x#danh-gia", "role": "product_page"},
        {"type": "keyword", "value": "ghế công thái học"},
        {"type": "keyword", "value": "Ghế Công Thái Học"},
    ], verbose=False)
    print(f"    {rep9.items_in} mục vào -> {rep9.items_out} ra "
          f"(bỏ {rep9.duplicates_removed} trùng)")
    for i in req9.inputs:
        print(f"      {i.type:<8} {i.url or i.value}")
    assert rep9.items_out == 2 and rep9.duplicates_removed == 4
    print("    -> OK (4 biến thể của cùng một URL và 2 từ khoá khác hoa thường)")

    # ---------- 10. Cùng URL khác role -> giữ role mạnh hơn ----------
    print("\n[10] cùng URL khai hai role -> giữ role có trọng số cao hơn")
    req10, rep10 = InputNormalizer.normalize_with_report([
        {"type": "url", "url": "https://shop.vn/ghe-x", "role": "url"},
        {"type": "url", "url": "https://shop.vn/ghe-x", "role": "product_page"},
    ], verbose=False)
    print(f"    giữ lại role: {req10.inputs[0].role} "
          f"(url={SOURCE_WEIGHTS['url']} < product_page={SOURCE_WEIGHTS['product_page']})")
    assert len(req10.inputs) == 1 and req10.inputs[0].role == "product_page"
    print("    -> OK")

    # ---------- 11. Chế độ E — xếp theo trọng số nguồn ----------
    print("\n[11] Chế độ E — nguồn giá trị cao được xếp lên trước")
    req11, rep11 = InputNormalizer.normalize_with_report([
        {"type": "keyword", "value": "ghế công thái học"},
        {"type": "url", "url": "https://doithu.vn/top", "role": "competitor_article"},
        {"type": "url", "url": "https://shop.vn/ghe", "role": "product_page"},
        {"type": "text", "content": "Mình ngồi 9 tiếng mỗi ngày và bị đau lưng.",
         "role": "user_experience"},
    ], verbose=False)
    order = [(i.type, i.role, InputNormalizer._weight(i)) for i in req11.inputs]
    for kind, role, weight in order:
        print(f"      {weight:<6} {kind:<8} {role}")
    weights = [w for _, _, w in order]
    assert weights == sorted(weights, reverse=True), "phải giảm dần theo trọng số"
    assert order[0][1] == "user_experience", "trải nghiệm thật phải lên đầu"
    assert order[-1][0] == "keyword", "từ khoá yếu nhất xuống cuối"
    print("    -> OK (ngân sách nguồn cạn thì nguồn bị bỏ là nguồn yếu nhất)")

    # ---------- 12. Chế độ E đầy đủ A+B+C+D ----------
    print("\n[12] Chế độ E đầy đủ — gộp cả A, B, C, D trong một request")
    req12, rep12 = InputNormalizer.normalize_with_report([
        {"type": "url", "url": "https://shop.vn/ghe-ergomax", "role": "product_page"},
        {"type": "text", "content": LONG_TEXT, "role": "user_experience"},
        {"type": "keyword", "value": "ghế công thái học dưới 5 triệu"},
        {"type": "file", "content": str(csv_path)},
    ], llm=llm, verbose=False)
    print("    " + rep12.summary().replace("\n", "\n    "))
    print(f"    chế độ nhận ra: {rep12.modes}")
    types = {}
    for i in req12.inputs:
        types[i.type] = types.get(i.type, 0) + 1
    print(f"    đầu vào sau chuẩn hoá: {types}")
    assert rep12.modes == [MODE_URL, MODE_TEXT, MODE_KEYWORD, MODE_FILE, MODE_COMBINED]
    # URL trong CSV trùng với URL người dùng đưa vào -> phải bị khử
    assert rep12.duplicates_removed >= 1, "URL ghe-ergomax xuất hiện ở cả hai nguồn"
    assert types["url"] == 2, "3 URL nhưng 1 trùng -> còn 2"
    print("    -> OK (đây là điều kiện 'xong' của B2.3: cả 5 chế độ chạy được)")

    # ---------- 13. role sai -> sửa và cảnh báo ----------
    print("\n[13] role không hợp lệ -> đưa về mặc định và cảnh báo, không im lặng")
    req13, rep13 = InputNormalizer.normalize_with_report([
        {"type": "url", "url": "https://a.vn/x", "role": "role_bay_bien"},
        {"type": "text", "content": "abc", "role": "cung_bay"},
        {"type": "khong_ton_tai", "value": "x"},
        {"type": "url", "url": "ftp://a.vn/x"},
        "khong phai object",
    ], verbose=False)
    for w in rep13.warnings:
        print(f"      ! {w[:80]}")
    assert len(rep13.warnings) >= 4
    assert req13.inputs[0].role in ("url", "user_text")
    print("    -> OK")

    # ---------- 14. Báo cáo đi vào request.notes ----------
    print("\n[14] báo cáo chuẩn hoá đi vào request.notes để B4.2 so sánh các chế độ")
    print("   ", json.dumps({k: v for k, v in req12.notes["normalizer"].items()
                             if k not in ("extracted", "warnings")},
                            ensure_ascii=False))
    assert req12.notes["normalizer"]["mode_label"].startswith("E.")
    assert ResearchRequest.model_validate(json.loads(req12.model_dump_json()))
    print("    -> OK (README mục 4.7 đòi 'so sánh chất lượng giữa các chế độ đầu vào')")

    # ---------- 15. Chữ ký cũ vẫn chạy ----------
    print("\n[15] cách gọi cũ InputNormalizer.normalize(...) vẫn chạy nguyên")
    legacy = InputNormalizer.normalize(
        [{"type": "keyword", "value": "x"}], "affiliate buying guide", 10, 0.2, "vi",
    )
    print(f"    {legacy.request_id} | budget {legacy.budget.max_sources} nguồn / "
          f"${legacy.budget.max_llm_cost_usd}")
    assert legacy.budget.max_sources == 10 and legacy.lang == "vi"
    print("    -> OK (run_research.py và main.py không phải sửa)")

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B2.3 ĐẠT — cả 5 chế độ đầu vào chạy được (G1)")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
