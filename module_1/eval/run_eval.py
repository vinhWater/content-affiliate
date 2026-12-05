# -*- coding: utf-8 -*-
"""
Bộ đánh giá Module 1 — bước B4.2
=================================

    python module_1\\eval\\run_eval.py                    # đánh giá + ghi REPORT.md (mock, $0)
    python module_1\\eval\\run_eval.py --live             # chạy pain-point trên nhãn bằng LLM thật
    python module_1\\eval\\run_eval.py --make-templates   # tạo 5 file nhãn trống để điền
    python module_1\\eval\\run_eval.py --self-test

Năm chỉ số (README mục 4.7, kế hoạch B4.2)
-------------------------------------------
1. Độ chính xác pain point so với nhãn người gán — precision / recall / F1, cộng
   độ đúng loại (pain/desire/objection) và độ đúng nguồn trích dẫn.   CẦN NHÃN
2. Độ phủ content gap — số khoảng trống tìm được, tỉ lệ có nguồn.     không cần
3. Tỉ lệ claim có nguồn (G2) — từ metadata.validation của brief.        không cần
4. Chi phí và thời gian mỗi brief.                                     không cần
5. So sánh chất lượng giữa các chế độ đầu vào A–E.                     không cần

Chỉ số 2–5 đọc từ bộ brief ở shared/mock_data/briefs/. Chỉ số 1 chạy hệ thống
trên những nhận xét mà NGƯỜI đã gán nhãn (module_1/eval/labels/*.json), rồi so.

Vì sao không tự sinh nhãn
--------------------------
Cách nhanh nhất để "có số" là để LLM viết nhận xét rồi viết luôn nhãn. Làm vậy
thì hệ thống tự chấm điểm cho chính nó: bộ nhãn mang đúng thiên kiến của bộ sinh,
và con số đẹp nhưng không đo được gì. Báo cáo này vì thế ghi rõ "CHƯA CÓ NHÃN"
khi chưa có, thay vì in một con số. File `labels/_vi_du_tong_hop.json` là dữ
liệu TỔNG HỢP chỉ để kiểm code; mọi file bắt đầu bằng `_` bị loại khỏi báo cáo.

Vì sao chạy với allow_web_research=false
-----------------------------------------
Nhãn được gán trên một tập nhận xét cố định. Nếu hệ thống được phép tìm thêm
nguồn trên web thì nó sẽ đưa ra insight từ những nguồn người gán chưa đọc, và
mọi insight đó bị tính là sai oan. Tắt tìm web (cờ này mới có tác dụng thật từ
24/11/2026) cô lập đúng Pain-point Analyst trên đúng tập dữ liệu đã gán.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import statistics
import sys
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

LABELS_DIR = HERE / "labels"
REPORT_FILE = HERE / "REPORT.md"
RESULTS_FILE = HERE / "results.json"
BRIEFS_DIR = ROOT / "shared" / "mock_data" / "briefs"

EVAL_VERSION = "eval.v1"
INSIGHT_TYPES = ("pain", "desire", "objection")
MODES = ("A", "B", "C", "D", "E")

# Ngưỡng khớp — xem `match_insights`. Đặt ở đây để báo cáo trích dẫn được.
MATCH_MIN_COVERAGE_WITH_EVIDENCE = 0.34   # có chung ít nhất 1 nhận xét nguồn
MATCH_MIN_COVERAGE_TEXT_ONLY = 0.60       # không chung nguồn nào

# Từ không mang nghĩa phân biệt. "may" (máy) và "san pham" xuất hiện trong gần
# như mọi câu về đồ điện tử, giữ lại thì hai insight bất kỳ đều "giống nhau".
STOPWORDS = frozenset("""
la va cua co khong rat bi thi nhung cho voi duoc nay mot cac nhieu khi de se da
dang the nen toi minh ma nhu cung lai qua hon vi neu sau truoc trong ngoai len
xuong ra vao nao gi ai do day kia oi nhe a u ah may san pham nguoi dung mua ban
""".split())

TEMPLATE_TOPICS = (
    ("ghe-cong-thai-hoc", "ghế công thái học dưới 5 triệu"),
    ("dien-thoai-pin-trau", "điện thoại pin trâu dưới 10 triệu"),
    ("robot-hut-bui", "robot hút bụi dưới 10 triệu"),
    ("tai-nghe-chong-on", "tai nghe chống ồn tầm giá 3 triệu"),
    ("noi-com-dien-tu", "nồi cơm điện tử cho gia đình"),
)


# ============================================================
# So khớp văn bản tiếng Việt
# ============================================================

def tokens(text: str) -> set:
    """Âm tiết đã bỏ dấu, chữ thường, bỏ từ dừng."""
    text = (text or "").replace("đ", "d").replace("Đ", "D")
    text = unicodedata.normalize("NFD", text)
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    return {t for t in re.split(r"[^0-9a-z]+", text.lower()) if t and t not in STOPWORDS}


def tokens_exact(text: str) -> set:
    """Âm tiết GIỮ NGUYÊN DẤU, chữ thường."""
    text = unicodedata.normalize("NFC", (text or "").lower())
    return {t for t in re.split(r"[^\w]+", text) if t}


def keyword_hit(keyword: str, system_text: str) -> bool:
    """
    Mọi âm tiết của từ khoá có mặt trong insight — so GIỮ NGUYÊN DẤU.

    Lỗi tìm ra khi kiểm bảng ghép của lần chạy live đầu tiên (27/11/2026): so
    bỏ dấu thì "mỏng" (từ khoá thiết kế) thành "mong" và khớp "MONG muốn...",
    còn "cầm" thành "cam" và khớp "đơ CẢM ứng". Hai cặp ghép sai đó đẩy
    precision lên. Bỏ dấu vẫn đúng cho độ phủ của NHÃN (người gán có thể gõ
    thiếu dấu), nhưng từ khoá ngắn một âm tiết thì không được bỏ dấu.
    """
    kw = tokens_exact(keyword)
    return bool(kw) and kw <= tokens_exact(system_text)


def coverage(label_text: str, system_text: str) -> float:
    """
    Tỉ lệ âm tiết của NHÃN xuất hiện trong insight của hệ thống.

    Không dùng Jaccard: nhãn người gán thường ngắn ("pin tụt nhanh") còn insight
    của LLM là cả câu ("Pin tụt rất nhanh khi chơi game nặng"). Jaccard phạt độ
    dài của câu dài nên hai ý trùng nhau vẫn ra điểm thấp. Hỏi "nhãn có nằm
    trong insight không" thì đúng câu hỏi hơn.
    """
    lab = tokens(label_text)
    if not lab:
        return 0.0
    return len(lab & tokens(system_text)) / len(lab)


# ============================================================
# Dữ liệu
# ============================================================

@dataclass
class Label:
    id: str
    type: str
    text: str
    reviews: List[int]
    # Từ khoá thay thế (trường "tu_khoa" trong file nhãn). Dùng cho nhãn mức
    # KHÍA CẠNH lấy từ bộ dữ liệu công bố (UIT-ViSFD: BATTERY, CAMERA...): một
    # nhãn "pin" phải khớp được insight "sạc đầy chỉ dùng nửa ngày" — chung
    # nguồn và chứa đủ một từ khoá ("sạc") là khớp.
    keywords: List[str] = field(default_factory=list)


@dataclass
class LabelSet:
    path: pathlib.Path
    topic_id: str
    topic: str
    reviews: Dict[int, str]
    labels: List[Label]
    annotator: str = ""
    source_note: str = ""
    status: str = "da_gan"

    @property
    def is_example(self) -> bool:
        return self.path.name.startswith("_")


@dataclass
class SystemInsight:
    type: str
    text: str
    evidence_reviews: List[int]
    evidence_raw: List[str] = field(default_factory=list)


class LabelError(ValueError):
    pass


def load_label_set(path: pathlib.Path) -> LabelSet:
    """Đọc và KIỂM một file nhãn. Sai thì báo đúng chỗ sai, không đoán."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise LabelError(f"{path.name}: không phải JSON hợp lệ ({exc})")

    where = path.name
    status = data.get("trang_thai", "da_gan")
    if status != "da_gan":
        # File còn đang điền dở: KHÔNG kiểm nội dung. Kiểm thì mọi file mẫu
        # mới tạo (ô trống) đều báo lỗi, và người gán nhận một tràng lỗi cho
        # những thứ họ chưa kịp làm. Lỗi được bắt khi họ đổi sang "da_gan".
        return LabelSet(path=path, topic_id=data.get("topic_id") or path.stem,
                        topic=data.get("topic") or "", reviews={}, labels=[],
                        status=status)

    reviews: Dict[int, str] = {}
    for idx, r in enumerate(data.get("reviews") or [], start=1):
        rid = r.get("id")
        if not isinstance(rid, int):
            raise LabelError(f"{where}: reviews[{idx}] thiếu 'id' kiểu số")
        if rid in reviews:
            raise LabelError(f"{where}: id nhận xét {rid} bị trùng")
        text = (r.get("text") or "").strip()
        if not text:
            raise LabelError(f"{where}: nhận xét {rid} để trống")
        reviews[rid] = text

    labels: List[Label] = []
    seen = set()
    for idx, raw in enumerate(data.get("nhan") or [], start=1):
        lid = str(raw.get("id") or f"P{idx}")
        if lid in seen:
            raise LabelError(f"{where}: id nhãn '{lid}' bị trùng")
        seen.add(lid)
        ltype = (raw.get("loai") or "pain").strip()
        if ltype not in INSIGHT_TYPES:
            raise LabelError(f"{where}: nhãn {lid} có loai='{ltype}', chỉ nhận "
                             f"{', '.join(INSIGHT_TYPES)}")
        text = (raw.get("text") or "").strip()
        if not text:
            raise LabelError(f"{where}: nhãn {lid} để trống nội dung")
        refs = raw.get("reviews") or []
        if not refs:
            raise LabelError(f"{where}: nhãn {lid} không trỏ tới nhận xét nào — "
                             f"mọi nhãn phải chỉ ra nó lấy từ nhận xét nào")
        bad = [x for x in refs if x not in reviews]
        if bad:
            raise LabelError(f"{where}: nhãn {lid} trỏ tới nhận xét không tồn tại: {bad}")
        kws = [k for k in (raw.get("tu_khoa") or []) if isinstance(k, str) and tokens(k)]
        labels.append(Label(lid, ltype, text, list(refs), kws))

    if len(reviews) < 3:
        raise LabelError(f"{where}: cần ít nhất 3 nhận xét, có {len(reviews)}")
    if not labels:
        raise LabelError(f"{where}: trang_thai='da_gan' nhưng chưa có nhãn nào")

    return LabelSet(
        path=path,
        topic_id=data.get("topic_id") or path.stem,
        topic=data.get("topic") or "",
        reviews=reviews,
        labels=labels,
        annotator=data.get("nguoi_gan_nhan") or "",
        source_note=data.get("nguon_nhan_xet") or "",
        status=status,
    )


