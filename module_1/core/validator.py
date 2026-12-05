"""
EvidenceValidator — chốt chặn cuối trước khi xuất brief
========================================================
Bước B2.2. Đây là nơi hiện thực hoá mục tiêu **G2** của đề cương: *100% pain
point và fact trong brief phải truy vết được về nguồn*.

Vì sao cần một lớp riêng dù đã có kiểm tra rải rác
---------------------------------------------------
Trước bước này hệ thống có hai chỗ kiểm tra, cả hai đều chỉ che một phần:

* `ResearchState.add_pain_point()` (B0.2) — chặn pain point không có nguồn,
  nhưng chỉ tại thời điểm thêm vào, và không nhìn `products`, `outline`,
  `audience_insights`.
* `InsightSynthesizerAgent._validate_outline()` (B1.5) — chỉ kiểm `outline`.

Nghĩa là **chưa có ai kiểm toàn bộ brief ở dạng cuối cùng**. Một claim có thể
mất nguồn sau khi được thêm vào (ví dụ Gap-filling dựng lại state), hoặc đi
đường khác vào brief mà không qua hai cửa trên. File này kiểm lại từ đầu, trên
đúng đối tượng `ContentBrief` sắp giao cho Module 2.

Hai mức kiểm tra
----------------
**Mức 1 — id nguồn có tồn tại không** (chống LLM bịa id). Mọi
`evidence`, `fact_sources`, `outline[].evidence` phải tra được trong
`EvidenceRegistry`. Id không tồn tại bị gỡ; claim hết nguồn thì bị loại khỏi
brief và ghi vào `gaps`.

**Mức 2 — giá trị có đúng của sản phẩm này không** (chống trích sai chỗ).
Đây là điểm yếu đã biết của B1.1: `_verify_fields` chỉ hỏi *"giá trị này có
xuất hiện ở đâu đó trên trang không"*. Trên một trang có nhiều sản phẩm (hoặc
có phụ kiện, sản phẩm gợi ý, quảng cáo), một mức giá **của sản phẩm khác** vẫn
trả lời "có" và lọt qua. Khi chạy thử, một mức giá mock `4.990.000đ` đã lọt
đúng theo cơ chế này.

Cách xử lý: với các fact mang tính cam kết (giá, bảo hành), giá trị phải xuất
hiện **gần tên sản phẩm** trong nội dung nguồn, không chỉ "có mặt đâu đó".
Khoảng cách đo bằng số ký tự sau khi chuẩn hoá, ngưỡng mặc định
`DEFAULT_PROXIMITY_WINDOW`. Cách này không hoàn hảo — nó vẫn là suy luận theo
vị trí văn bản, không phải hiểu cấu trúc DOM — nhưng loại được đúng trường hợp
trang nhiều sản phẩm, và quan trọng hơn là **không bắt oan**: nếu không tìm
thấy tên sản phẩm trong nguồn, hoặc nguồn không có nội dung lưu lại, kết quả
được ghi là "không kiểm được" và giá trị vẫn được giữ.

Dùng:

    validator = EvidenceValidator(state.evidence, on_gap=state.add_gap)
    report = validator.validate_brief(brief)        # sửa trực tiếp trên brief
    brief.metadata["validation"] = report.to_dict()

Tự kiểm tra:  python -m module_1.core.validator
"""

from __future__ import annotations

import os
import re
import sys
import unicodedata
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.core.state import EvidenceItem, EvidenceRegistry
from shared.schemas.brief import ContentBrief, OutlineSection

# ============================================================
# Hằng số
# ============================================================

# Loại claim — dùng cho bảng bóc tách trong báo cáo
CLAIM_PAIN = "pain_point"
CLAIM_DESIRE = "desire"
CLAIM_OBJECTION = "objection"
CLAIM_PRODUCT = "product"
CLAIM_OUTLINE = "outline_section"

CLAIM_KINDS = (CLAIM_PAIN, CLAIM_DESIRE, CLAIM_OBJECTION, CLAIM_PRODUCT, CLAIM_OUTLINE)

# Hành động đã áp dụng cho một claim có vấn đề
ACT_REMOVED = "removed"              # loại khỏi brief vì không còn nguồn hợp lệ
ACT_IDS_STRIPPED = "ids_stripped"    # gỡ id bịa, claim vẫn còn nguồn thật nên được giữ
ACT_FACT_REMOVED = "fact_removed"    # gỡ một fact của sản phẩm
ACT_FLAGGED = "flagged"              # chỉ cảnh báo, không sửa
ACT_EXEMPTED = "exempted"            # được miễn yêu cầu nguồn (mục kết luận không nêu số)
ACT_MERGED = "merged"                # gộp vào một sản phẩm trùng tên

# Từ xuất hiện trong tên sản phẩm nhưng KHÔNG dùng để phân biệt sản phẩm.
# Dùng khi gộp bản trùng — xem `EvidenceValidator._same_product`.
NAME_NOISE_TOKENS = frozenset({
    "chinh", "hang", "chinhhang", "moi", "new", "nguyen", "seal", "box", "fullbox",
    "vn", "vna", "quoc", "te", "ban", "phien", "dien", "thoai", "may", "tinh",
    "smartphone", "dt", "va", "la", "cua", "gia", "re", "tot",
})

# Kết quả đối chiếu một giá trị với nội dung nguồn
GROUND_OK = "ok"              # có trong nguồn, và gần tên sản phẩm (nếu kiểm được)
GROUND_FAR = "far"            # có trong nguồn nhưng cách tên sản phẩm quá xa
GROUND_ABSENT = "absent"      # không có trong nguồn
GROUND_UNKNOWN = "unknown"    # không kiểm được (nguồn rỗng, giá trị quá ngắn, không thấy tên)
GROUND_NOISE = "noise"        # số tiền nằm trong khối khuyến mãi / trả góp, không phải giá bán

# Các fact phải nằm gần tên sản phẩm mới được nhận. Đây là những con số mà
# người đọc brief sẽ dùng để ra quyết định mua, nên sai là sai nặng.
PROXIMITY_FACTS = frozenset({"price", "price_original", "sale_price", "warranty"})

# Những fact là SỐ TIỀN — phải kiểm thêm ngữ cảnh quanh con số (xem dưới)
MONEY_FACTS = frozenset({"price", "price_original", "sale_price"})

# Dấu hiệu cho thấy một con số tiền KHÔNG phải giá bán của sản phẩm
# ---------------------------------------------------------------
# Phép kiểm vị trí (gần tên sản phẩm) không đủ: trang sản phẩm thật nhồi rất
# nhiều con số tiền ngay cạnh tên máy mà không có cái nào là giá bán. Đo trên
# trang thật thegioididong.com/dtdd/samsung-galaxy-s25 ngày 22/11/2026, brief
# đã nhận sai 3.890.000đ làm giá của máy 22,99 triệu, và ngữ cảnh của nó là:
#
#     "... | Chọn 1 trong các khuyến mãi | : | Giảm giá 3,890,000đ | Phiếu mua hàng ..."
#
# Cùng trang đó còn có "Trợ giá đến 5,000,000Đ" (thu cũ đổi mới),
# "Gói an tâm sử dụng +945.000đ", "NHẬN HOÀN NGAY ĐẾN 800.000đ",
# "Phiếu mua hàng ... 500,000đ". Trong khi giá thật nằm ở ngữ cảnh sạch:
# "Giá bán tại Việt Nam | Samsung Galaxy S25 256GB | 799,99$ | 22.990.000đ".
#
# Nên quy tắc: một con số tiền chỉ được nhận làm giá nếu nó có **ít nhất một
# lần xuất hiện** mà ngữ cảnh xung quanh không chứa dấu hiệu nào dưới đây.
PRICE_NOISE_MARKERS = (
    "giảm giá", "giam gia", "khuyến mãi", "khuyen mai", "trợ giá", "tro gia",
    "thu cũ", "thu cu", "phiếu mua hàng", "phieu mua hang", "voucher",
    "gói an tâm", "goi an tam", "bảo hiểm", "bao hiem", "hoàn ngay", "hoan ngay",
    "hoàn tiền", "hoan tien", "tiết kiệm", "tiet kiem", "trả góp", "tra gop",
    "/tháng", "/thang", "mỗi tháng", "moi thang", "ưu đãi", "uu dai",
    "quà tặng", "qua tang", "phụ kiện", "phu kien", "combo", "trừ giá",
    "giá trị đơn hàng", "gia tri don hang", "mở thẻ", "mo the", "tín dụng",
    "tin dung", "tặng", "tang kem", "chiết khấu", "chiet khau",
)

