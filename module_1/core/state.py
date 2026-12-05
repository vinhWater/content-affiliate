"""
EvidenceRegistry & ResearchState — bộ nhớ dùng chung của Research Deep Agent
============================================================================
Bước B0.2.

`EvidenceRegistry` là chốt chặn cho mục tiêu **G2**: 100% pain point và fact
trong brief phải truy vết được về nguồn. Mọi mẩu dữ liệu đưa vào hệ thống đều
phải đăng ký ở đây và nhận một **id ổn định** (`url:1`, `user_experience:2`,
`user_file:1`). Sub-agent chỉ được trích dẫn bằng id đó; id không tồn tại
nghĩa là LLM bịa nguồn và bị loại.

`ResearchState` là thứ được truyền qua từng sub-agent: giữ kết quả trung gian,
todo list, sổ chi phí, ngân sách và nhật ký. Ở bước B2.1 nó trở thành state
của LangGraph.

Luồng dùng:

    state = new_research_state(request)          # tạo registry + ledger + budget
    llm = provider_for(state)                    # LLMProvider dùng chung sổ chi phí
    FactCollectorAgent(llm).run(state)
    PainPointAgent(llm).run(state)
    ...
    brief_metadata = state.metrics()
"""

from __future__ import annotations

import re
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Tuple
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from module_1.llm import UsageLedger
from shared.schemas.brief import PainPoint, ProductItem
from shared.schemas.research_request import ResearchRequest

from .budget import BudgetGuard

# ============================================================
# Chuẩn hoá URL — dùng chung cho registry, cache và khử trùng lặp ở B2.3
# ============================================================

_TRACKING_PARAMS = {
    "utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content",
    "utm_id", "gclid", "fbclid", "msclkid", "ref", "spm", "sprefix",
}


def normalize_url(url: str) -> str:
    """
    Bỏ tham số theo dõi, fragment và dấu `/` cuối để cùng một trang
    không bị tính thành hai nguồn khác nhau.
    """
    if not url:
        return ""
    raw = url.strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
    except ValueError:
        return raw.lower()

    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in _TRACKING_PARAMS]
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((
        parts.scheme.lower(),
        parts.netloc.lower(),
        path,
        urlencode(query),
        "",  # bỏ fragment
    ))


# ============================================================
# Evidence
# ============================================================

# Trọng số theo loại nguồn — trải nghiệm thật của người dùng là nguồn duy nhất
# cho chữ "Experience" trong E-E-A-T nên được ưu tiên cao nhất.
SOURCE_WEIGHTS: Dict[str, float] = {
    "user_experience": 1.0,
    "user_file": 0.9,
    "product_page": 0.85,
    "url": 0.8,
    "review": 0.8,
    "user_text": 0.75,
    "competitor_article": 0.6,
    "search_result": 0.5,
    "keyword": 0.4,
}


@dataclass
class EvidenceItem:
    """Một nguồn bằng chứng đã đăng ký."""

    id: str                      # "url:1", "user_experience:2", ...
    kind: str                    # xem SOURCE_WEIGHTS
    locator: str                 # URL, tên file, hoặc "input[3]"
    content: str = ""            # text thô để sub-agent và LLM đọc
    title: str = ""
    weight: float = 0.8
    collected_at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())
    meta: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "locator": self.locator,
            "title": self.title,
            "weight": self.weight,
            "collected_at": self.collected_at,
            "content_chars": len(self.content),
            "meta": self.meta,
        }

    def __str__(self) -> str:
        return f"[{self.id}] {self.kind}: {self.title or self.locator}"