def discover_label_sets(directory: pathlib.Path, include_examples: bool = False
                        ) -> Tuple[List[LabelSet], List[str], List[str]]:
    """Trả về (bộ đã gán, file còn trống, lỗi)."""
    ready, pending, errors = [], [], []
    if not directory.exists():
        return ready, pending, errors
    for path in sorted(directory.glob("*.json")):
        if path.name.startswith("_") and not include_examples:
            continue
        try:
            ls = load_label_set(path)
        except LabelError as exc:
            errors.append(str(exc))
            continue
        if ls.status != "da_gan":
            pending.append(path.name)
        else:
            ready.append(ls)
    return ready, pending, errors


# ============================================================
# Chỉ số 1: so với nhãn người gán
# ============================================================

def match_insights(labels: Sequence[Label], system: Sequence[SystemInsight]
                   ) -> List[Tuple[int, int, float]]:
    """
    Ghép một-một giữa nhãn và insight của hệ thống. Trả về [(i_nhãn, j_hệ_thống, điểm)].

    Một cặp được nhận khi:
      * chung ít nhất một nhận xét nguồn VÀ phủ ≥ 34% âm tiết của nhãn, hoặc
      * không chung nguồn nhưng phủ ≥ 60%.

    Ghép tham lam theo điểm giảm dần, mỗi bên chỉ dùng một lần. Hệ quả có chủ ý:
    hai insight của hệ thống cùng nói một ý thì chỉ một được ghép, cái còn lại
    tính là sai — vì gom cụm là việc của Pain-point Analyst, nói trùng là lỗi
    gom cụm.

    Giới hạn đã biết: hai câu cùng nghĩa nhưng KHÔNG chung âm tiết nào ("pin
    yếu" và "nhanh hết điện") không được ghép. Bảng ghép được in vào báo cáo để
    người kiểm tra lại bằng mắt.
    """
    candidates = []
    for i, lab in enumerate(labels):
        for j, s in enumerate(system):
            cov = coverage(lab.text, s.text)
            shared = bool(set(lab.reviews) & set(s.evidence_reviews))
            # Đường từ khoá CHỈ mở khi chung nguồn: "pin" xuất hiện trong gần
            # như mọi insight về điện thoại, không đòi chung nguồn thì nhãn pin
            # khớp với bất kỳ câu nào.
            if shared and any(keyword_hit(k, s.text) for k in lab.keywords):
                cov = max(cov, 1.0)
            ok = (shared and cov >= MATCH_MIN_COVERAGE_WITH_EVIDENCE) or \
                 cov >= MATCH_MIN_COVERAGE_TEXT_ONLY
            if ok:
                candidates.append((cov + (0.25 if shared else 0.0), i, j, cov))
    candidates.sort(key=lambda c: (-c[0], c[1], c[2]))
    used_l, used_s, pairs = set(), set(), []
    for _, i, j, cov in candidates:
        if i in used_l or j in used_s:
            continue
        used_l.add(i)
        used_s.add(j)
        pairs.append((i, j, round(cov, 3)))
    return sorted(pairs)


def _ratio(a: int, b: int) -> Optional[float]:
    return round(a / b, 3) if b else None


