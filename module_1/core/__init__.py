"""
Gói `module_1.core` — bộ nhớ dùng chung và cơ chế kiểm soát của Module 1
=======================================================================
Bước B0.2.

    from module_1.core import new_research_state, EvidenceRegistry, BudgetGuard

- `EvidenceRegistry`: sổ đăng ký nguồn, sinh id ổn định (`url:1`,
  `user_experience:2`) để mọi claim trong brief truy vết được (mục tiêu G2).
- `ResearchState`: state truyền qua từng sub-agent; ở B2.1 thành state LangGraph.
- `BudgetGuard`: canh ngân sách nguồn / chi phí LLM / số vòng lặp (mục tiêu G6).
"""

from .budget import (
    STOP_COST_EXHAUSTED,
    STOP_EVIDENCE_SUFFICIENT,
    STOP_ROUNDS_EXHAUSTED,
    STOP_SOURCES_EXHAUSTED,
    BudgetExhausted,
    BudgetGuard,
)
from .state import (
    SOURCE_WEIGHTS,
    TODO_DONE,
    TODO_IN_PROGRESS,
    TODO_PENDING,
    TODO_SKIPPED,
    EvidenceItem,
    EvidenceRegistry,
    ResearchState,
    SerpInsight,
    TodoItem,
    new_research_state,
    normalize_url,
)
from .validator import (
    DEFAULT_PROXIMITY_WINDOW,
    GROUND_ABSENT,
    GROUND_FAR,
    GROUND_OK,
    GROUND_UNKNOWN,
    EvidenceValidator,
    ValidationIssue,
    ValidationReport,
    check_value_in_source,
    makes_numeric_claim,
)

__all__ = [
    # State
    "ResearchState",
    "new_research_state",
    "EvidenceRegistry",
    "EvidenceItem",
    "SerpInsight",
    "TodoItem",
    "normalize_url",
    "SOURCE_WEIGHTS",
    "TODO_PENDING",
    "TODO_IN_PROGRESS",
    "TODO_DONE",
    "TODO_SKIPPED",
    # Budget
    "BudgetGuard",
    "BudgetExhausted",
    "STOP_SOURCES_EXHAUSTED",
    "STOP_COST_EXHAUSTED",
    "STOP_ROUNDS_EXHAUSTED",
    "STOP_EVIDENCE_SUFFICIENT",
    # Validator (B2.2)
    "EvidenceValidator",
    "ValidationReport",
    "ValidationIssue",
    "check_value_in_source",
    "makes_numeric_claim",
    "DEFAULT_PROXIMITY_WINDOW",
    "GROUND_OK",
    "GROUND_FAR",
    "GROUND_ABSENT",
    "GROUND_UNKNOWN",
]
