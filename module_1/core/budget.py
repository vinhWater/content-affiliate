"""
BudgetGuard — canh ngân sách cho một yêu cầu nghiên cứu
=======================================================
Bước B0.2. Đây là chốt chặn cho yêu cầu G6 và mục 4.4 của đề tài:
"nghiên cứu theo yêu cầu, có ngân sách — không chạy hàng loạt".

Ba loại ngân sách được canh:

1. **Số nguồn** (`max_sources`): mỗi URL cào / kết quả tìm kiếm tính là một nguồn.
2. **Chi phí LLM** (`max_llm_cost_usd`): đọc từ `UsageLedger` của B0.1.
3. **Số vòng lặp** (`max_rounds`): chặn Gap-filling Researcher chạy mãi (B1.4).

Nguyên tắc dùng: **hỏi trước khi tiêu**, không tiêu rồi mới kiểm.

    if not state.budget.try_consume_source(url):
        state.log("Hết ngân sách nguồn, dừng cào thêm")
        return

Khi hết ngân sách, `stop_reason` được ghi lại và đi vào `brief.v1.metadata`
để báo cáo biết brief này dừng vì lý do gì (yêu cầu của B1.4).
"""

from __future__ import annotations

import threading
from typing import Any, Dict, List, Optional

from module_1.llm import UsageLedger

# Lý do dừng — dùng hằng số để báo cáo đánh giá gom nhóm được
STOP_SOURCES_EXHAUSTED = "budget_sources_exhausted"
STOP_COST_EXHAUSTED = "budget_cost_exhausted"
STOP_ROUNDS_EXHAUSTED = "max_rounds_reached"
STOP_EVIDENCE_SUFFICIENT = "evidence_sufficient"


class BudgetExhausted(RuntimeError):
    """Ném ra khi gọi `require_*` mà ngân sách đã cạn."""

    def __init__(self, reason: str, message: str):
        super().__init__(message)
        self.reason = reason