def score_label_set(labels: Sequence[Label], system: Sequence[SystemInsight]) -> Dict[str, Any]:
    pairs = match_insights(labels, system)
    tp = len(pairs)
    precision = _ratio(tp, len(system))
    recall = _ratio(tp, len(labels))
    f1 = (round(2 * precision * recall / (precision + recall), 3)
          if precision and recall else (0.0 if precision == 0 or recall == 0 else None))

    type_ok = sum(1 for i, j, _ in pairs if labels[i].type == system[j].type)
    # Đúng CỰC TÍNH: lỏng hơn đúng loại. Nhãn chê (pain) mà hệ thống gọi là
    # phản đối (objection) vẫn là đúng chiều — cả hai đều là điều tiêu cực.
    # Nhãn khen (desire) mà hệ thống gọi là pain mới là sai chiều thật.
    neg = {"pain", "objection"}
    polarity_ok = sum(1 for i, j, _ in pairs
                      if (labels[i].type in neg) == (system[j].type in neg))
    ev_scores = []
    for i, j, _ in pairs:
        cited = system[j].evidence_reviews
        if cited:
            ev_scores.append(len(set(cited) & set(labels[i].reviews)) / len(cited))

    matched_l = {i for i, _, _ in pairs}
    matched_s = {j for _, j, _ in pairs}
    # Recall theo loại nhãn: hệ thống bỏ sót lời CHÊ hay lời KHEN nhiều hơn?
    # Một con số recall chung che mất câu trả lời đó.
    recall_by_type = {}
    for t in INSIGHT_TYPES:
        idx = [i for i, l in enumerate(labels) if l.type == t]
        if idx:
            recall_by_type[t] = {"labels": len(idx),
                                 "matched": sum(1 for i in idx if i in matched_l)}
    return {
        "recall_by_type": recall_by_type,
        "labels": len(labels),
        "system_insights": len(system),
        "matched": tp,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        # Trong các cặp đã ghép, hệ thống phân loại đúng loại bao nhiêu
        "type_accuracy": _ratio(type_ok, tp),
        "polarity_accuracy": _ratio(polarity_ok, tp),
        # Trong các cặp đã ghép, nguồn trích dẫn có đúng là nhận xét chứa ý đó
        # không. G2 chỉ đo "có nguồn"; chỉ số này đo "nguồn có đúng không".
        "evidence_precision": round(statistics.mean(ev_scores), 3) if ev_scores else None,
        "pairs": [{"label": labels[i].id, "label_text": labels[i].text,
                   "label_type": labels[i].type, "system_text": system[j].text,
                   "system_type": system[j].type, "coverage": cov,
                   "system_reviews": system[j].evidence_reviews,
                   "label_reviews": labels[i].reviews}
                  for i, j, cov in pairs],
        "missed": [{"label": l.id, "type": l.type, "text": l.text}
                   for i, l in enumerate(labels) if i not in matched_l],
        "unmatched_system": [{"type": s.type, "text": s.text,
                              "reviews": s.evidence_reviews}
                             for j, s in enumerate(system) if j not in matched_s],
    }


def run_system_on(label_set: LabelSet, *, verbose: bool = False) -> Dict[str, Any]:
    """
    Chạy Module 1 trên đúng tập nhận xét đã gán, không cho tìm web.

    Chế độ LLM theo biến môi trường hiện hành; `main()` ép mock trừ khi --live.
    """
    from module_1.agents.research_agent import ResearchAgentEngine
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    order = sorted(label_set.reviews)
    request = ResearchRequest(
        request_id=f"rq_eval_{label_set.topic_id}_{int(time.time())}",
        goal="affiliate buying guide",
        inputs=[InputItem(type="text", role="review", content=label_set.reviews[rid])
                for rid in order],
        budget=BudgetConfig(max_sources=len(order) + 2, max_llm_cost_usd=0.05),
        allow_web_research=False,
    )
    started = time.perf_counter()
    engine = ResearchAgentEngine(request, verbose=verbose)
    brief = engine.run()
    elapsed = round(time.perf_counter() - started, 2)

    # id nguồn -> id nhận xét. Nguồn text được đăng ký với locator "input[k]"
    # theo đúng thứ tự trong request (core/state.py · new_research_state).
    ev_to_review: Dict[str, int] = {}
    for ev in engine.state.evidence.all():
        m = re.fullmatch(r"input\[(\d+)\]", ev.locator or "")
        if m:
            k = int(m.group(1))
            if 1 <= k <= len(order):
                ev_to_review[ev.id] = order[k - 1]

    def convert(items, kind) -> List[SystemInsight]:
        out = []
        for it in items:
            raw = list(getattr(it, "evidence", []) or [])
            out.append(SystemInsight(
                type=kind, text=it.text, evidence_raw=raw,
                evidence_reviews=sorted({ev_to_review[e] for e in raw if e in ev_to_review}),
            ))
        return out

    ai = brief.audience_insights
    system = (convert(brief.pain_points, "pain") + convert(ai.desires, "desire")
              + convert(ai.objections, "objection"))
    md = brief.metadata
    return {
        "system": system,
        "llm_mode": (md.get("llm") or {}).get("llm_mode"),
        "cost_usd": (md.get("usage") or {}).get("cost_usd", 0.0),
        "projected_cost_usd": (md.get("usage") or {}).get("projected_cost_usd", 0.0),
        "elapsed_s": elapsed,
        "g2_after": (md.get("validation") or {}).get("coverage_after_pct"),
        "ev_mapped": len(ev_to_review),
        "unmapped_citations": sorted({e for s in system for e in s.evidence_raw
                                      if e not in ev_to_review}),
    }


# ============================================================
# Chỉ số 2–5: đọc từ bộ brief
# ============================================================

def _mean(xs, digits: int = 4):
    xs = [x for x in xs if x is not None]
    # float(): statistics.mean trên toàn số nguyên trả số nguyên, làm bảng in
    # lẫn "3" và "3.50" trong cùng một cột
    return round(float(statistics.mean(xs)), digits) if xs else None


def brief_metrics(directory: pathlib.Path) -> Dict[str, Any]:
    summary_file = directory / "summary.json"
    index: Dict[int, Dict[str, Any]] = {}
    if summary_file.exists():
        for row in json.loads(summary_file.read_text(encoding="utf-8")).get("briefs", []):
            index[int(row["id"])] = row

    rows = []
    for path in sorted(directory.glob("br_*.json")):
        b = json.loads(path.read_text(encoding="utf-8"))
        md = b.get("metadata") or {}
        m = re.match(r"br_(\d+)_", path.name)
        topic_id = int(m.group(1)) if m else None
        meta_row = index.get(topic_id, {})
        val = md.get("validation") or {}
        usage = md.get("usage") or {}
        ai = b.get("audience_insights") or {}
        serp = (md.get("serp") or {}).get("insights") or []
        gaps = sum(len(i.get("content_gaps") or []) for i in serp)
        sourced_insights = sum(1 for i in serp if i.get("evidence_ids"))
        rows.append({
            "file": path.name,
            "topic_id": topic_id,
            # Chế độ CHÍNH theo thiết kế chủ đề (sample_topics). Metadata của
            # normalizer ghi cả các chế độ phụ, ví dụ chế độ B luôn kèm C.
            "mode": meta_row.get("mode") or "?",
            "llm_mode": (md.get("llm") or {}).get("llm_mode") or meta_row.get("llm_mode") or "?",
            "pain": len(b.get("pain_points") or []),
            "desire": len(ai.get("desires") or []),
            "objection": len(ai.get("objections") or []),
            "products": len(b.get("products") or []),
            "products_with_price": sum(1 for p in b.get("products") or []
                                       if (p.get("facts") or {}).get("price")),
            "outline": len(b.get("outline") or []),
            "gaps_unverified": len(b.get("gaps") or []),
            "content_gaps": gaps,
            "serp_insights": len(serp),
            "serp_sourced": sourced_insights,
            "g2_before": val.get("coverage_before_pct"),
            "g2_after": val.get("coverage_after_pct"),
            "claims": val.get("total_claims"),
            "removed": val.get("removed_claims"),
            "validation_passed": val.get("passed"),
            "cost_usd": usage.get("cost_usd"),
            "projected_cost_usd": usage.get("projected_cost_usd"),
            "llm_calls": usage.get("llm_calls"),
            "tokens": usage.get("total_tokens"),
            "elapsed_s": md.get("elapsed_s"),
            # Lý do dừng của VÒNG LẶP bù bằng chứng, không phải của BudgetGuard.
            # budget.stop_reason giữ lần đánh dấu ĐẦU TIÊN của BudgetGuard, có
            # thể từ trước khi vòng lặp kết thúc: br_01 có vòng lặp dừng vì
            # no_progress nhưng budget ghi budget_sources_exhausted.
            "stop_reason": ((md.get("gap_filling") or {}).get("stop_reason")
                            or (md.get("budget") or {}).get("stop_reason")),
        })

    for r in rows:
        r["insights"] = r["pain"] + r["desire"] + r["objection"]

    def group(subset):
        if not subset:
            return None
        return {
            "n": len(subset),
            "insights_avg": _mean(r["insights"] for r in subset),
            "pain_avg": _mean(r["pain"] for r in subset),
            "insights_ge5": sum(1 for r in subset if r["insights"] >= 5),
            "products_with_price_avg": _mean(r["products_with_price"] for r in subset),
            "outline_avg": _mean(r["outline"] for r in subset),
            "content_gaps_avg": _mean(r["content_gaps"] for r in subset),
            "g2_before_avg": _mean(r["g2_before"] for r in subset),
            "g2_after_min": min((r["g2_after"] for r in subset if r["g2_after"] is not None),
                                default=None),
            # 6 chữ số: chi phí mỗi brief ở mức $0,01, làm tròn 4 chữ số thì
            # $0.010533 thành $0.0105 và bảng chế độ lệch với bảng từng brief
            "cost_avg": _mean((r["cost_usd"] for r in subset), digits=6),
            "elapsed_avg": _mean(r["elapsed_s"] for r in subset),
        }

    live = [r for r in rows if r["llm_mode"] == "live"]
    mock = [r for r in rows if r["llm_mode"] != "live"]
    return {
        "rows": rows,
        "total": len(rows),
        "live": len(live),
        "mock": len(mock),
        "overall": group(rows),
        "overall_live": group(live),
        "by_mode_live": {m: group([r for r in live if r["mode"] == m]) for m in MODES},
        "by_mode_all": {m: group([r for r in rows if r["mode"] == m]) for m in MODES},
        "all_passed": all(r["validation_passed"] for r in rows) if rows else None,
        "g2_all_100": all(r["g2_after"] == 100.0 for r in rows) if rows else None,
    }