# Số ký tự lấy quanh mỗi lần xuất hiện để xét ngữ cảnh.
#
# Cửa sổ TRƯỚC rộng (70) vì trên dữ liệu thật mọi dấu hiệu nhiễu đều đứng
# trước con số: "Giảm giá 3,890,000đ", "Trợ giá đến 5,000,000Đ",
# "Gói an tâm sử dụng +945.000đ", "NHẬN HOÀN NGAY ĐẾN 800.000đ".
#
# Cửa sổ SAU hẹp (15) và đây là một con số đã phải sửa: để 30 thì
# "26.490.000đ" — giá bản 512GB, một giá bán hợp lệ — bị loại oan, vì cửa sổ
# quét sang dòng kế tiếp và gặp cụm "Thu cũ Đổi mới: Trợ giá đến". 15 ký tự vẫn
# đủ bắt hậu tố dính liền con số như "/tháng" trong "1.916.000đ/tháng".
PRICE_CONTEXT_BEFORE = 70
PRICE_CONTEXT_AFTER = 15

_MONEY_IN_TEXT = re.compile(
    r"\d{1,3}(?:[.,]\d{3}){1,4}\s*(?:₫|đ|Đ|VNĐ|VND)?", re.IGNORECASE
)

# Khoảng cách tối đa (ký tự đã chuẩn hoá) giữa tên sản phẩm và giá trị fact.
# Chọn 1500 sau khi đo trên trang thật: trên thegioididong.com/dtdd/iphone-16
# tên và giá cách nhau vài trăm ký tự, còn trang danh mục Tiki thì các mức giá
# của sản phẩm khác cách tên sản phẩm đầu tiên hàng nghìn ký tự.
DEFAULT_PROXIMITY_WINDOW = 1500

# Giá trị ngắn hơn ngưỡng này thì không đối chiếu — dễ báo sai
MIN_CHECKABLE_LEN = 3

# Số lần xuất hiện tối đa cần xét của một chuỗi, chặn trường hợp bệnh lý
MAX_OCCURRENCES = 200

# Từ quá chung, không dùng làm mốc định vị tên sản phẩm
_STOP_TOKENS = frozenset({
    "điện", "thoại", "máy", "chính", "hãng", "mới", "bản", "loại", "sản", "phẩm",
    "cao", "cấp", "giá", "rẻ", "tốt", "nhất", "dùng", "cho", "của", "với", "và",
    "the", "and", "for", "new", "pro", "plus", "max", "mini", "model",
})

# Chuẩn hoá để so khớp nới lỏng. Giữ y hệt quy tắc của
# `ProductFactCollectorAgent._normalize_for_match` (B1.1) để hai lớp kiểm tra
# không cho ra kết quả khác nhau trên cùng một dữ liệu.
_STRIP_FOR_MATCH = re.compile(r"[\s.,:;đ₫]+")


def normalize_for_match(text: str) -> str:
    """Bỏ dấu cách, dấu câu và ký hiệu tiền để so khớp nới lỏng, hạ chữ thường."""
    return _STRIP_FOR_MATCH.sub("", (text or "").lower())


def makes_numeric_claim(points: Iterable[str]) -> bool:
    """
    Mục outline này có nêu con số nào không?

    Dùng để quyết định mục kết luận có được miễn yêu cầu nguồn hay không: "Lưu ý
    trước khi mua" thì không cần nguồn, nhưng "Giá chỉ 4.890.000đ" thì phải có.
    """
    return bool(re.search(r"\d", " ".join(points or [])))


def anchor_tokens(name: str, *, min_len: int = 4, max_tokens: int = 4) -> List[str]:
    """
    Rút các từ đặc trưng của tên sản phẩm để làm mốc định vị trong nội dung nguồn.

    Không so khớp cả tên vì LLM thường làm sạch tên ("Điện thoại iPhone 16 128GB"
    trong khi trang ghi "iPhone 16 128GB"), so cả cụm sẽ trượt. Lấy các token dài
    nhất, bỏ từ quá chung.
    """
    raw = re.findall(r"[0-9a-zA-ZÀ-ỹ]+", name or "")
    tokens = [t for t in raw if len(t) >= min_len and t.lower() not in _STOP_TOKENS]
    tokens.sort(key=len, reverse=True)

    out: List[str] = []
    for token in tokens:
        key = normalize_for_match(token)
        if key and key not in {normalize_for_match(x) for x in out}:
            out.append(token)
        if len(out) >= max_tokens:
            break
    return out


def _occurrences(needle: str, haystack: str) -> List[int]:
    """Mọi vị trí xuất hiện của `needle` trong `haystack` (đều đã chuẩn hoá)."""
    if not needle or not haystack:
        return []
    out: List[int] = []
    start = 0
    while len(out) < MAX_OCCURRENCES:
        pos = haystack.find(needle, start)
        if pos < 0:
            break
        out.append(pos)
        start = pos + 1
    return out


# ============================================================
# Kết quả đối chiếu một giá trị
# ============================================================

@dataclass
class Grounding:
    """Kết quả đối chiếu một giá trị fact với nội dung của nguồn đã trích dẫn."""

    status: str = GROUND_UNKNOWN
    distance: int = -1          # khoảng cách nhỏ nhất tới tên sản phẩm, -1 nếu không đo được
    anchor_found: bool = False  # có tìm thấy tên sản phẩm trong nguồn không
    source_id: str = ""         # nguồn cho kết quả tốt nhất

    @property
    def ok(self) -> bool:
        return self.status in (GROUND_OK, GROUND_UNKNOWN)


# Thứ tự ưu tiên khi một giá trị được đối chiếu với nhiều nguồn: chỉ cần MỘT
# nguồn xác nhận được là đủ.
_GROUND_RANK = {GROUND_OK: 4, GROUND_UNKNOWN: 3, GROUND_NOISE: 2, GROUND_FAR: 1,
                GROUND_ABSENT: 0}


# ============================================================
# Ngữ cảnh của một con số tiền
# ============================================================

def _digits(text: str) -> str:
    return re.sub(r"[^0-9]", "", text or "")


def money_contexts(value: str, source_text: str) -> List[str]:
    """
    Mọi đoạn ngữ cảnh quanh các lần con số tiền `value` xuất hiện trong nguồn.

    So theo CHỮ SỐ nên "3,890,000", "3.890.000" và "3890000đ" đều khớp nhau —
    LLM hay đổi cách ngăn nhóm so với trang gốc.
    """
    target = _digits(value)
    if len(target) < 6:          # dưới 100.000 thì không xét, dễ trùng số thường
        return []

    out: List[str] = []
    for match in _MONEY_IN_TEXT.finditer(source_text or ""):
        if _digits(match.group(0)) != target:
            continue
        start = max(0, match.start() - PRICE_CONTEXT_BEFORE)
        out.append(source_text[start:match.end() + PRICE_CONTEXT_AFTER])
        if len(out) >= MAX_OCCURRENCES:
            break
    return out


def has_clean_money_context(value: str, source_text: str) -> Tuple[bool, str]:
    """
    Con số tiền này có ít nhất một lần xuất hiện ở ngữ cảnh KHÔNG phải khuyến
    mãi / trả góp / thu cũ đổi mới không?

    Trả `(sạch, dấu_hiệu_nhiễu_gặp_phải)`. Không tìm thấy lần nào thì coi là
    sạch (`True`) và để lớp kiểm khác xử lý — nhiệm vụ của hàm này chỉ là xét
    ngữ cảnh, không xét sự tồn tại.
    """
    contexts = money_contexts(value, source_text)
    if not contexts:
        return True, ""

    markers_hit: List[str] = []
    for context in contexts:
        lowered = context.lower()
        hits = [m for m in PRICE_NOISE_MARKERS if m in lowered]
        if not hits:
            return True, ""          # có một lần xuất hiện sạch là đủ
        markers_hit.extend(hits)

    # Mọi lần xuất hiện đều nằm trong khối nhiễu
    unique = []
    for marker in markers_hit:
        if marker not in unique:
            unique.append(marker)
    return False, ", ".join(unique[:3])