class BudgetGuard:
    """
    Theo dõi và chặn vượt ngân sách của một `research_request`.

    Args:
        max_sources: số nguồn tối đa (lấy từ `request.budget.max_sources`)
        max_llm_cost_usd: chi phí LLM tối đa (lấy từ `request.budget.max_llm_cost_usd`)
        ledger: sổ chi phí dùng chung với `LLMProvider` — bắt buộc, nếu không thì
                không biết đã tiêu bao nhiêu
        max_rounds: số vòng gap-filling tối đa
    """

    def __init__(
        self,
        max_sources: int,
        max_llm_cost_usd: float,
        ledger: UsageLedger,
        max_rounds: int = 3,
    ):
        self.max_sources = int(max_sources)
        self.max_llm_cost_usd = float(max_llm_cost_usd)
        self.max_rounds = int(max_rounds)
        self.ledger = ledger

        self._lock = threading.Lock()
        self._sources_used: int = 0
        self._sources_seen: set[str] = set()   # khử trùng lặp: cùng nguồn không tính hai lần
        self._rounds_used: int = 0
        self._stop_reasons: List[str] = []

    # ------------------------------------------------------------
    # Trạng thái
    # ------------------------------------------------------------

    @property
    def sources_used(self) -> int:
        return self._sources_used

    @property
    def sources_remaining(self) -> int:
        return max(0, self.max_sources - self._sources_used)

    @property
    def cost_used_usd(self) -> float:
        return self.ledger.cost_usd

    @property
    def cost_remaining_usd(self) -> float:
        return round(max(0.0, self.max_llm_cost_usd - self.ledger.cost_usd), 8)

    @property
    def rounds_used(self) -> int:
        return self._rounds_used

    @property
    def stop_reason(self) -> Optional[str]:
        """Lý do dừng đầu tiên gặp phải (cái quan trọng nhất cho báo cáo)."""
        return self._stop_reasons[0] if self._stop_reasons else None

    @property
    def stop_reasons(self) -> List[str]:
        return list(self._stop_reasons)

    @property
    def exhausted(self) -> bool:
        return bool(self._stop_reasons)

    def _mark_stop(self, reason: str) -> None:
        if reason not in self._stop_reasons:
            self._stop_reasons.append(reason)

    def mark_stop(self, reason: str) -> None:
        """Ghi lý do dừng từ bên ngoài (ví dụ: đã đủ bằng chứng)."""
        with self._lock:
            self._mark_stop(reason)

    # ------------------------------------------------------------
    # Ngân sách nguồn
    # ------------------------------------------------------------

    def can_fetch_source(self) -> bool:
        """Còn chỗ cho một nguồn nữa không? (chỉ hỏi, không trừ)"""
        return self._sources_used < self.max_sources

    def try_consume_source(self, locator: str = "") -> bool:
        """
        Xin một suất nguồn. Trả về False nếu đã hết ngân sách.

        `locator` (URL hoặc tên file) dùng để khử trùng lặp: cào lại nguồn đã
        tính rồi thì không trừ thêm — khớp với cơ chế cache ở `product_fact_collector`.
        """
        with self._lock:
            key = (locator or "").strip().lower()
            if key and key in self._sources_seen:
                return True  # đã tính trước đó, cho qua miễn phí
            if self._sources_used >= self.max_sources:
                self._mark_stop(STOP_SOURCES_EXHAUSTED)
                return False
            self._sources_used += 1
            if key:
                self._sources_seen.add(key)
            return True

    def require_source(self, locator: str = "") -> None:
        """Như `try_consume_source` nhưng ném `BudgetExhausted` khi hết."""
        if not self.try_consume_source(locator):
            raise BudgetExhausted(
                STOP_SOURCES_EXHAUSTED,
                f"Đã dùng hết {self.max_sources} nguồn cho phép",
            )

    # ------------------------------------------------------------
    # Ngân sách chi phí LLM
    # ------------------------------------------------------------

    def can_spend(self, estimated_usd: float = 0.0) -> bool:
        """
        Còn tiền để gọi thêm một lượt LLM ước lượng `estimated_usd` không?

        Ở chế độ mock `ledger.cost_usd` luôn bằng 0 nên hàm này luôn cho phép —
        đúng mong muốn: chạy thử không bị ngân sách chặn.
        """
        if self.ledger.would_exceed(self.max_llm_cost_usd, estimated_usd):
            with self._lock:
                self._mark_stop(STOP_COST_EXHAUSTED)
            return False
        return True

    def require_spend(self, estimated_usd: float = 0.0) -> None:
        if not self.can_spend(estimated_usd):
            raise BudgetExhausted(
                STOP_COST_EXHAUSTED,
                f"Đã tiêu ${self.cost_used_usd:.6f} / ${self.max_llm_cost_usd} ngân sách LLM",
            )

    # ------------------------------------------------------------
    # Ngân sách vòng lặp (cho Gap-filling Researcher — B1.4)
    # ------------------------------------------------------------

    def try_consume_round(self) -> bool:
        with self._lock:
            if self._rounds_used >= self.max_rounds:
                self._mark_stop(STOP_ROUNDS_EXHAUSTED)
                return False
            self._rounds_used += 1
            return True

    # ------------------------------------------------------------
    # Báo cáo
    # ------------------------------------------------------------

    def as_dict(self) -> Dict[str, Any]:
        """Số liệu ngân sách để nhúng vào `brief.v1.metadata`."""
        return {
            "max_sources": self.max_sources,
            "sources_used": self.sources_used,
            "sources_remaining": self.sources_remaining,
            "max_llm_cost_usd": self.max_llm_cost_usd,
            "cost_used_usd": self.cost_used_usd,
            "cost_remaining_usd": self.cost_remaining_usd,
            "max_rounds": self.max_rounds,
            "rounds_used": self.rounds_used,
            "stop_reason": self.stop_reason,
            "stop_reasons": self.stop_reasons,
        }

    def summary(self) -> str:
        lines = [
            "=== Ngân sách ===",
            f"  Nguồn    : {self.sources_used}/{self.max_sources}",
            f"  Chi phí  : ${self.cost_used_usd:.6f}/${self.max_llm_cost_usd}",
            f"  Vòng lặp : {self.rounds_used}/{self.max_rounds}",
        ]
        if self._stop_reasons:
            lines.append(f"  Lý do dừng: {', '.join(self._stop_reasons)}")
        return "\n".join(lines)

    def __repr__(self) -> str:
        return (f"BudgetGuard(sources={self.sources_used}/{self.max_sources}, "
                f"cost=${self.cost_used_usd:.6f}/${self.max_llm_cost_usd}, "
                f"rounds={self.rounds_used}/{self.max_rounds})")