# ============================================================
# Báo cáo
# ============================================================

def _f(v, kind="num"):
    if v is None:
        return "—"
    if kind == "pct":
        return f"{v:.1f}%"
    if kind == "usd":
        return f"${v:.6f}"
    if kind == "ratio":
        return f"{v:.3f}"
    if isinstance(v, float):
        return f"{v:.2f}"
    return str(v)


def render_report(briefs: Dict[str, Any], label_results: List[Dict[str, Any]],
                  pending: List[str], errors: List[str], llm_mode_eval: str) -> str:
    now = datetime.now(timezone.utc).astimezone().strftime("%d/%m/%Y %H:%M")
    L: List[str] = []
    w = L.append

    w("# Báo cáo đánh giá Module 1 — Research Insight Service (B4.2)")
    w("")
    w(f"Sinh tự động bởi `module_1/eval/run_eval.py` ({EVAL_VERSION}) lúc {now}. "
      "**Đừng sửa tay** — chạy lại lệnh để cập nhật.")
    w("")

    # ---------------- 0. Nguồn dữ liệu ----------------
    w("## 0. Dữ liệu dùng để đánh giá — đọc trước khi đọc số")
    w("")
    w(f"- Bộ brief: **{briefs['total']}** brief ở `shared/mock_data/briefs/`, trong đó "
      f"**{briefs['live']} live** (LLM thật) và **{briefs['mock']} mock** (giả lập).")
    w(f"- Nhãn pain point của người: **{len(label_results)}** chủ đề đã gán"
      + (f", {len(pending)} file còn trống ({', '.join(pending)})" if pending else "")
      + (f", **{len(errors)} file lỗi**" if errors else "") + ".")
    w("")
    w("> Brief **mock** sinh nội dung tiền định có nhãn `[MOCK]`. Chúng đo được "
      "đường ống có chạy đúng không, nhưng **không** đo được chất lượng insight. "
      "Mọi kết luận về chất lượng chỉ dựa trên cột **live**. Với "
      f"{briefs['live']} brief live, các con số dưới đây là **quan sát trên mẫu nhỏ**, "
      "chưa đủ để khẳng định khác biệt giữa các chế độ.")
    w("")
    if errors:
        w("**File nhãn bị lỗi, không được tính:**")
        w("")
        for e in errors:
            w(f"- {e}")
        w("")

    # ---------------- 1. Độ chính xác pain point ----------------
    w("## 1. Độ chính xác insight so với nhãn người gán")
    w("")
    if not label_results:
        w("**CHƯA CÓ NHÃN — chỉ số này chưa đo được.**")
        w("")
        w("Báo cáo không in con số nào ở đây, vì không có chuẩn đối chiếu thì mọi con "
          "số đều là tự chấm. Cách có số: điền nhận xét và nhãn vào các file trong "
          "`module_1/eval/labels/` theo hướng dẫn ở `module_1/eval/dataset.md` "
          "(khoảng 30–45 phút mỗi chủ đề), rồi chạy:")
        w("")
        w("```")
        w("python module_1\\eval\\run_eval.py --live")
        w("```")
        w("")
        w("Bộ đánh giá đã được kiểm bằng dữ liệu tổng hợp (`labels/_vi_du_tong_hop.json`, "
          "bị loại khỏi báo cáo này): đọc nhãn, chạy hệ thống với tìm web tắt, ghép "
          "insight với nhãn, tính precision / recall / F1, độ đúng loại và độ đúng nguồn.")
        w("")
    else:
        if llm_mode_eval != "live":
            w(f"> **Chạy ở chế độ `{llm_mode_eval}`.** Insight do LLM giả lập sinh ra nên "
              "các số dưới đây KHÔNG phản ánh chất lượng thật. Chạy lại với `--live`.")
            w("")
        w(f"Ngưỡng ghép: chung nguồn và phủ ≥ {MATCH_MIN_COVERAGE_WITH_EVIDENCE:.0%} âm "
          f"tiết của nhãn, hoặc phủ ≥ {MATCH_MIN_COVERAGE_TEXT_ONLY:.0%} khi không chung "
          "nguồn. Xem bảng ghép ở cuối để kiểm lại bằng mắt.")
        w("")
        sources = sorted({r.get("source_note") or "" for r in label_results} - {""})
        if sources:
            w("**Nguồn nhãn:** " + " · ".join(sources))
            w("")
        w("| Tập | Nhận xét | Nhãn | Insight | Ghép | Precision | Recall | F1 | Đúng loại | Đúng chiều | Đúng nguồn | Chi phí |")
        w("|---|---|---|---|---|---|---|---|---|---|---|---|")
        for r in label_results:
            s = r["score"]
            w(f"| {r['topic_id']} | {r['reviews']} | {s['labels']} | {s['system_insights']} | "
              f"{s['matched']} | {_f(s['precision'], 'ratio')} | {_f(s['recall'], 'ratio')} | "
              f"{_f(s['f1'], 'ratio')} | {_f(s['type_accuracy'], 'ratio')} | "
              f"{_f(s.get('polarity_accuracy'), 'ratio')} | "
              f"{_f(s['evidence_precision'], 'ratio')} | {_f(r['run']['cost_usd'], 'usd')} |")
        tp = sum(r["score"]["matched"] for r in label_results)
        nl = sum(r["score"]["labels"] for r in label_results)
        ns = sum(r["score"]["system_insights"] for r in label_results)
        mp, mr = _ratio(tp, ns), _ratio(tp, nl)
        mf = round(2 * mp * mr / (mp + mr), 3) if mp and mr else None
        w(f"| **Gộp (micro)** | | **{nl}** | **{ns}** | **{tp}** | **{_f(mp, 'ratio')}** | "
          f"**{_f(mr, 'ratio')}** | **{_f(mf, 'ratio')}** | | | | |")
        w("")
        by_type: Dict[str, List[int]] = {}
        for r in label_results:
            for t, v in (r["score"].get("recall_by_type") or {}).items():
                acc = by_type.setdefault(t, [0, 0])
                acc[0] += v["matched"]
                acc[1] += v["labels"]
        if by_type:
            names = {"pain": "lời chê (pain)", "desire": "lời khen (desire)",
                     "objection": "phản đối"}
            w("**Recall theo loại nhãn:** " + " · ".join(
                f"{names.get(t, t)} {m}/{n} = {_f(_ratio(m, n), 'ratio')}"
                for t, (m, n) in sorted(by_type.items())))
            w("")
        if any(r.get("source_note", "").startswith("UIT-ViSFD") for r in label_results):
            w("> Nhãn UIT-ViSFD ở **mức khía cạnh** (pin, camera, hiệu năng… × khen/chê), "
              "thô hơn pain point: nhãn \u201cpin bị chê\u201d không phân biệt \u201ctụt nhanh\u201d với "
              "\u201csạc chậm\u201d. Bỏ khía cạnh GENERAL/OTHERS và nhãn trung tính. Chỉ có một "
              "nhóm sản phẩm (điện thoại).")
            w("")
        w("- **Precision**: trong các insight hệ thống đưa ra, bao nhiêu khớp một nhãn. "
          "Insight không khớp có thể là sai, hoặc là ý người gán bỏ sót — xem danh sách bên dưới.")
        w("- **Recall**: trong các ý người gán, hệ thống tìm ra bao nhiêu.")
        w("- **Đúng nguồn**: trong các cặp đã ghép, tỉ lệ nhận xét được trích dẫn thật sự "
          "chứa ý đó. G2 chỉ đo *có nguồn*; chỉ số này đo *nguồn có đúng không*.")
        w("")
        for r in label_results:
            s = r["score"]
            w(f"<details><summary>{r['topic_id']} — bảng ghép, ý bị sót, insight không khớp</summary>")
            w("")
            w("| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |")
            w("|---|---|---|---|")
            for p in s["pairs"]:
                w(f"| {p['label']}: {p['label_text']} | {p['system_text'][:110]} | "
                  f"{p['coverage']:.2f} | {p['label_type']}/{p['system_type']} |")
            w("")
            w("**Hệ thống bỏ sót:** " + ("; ".join(f"{m['label']} ({m['type']}): {m['text']}"
                                                 for m in s["missed"]) or "không"))
            w("")
            w("**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): "
              + ("; ".join(f"[{u['type']}] {u['text'][:90]}" for u in s["unmatched_system"])
                 or "không"))
            w("")
            w("</details>")
            w("")

    # ---------------- 2. G2 ----------------
    o, ol = briefs["overall"], briefs["overall_live"]
    w("## 2. Tỉ lệ claim có nguồn (G2)")
    w("")
    w(f"- Sau chốt kiểm: **{'100% ở cả ' + str(briefs['total']) + ' brief' if briefs['g2_all_100'] else 'KHÔNG đạt 100% ở mọi brief'}**; "
      f"validator đạt ở mọi brief: **{'có' if briefs['all_passed'] else 'KHÔNG'}**.")
    if ol:
        w(f"- Trước chốt kiểm (chất lượng của chính các sub-agent), trung bình brief live: "
          f"**{_f(ol['g2_before_avg'], 'pct')}**.")
    removed = sum(r["removed"] or 0 for r in briefs["rows"])
    w(f"- Tổng claim bị gỡ vì nguồn không tra được: **{removed}** trên "
      f"{sum(r['claims'] or 0 for r in briefs['rows'])} claim.")
    w("")
    w("G2 = 100% nghĩa là mọi claim còn lại đều trỏ tới một nguồn **có thật trong sổ nguồn**. "
      "Nó KHÔNG nói nguồn đó có đúng là chứa ý đó không — đó là chỉ số *đúng nguồn* ở mục 1, "
      "cần nhãn.")
    w("")

    # ---------------- 3. Chi phí ----------------
    w("## 3. Chi phí và thời gian mỗi brief")
    w("")
    live_rows = [r for r in briefs["rows"] if r["llm_mode"] == "live"]
    if live_rows:
        costs = [r["cost_usd"] for r in live_rows if r["cost_usd"] is not None]
        times = [r["elapsed_s"] for r in live_rows if r["elapsed_s"] is not None]
        w(f"Trên {len(live_rows)} brief live:")
        w("")
        w("| | Nhỏ nhất | Trung bình | Lớn nhất |")
        w("|---|---|---|---|")
        w(f"| Chi phí LLM | {_f(min(costs), 'usd')} | {_f(statistics.mean(costs), 'usd')} | {_f(max(costs), 'usd')} |")
        w(f"| Thời gian (giây) | {min(times):.1f} | {statistics.mean(times):.1f} | {max(times):.1f} |")
        w(f"| Lượt gọi LLM | {min(r['llm_calls'] or 0 for r in live_rows)} | "
          f"{statistics.mean(r['llm_calls'] or 0 for r in live_rows):.1f} | "
          f"{max(r['llm_calls'] or 0 for r in live_rows)} |")
        w("")
        w(f"Ước tính cho 100 brief: khoảng **${statistics.mean(costs) * 100:.2f}**.")
    else:
        w("Chưa có brief live nào nên chưa có số chi phí thật.")
    w("")
    w("Brief mock có `cost_usd = 0`; cột `projected_cost_usd` của chúng là ước tính theo "
      "bảng giá cho số token giả lập, không phải số đo.")
    w("")

    # ---------------- 4. Content gap ----------------
    w("## 4. Độ phủ content gap")
    w("")
    w("| Chế độ | Brief (live) | Content gap TB | Phân tích SERP có nguồn |")
    w("|---|---|---|---|")
    for m in MODES:
        sub = [r for r in live_rows if r["mode"] == m]
        if not sub:
            w(f"| {m} | 0 | — | — |")
            continue
        w(f"| {m} | {len(sub)} | {statistics.mean(r['content_gaps'] for r in sub):.1f} | "
          f"{sum(r['serp_sourced'] for r in sub)}/{sum(r['serp_insights'] for r in sub)} |")
    w("")
    w("Content gap chỉ sinh khi có từ khoá để phân tích đối thủ (chế độ C, E). Chế độ A "
      "chỉ có URL nên không có SERP — số 0 ở đây là đúng thiết kế, không phải lỗi.")
    w("")

    # ---------------- 5. So sánh chế độ ----------------
    w("## 5. So sánh giữa các chế độ đầu vào")
    w("")
    w("| Chế độ | Brief live | Insight TB | Pain TB | Brief ≥5 insight | SP có giá TB | Outline TB | Chi phí TB | Thời gian TB |")
    w("|---|---|---|---|---|---|---|---|---|")
    for m in MODES:
        g = briefs["by_mode_live"].get(m)
        if not g:
            w(f"| {m} | 0 | — | — | — | — | — | — | — |")
            continue
        w(f"| {m} | {g['n']} | {_f(g['insights_avg'])} | {_f(g['pain_avg'])} | "
          f"{g['insights_ge5']}/{g['n']} | {_f(g['products_with_price_avg'])} | "
          f"{_f(g['outline_avg'])} | {_f(g['cost_avg'], 'usd')} | {_f(g['elapsed_avg'])}s |")
    w("")
    missing_modes = [m for m in MODES if not briefs["by_mode_live"].get(m)]
    if missing_modes:
        w(f"**Chưa có brief live cho chế độ {', '.join(missing_modes)}** — chưa so sánh được. "
          "Sinh bộ live đầy đủ: `python module_1\\scripts\\generate_sample_briefs.py --live "
          "--max-total-cost 0.5` (≈ $0,29, 15 phút).")
        w("")

    # ---------------- 6. Bảng chi tiết ----------------
    w("## 6. Từng brief")
    w("")
    w("| File | Chế độ | LLM | Insight (v/m/p) | SP có giá | Outline | Gap SERP | G2 trước→sau | Chi phí | Giây | Lý do dừng |")
    w("|---|---|---|---|---|---|---|---|---|---|---|")
    for r in briefs["rows"]:
        w(f"| {r['file'][:34]} | {r['mode']} | {r['llm_mode']} | "
          f"{r['insights']} ({r['pain']}/{r['desire']}/{r['objection']}) | "
          f"{r['products_with_price']}/{r['products']} | {r['outline']} | {r['content_gaps']} | "
          f"{_f(r['g2_before'], 'pct')}→{_f(r['g2_after'], 'pct')} | {_f(r['cost_usd'], 'usd')} | "
          f"{_f(r['elapsed_s'])} | {r['stop_reason'] or '—'} |")
    w("")

    # ---------------- 7. Giới hạn ----------------
    w("## 7. Giới hạn của chính bộ đánh giá")
    w("")
    w("- **Ghép bằng âm tiết, không bằng nghĩa.** Hai câu cùng nghĩa mà không chung âm "
      "tiết nào không được ghép, nên recall có thể bị đánh giá thấp hơn thật. Bảng ghép "
      "được in ra để người kiểm lại.")
    w("- **Một người gán nhãn.** Chưa đo độ đồng thuận giữa hai người gán, nên chưa "
      "biết bản thân nhãn chắc chắn tới đâu.")
    w("- **Chỉ số 1 cô lập Pain-point Analyst** (tìm web tắt). Nó không đo chất lượng "
      "khi hệ thống tự đi tìm nguồn — phần đó được thể hiện gián tiếp ở mục 5.")
    w("- **Mẫu live nhỏ.** Chênh lệch giữa các chế độ ở mục 5 là quan sát, chưa phải "
      "kết luận thống kê.")
    w("")
    return "\n".join(L) + "\n"