class EvidenceRegistry:
    """
    Sổ đăng ký nguồn. An toàn đa luồng vì B2.1 chạy nhiều sub-agent song song.

    Id được sinh theo từng loại nguồn: `url:1`, `url:2`, `user_experience:1`...
    Cùng một `locator` (sau khi chuẩn hoá) đăng ký lại sẽ trả về đúng item cũ,
    nên không bị đếm trùng nguồn.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._items: Dict[str, EvidenceItem] = {}
        self._by_locator: Dict[Tuple[str, str], str] = {}
        self._counters: Dict[str, int] = {}

    # ---------- ghi ----------

    def register(
        self,
        kind: str,
        locator: str,
        content: str = "",
        title: str = "",
        weight: Optional[float] = None,
        **meta: Any,
    ) -> EvidenceItem:
        """
        Đăng ký một nguồn và nhận lại `EvidenceItem` có id ổn định.

        Nếu nguồn đã tồn tại thì trả về item cũ, đồng thời bổ sung `content`
        nếu lần đăng ký trước chưa có nội dung.
        """
        key_locator = normalize_url(locator) if locator.startswith(("http://", "https://")) else locator.strip()
        key = (kind, key_locator.lower())

        with self._lock:
            existing_id = self._by_locator.get(key)
            if existing_id:
                item = self._items[existing_id]
                if content and not item.content:
                    item.content = content
                if title and not item.title:
                    item.title = title
                return item

            self._counters[kind] = self._counters.get(kind, 0) + 1
            item = EvidenceItem(
                id=f"{kind}:{self._counters[kind]}",
                kind=kind,
                locator=key_locator or locator,
                content=content,
                title=title,
                weight=SOURCE_WEIGHTS.get(kind, 0.7) if weight is None else weight,
                meta=dict(meta),
            )
            self._items[item.id] = item
            if key_locator:
                self._by_locator[key] = item.id
            return item

    # ---------- đọc ----------

    def get(self, evidence_id: str) -> Optional[EvidenceItem]:
        return self._items.get(evidence_id)

    def exists(self, evidence_id: str) -> bool:
        return evidence_id in self._items

    def ids(self) -> List[str]:
        return list(self._items.keys())

    def all(self, kinds: Optional[Iterable[str]] = None) -> List[EvidenceItem]:
        items = list(self._items.values())
        if kinds is not None:
            wanted = set(kinds)
            items = [i for i in items if i.kind in wanted]
        return items

    def __len__(self) -> int:
        return len(self._items)

    def count_by_kind(self) -> Dict[str, int]:
        out: Dict[str, int] = {}
        for item in self._items.values():
            out[item.kind] = out.get(item.kind, 0) + 1
        return out

    # ---------- kiểm chứng (dùng ở B2.2) ----------

    def validate_ids(self, evidence_ids: Iterable[str]) -> Tuple[List[str], List[str]]:
        """
        Tách danh sách id thành `(hợp_lệ, không_tồn_tại)`.

        Id không tồn tại nghĩa là LLM bịa nguồn — phải loại claim đó.
        """
        valid, invalid = [], []
        for eid in evidence_ids or []:
            (valid if self.exists(eid) else invalid).append(eid)
        return valid, invalid

    # ---------- dựng ngữ cảnh cho LLM ----------

    def as_llm_context(
        self,
        kinds: Optional[Iterable[str]] = None,
        max_chars_per_item: int = 2000,
        max_total_chars: int = 20000,
    ) -> str:
        """
        Gộp nội dung các nguồn thành một khối text có **gắn nhãn id**, để LLM
        trích dẫn đúng `evidence_ids`. Có giới hạn ký tự để không đốt token.
        """
        blocks: List[str] = []
        total = 0
        for item in sorted(self.all(kinds), key=lambda x: -x.weight):
            if not item.content:
                continue
            snippet = item.content.strip()[:max_chars_per_item]
            block = f"<<{item.id}>> ({item.kind}) {item.title or item.locator}\n{snippet}"
            if total + len(block) > max_total_chars:
                break
            blocks.append(block)
            total += len(block)
        return "\n\n".join(blocks)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "total": len(self._items),
            "by_kind": self.count_by_kind(),
            "items": [i.to_dict() for i in self._items.values()],
        }


# ============================================================
# Kết quả của SERP Analyst (B1.3)
# ============================================================

@dataclass
class SerpInsight:
    keyword: str
    covered_topics: List[str] = field(default_factory=list)
    content_gaps: List[str] = field(default_factory=list)   # dạng ngắn, để đưa vào brief
    suggested_angle: str = ""
    evidence_ids: List[str] = field(default_factory=list)
    serp_intent: str = ""
    # Bản đầy đủ của từng gap: {text, why, evidence_ids} — dùng cho báo cáo đánh giá
    gap_details: List[Dict[str, Any]] = field(default_factory=list)
    competitors_examined: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "keyword": self.keyword,
            "serp_intent": self.serp_intent,
            "covered_topics": self.covered_topics,
            "content_gaps": self.content_gaps,
            "gap_details": self.gap_details,
            "suggested_angle": self.suggested_angle,
            "evidence_ids": self.evidence_ids,
            "competitors_examined": self.competitors_examined,
        }


# ============================================================
# Todo list của Deep Agent (B2.1 dùng lại)
# ============================================================

TODO_PENDING = "pending"
TODO_IN_PROGRESS = "in_progress"
TODO_DONE = "done"
TODO_SKIPPED = "skipped"


@dataclass
class TodoItem:
    id: str
    task: str
    status: str = TODO_PENDING
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {"id": self.id, "task": self.task, "status": self.status, "note": self.note}


# ============================================================
# ResearchState
# ============================================================

class ResearchState:
    """
    Bộ nhớ dùng chung của một yêu cầu nghiên cứu, truyền qua từng sub-agent.

    Mọi phương thức ghi đều có lock vì B2.1 chạy Fact Collector, Pain-point
    Analyst và SERP Analyst song song.
    """

    def __init__(
        self,
        request: ResearchRequest,
        evidence: Optional[EvidenceRegistry] = None,
        ledger: Optional[UsageLedger] = None,
        budget: Optional[BudgetGuard] = None,
        max_rounds: int = 3,
    ):
        self.request = request
        self.evidence = evidence or EvidenceRegistry()
        self.ledger = ledger or UsageLedger(label=request.request_id)
        self.budget = budget or BudgetGuard(
            max_sources=request.budget.max_sources,
            max_llm_cost_usd=request.budget.max_llm_cost_usd,
            ledger=self.ledger,
            max_rounds=max_rounds,
        )

        self.pain_points: List[PainPoint] = []
        self.products: List[ProductItem] = []
        self.serp_insights: List[SerpInsight] = []
        self.gaps: List[str] = []
        self.todos: List[TodoItem] = []
        self.trace_log: List[str] = []
        self.validation_errors: List[str] = []
        self.metadata: Dict[str, Any] = {}

        self.started_at = datetime.now(timezone.utc)
        self._lock = threading.Lock()
        self._todo_counter = 0

    # ------------------------------------------------------------
    # Nhật ký
    # ------------------------------------------------------------

    def log(self, message: str, agent: str = "") -> str:
        """Ghi một dòng nhật ký, có mốc thời gian tương đối để đo hiệu năng."""
        elapsed = (datetime.now(timezone.utc) - self.started_at).total_seconds()
        prefix = f"[{elapsed:6.2f}s]" + (f"[{agent}]" if agent else "")
        line = f"{prefix} {message}"
        with self._lock:
            self.trace_log.append(line)
        return line

    # ------------------------------------------------------------
    # Pain point / sản phẩm / gap — đều phải có nguồn
    # ------------------------------------------------------------

    def add_pain_point(self, pain: PainPoint, agent: str = "") -> bool:
        """
        Thêm một pain point. **Bị từ chối nếu không có evidence hợp lệ.**

        Đây là lớp chặn tại chỗ cho nguyên tắc G2; bước B2.2 còn kiểm tra lại
        toàn bộ brief (gồm cả evidence trong `outline`) trước khi xuất.
        """
        valid, invalid = self.evidence.validate_ids(pain.evidence)
        if not valid:
            self.log(
                f"TỪ CHỐI pain point vì không có nguồn hợp lệ: \"{pain.text[:60]}\"" +
                (f" (id không tồn tại: {invalid})" if invalid else ""),
                agent,
            )
            self.add_gap(f"Bỏ pain point thiếu nguồn: {pain.text[:80]}")
            with self._lock:
                self.validation_errors.append(
                    f"pain_point không có evidence hợp lệ: {pain.text[:80]} | id sai: {invalid}"
                )
            return False

        if invalid:
            self.log(f"Gỡ {len(invalid)} evidence id không tồn tại khỏi pain point: {invalid}", agent)
            with self._lock:
                self.validation_errors.append(f"evidence id không tồn tại: {invalid}")
            pain = PainPoint(text=pain.text, evidence=valid, weight=pain.weight)

        with self._lock:
            self.pain_points.append(pain)
        return True

    def add_product(self, product: ProductItem, agent: str = "") -> bool:
        """Thêm sản phẩm. Yêu cầu có `fact_sources`, nếu không thì ghi vào gaps."""
        if not product.fact_sources:
            self.log(f"TỪ CHỐI sản phẩm vì thiếu fact_sources: {product.name}", agent)
            self.add_gap(f"Sản phẩm thiếu nguồn, chưa đưa vào brief: {product.name}")
            return False
        with self._lock:
            self.products.append(product)
        return True

    def add_gap(self, gap: str) -> None:
        """Ghi một mục còn thiếu (tự khử trùng lặp)."""
        text = gap.strip()
        if not text:
            return
        with self._lock:
            if text not in self.gaps:
                self.gaps.append(text)

    def add_serp_insight(self, insight: SerpInsight) -> None:
        with self._lock:
            self.serp_insights.append(insight)

    # ------------------------------------------------------------
    # Todo list
    # ------------------------------------------------------------

    def add_todo(self, task: str) -> TodoItem:
        with self._lock:
            self._todo_counter += 1
            item = TodoItem(id=f"t{self._todo_counter}", task=task)
            self.todos.append(item)
        return item

    def set_todo_status(self, todo_id: str, status: str, note: str = "") -> None:
        with self._lock:
            for t in self.todos:
                if t.id == todo_id:
                    t.status = status
                    if note:
                        t.note = note
                    return

    def find_todo(self, task_contains: str) -> Optional[TodoItem]:
        key = task_contains.lower()
        for t in self.todos:
            if key in t.task.lower():
                return t
        return None

    def todo_progress(self) -> Dict[str, int]:
        out = {TODO_PENDING: 0, TODO_IN_PROGRESS: 0, TODO_DONE: 0, TODO_SKIPPED: 0}
        for t in self.todos:
            out[t.status] = out.get(t.status, 0) + 1
        return out

    # ------------------------------------------------------------
    # Số liệu cho brief.v1.metadata
    # ------------------------------------------------------------

    @property
    def elapsed_s(self) -> float:
        return round((datetime.now(timezone.utc) - self.started_at).total_seconds(), 3)

    def metrics(self, include_evidence: bool = False) -> Dict[str, Any]:
        """Gộp toàn bộ số liệu đo được của lần nghiên cứu này."""
        data: Dict[str, Any] = {
            "request_id": self.request.request_id,
            "elapsed_s": self.elapsed_s,
            "steps_executed": len(self.trace_log),
            "evidence_count": len(self.evidence),
            "evidence_by_kind": self.evidence.count_by_kind(),
            "pain_points": len(self.pain_points),
            "products": len(self.products),
            "gaps": len(self.gaps),
            "todo_progress": self.todo_progress(),
            "validation_errors": len(self.validation_errors),
            "budget": self.budget.as_dict(),
            "usage": self.ledger.as_dict(),
        }
        data.update(self.metadata)
        if include_evidence:
            data["evidence"] = self.evidence.to_dict()
        return data

    def summary(self) -> str:
        p = self.todo_progress()
        return "\n".join([
            f"=== Trạng thái nghiên cứu {self.request.request_id} ===",
            f"  Nguồn        : {len(self.evidence)} ({self.evidence.count_by_kind()})",
            f"  Pain points  : {len(self.pain_points)}",
            f"  Sản phẩm     : {len(self.products)}",
            f"  SERP insight : {len(self.serp_insights)}",
            f"  Gaps         : {len(self.gaps)}",
            f"  Todo         : {p[TODO_DONE]} xong / {p[TODO_PENDING]} chờ / {p[TODO_SKIPPED]} bỏ qua",
            f"  Thời gian    : {self.elapsed_s}s",
            self.budget.summary(),
        ])

    def __repr__(self) -> str:
        return (f"ResearchState({self.request.request_id}, evidence={len(self.evidence)}, "
                f"pain={len(self.pain_points)}, products={len(self.products)}, gaps={len(self.gaps)})")


# ============================================================
# Hàm dựng state từ research_request
# ============================================================

# Loại nguồn mà một input dạng `text` được phép mang (xem `new_research_state`)
_TEXT_KINDS = ("user_experience", "user_text", "review")

_TEXT_TITLES = {
    "user_experience": "Trải nghiệm người dùng",
    "user_text": "Văn bản người dùng",
    "review": "Nhận xét người mua",
}


def new_research_state(request: ResearchRequest, max_rounds: int = 3) -> ResearchState:
    """
    Tạo `ResearchState` và **đăng ký sẵn các nguồn có ngay trong request**
    (văn bản người dùng, từ khoá, file, URL) để sub-agent có id mà trích dẫn.

    URL chỉ được đăng ký ở dạng "chưa có nội dung"; nội dung sẽ do Fact
    Collector bổ sung sau khi cào (B1.1).
    """
    state = ResearchState(request, max_rounds=max_rounds)
    state.log(f"Khởi tạo state cho {request.request_id} · mục tiêu: {request.goal}")
    state.log(
        f"Ngân sách: tối đa {request.budget.max_sources} nguồn, "
        f"${request.budget.max_llm_cost_usd} chi phí LLM"
    )

    for idx, item in enumerate(request.inputs, start=1):
        if item.type == "url" and item.url:
            kind = item.role if item.role in SOURCE_WEIGHTS else "url"
            ev = state.evidence.register(kind, item.url, title=f"URL đầu vào #{idx}", input_index=idx)
            state.log(f"Đăng ký nguồn {ev.id}: {item.url}")

        elif item.type == "text" and item.content:
            # `role` quyết định loại nguồn, và loại nguồn quyết định trọng số.
            # Từ B2.3, Input Normalizer đẩy nhận xét đọc từ file CSV/JSON vào
            # dưới dạng text với role="review", nên phải tôn trọng role đó —
            # gán hết về "user_text" sẽ làm Pain-point Analyst mất thông tin
            # rằng đây là nhận xét của người mua, không phải ghi chú cá nhân.
            kind = item.role if item.role in _TEXT_KINDS else "user_text"
            ev = state.evidence.register(
                kind, f"input[{idx}]", content=item.content,
                title=_TEXT_TITLES.get(kind, "Văn bản người dùng"),
                input_index=idx,
            )
            state.log(f"Đăng ký nguồn {ev.id} ({kind}, {len(item.content)} ký tự)")

        elif item.type == "keyword" and item.value:
            ev = state.evidence.register(
                "keyword", f"keyword:{item.value}", content=item.value,
                title=f"Từ khoá: {item.value}", input_index=idx,
            )
            state.log(f"Đăng ký nguồn {ev.id}: từ khoá '{item.value}'")

        elif item.type == "file" and item.content:
            # Từ B2.3, `content` là NỘI DUNG đã đọc được từ file (do
            # `FileParser.summary_text()` dựng), không còn là tên file. Dùng
            # locator riêng để hai file khác nhau không bị gộp thành một nguồn
            # chỉ vì nội dung dài giống nhau ở phần đầu.
            ev = state.evidence.register(
                "user_file", f"user_file[{idx}]", content=item.content,
                title=f"File người dùng #{idx}", input_index=idx,
            )
            state.log(f"Đăng ký nguồn {ev.id}: file người dùng "
                      f"({len(item.content)} ký tự)")

    if not state.evidence.all(["user_experience"]):
        state.add_gap(
            "Chưa có nguồn trải nghiệm thực tế (user_experience) — "
            "thiếu chữ 'Experience' của E-E-A-T, cần người dùng bổ sung"
        )

    return state