def check_value_in_source(
    value: str,
    source_text: str,
    *,
    anchor: str = "",
    window: int = DEFAULT_PROXIMITY_WINDOW,
) -> Grounding:
    """
    Giá trị `value` có thật nằm trong `source_text`, và có gần `anchor` không?

    `anchor` là tên sản phẩm. Truyền chuỗi rỗng nếu chỉ cần kiểm "có mặt trong
    nguồn" mà không cần xét vị trí.

    Trả `Grounding`. Quy ước quan trọng: **không kiểm được thì không kết luận
    sai** — trả `GROUND_UNKNOWN` để bên gọi giữ lại giá trị và ghi vào mục
    "không kiểm được" của báo cáo, chứ không gỡ oan.
    """
    value = (value or "").strip()
    if len(value) < MIN_CHECKABLE_LEN:
        return Grounding(GROUND_UNKNOWN)

    hay = normalize_for_match(source_text)
    needle = normalize_for_match(value)
    if not hay or not needle:
        return Grounding(GROUND_UNKNOWN)

    value_positions = _occurrences(needle, hay)
    if not value_positions:
        return Grounding(GROUND_ABSENT)

    if not anchor:
        return Grounding(GROUND_OK)

    anchor_positions: List[int] = []
    for token in anchor_tokens(anchor):
        anchor_positions.extend(_occurrences(normalize_for_match(token), hay))

    if not anchor_positions:
        # Có giá trị trong nguồn nhưng không định vị được tên sản phẩm -> không
        # đủ căn cứ để nói giá trị này thuộc sản phẩm khác.
        return Grounding(GROUND_UNKNOWN, anchor_found=False)

    distance = min(abs(v - a) for v in value_positions for a in anchor_positions)
    status = GROUND_OK if distance <= window else GROUND_FAR
    return Grounding(status, distance=distance, anchor_found=True)


# ============================================================
# Báo cáo
# ============================================================

@dataclass
class ValidationIssue:
    """Một vấn đề đã phát hiện và cách đã xử lý."""

    claim_kind: str
    target: str
    reason: str
    action: str
    bad_ids: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        data = {
            "claim_kind": self.claim_kind,
            "target": self.target,
            "reason": self.reason,
            "action": self.action,
        }
        if self.bad_ids:
            data["bad_ids"] = self.bad_ids
        return data

    def __str__(self) -> str:
        return f"[{self.action}] {self.claim_kind} \"{self.target}\": {self.reason}"


@dataclass
class ValidationReport:
    """
    Số liệu kiểm chứng của một brief — đi vào `brief.metadata["validation"]`.

    Hai con số tỉ lệ nói hai chuyện khác nhau, cần đọc đúng:

    * `coverage_before_pct` — tỉ lệ claim **đã có nguồn hợp lệ ngay khi các
      sub-agent sinh ra**. Đây là chỉ số chất lượng của agent, dùng cho báo cáo
      đánh giá ở B4.2. Thấp nghĩa là LLM bịa nhiều.
    * `coverage_after_pct` — tỉ lệ claim có nguồn trong brief **sau khi đã dọn**.
      Phải luôn là 100%, nếu không thì validator có lỗi. Đây là cam kết G2 với
      Module 2.
    """

    by_kind: Dict[str, Dict[str, int]] = field(default_factory=dict)
    issues: List[ValidationIssue] = field(default_factory=list)

    ids_checked: int = 0
    ids_invalid: int = 0
    invalid_ids: List[str] = field(default_factory=list)

    facts_checked: int = 0
    facts_absent: int = 0            # giá trị không có trong nguồn -> đã gỡ
    facts_far: int = 0               # có trong nguồn nhưng xa tên sản phẩm
    facts_noise: int = 0             # số tiền nằm trong khối khuyến mãi -> đã gỡ
    facts_unverifiable: int = 0      # không kiểm được, giữ lại và ghi nhận
    products_merged: int = 0         # sản phẩm trùng tên đã gộp

    unsourced_remaining: int = 0     # claim còn lại mà không có nguồn (phải là 0 hoặc mục được miễn)

    # ---------- ghi ----------

    def _bucket(self, kind: str) -> Dict[str, int]:
        return self.by_kind.setdefault(kind, {"total": 0, "sourced": 0, "removed": 0, "exempted": 0})

    def count_claim(self, kind: str, *, sourced: bool, removed: bool = False,
                    exempted: bool = False) -> None:
        bucket = self._bucket(kind)
        bucket["total"] += 1
        if sourced:
            bucket["sourced"] += 1
        if removed:
            bucket["removed"] += 1
        if exempted:
            bucket["exempted"] += 1

    def add_issue(self, issue: ValidationIssue) -> None:
        self.issues.append(issue)

    def note_ids(self, valid: Sequence[str], invalid: Sequence[str]) -> None:
        self.ids_checked += len(valid) + len(invalid)
        self.ids_invalid += len(invalid)
        for bad in invalid:
            if bad not in self.invalid_ids:
                self.invalid_ids.append(bad)

    # ---------- đọc ----------

    @property
    def total_claims(self) -> int:
        return sum(b["total"] for b in self.by_kind.values())

    @property
    def sourced_claims(self) -> int:
        return sum(b["sourced"] for b in self.by_kind.values())

    @property
    def removed_claims(self) -> int:
        return sum(b["removed"] for b in self.by_kind.values())

    @property
    def exempted_claims(self) -> int:
        return sum(b["exempted"] for b in self.by_kind.values())

    @property
    def coverage_before_pct(self) -> float:
        total = self.total_claims
        return 100.0 if total == 0 else round(self.sourced_claims * 100.0 / total, 2)

    @property
    def coverage_after_pct(self) -> float:
        """Tỉ lệ claim CÒN LẠI trong brief có nguồn hợp lệ."""
        kept = self.total_claims - self.removed_claims
        if kept == 0:
            return 100.0
        return round((kept - self.unsourced_remaining) * 100.0 / kept, 2)

    @property
    def passed(self) -> bool:
        """Brief đạt cam kết G2 sau khi dọn."""
        return self.unsourced_remaining == 0

    def to_dict(self, max_issues: int = 40) -> Dict[str, Any]:
        return {
            "validator_version": VERSION,
            "passed": self.passed,
            "total_claims": self.total_claims,
            "sourced_claims": self.sourced_claims,
            "removed_claims": self.removed_claims,
            "exempted_claims": self.exempted_claims,
            "coverage_before_pct": self.coverage_before_pct,
            "coverage_after_pct": self.coverage_after_pct,
            "evidence_ids": {
                "checked": self.ids_checked,
                "invalid": self.ids_invalid,
                "invalid_list": self.invalid_ids[:20],
            },
            "product_facts": {
                "checked": self.facts_checked,
                "absent_from_source": self.facts_absent,
                "far_from_product_name": self.facts_far,
                "promo_block_not_a_price": self.facts_noise,
                "unverifiable": self.facts_unverifiable,
            },
            "products_merged": self.products_merged,
            "by_kind": self.by_kind,
            "issues": [i.to_dict() for i in self.issues[:max_issues]],
            "issues_total": len(self.issues),
        }

    def summary(self) -> str:
        lines = [
            f"Kiểm chứng brief: {self.sourced_claims}/{self.total_claims} claim có nguồn "
            f"({self.coverage_before_pct}%) trước khi dọn, "
            f"{self.coverage_after_pct}% sau khi dọn",
            f"  id nguồn    : {self.ids_checked} kiểm, {self.ids_invalid} không tồn tại",
            f"  fact sản phẩm: {self.facts_checked} kiểm, {self.facts_absent} không có trong nguồn, "
            f"{self.facts_far} xa tên sản phẩm, {self.facts_unverifiable} không kiểm được",
            f"  đã loại     : {self.removed_claims} claim, miễn trừ {self.exempted_claims}",
        ]
        for issue in self.issues[:8]:
            lines.append(f"  - {issue}")
        if len(self.issues) > 8:
            lines.append(f"  ... và {len(self.issues) - 8} vấn đề nữa")
        return "\n".join(lines)


VERSION = "validator.v1"


# ============================================================
# EvidenceValidator
# ============================================================

def _dedup(ids: Iterable[str]) -> List[str]:
    """Khử trùng lặp nhưng giữ thứ tự, để log đọc được."""
    seen = set()
    out: List[str] = []
    for value in ids:
        if value not in seen:
            seen.add(value)
            out.append(value)
    return out