# ============================================================
# Mẫu file nhãn
# ============================================================

def template_for(topic_id: str, topic: str) -> Dict[str, Any]:
    return {
        "_huong_dan": "Xem module_1/eval/dataset.md. Đổi trang_thai thành 'da_gan' khi điền xong.",
        "trang_thai": "chua_gan",
        "topic_id": topic_id,
        "topic": topic,
        "nguoi_gan_nhan": "",
        "ngay_gan": "",
        "nguon_nhan_xet": "Ví dụ: Shopee, trang sản phẩm X, chép tay ngày 27/11/2026",
        "reviews": [
            {"id": 1, "text": ""},
            {"id": 2, "text": ""},
        ],
        "nhan": [
            {"id": "P1", "loai": "pain", "text": "", "reviews": []},
        ],
    }


def make_templates(directory: pathlib.Path) -> List[str]:
    directory.mkdir(parents=True, exist_ok=True)
    created = []
    for topic_id, topic in TEMPLATE_TOPICS:
        target = directory / f"{topic_id}.json"
        if target.exists():
            continue      # không bao giờ ghi đè nhãn người đã gán
        target.write_text(json.dumps(template_for(topic_id, topic), ensure_ascii=False,
                                     indent=2) + "\n", encoding="utf-8")
        created.append(target.name)
    return created


