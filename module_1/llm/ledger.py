"""
Sổ ghi chi phí (Usage Ledger)
=============================
Mỗi lần gọi LLM đều phải ghi một dòng vào sổ này. Nhờ đó:

- `BudgetGuard` (bước B0.2) biết còn bao nhiêu ngân sách để quyết định chạy tiếp hay dừng.
- `brief.v1.metadata` có số token / chi phí / số lời gọi thật — số liệu bắt buộc
  cho báo cáo đánh giá (README mục 4.8).
- Dashboard hiển thị chi phí từng brief.

Sổ này an toàn khi dùng đa luồng (FastAPI BackgroundTasks có thể chạy song song).
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field, asdict
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional


@dataclass
class LLMUsage:
    """Một dòng trong sổ: kết quả đo của đúng một lời gọi LLM."""

    model: str
    tier: str                       # cheap | strong
    prompt_tokens: int = 0
    completion_tokens: int = 0
    cost_usd: float = 0.0           # Chi phí thực tế (mock = 0)
    projected_cost_usd: float = 0.0 # Chi phí nếu chạy live — để chế độ mock vẫn báo được chi phí dự kiến
    latency_s: float = 0.0
    mode: str = "mock"              # mock | live
    agent: str = "unknown"          # Sub-agent nào gọi: pain_point | fact_collector | ...
    purpose: str = ""               # Mô tả ngắn việc gọi để làm gì
    price_estimated: bool = False   # True nếu model chưa có trong bảng giá
    from_cache: bool = False
    at: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat())

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_dict(self) -> Dict[str, Any]:
        data = asdict(self)
        data["total_tokens"] = self.total_tokens
        return data

    def __str__(self) -> str:
        money = f"${self.cost_usd:.6f}" if self.mode == "live" else f"~${self.projected_cost_usd:.6f} (mock)"
        return (
            f"[{self.tier}/{self.agent}] {self.model} "
            f"{self.prompt_tokens}+{self.completion_tokens} tok, {money}, {self.latency_s:.2f}s"
        )


class UsageLedger:
    """Cộng dồn chi phí của một phiên nghiên cứu (một `research_request`)."""

    def __init__(self, label: str = "research"):
        self.label = label
        self._lock = threading.Lock()
        self._records: List[LLMUsage] = []

    # ---------- Ghi ----------

    def record(self, usage: LLMUsage) -> LLMUsage:
        with self._lock:
            self._records.append(usage)
        return usage

    # ---------- Đọc ----------

    @property
    def records(self) -> List[LLMUsage]:
        with self._lock:
            return list(self._records)

    @property
    def calls(self) -> int:
        return len(self.records)

    @property
    def prompt_tokens(self) -> int:
        return sum(r.prompt_tokens for r in self.records)

    @property
    def completion_tokens(self) -> int:
        return sum(r.completion_tokens for r in self.records)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def cost_usd(self) -> float:
        return round(sum(r.cost_usd for r in self.records), 8)

    @property
    def projected_cost_usd(self) -> float:
        """Chi phí nếu toàn bộ lời gọi đều chạy live — dùng để ước lượng khi chạy mock."""
        return round(sum(r.projected_cost_usd for r in self.records), 8)

    @property
    def latency_s(self) -> float:
        return round(sum(r.latency_s for r in self.records), 3)

    @property
    def has_estimated_price(self) -> bool:
        """True nếu có model chưa nằm trong bảng giá → số chi phí chưa đáng tin."""
        return any(r.price_estimated for r in self.records)

    # ---------- Ngân sách ----------

    def remaining_usd(self, budget_usd: float) -> float:
        """Số tiền còn lại trong ngân sách (có thể âm nếu đã vượt)."""
        return round(budget_usd - self.cost_usd, 8)

    def would_exceed(self, budget_usd: float, estimated_next_usd: float = 0.0) -> bool:
        """Hỏi trước khi gọi: thêm một lời gọi nữa có vượt ngân sách không?"""
        return (self.cost_usd + estimated_next_usd) > budget_usd

    # ---------- Tổng hợp ----------

    def group_by(self, attr: str) -> Dict[str, Dict[str, Any]]:
        """Gom nhóm theo `tier` hoặc `agent` để biết tiền tiêu vào đâu."""
        out: Dict[str, Dict[str, Any]] = {}
        for r in self.records:
            key = str(getattr(r, attr, "unknown"))
            bucket = out.setdefault(key, {"calls": 0, "tokens": 0, "cost_usd": 0.0, "projected_cost_usd": 0.0})
            bucket["calls"] += 1
            bucket["tokens"] += r.total_tokens
            bucket["cost_usd"] = round(bucket["cost_usd"] + r.cost_usd, 8)
            bucket["projected_cost_usd"] = round(bucket["projected_cost_usd"] + r.projected_cost_usd, 8)
        return out

    def as_dict(self, include_records: bool = False) -> Dict[str, Any]:
        """Xuất số liệu để nhúng vào `brief.v1.metadata`."""
        data: Dict[str, Any] = {
            "label": self.label,
            "llm_calls": self.calls,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
            "cost_usd": self.cost_usd,
            "projected_cost_usd": self.projected_cost_usd,
            "llm_latency_s": self.latency_s,
            "price_estimated": self.has_estimated_price,
            "by_tier": self.group_by("tier"),
            "by_agent": self.group_by("agent"),
        }
        if include_records:
            data["records"] = [r.to_dict() for r in self.records]
        return data

    def summary(self) -> str:
        """Bản tóm tắt một dòng nhiều dòng cho log/terminal."""
        lines = [
            f"=== Chi phí phiên '{self.label}' ===",
            f"  Số lời gọi LLM : {self.calls}",
            f"  Token          : {self.prompt_tokens} vào + {self.completion_tokens} ra = {self.total_tokens}",
            f"  Chi phí thực   : ${self.cost_usd:.6f}",
            f"  Chi phí dự kiến: ${self.projected_cost_usd:.6f} (nếu chạy live)",
            f"  Tổng thời gian : {self.latency_s:.2f}s",
        ]
        by_tier = self.group_by("tier")
        if by_tier:
            lines.append("  Theo tier:")
            for tier, b in sorted(by_tier.items()):
                lines.append(f"    - {tier:<7}: {b['calls']} lời gọi, {b['tokens']} token, ${b['cost_usd']:.6f}")
        by_agent = self.group_by("agent")
        if len(by_agent) > 1:
            lines.append("  Theo sub-agent:")
            for agent, b in sorted(by_agent.items(), key=lambda kv: -kv[1]["tokens"]):
                lines.append(f"    - {agent:<16}: {b['calls']} lời gọi, {b['tokens']} token, ${b['cost_usd']:.6f}")
        if self.has_estimated_price:
            lines.append("  CẢNH BÁO: có model chưa nằm trong bảng giá → cập nhật module_1/llm/pricing.py")
        return "\n".join(lines)

    def reset(self) -> None:
        with self._lock:
            self._records.clear()


# Sổ dùng chung khi chưa có phiên riêng (tiện cho script thử nghiệm).
GLOBAL_LEDGER = UsageLedger(label="global")