class EvidenceValidator:
    """
    Kiểm chứng toàn bộ một `ContentBrief` trước khi giao cho Module 2.

    Args:
        registry:   sổ nguồn của lần nghiên cứu này
        on_gap:     hàm ghi gap (thường là `state.add_gap`) để brief nói rõ
                    claim nào đã bị loại và vì sao
        proximity_window:  khoảng cách tối đa giữa tên sản phẩm và giá trị fact
        proximity_action:  "remove" gỡ fact xa tên sản phẩm, "flag" chỉ cảnh báo
        allow_unsourced_closing_section: mục outline cuối không nêu con số thì
                    được miễn yêu cầu nguồn (mục "Lưu ý trước khi mua")
    """

    def __init__(
        self,
        registry: EvidenceRegistry,
        *,
        on_gap: Optional[Callable[[str], None]] = None,
        proximity_window: int = DEFAULT_PROXIMITY_WINDOW,
        proximity_action: str = "remove",
        proximity_facts: Iterable[str] = PROXIMITY_FACTS,
        allow_unsourced_closing_section: bool = True,
    ):
        if proximity_action not in ("remove", "flag"):
            raise ValueError("proximity_action chỉ nhận 'remove' hoặc 'flag'")
        self.registry = registry
        self.on_gap = on_gap
        self.proximity_window = proximity_window
        self.proximity_action = proximity_action
        self.proximity_facts = frozenset(proximity_facts)
        self.allow_unsourced_closing_section = allow_unsourced_closing_section

    # ------------------------------------------------------------
    # API chính
    # ------------------------------------------------------------

    def validate_brief(self, brief: ContentBrief) -> ValidationReport:
        """
        Kiểm và **dọn trực tiếp trên `brief`**, trả về báo cáo.

        Sau khi gọi, brief chỉ còn claim có nguồn tra được (trừ mục outline kết
        luận được miễn). Mọi thứ bị loại đều được ghi vào `brief.gaps` qua
        `on_gap`, để Module 2 biết là thiếu chứ không tưởng là không có vấn đề.
        """
        report = ValidationReport()

        brief.pain_points = self._filter_claims(brief.pain_points, CLAIM_PAIN, report)
        brief.audience_insights.desires = self._filter_claims(
            brief.audience_insights.desires, CLAIM_DESIRE, report
        )
        brief.audience_insights.objections = self._filter_claims(
            brief.audience_insights.objections, CLAIM_OBJECTION, report
        )
        brief.products = self._filter_products(brief.products, report)
        brief.products = self._merge_duplicate_products(brief.products, report)
        brief.outline = self._filter_outline(brief.outline, report)

        return report

    # ------------------------------------------------------------
    # Gộp sản phẩm trùng
    # ------------------------------------------------------------

    @staticmethod
    def _name_tokens(name: str) -> frozenset:
        """Tập từ của tên sản phẩm, bỏ dấu câu và dấu tiếng Việt."""
        stripped = unicodedata.normalize("NFD", str(name or ""))
        stripped = "".join(ch for ch in stripped if unicodedata.category(ch) != "Mn")
        stripped = stripped.replace("đ", "d").replace("Đ", "D").lower()
        return frozenset(t for t in re.findall(r"[a-z0-9]+", stripped) if t)

    @classmethod
    def _same_product(cls, name_a: str, name_b: str) -> bool:
        """
        Hai tên này có cùng chỉ một sản phẩm không?

        Quy tắc **bảo thủ có chủ ý**: chỉ gộp khi hai tập từ bằng nhau, hoặc khi
        tập này nằm trong tập kia và phần dôi ra TOÀN BỘ là từ vô nghĩa về mặt
        phân biệt sản phẩm (xem `NAME_NOISE_TOKENS`).

        Vì sao không dùng quy tắc "tập con là trùng": "Xiaomi 15" sẽ bị gộp vào
        "Xiaomi 15 Pro" — hai máy khác nhau, khác giá. Gộp sai hai sản phẩm còn
        tệ hơn để chúng trùng, vì nó trộn giá của máy này sang máy kia.

        Trường hợp thật đã gặp (chạy chế độ E ngày 22/11/2026): "Xiaomi 15 5G
        12GB/512GB", "Xiaomi 15 5G (12GB | 512GB)" và "Xiaomi 15 5G (12GB -
        512GB) - Chính Hãng" là một máy, vào brief thành ba dòng với ba giá khác
        nhau.
        """
        tokens_a, tokens_b = cls._name_tokens(name_a), cls._name_tokens(name_b)
        if not tokens_a or not tokens_b:
            return False
        if tokens_a == tokens_b:
            return True
        smaller, larger = sorted((tokens_a, tokens_b), key=len)
        if not smaller <= larger:
            return False
        return (larger - smaller) <= NAME_NOISE_TOKENS

    def _merge_duplicate_products(
        self, products: Sequence[Any], report: ValidationReport
    ) -> List[Any]:
        """Gộp các sản phẩm cùng tên, hợp nhất fact và nguồn."""
        kept: List[Any] = []

        for product in products or []:
            target = None
            for existing in kept:
                if self._same_product(existing.name, product.name):
                    target = existing
                    break

            if target is None:
                kept.append(product)
                continue

            report.products_merged += 1
            before = dict(target.facts)

            # Fact: giữ giá trị đã có, chỉ bổ sung trường còn trống. Bản đầu tiên
            # đã đi qua kiểm chứng nên được tin hơn.
            for key, value in (product.facts or {}).items():
                if key not in target.facts or not target.facts.get(key):
                    target.facts[key] = value

            target.fact_sources = _dedup(list(target.fact_sources)
                                         + list(product.fact_sources or []))
            # Giữ tên dài hơn: nó thường là tên đầy đủ hơn
            if len(product.name) > len(target.name):
                target.name = product.name
            if not target.affiliate_url and product.affiliate_url:
                target.affiliate_url = product.affiliate_url

            added = [k for k in target.facts if k not in before]
            report.add_issue(ValidationIssue(
                claim_kind=CLAIM_PRODUCT, target=target.name[:70],
                reason=(f"gộp với bản trùng tên \"{product.name[:40]}\""
                        + (f", bổ sung {added}" if added else "")),
                action=ACT_MERGED,
            ))
            self._gap(
                f"Đã gộp {report.products_merged} bản trùng của sản phẩm "
                f"'{target.name[:60]}' — kiểm lại nếu đây là hai phiên bản khác nhau"
            )

        return kept

    # ------------------------------------------------------------
    # Claim dạng {text, evidence} — pain point, desire, objection
    # ------------------------------------------------------------

    def _filter_claims(self, claims: Sequence[Any], kind: str, report: ValidationReport) -> List[Any]:
        """Giữ lại claim còn ít nhất một id nguồn tra được."""
        kept: List[Any] = []

        for claim in claims or []:
            target = str(getattr(claim, "text", ""))[:80]
            valid, invalid = self.registry.validate_ids(getattr(claim, "evidence", []) or [])
            report.note_ids(valid, invalid)

            if invalid:
                report.add_issue(ValidationIssue(
                    claim_kind=kind, target=target,
                    reason="trích id nguồn không tồn tại trong registry",
                    action=ACT_IDS_STRIPPED if valid else ACT_REMOVED,
                    bad_ids=list(invalid),
                ))

            if not valid:
                report.count_claim(kind, sourced=False, removed=True)
                self._gap(f"Đã loại {kind} vì không có nguồn tra được: {target}")
                continue

            claim.evidence = _dedup(valid)
            report.count_claim(kind, sourced=True)
            kept.append(claim)

        return kept

    # ------------------------------------------------------------
    # Sản phẩm — kiểm cả id nguồn và từng giá trị fact
    # ------------------------------------------------------------

    def _filter_products(self, products: Sequence[Any], report: ValidationReport) -> List[Any]:
        kept: List[Any] = []

        for product in products or []:
            name = str(getattr(product, "name", ""))[:80]
            valid, invalid = self.registry.validate_ids(getattr(product, "fact_sources", []) or [])
            report.note_ids(valid, invalid)

            if invalid:
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_PRODUCT, target=name,
                    reason="fact_sources trích id không tồn tại",
                    action=ACT_IDS_STRIPPED if valid else ACT_REMOVED,
                    bad_ids=list(invalid),
                ))

            if not valid:
                report.count_claim(CLAIM_PRODUCT, sourced=False, removed=True)
                self._gap(f"Đã loại sản phẩm vì không có nguồn tra được: {name}")
                continue

            product.fact_sources = _dedup(valid)
            sources = [item for item in (self.registry.get(i) for i in product.fact_sources)
                       if item is not None]

            # Tên sản phẩm phải có dấu vết trong nguồn, nếu không thì cả sản phẩm
            # là do bịa ra. So theo token đặc trưng vì LLM thường làm sạch tên.
            if not self._name_appears(product.name, sources):
                report.count_claim(CLAIM_PRODUCT, sourced=False, removed=True)
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_PRODUCT, target=name,
                    reason="không tìm thấy dấu vết tên sản phẩm trong nội dung nguồn đã trích",
                    action=ACT_REMOVED,
                ))
                self._gap(f"Đã loại sản phẩm vì tên không xuất hiện trong nguồn: {name}")
                continue

            self._validate_facts(product, sources, report)
            report.count_claim(CLAIM_PRODUCT, sourced=True)
            kept.append(product)

        return kept

    def _name_appears(self, name: str, sources: Sequence[EvidenceItem]) -> bool:
        """
        Tên sản phẩm có dấu vết trong nội dung nguồn không?

        Trả True khi **không kiểm được** (nguồn chưa lưu nội dung, hoặc tên không
        có token nào đủ đặc trưng) — nguyên tắc không bắt oan.
        """
        tokens = anchor_tokens(name)
        if not tokens:
            return True

        bodies = [normalize_for_match(s.content) for s in sources if s.content]
        if not bodies:
            return True

        return any(normalize_for_match(t) in body for t in tokens for body in bodies)

    def _validate_facts(
        self, product: Any, sources: Sequence[EvidenceItem], report: ValidationReport
    ) -> None:
        """Đối chiếu từng fact của sản phẩm với nội dung nguồn đã trích dẫn."""
        facts: Dict[str, Any] = dict(getattr(product, "facts", {}) or {})
        name = str(getattr(product, "name", ""))

        for key, raw_value in list(facts.items()):
            value = raw_value if isinstance(raw_value, str) else str(raw_value)
            needs_anchor = key.lower() in self.proximity_facts
            grounding = self._ground(value, sources, anchor=name if needs_anchor else "")

            report.facts_checked += 1

            # Số tiền: xét thêm ngữ cảnh. Một con số nằm trong khối khuyến mãi
            # hay trả góp thì dù có trên trang và dù ở ngay cạnh tên sản phẩm
            # cũng KHÔNG phải giá bán.
            if key.lower() in MONEY_FACTS and grounding.status in (GROUND_OK,
                                                                   GROUND_UNKNOWN):
                clean, markers = self._money_context_clean(value, sources)
                if not clean:
                    report.facts_noise += 1
                    facts.pop(key, None)
                    report.add_issue(ValidationIssue(
                        claim_kind=CLAIM_PRODUCT,
                        target=f"{name[:50]} · {key}={value[:40]}",
                        reason=(f"con số chỉ xuất hiện trong khối khuyến mãi/trả góp "
                                f"(dấu hiệu: {markers}) — không phải giá bán"),
                        action=ACT_FACT_REMOVED,
                    ))
                    self._gap(
                        f"Đã gỡ '{key}' của {name[:60]}: con số nằm trong khối "
                        f"{markers}, không phải giá bán của sản phẩm"
                    )
                    continue

            if grounding.status == GROUND_OK:
                continue

            if grounding.status == GROUND_UNKNOWN:
                report.facts_unverifiable += 1
                continue

            if grounding.status == GROUND_ABSENT:
                report.facts_absent += 1
                facts.pop(key, None)
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_PRODUCT, target=f"{name[:50]} · {key}={value[:40]}",
                    reason="giá trị không xuất hiện trong nội dung nguồn đã trích dẫn",
                    action=ACT_FACT_REMOVED,
                ))
                self._gap(
                    f"Đã gỡ '{key}' của {name[:60]} vì không tìm thấy trong nguồn — cần kiểm lại"
                )
                continue

            # GROUND_FAR — có trên trang nhưng không thuộc vùng của sản phẩm này
            report.facts_far += 1
            reason = (
                f"giá trị có trên trang nhưng cách tên sản phẩm {grounding.distance} ký tự "
                f"(ngưỡng {self.proximity_window}) — khả năng là của sản phẩm khác trên cùng trang"
            )
            if self.proximity_action == "remove":
                facts.pop(key, None)
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_PRODUCT, target=f"{name[:50]} · {key}={value[:40]}",
                    reason=reason, action=ACT_FACT_REMOVED,
                ))
                self._gap(
                    f"Đã gỡ '{key}' của {name[:60]}: giá trị nằm xa tên sản phẩm trên trang nguồn, "
                    f"không chắc là của sản phẩm này"
                )
            else:
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_PRODUCT, target=f"{name[:50]} · {key}={value[:40]}",
                    reason=reason, action=ACT_FLAGGED,
                ))

        product.facts = facts

    @staticmethod
    def _money_context_clean(
        value: str, sources: Sequence[EvidenceItem]
    ) -> Tuple[bool, str]:
        """Sạch ở ÍT NHẤT MỘT nguồn là đủ — xem `has_clean_money_context`."""
        markers = ""
        for item in sources:
            if not item.content:
                continue
            clean, hit = has_clean_money_context(value, item.content)
            if clean:
                return True, ""
            markers = markers or hit
        return (False, markers) if markers else (True, "")

    def _ground(self, value: str, sources: Sequence[EvidenceItem], *, anchor: str) -> Grounding:
        """Đối chiếu một giá trị với nhiều nguồn, lấy kết quả tốt nhất."""
        best = Grounding(GROUND_ABSENT)
        checked_any = False

        for item in sources:
            if not item.content:
                continue
            checked_any = True
            result = check_value_in_source(
                value, item.content, anchor=anchor, window=self.proximity_window
            )
            result.source_id = item.id
            if _GROUND_RANK[result.status] > _GROUND_RANK[best.status]:
                best = result
            if best.status == GROUND_OK:
                break

        if not checked_any:
            # Nguồn chưa lưu nội dung (ví dụ URL đăng ký nhưng chưa cào xong)
            return Grounding(GROUND_UNKNOWN)
        return best

    # ------------------------------------------------------------
    # Outline
    # ------------------------------------------------------------

    def _filter_outline(
        self, sections: Sequence[OutlineSection], report: ValidationReport
    ) -> List[OutlineSection]:
        kept: List[OutlineSection] = []
        total = len(sections or [])

        for idx, section in enumerate(sections or []):
            target = str(section.h2)[:80]
            valid, invalid = self.registry.validate_ids(section.evidence or [])
            report.note_ids(valid, invalid)

            if invalid:
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_OUTLINE, target=target,
                    reason="mục outline trích id nguồn không tồn tại",
                    action=ACT_IDS_STRIPPED if valid else ACT_REMOVED,
                    bad_ids=list(invalid),
                ))

            if valid:
                section.evidence = _dedup(valid)
                report.count_claim(CLAIM_OUTLINE, sourced=True)
                kept.append(section)
                continue

            # Mục cuối không nêu con số nào thì được miễn nguồn
            is_closing = idx == total - 1
            if (self.allow_unsourced_closing_section and is_closing
                    and not makes_numeric_claim(section.points)):
                section.evidence = []
                report.count_claim(CLAIM_OUTLINE, sourced=False, exempted=True)
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_OUTLINE, target=target,
                    reason="mục kết luận không nêu con số nên được miễn yêu cầu nguồn",
                    action=ACT_EXEMPTED,
                ))
                kept.append(section)
                continue

            report.count_claim(CLAIM_OUTLINE, sourced=False, removed=True)
            if not invalid:
                # Mục không trích id nào. Nếu có id bịa thì vấn đề đã được ghi ở
                # trên rồi, không ghi hai lần cho cùng một mục.
                report.add_issue(ValidationIssue(
                    claim_kind=CLAIM_OUTLINE, target=target,
                    reason="mục outline không trích nguồn nào, Module 2 sẽ phải tự bịa nội dung",
                    action=ACT_REMOVED,
                ))
            self._gap(f"Đã loại mục outline thiếu nguồn: {target}")

        return kept

    # ------------------------------------------------------------
    # Dùng lại cho Synthesizer (B1.5) — làm việc trên dict, trước khi dựng brief
    # ------------------------------------------------------------

    def check_outline_items(
        self, items: Sequence[Dict[str, Any]]
    ) -> Tuple[List[Dict[str, Any]], List[str], List[str]]:
        """
        Lọc outline ở dạng dict do LLM trả về.

        Trả `(sections_hợp_lệ, h2_bị_loại, thông_báo_lỗi)`. Synthesizer gọi hàm
        này để chỉ có **một** chỗ cài đặt quy tắc kiểm evidence của outline.
        """
        sections: List[Dict[str, Any]] = []
        dropped: List[str] = []
        errors: List[str] = []
        raw = [i for i in (items or []) if isinstance(i, dict)]

        for idx, item in enumerate(raw):
            h2 = str(item.get("h2") or "").strip()
            if not h2:
                continue

            points = [str(p).strip() for p in (item.get("points") or []) if str(p).strip()]
            h3 = [str(x).strip() for x in (item.get("h3") or []) if str(x).strip()]
            ids = [str(i).strip() for i in (item.get("evidence_ids") or []) if str(i).strip()]
            valid, invalid = self.registry.validate_ids(ids)

            if invalid:
                errors.append(f"gỡ evidence id không tồn tại khỏi mục \"{h2[:40]}\": {invalid}")

            is_closing = idx == len(raw) - 1
            exempted = (self.allow_unsourced_closing_section and is_closing
                        and not makes_numeric_claim(points))

            if not valid and not exempted:
                dropped.append(h2[:80])
                errors.append(f"loại mục outline \"{h2[:50]}\" vì không có nguồn hợp lệ")
                continue

            sections.append({
                "h2": h2, "h3": h3, "points": points, "evidence": sorted(set(valid)),
            })

        return sections, dropped, errors

    # ------------------------------------------------------------

    def _gap(self, message: str) -> None:
        if self.on_gap is not None:
            self.on_gap(message)


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.core.validator
# ============================================================