# ============================================================
# Chương trình chính
# ============================================================

def evaluate(*, labels_dir: pathlib.Path, briefs_dir: pathlib.Path,
             include_examples: bool = False, verbose: bool = False,
             max_total_cost: float = 0.2) -> Dict[str, Any]:
    briefs = brief_metrics(briefs_dir)
    ready, pending, errors = discover_label_sets(labels_dir, include_examples)

    label_results = []
    spent = 0.0
    modes = set()
    for ls in ready:
        if spent >= max_total_cost:
            errors.append(f"{ls.path.name}: bỏ qua vì đã chạm trần chi phí ${max_total_cost}")
            continue
        run = run_system_on(ls, verbose=verbose)
        spent += run["cost_usd"] or 0.0
        modes.add(run["llm_mode"])
        label_results.append({
            "topic_id": ls.topic_id,
            "file": ls.path.name,
            "reviews": len(ls.reviews),
            "annotator": ls.annotator,
            "source_note": ls.source_note,
            "run": {k: v for k, v in run.items() if k != "system"},
            # Lưu nguyên đầu ra của hệ thống để chấm lại (--rescore) khi sửa
            # bộ ghép mà KHÔNG gọi lại LLM: vừa không tốn tiền, vừa so được
            # hai cách chấm trên ĐÚNG cùng một đầu ra (LLM không tất định).
            "system_insights": [{"type": s.type, "text": s.text,
                                 "evidence_reviews": s.evidence_reviews,
                                 "evidence_raw": s.evidence_raw} for s in run["system"]],
            "score": score_label_set(ls.labels, run["system"]),
        })
    llm_mode_eval = ",".join(sorted(m for m in modes if m)) or "—"
    return {
        "eval_version": EVAL_VERSION,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "llm_mode_eval": llm_mode_eval,
        "spent_usd": round(spent, 6),
        "briefs": briefs,
        "labels": label_results,
        "pending_label_files": pending,
        "label_errors": errors,
    }


def saved_system(entry: Dict[str, Any]) -> List[SystemInsight]:
    """Đầu ra hệ thống đã lưu trong results.json của lần chạy trước."""
    if entry.get("system_insights") is not None:
        return [SystemInsight(x["type"], x["text"], list(x.get("evidence_reviews") or []),
                              list(x.get("evidence_raw") or []))
                for x in entry["system_insights"]]
    # results.json cũ chưa lưu system_insights: dựng lại từ bảng ghép + phần
    # không khớp — hai phần đó cộng lại đúng bằng toàn bộ insight đã sinh.
    s = entry["score"]
    out = [SystemInsight(p["system_type"], p["system_text"], list(p["system_reviews"]))
           for p in s["pairs"]]
    out += [SystemInsight(u["type"], u["text"], list(u["reviews"]))
            for u in s["unmatched_system"]]
    assert len(out) == s["system_insights"], "results.json không đủ để dựng lại đầu ra"
    return out


