"""
Gói `module_1.llm` — tầng gọi LLM dùng chung cho Module 1
=========================================================
Mọi sub-agent gọi LLM qua `LLMProvider`, không gọi trực tiếp API nhà cung cấp.
Chi tiết xem docstring trong `provider.py`.

    from module_1.llm import LLMProvider, UsageLedger

    ledger = UsageLedger(label="rq_0007")      # một sổ chi phí cho một research_request
    llm = LLMProvider(ledger=ledger)
    res = llm.complete("...", tier="cheap", agent="pain_point")
"""

from .ledger import GLOBAL_LEDGER, LLMUsage, UsageLedger
from .mock_engine import generate_from_schema, mock_json_text, mock_text
from .pricing import (
    PRICING,
    PRICING_LAST_CHECKED,
    ModelPrice,
    describe_pricing,
    estimate_cost_usd,
    estimate_tokens,
    lookup_price,
)
from .provider import (
    DEFAULT_MODELS,
    TIERS,
    LLMAuthError,
    LLMConfig,
    LLMError,
    LLMProvider,
    LLMRateLimitError,
    LLMResponse,
    LLMResponseError,
    enable_utf8_console,
    get_provider,
    safe_print,
)

__all__ = [
    # Provider
    "LLMProvider",
    "LLMConfig",
    "LLMResponse",
    "get_provider",
    "TIERS",
    "DEFAULT_MODELS",
    "enable_utf8_console",
    "safe_print",
    # Lỗi
    "LLMError",
    "LLMAuthError",
    "LLMRateLimitError",
    "LLMResponseError",
    # Sổ chi phí
    "UsageLedger",
    "LLMUsage",
    "GLOBAL_LEDGER",
    # Bảng giá
    "PRICING",
    "PRICING_LAST_CHECKED",
    "ModelPrice",
    "lookup_price",
    "estimate_cost_usd",
    "estimate_tokens",
    "describe_pricing",
    # Mock
    "generate_from_schema",
    "mock_json_text",
    "mock_text",
]