def _self_test() -> int:  # noqa: C901 - kịch bản kiểm thử, dài là bình thường
    import json

    from module_1.llm import enable_utf8_console
    from shared.schemas.brief import (
        Audience,
        AudienceInsight,
        AudienceInsights,
        ContentBrief,
        OutlineSection,
        PainPoint,
        ProductItem,
    )

    enable_utf8_console()
    print("=" * 70)
    print("B2.2 — Kiểm tra EvidenceValidator")
    print("=" * 70)

    # Nội dung một trang sản phẩm thật: tên và giá nằm sát nhau
    PRODUCT_PAGE = (
        "heading \"Ghế công thái học ErgoMax Pro\"\n"
        "4.890.000 ₫\n"
        "Giá gốc 5.500.000 ₫\n"
        "Bảo hành: 36 tháng chính hãng\n"
        "Chất liệu: lưới Mesh cao cấp\n"
    )

    # Trang danh mục: tên sản phẩm ở đầu, giá của SẢN PHẨM KHÁC ở rất xa
    FILLER = "mô tả phụ kiện và chính sách giao hàng. " * 120   # ~4.000 ký tự
    LISTING_PAGE = (
        "heading \"Ghế công thái học ErgoMax Pro\"\n4.890.000 ₫\n"
        + FILLER
        + "\nGhế xoay văn phòng Basic\n1.290.000 ₫\n"
    )

    def make_registry():
        reg = EvidenceRegistry()
        reg.register("product_page", "https://shop.vn/ghe-ergomax", content=PRODUCT_PAGE,
                     title="Ghế ErgoMax Pro")
        reg.register("user_experience", "input[2]",
                     content="Ngồi 8 tiếng/ngày, đau lưng dưới từ tháng thứ 2.")
        reg.register("review", "product_page:1#review-1", content="Tay vịn hơi cứng, mỏi khuỷu.")
        reg.register("competitor_article", "https://doithu.vn/top-ghe", content="Top 5 ghế 2026")
        return reg

    def make_brief(reg) -> ContentBrief:
        return ContentBrief(
            brief_id="br_test", research_id="rq_test",
            topic="Chọn ghế công thái học",
            audience=Audience(persona="Người đi làm", intent="commercial investigation"),
            pain_points=[
                PainPoint(text="Đau lưng khi ngồi lâu",
                          evidence=["user_experience:1", "review:1"], weight=0.9),
                PainPoint(text="Pain point bịa nguồn", evidence=["review:9999"], weight=0.5),
                PainPoint(text="Pain point nửa bịa",
                          evidence=["review:1", "url:777"], weight=0.6),
            ],
            audience_insights=AudienceInsights(
                summary="Cần ghế bền",
                desires=[AudienceInsight(text="Muốn ngồi cả ngày không mỏi",
                                         evidence=["review:1"])],
                objections=[AudienceInsight(text="Objection bịa", evidence=["user_file:42"])],
            ),
            products=[
                ProductItem(
                    name="Ghế công thái học ErgoMax Pro",
                    affiliate_url="https://shop.vn/ghe-ergomax",
                    facts={"price": "4.890.000 ₫", "warranty": "36 tháng",
                           "material": "lưới Mesh cao cấp", "cpu": "Snapdragon 8 Gen 5"},
                    fact_sources=["product_page:1"],
                ),
            ],
            outline=[
                OutlineSection(h2="Vấn đề thường gặp", points=["Đau lưng"],
                               evidence=["user_experience:1"]),
                OutlineSection(h2="Mục bịa nguồn", points=["Giá chỉ 1.000.000đ"],
                               evidence=["url:8888"]),
                OutlineSection(h2="Lưu ý trước khi mua",
                               points=["Đối chiếu chính sách bảo hành"], evidence=[]),
            ],
        )

    # ---------- 1. Hàm đối chiếu giá trị ----------
    print("\n[1] đối chiếu giá trị với nội dung nguồn")
    cases = [
        ("4.890.000 ₫", PRODUCT_PAGE, "Ghế công thái học ErgoMax Pro", GROUND_OK),
        ("1.000.000 ₫", PRODUCT_PAGE, "Ghế công thái học ErgoMax Pro", GROUND_ABSENT),
        ("1.290.000 ₫", LISTING_PAGE, "Ghế công thái học ErgoMax Pro", GROUND_FAR),
        ("4.890.000 ₫", LISTING_PAGE, "Ghế công thái học ErgoMax Pro", GROUND_OK),
        ("36 tháng", PRODUCT_PAGE, "Sản phẩm không có trên trang", GROUND_UNKNOWN),
        ("36 tháng", "", "x", GROUND_UNKNOWN),
    ]
    for value, source, anchor, expect in cases:
        got = check_value_in_source(value, source, anchor=anchor)
        print(f"    {value:<14} | mốc '{anchor[:28]:<28}' -> {got.status:<8} "
              f"(cách {got.distance})")
        assert got.status == expect, f"kỳ vọng {expect}, nhận {got.status}"
    print("    -> OK (đây chính là lỗ hổng cũ: '1.290.000' của sản phẩm khác giờ bị bắt)")

    # ---------- 2. Rút token định vị tên sản phẩm ----------
    print("\n[2] token định vị bỏ từ chung, giữ từ đặc trưng")
    for name in ("Điện thoại iPhone 16 128GB", "Ghế công thái học ErgoMax Pro", "X1"):
        print(f"    {name:<34} -> {anchor_tokens(name)}")
    assert "iPhone" in anchor_tokens("Điện thoại iPhone 16 128GB")
    assert "điện" not in [t.lower() for t in anchor_tokens("Điện thoại iPhone 16 128GB")]
    assert anchor_tokens("X1") == [], "tên quá ngắn -> không có mốc -> không kiểm được"
    print("    -> OK")

    # ---------- 3. Dọn brief đầy đủ ----------
    print("\n[3] kiểm và dọn một brief có 6 lỗi cố ý")
    reg = make_registry()
    brief = make_brief(reg)
    gaps: List[str] = []
    report = EvidenceValidator(reg, on_gap=gaps.append).validate_brief(brief)
    print(report.summary())

    print(f"\n    pain point : {len(brief.pain_points)} (còn lại)")
    for p in brief.pain_points:
        print(f"      {p.text[:34]:<34} nguồn={p.evidence}")
    assert len(brief.pain_points) == 2, "pain point bịa toàn bộ nguồn phải bị loại"
    assert brief.pain_points[1].evidence == ["review:1"], "chỉ gỡ id bịa, giữ id thật"
    print("    -> OK")

    # ---------- 4. Desire / objection cũng bị kiểm ----------
    print("\n[4] desire và objection của brief.v2 cũng phải có nguồn")
    print(f"    desires   : {[d.text for d in brief.audience_insights.desires]}")
    print(f"    objections: {[o.text for o in brief.audience_insights.objections]}")
    assert len(brief.audience_insights.desires) == 1
    assert brief.audience_insights.objections == [], "objection bịa nguồn phải bị loại"
    assert report.by_kind[CLAIM_OBJECTION]["removed"] == 1
    print("    -> OK")

    # ---------- 5. Fact không có trong nguồn bị gỡ ----------
    print("\n[5] fact không có trong nguồn bị gỡ, fact thật được giữ")
    facts = brief.products[0].facts
    print(f"    facts còn lại: {facts}")
    assert "cpu" not in facts, "spec bịa phải bị gỡ"
    assert facts.get("price", "").startswith("4.890.000")
    assert facts.get("warranty") == "36 tháng"
    assert facts.get("material") == "lưới Mesh cao cấp"
    assert report.facts_absent == 1
    print("    -> OK")

    # ---------- 6. Outline ----------
    print("\n[6] outline: mục bịa bị loại, mục kết luận được miễn")
    for s in brief.outline:
        print(f"      {s.h2[:34]:<34} nguồn={s.evidence}")
    assert len(brief.outline) == 2
    assert brief.outline[-1].h2 == "Lưu ý trước khi mua"
    assert report.by_kind[CLAIM_OUTLINE]["exempted"] == 1
    assert report.by_kind[CLAIM_OUTLINE]["removed"] == 1
    print("    -> OK")

    # ---------- 7. Mọi thứ bị loại đều thành gap ----------
    print("\n[7] claim bị loại phải được ghi vào gaps (minh bạch với Module 2)")
    for g in gaps:
        print(f"      {g[:96]}")
    assert len(gaps) >= 4
    assert any("pain_point" in g for g in gaps)
    assert any("outline" in g for g in gaps)
    print("    -> OK")

    # ---------- 8. Báo cáo G2 ----------
    print("\n[8] số liệu G2 trong metadata")
    data = report.to_dict()
    print(json.dumps({k: v for k, v in data.items() if k != "issues"},
                     ensure_ascii=False, indent=2))
    assert data["passed"] is True, "sau khi dọn thì brief phải đạt G2"
    assert data["coverage_after_pct"] == 100.0
    assert data["coverage_before_pct"] < 100.0, "brief đầu vào có lỗi nên tỉ lệ trước phải < 100"
    assert data["evidence_ids"]["invalid"] == 4
    assert data["removed_claims"] == 3
    print("    -> OK")

    # ---------- 9. Giá của sản phẩm khác trên trang danh mục ----------
    print("\n[9] LỖ HỔNG CŨ: giá của sản phẩm khác trên cùng trang")
    reg2 = EvidenceRegistry()
    reg2.register("product_page", "https://shop.vn/danh-muc", content=LISTING_PAGE)
    bad = ContentBrief(
        brief_id="br_x", research_id="rq_x", topic="t",
        audience=Audience(persona="p"),
        products=[ProductItem(name="Ghế công thái học ErgoMax Pro",
                              facts={"price": "1.290.000 ₫"},     # giá của ghế Basic
                              fact_sources=["product_page:1"])],
    )
    rep2 = EvidenceValidator(reg2).validate_brief(bad)
    print(f"    facts sau kiểm: {bad.products[0].facts}")
    print(f"    far={rep2.facts_far} | vấn đề: {rep2.issues[0].reason[:88]}")
    assert bad.products[0].facts == {}, "giá của sản phẩm khác phải bị gỡ"
    assert rep2.facts_far == 1
    print("    -> OK (trước B2.2 giá này lọt vào brief vì 'có trên trang')")

    print("\n[9b] chế độ 'flag' chỉ cảnh báo, không gỡ")
    bad2 = ContentBrief(
        brief_id="br_y", research_id="rq_y", topic="t", audience=Audience(persona="p"),
        products=[ProductItem(name="Ghế công thái học ErgoMax Pro",
                              facts={"price": "1.290.000 ₫"}, fact_sources=["product_page:1"])],
    )
    rep2b = EvidenceValidator(reg2, proximity_action="flag").validate_brief(bad2)
    print(f"    facts: {bad2.products[0].facts} | issue: {rep2b.issues[0].action}")
    assert bad2.products[0].facts.get("price") == "1.290.000 ₫"
    assert rep2b.issues[0].action == ACT_FLAGGED
    print("    -> OK")

    # ---------- 10. Không kiểm được thì không bắt oan ----------
    print("\n[10] nguồn chưa có nội dung -> giữ fact, ghi 'không kiểm được'")
    reg3 = EvidenceRegistry()
    reg3.register("product_page", "https://shop.vn/chua-cao")       # content rỗng
    unknown = ContentBrief(
        brief_id="br_z", research_id="rq_z", topic="t", audience=Audience(persona="p"),
        products=[ProductItem(name="Sản phẩm chưa cào được",
                              facts={"price": "9.999.000 ₫", "warranty": "24 tháng"},
                              fact_sources=["product_page:1"])],
    )
    rep3 = EvidenceValidator(reg3).validate_brief(unknown)
    print(f"    sản phẩm giữ lại: {len(unknown.products)} | facts: {unknown.products[0].facts}")
    print(f"    không kiểm được: {rep3.facts_unverifiable}/{rep3.facts_checked}")
    assert len(unknown.products) == 1, "không kiểm được thì không được loại sản phẩm"
    assert rep3.facts_unverifiable == 2 and rep3.facts_absent == 0
    print("    -> OK (nguyên tắc: không kiểm được thì không kết luận sai)")

    # ---------- 11. Sản phẩm bịa hoàn toàn bị loại ----------
    print("\n[11] sản phẩm có tên không hề xuất hiện trong nguồn -> loại")
    reg4 = make_registry()
    fake = ContentBrief(
        brief_id="br_f", research_id="rq_f", topic="t", audience=Audience(persona="p"),
        products=[
            ProductItem(name="Máy lọc nước Kangaroo KG100",
                        facts={"price": "4.890.000 ₫"}, fact_sources=["product_page:1"]),
            ProductItem(name="Ghế ErgoMax Pro",
                        facts={"price": "4.890.000 ₫"}, fact_sources=["product_page:1"]),
        ],
    )
    rep4 = EvidenceValidator(reg4).validate_brief(fake)
    print(f"    sản phẩm còn lại: {[p.name for p in fake.products]}")
    print(f"    lý do loại: {[i.reason[:70] for i in rep4.issues]}")
    assert len(fake.products) == 1 and fake.products[0].name == "Ghế ErgoMax Pro"
    print("    -> OK (giá đúng nhưng sản phẩm không có trên trang vẫn bị loại)")

    # ---------- 12. Brief sạch không bị sửa gì ----------
    print("\n[12] brief vốn đã sạch -> không gỡ gì, coverage 100% cả trước và sau")
    reg5 = make_registry()
    clean = ContentBrief(
        brief_id="br_c", research_id="rq_c", topic="t", audience=Audience(persona="p"),
        pain_points=[PainPoint(text="Đau lưng", evidence=["user_experience:1"])],
        products=[ProductItem(name="Ghế ErgoMax Pro",
                              facts={"price": "4.890.000 ₫", "warranty": "36 tháng"},
                              fact_sources=["product_page:1"])],
        outline=[OutlineSection(h2="Vấn đề", points=["x"], evidence=["review:1"])],
    )
    gaps5: List[str] = []
    rep5 = EvidenceValidator(reg5, on_gap=gaps5.append).validate_brief(clean)
    print(f"    trước={rep5.coverage_before_pct}% sau={rep5.coverage_after_pct}% "
          f"| issues={len(rep5.issues)} | gaps={len(gaps5)}")
    assert rep5.coverage_before_pct == 100.0 and rep5.issues == [] and gaps5 == []
    assert len(clean.pain_points) == 1 and len(clean.products) == 1 and len(clean.outline) == 1
    assert clean.products[0].facts == {"price": "4.890.000 ₫", "warranty": "36 tháng"}
    print("    -> OK (không bắt oan brief sạch)")

    # ---------- 15. LỖI THẬT: số tiền trong khối khuyến mãi không phải giá ----------
    print("\n[15] số tiền trong khối khuyến mãi/trả góp KHÔNG được nhận làm giá")
    # Ngữ cảnh lấy nguyên văn từ trang thegioididong.com/dtdd/samsung-galaxy-s25
    # đo ngày 22/11/2026 — chính đoạn đã làm brief ghi sai giá
    S25_PAGE = (
        "Điện thoại Samsung Galaxy S25 5G 12GB/256GB\n"
        "Giá bán tại Việt Nam | Samsung Galaxy S25 256GB | 799,99$ | 22.990.000đ | "
        "Samsung Galaxy S25 512GB | 859,99$ | 26.490.000đ | Lưu ý: Giá có thể thay đổi\n"
        "Thu cũ Đổi mới: Trợ giá đến 5,000,000Đ (Không kèm ưu đãi học sinh)\n"
        "Chọn 1 trong các khuyến mãi : Giảm giá 3,890,000đ | Phiếu mua hàng mua "
        "smartphone 4.400.000đ\n"
        "Gói an tâm sử dụng +945.000 đ KHUYÊN DÙNG\n"
        "Bảo hành theo nhà sản xuất - 12 tháng\n"
        "Mua ngay 1.916.000đ/tháng không lãi suất\n"
    )
    checks = [
        ("22.990.000đ", True, "giá bán thật"),
        ("3,890,000đ", False, "số tiền giảm giá"),
        ("5,000,000Đ", False, "trợ giá thu cũ đổi mới"),
        ("945.000 đ", False, "gói an tâm sử dụng"),
        ("4.400.000đ", False, "phiếu mua hàng"),
        ("26.490.000đ", True, "giá bản 512GB, vẫn là giá bán"),
        # Hậu tố dính liền con số: cửa sổ sau 15 ký tự phải bắt được
        ("1.916.000", False, "giá trả góp mỗi tháng"),
    ]
    for value, expect_clean, label in checks:
        clean, markers = has_clean_money_context(value, S25_PAGE)
        mark = "SẠCH " if clean else "NHIỄU"
        print(f"    [{mark}] {value:<14} {label:<32} {markers}")
        assert clean == expect_clean, f"{label}: kỳ vọng {expect_clean}"
    print("    -> OK (phép kiểm vị trí không bắt được: mọi số này đều ở gần tên máy)")

    print("\n[15b] qua cả validator: giá sai bị gỡ, giá thật được giữ")
    reg15 = EvidenceRegistry()
    reg15.register("product_page", "https://www.thegioididong.com/dtdd/samsung-galaxy-s25",
                   content=S25_PAGE)
    wrong = ContentBrief(
        brief_id="br_s25", research_id="rq_s25", topic="t", audience=Audience(persona="p"),
        products=[ProductItem(name="Điện thoại Samsung Galaxy S25 5G 12GB/256GB",
                              facts={"price": "3,890,000", "warranty": "12 tháng"},
                              fact_sources=["product_page:1"])],
    )
    gaps15: List[str] = []
    rep15 = EvidenceValidator(reg15, on_gap=gaps15.append).validate_brief(wrong)
    print(f"    facts sau kiểm: {wrong.products[0].facts}")
    print(f"    promo_block_not_a_price = {rep15.facts_noise}")
    print(f"    gap: {[g for g in gaps15 if 'giá bán' in g][0][:100]}")
    assert "price" not in wrong.products[0].facts, "giá sai PHẢI bị gỡ"
    assert wrong.products[0].facts.get("warranty") == "12 tháng", "bảo hành vẫn phải giữ"
    assert rep15.facts_noise == 1

    right = ContentBrief(
        brief_id="br_s25b", research_id="rq_s25b", topic="t",
        audience=Audience(persona="p"),
        products=[ProductItem(name="Điện thoại Samsung Galaxy S25 5G 12GB/256GB",
                              facts={"price": "22.990.000đ"},
                              fact_sources=["product_page:1"])],
    )
    EvidenceValidator(reg15).validate_brief(right)
    print(f"    giá thật được giữ: {right.products[0].facts}")
    assert right.products[0].facts.get("price") == "22.990.000đ", "không được bắt oan"
    print("    -> OK")

    # ---------- 16. LỖI THẬT: sản phẩm trùng tên ----------
    print("\n[16] sản phẩm trùng tên -> gộp thành một, hợp nhất fact và nguồn")
    reg16 = EvidenceRegistry()
    page = ("Xiaomi 15 5G 12GB/512GB chính hãng\n15.999.000 ₫\nBảo hành 18 tháng\n"
            "Màn hình AMOLED 6.36 inch\n")
    reg16.register("product_page", "https://a.vn/xiaomi-15", content=page)
    reg16.register("product_page", "https://b.vn/xiaomi-15", content=page)
    reg16.register("product_page", "https://c.vn/xiaomi-15", content=page)
    dup = ContentBrief(
        brief_id="br_dup", research_id="rq_dup", topic="t", audience=Audience(persona="p"),
        products=[
            ProductItem(name="Xiaomi 15 5G 12GB/512GB", facts={},
                        fact_sources=["product_page:1"]),
            ProductItem(name="Xiaomi 15 5G (12GB | 512GB)",
                        facts={"price": "15.999.000 ₫"}, fact_sources=["product_page:2"]),
            ProductItem(name="Xiaomi 15 5G (12GB - 512GB) - Chính Hãng",
                        facts={"warranty": "18 tháng"}, fact_sources=["product_page:3"]),
        ],
    )
    gaps16: List[str] = []
    rep16 = EvidenceValidator(reg16, on_gap=gaps16.append).validate_brief(dup)
    print(f"    sản phẩm sau khi gộp: {len(dup.products)} (vào 3)")
    for p in dup.products:
        print(f"      {p.name[:48]:<48} {p.facts} nguồn={p.fact_sources}")
    print(f"    products_merged = {rep16.products_merged}")
    assert len(dup.products) == 1, "ba bản của một máy phải thành một"
    assert rep16.products_merged == 2
    merged = dup.products[0]
    assert merged.facts.get("price") == "15.999.000 ₫", "fact phải được hợp nhất"
    assert merged.facts.get("warranty") == "18 tháng"
    assert len(merged.fact_sources) == 3, "nguồn của cả ba bản phải được giữ"
    print("    -> OK")

    print("\n[16b] KHÔNG gộp hai sản phẩm khác nhau")
    pairs = [
        ("Xiaomi 15 5G 12GB/512GB", "Xiaomi 15 5G (12GB | 512GB)", True),
        ("Xiaomi 15 5G 12GB/512GB", "Xiaomi 15 5G 12GB/512GB Chính Hãng", True),
        ("Xiaomi 15", "Xiaomi 15 Pro", False),
        ("iPhone 16 128GB", "iPhone 16 256GB", False),
        ("Điện thoại iPhone 16 128GB", "iPhone 16 128GB", True),
        ("Samsung Galaxy S25", "Samsung Galaxy S25 Ultra", False),
    ]
    for a, b, expect in pairs:
        got = EvidenceValidator._same_product(a, b)
        print(f"    {'GỘP  ' if got else 'KHÁC '} {a[:30]:<30} | {b[:34]}")
        assert got == expect, f"{a} vs {b}: kỳ vọng {expect}"
    print("    -> OK (gộp sai hai sản phẩm còn tệ hơn để chúng trùng)")

    # ---------- 13. Brief sau khi dọn vẫn hợp lệ với schema ----------
    print("\n[13] brief sau khi dọn vẫn parse lại được bằng schema brief.v2")
    again = ContentBrief.model_validate(json.loads(brief.model_dump_json()))
    print(f"    schema_version={again.schema_version} | "
          f"pain={len(again.pain_points)} outline={len(again.outline)}")
    assert again.schema_version == "brief.v2"
    print("    -> OK")

    # ---------- 14. check_outline_items dùng cho Synthesizer ----------
    print("\n[14] check_outline_items (Synthesizer dùng) cho cùng kết quả")
    sections, dropped, errors = EvidenceValidator(make_registry()).check_outline_items([
        {"h2": "Có nguồn", "points": ["a"], "evidence_ids": ["review:1"]},
        {"h2": "Bịa nguồn", "points": ["b"], "evidence_ids": ["review:9999"]},
        {"h2": "Kết luận", "points": ["không có số"], "evidence_ids": []},
    ])
    print(f"    giữ={[s['h2'] for s in sections]} loại={dropped}")
    print(f"    lỗi={[e[:60] for e in errors]}")
    assert [s["h2"] for s in sections] == ["Có nguồn", "Kết luận"]
    assert dropped == ["Bịa nguồn"] and len(errors) == 2
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B2.2 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