def rescore(results_path: pathlib.Path, labels_dir: pathlib.Path,
            briefs_dir: pathlib.Path) -> Dict[str, Any]:
    """Chấm lại đầu ra đã lưu với bộ ghép và bộ nhãn HIỆN TẠI. Không gọi LLM."""
    old = json.loads(results_path.read_text(encoding="utf-8"))
    entries = []
    for e in old.get("labels") or []:
        ls = load_label_set(labels_dir / e["file"])
        system = saved_system(e)
        e = dict(e, system_insights=[{"type": s.type, "text": s.text,
                                      "evidence_reviews": s.evidence_reviews,
                                      "evidence_raw": s.evidence_raw} for s in system],
                 score=score_label_set(ls.labels, system))
        entries.append(e)
    _, pending, errors = discover_label_sets(labels_dir)
    return dict(old, labels=entries, briefs=brief_metrics(briefs_dir),
                pending_label_files=pending, label_errors=errors,
                rescored_at=datetime.now(timezone.utc).isoformat())


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Bộ đánh giá Module 1 (B4.2)")
    parser.add_argument("--rescore", action="store_true",
                        help="chấm lại đầu ra đã lưu trong results.json, KHÔNG gọi LLM ($0)")
    parser.add_argument("--live", action="store_true",
                        help="chạy Pain-point Analyst bằng LLM THẬT trên nhãn (tốn tiền)")
    parser.add_argument("--labels", default=str(LABELS_DIR))
    parser.add_argument("--briefs", default=str(BRIEFS_DIR))
    parser.add_argument("--report", default=str(REPORT_FILE))
    parser.add_argument("--max-total-cost", type=float, default=0.2)
    parser.add_argument("--make-templates", action="store_true")
    parser.add_argument("--verbose", action="store_true")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)

    from module_1.llm import enable_utf8_console, safe_print
    enable_utf8_console()

    if args.self_test:
        return _self_test()

    if args.make_templates:
        created = make_templates(pathlib.Path(args.labels))
        safe_print(f"Đã tạo {len(created)} file mẫu: {created or '(đã có sẵn, không ghi đè)'}")
        safe_print("Điền theo hướng dẫn ở module_1/eval/dataset.md")
        return 0

    if not args.live:
        # Mặc định KHÔNG tốn tiền. Chạy nhầm một lệnh không được gọi API thật.
        os.environ["LLM_MODE"] = "mock"
    # Không bao giờ ra web khi đánh giá: request đã tắt tìm web, đây là lớp thứ hai
    os.environ["SEARCH_PROVIDER"] = "mock"
    os.environ["OPENCLAW_MODE"] = "mock"
    os.environ.setdefault("URL_CACHE", "memory")

    if args.rescore:
        result = rescore(RESULTS_FILE, pathlib.Path(args.labels), pathlib.Path(args.briefs))
        result["spent_usd"] = 0.0
    else:
        result = evaluate(labels_dir=pathlib.Path(args.labels),
                          briefs_dir=pathlib.Path(args.briefs),
                          verbose=args.verbose, max_total_cost=args.max_total_cost)
    report = render_report(result["briefs"], result["labels"], result["pending_label_files"],
                           result["label_errors"], result["llm_mode_eval"])
    report_path, results_path = pathlib.Path(args.report), RESULTS_FILE

    # KHÔNG để lần chạy mock ghi đè kết quả live. Lệnh mặc định là mock (để
    # không tốn tiền), nên ai đó chạy lại lệnh mặc định sẽ xoá mất số đo thật
    # đã trả tiền để có, và REPORT.md lại in số giả lập.
    if "live" not in result["llm_mode_eval"] and result["labels"] and results_path.exists():
        try:
            prev = json.loads(results_path.read_text(encoding="utf-8"))
        except ValueError:
            prev = {}
        if prev.get("labels") and "live" in str(prev.get("llm_mode_eval")):
            report_path = report_path.with_name(report_path.stem + ".mock.md")
            results_path = results_path.with_name(results_path.stem + ".mock.json")
            safe_print(f"  Đã có kết quả LIVE trong {RESULTS_FILE.name} — giữ nguyên, "
                       f"ghi lần chạy mock sang {report_path.name}")

    report_path.write_text(report, encoding="utf-8")
    results_path.write_text(json.dumps(dict(result), ensure_ascii=False, indent=2,
                                       default=str) + "\n", encoding="utf-8")
    args.report = str(report_path)

    b = result["briefs"]
    safe_print("=" * 68)
    safe_print("B4.2 — đánh giá Module 1")
    safe_print("=" * 68)
    safe_print(f"  brief: {b['total']} ({b['live']} live, {b['mock']} mock) · "
               f"G2 100% mọi brief: {b['g2_all_100']}")
    safe_print(f"  nhãn : {len(result['labels'])} chủ đề đã gán · "
               f"{len(result['pending_label_files'])} còn trống · {len(result['label_errors'])} lỗi")
    for e in result["label_errors"]:
        safe_print(f"         LỖI: {e}")
    for r in result["labels"]:
        s = r["score"]
        safe_print(f"    {r['topic_id']:<22} P={_f(s['precision'], 'ratio')} "
                   f"R={_f(s['recall'], 'ratio')} F1={_f(s['f1'], 'ratio')} "
                   f"({result['llm_mode_eval']})")
    safe_print(f"  chi phí lần đánh giá: ${result['spent_usd']:.6f}")
    safe_print(f"  đã ghi: {args.report}")
    return 1 if result["label_errors"] else 0


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import tempfile

    os.environ["LLM_MODE"] = "mock"
    os.environ["SEARCH_PROVIDER"] = "mock"
    os.environ["OPENCLAW_MODE"] = "mock"
    os.environ["URL_CACHE"] = "memory"

    print("=" * 68)
    print("B4.2 — kiểm tra bộ đánh giá")
    print("=" * 68)

    print("\n[1] tách âm tiết: bỏ dấu, bỏ từ dừng, đ -> d")
    t = tokens("Pin tụt RẤT nhanh, đặc biệt khi chơi game!")
    print(f"    {sorted(t)}")
    assert t == {"pin", "tut", "nhanh", "dac", "biet", "choi", "game"}, t
    assert coverage("pin tụt nhanh", "Pin tụt rất nhanh khi chơi game") == 1.0
    assert coverage("", "bất kỳ") == 0.0
    print("    -> OK")

    L = [Label("P1", "pain", "pin tụt nhanh", [1, 2]),
         Label("P2", "pain", "đệm ghế xẹp sau vài tháng", [3]),
         Label("P3", "objection", "sợ bảo hành khó", [4])]

    print("\n[2] ghép đúng, không ghép bừa")
    S = [SystemInsight("pain", "Pin tụt rất nhanh khi chơi game", [1]),
         SystemInsight("desire", "Muốn màn hình sáng hơn ngoài trời", [5])]
    pairs = match_insights(L, S)
    print(f"    cặp: {pairs}")
    assert pairs == [(0, 0, 1.0)], pairs
    print("    -> OK")

    print("\n[3] hai insight cùng ý -> chỉ một được ghép, cái kia tính là sai (lỗi gom cụm)")
    S = [SystemInsight("pain", "Pin tụt nhanh", [1]),
         SystemInsight("pain", "Pin tụt rất nhanh vào buổi tối", [2])]
    s = score_label_set(L, S)
    print(f"    ghép {s['matched']} · precision {s['precision']} · recall {s['recall']}")
    assert s["matched"] == 1 and s["precision"] == 0.5 and s["recall"] == 0.333
    print("    -> OK")

    print("\n[4] chỉ số phụ: đúng loại và đúng nguồn")
    S = [SystemInsight("pain", "Pin tụt nhanh", [1, 9]),           # 1 đúng, 9 sai -> 0.5
         SystemInsight("pain", "Đệm ghế bị xẹp sau vài tháng", [3]),  # đúng nguồn
         SystemInsight("pain", "Sợ bảo hành khó khăn", [4])]          # sai loại (nhãn objection)
    s = score_label_set(L, S)
    print(f"    P={s['precision']} R={s['recall']} F1={s['f1']} "
          f"loại={s['type_accuracy']} nguồn={s['evidence_precision']}")
    assert (s["precision"], s["recall"], s["f1"]) == (1.0, 1.0, 1.0)
    assert s["type_accuracy"] == 0.667, "nhãn objection mà hệ thống gọi là pain phải tính sai loại"
    assert s["evidence_precision"] == 0.833, s["evidence_precision"]
    print("    -> OK")

    print("\n[5] trường hợp biên: không có insight / không có nhãn")
    s0 = score_label_set(L, [])
    s1 = score_label_set([], [SystemInsight("pain", "x", [1])])
    print(f"    0 insight -> P={s0['precision']} R={s0['recall']} F1={s0['f1']}")
    print(f"    0 nhãn    -> P={s1['precision']} R={s1['recall']}")
    assert s0["precision"] is None and s0["recall"] == 0.0 and s0["f1"] == 0.0
    assert s1["recall"] is None
    print("    -> OK (không chia cho 0, không giả vờ là 100%)")

    print("\n[5b] từ khoá so GIỮ DẤU: 'mỏng' không khớp 'mong muốn', 'cầm' không khớp 'cảm ứng'")
    design = [Label("A1", "desire", "thiết kế tốt", [1], ["mỏng", "cầm", "đẹp"])]
    wrong1 = score_label_set(design, [SystemInsight("desire", "Mong muốn máy chơi game mượt", [1])])
    wrong2 = score_label_set(design, [SystemInsight("pain", "Máy bị đơ cảm ứng", [1])])
    right = score_label_set(design, [SystemInsight("desire", "Máy mỏng nhẹ, cầm rất vừa tay", [1])])
    print(f"    'Mong muốn…' -> {wrong1['matched']} · 'đơ cảm ứng' -> {wrong2['matched']} "
          f"· 'mỏng nhẹ, cầm vừa tay' -> {right['matched']}")
    assert wrong1["matched"] == 0 and wrong2["matched"] == 0, "bỏ dấu làm từ khoá khớp sai"
    assert right["matched"] == 1
    print("    -> OK (hai cặp ghép sai tìm thấy ở lần chạy live đầu tiên)")

    print("\n[6] giới hạn đã ghi: cùng nghĩa nhưng không chung âm tiết -> KHÔNG ghép")
    s = score_label_set([Label("P1", "pain", "pin yếu", [1])],
                        [SystemInsight("pain", "nhanh hết điện", [1])])
    assert s["matched"] == 0
    print("    -> OK (đúng như mục Giới hạn của báo cáo nói)")

    print("\n[7] đọc file nhãn: bắt lỗi đúng chỗ")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_eval_"))
    good = {"trang_thai": "da_gan", "topic_id": "t", "reviews": [
        {"id": 1, "text": "a"}, {"id": 2, "text": "b"}, {"id": 3, "text": "c"}],
        "nhan": [{"id": "P1", "loai": "pain", "text": "x", "reviews": [1]}]}
    bad_cases = {
        "trỏ tới nhận xét không tồn tại": {**good, "nhan": [{"id": "P1", "text": "x", "reviews": [7]}]},
        "nhãn không trỏ tới nhận xét": {**good, "nhan": [{"id": "P1", "text": "x", "reviews": []}]},
        "loại sai": {**good, "nhan": [{"id": "P1", "loai": "khen", "text": "x", "reviews": [1]}]},
        "id nhận xét trùng": {**good, "reviews": good["reviews"] + [{"id": 1, "text": "d"}]},
        "nhận xét trống": {**good, "reviews": good["reviews"] + [{"id": 4, "text": " "}]},
        "ít hơn 3 nhận xét": {**good, "reviews": good["reviews"][:2]},
    }
    for label, data in bad_cases.items():
        p = tmp / "x.json"
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        try:
            load_label_set(p)
        except LabelError as exc:
            print(f"    {label:<32} -> bắt được: {str(exc)[:46]}")
        else:
            raise AssertionError(f"không bắt được: {label}")
    print("    -> OK")

    print("\n[8] file mẫu trống bị bỏ qua (không tính, không báo lỗi); không ghi đè")
    made = make_templates(tmp / "labels")
    again = make_templates(tmp / "labels")
    ready, pending, errors = discover_label_sets(tmp / "labels")
    print(f"    tạo {len(made)}, lần hai tạo {len(again)} · đã gán {len(ready)} · "
          f"còn trống {len(pending)} · lỗi {len(errors)}")
    assert len(made) == 5 and again == [] and not ready and len(pending) == 5 and not errors
    print("    -> OK")

    print("\n[9] chạy thật đường ống trên bộ ví dụ tổng hợp (mock, $0, KHÔNG ra web)")
    from module_1.services.search_client import SearchClient
    calls: List[str] = []
    real = SearchClient.search
    SearchClient.search = lambda self, q, max_results=None: calls.append(q) or real(self, q, max_results)
    try:
        ex = load_label_set(LABELS_DIR / "_vi_du_tong_hop.json")
        run = run_system_on(ex)
    finally:
        SearchClient.search = real
    sc = score_label_set(ex.labels, run["system"])
    print(f"    {len(ex.reviews)} nhận xét · {len(run['system'])} insight · "
          f"ánh xạ {run['ev_mapped']} nguồn · trích dẫn lạc {run['unmapped_citations']}")
    print(f"    tìm web: {len(calls)} lượt · chế độ {run['llm_mode']} · ${run['cost_usd']}")
    print(f"    P={sc['precision']} R={sc['recall']} (mock — số không mang nghĩa chất lượng)")
    assert run["llm_mode"] == "mock" and run["cost_usd"] == 0.0
    assert not calls, "đánh giá không được tìm web — nhãn chỉ phủ tập nhận xét đã cho"
    assert run["ev_mapped"] == len(ex.reviews), "mọi nhận xét phải ánh xạ được về id nguồn"
    assert not run["unmapped_citations"], "insight trích nguồn ngoài tập nhận xét đã gán"
    for k in ("precision", "recall"):
        assert sc[k] is None or 0.0 <= sc[k] <= 1.0
    print("    -> OK")

    print("\n[10] chỉ số từ bộ brief thật ở shared/mock_data/briefs")
    bm = brief_metrics(BRIEFS_DIR)
    print(f"    {bm['total']} brief · {bm['live']} live · {bm['mock']} mock · "
          f"G2 100% mọi brief: {bm['g2_all_100']}")
    summary = json.loads((BRIEFS_DIR / "summary.json").read_text(encoding="utf-8"))
    assert bm["total"] == len(summary["briefs"])
    assert bm["live"] == summary["live_briefs"], (bm["live"], summary["live_briefs"])
    assert all(r["mode"] in MODES for r in bm["rows"]), "chế độ phải lấy được cho mọi brief"
    print("    -> OK (khớp summary.json)")

    print("\n[11] báo cáo KHÔNG in số độ chính xác khi chưa có nhãn")
    rep = render_report(bm, [], ["a.json"], [], "—")
    assert "CHƯA CÓ NHÃN" in rep and "Precision |" not in rep
    for heading in ("## 0.", "## 1.", "## 2.", "## 3.", "## 4.", "## 5.", "## 7."):
        assert heading in rep, f"thiếu mục {heading}"
    print("    -> OK")

    print("\n[12] có nhãn chạy mock -> báo cáo có số NHƯNG cảnh báo không mang nghĩa")
    fake = [{"topic_id": "t", "file": "t.json", "reviews": 3, "annotator": "",
             "run": {"cost_usd": 0.0}, "score": sc}]
    rep = render_report(bm, fake, [], [], "mock")
    assert "KHÔNG phản ánh chất lượng thật" in rep and "Gộp (micro)" in rep
    print("    -> OK")

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)
    print("\n" + "=" * 68)
    print("TẤT CẢ PHÉP THỬ run_eval ĐẠT")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
