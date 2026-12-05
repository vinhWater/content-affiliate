"""
Bảng giá token & quy đổi chi phí USD
====================================
Dùng cho yêu cầu G6 (kiểm soát chi phí) và mục 4.4 (phân tầng mô hình) của đề tài.

Giá niêm yết dạng **USD / 1 triệu token**, tách riêng input và output.
Một số model tính giá cao hơn khi prompt vượt ngưỡng context (long-context tier),
nên `ModelPrice` có thêm trường `*_long` và `long_context_threshold`.

Nguồn giá (kiểm tra ngày 2026-11-21):
- OpenAI: https://openai.com/api/pricing/
- Anthropic: https://docs.anthropic.com/en/docs/about-claude/pricing
- Google Gemini: https://ai.google.dev/gemini-api/docs/pricing

LƯU Ý CHO LUẬN VĂN: giá LLM thay đổi liên tục (Gemini 4 Argon tăng giá từ 01/12/2026).
Trước khi viết phần báo cáo chi phí, mở lại 3 trang trên và cập nhật bảng `PRICING`,
rồi sửa `PRICING_LAST_CHECKED`. Nội dung giá ở đây đã được diễn giải lại từ trang giá
chính thức của từng nhà cung cấp.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional, Tuple

PRICING_LAST_CHECKED = "2026-11-21"

# Số token quy đổi: 1 triệu
MTOK = 1_000_000


@dataclass(frozen=True)
class ModelPrice:
    """Giá của một model, đơn vị USD / 1 triệu token."""

    input_usd: float
    output_usd: float
    # Giá cho phần prompt vượt ngưỡng long-context (nếu nhà cung cấp tính riêng)
    input_usd_long: Optional[float] = None
    output_usd_long: Optional[float] = None
    long_context_threshold: Optional[int] = None
    note: str = ""


# ============================================================
# BẢNG GIÁ — khoá là tên model (so khớp theo tiền tố, không phân biệt hoa thường)
# ============================================================
PRICING: Dict[str, ModelPrice] = {
    # ---------- OpenAI ----------
    "gpt-6.2-astra": ModelPrice(8.00, 40.00),
    "gpt-6.2-sol": ModelPrice(2.00, 10.00),
    "gpt-6.1-sol": ModelPrice(2.00, 10.00),
    "gpt-6.1-terra": ModelPrice(1.00, 5.00),
    "gpt-6-luna": ModelPrice(0.10, 0.50, note="rẻ nhất họ GPT-6 — ưu tiên cho tier cheap"),
    "gpt-5.4-mini": ModelPrice(0.75, 4.50),
    "gpt-5-mini": ModelPrice(0.25, 2.00),
    "gpt-4o-mini": ModelPrice(0.15, 0.60, note="model cũ, giữ lại cho tương thích"),
    "gpt-4o": ModelPrice(2.50, 10.00, note="model cũ"),

    # ---------- Anthropic ----------
    "claude-haiku-5.5": ModelPrice(
        0.10, 0.50,
        input_usd_long=0.50, output_usd_long=2.50, long_context_threshold=100_000,
        note="giá tăng khi prompt > 100k token",
    ),
    "claude-haiku-4.5": ModelPrice(1.00, 5.00),
    "claude-sonnet-5.5": ModelPrice(2.00, 10.00),
    "claude-sonnet-5": ModelPrice(2.00, 10.00),
    "claude-opus-5.5": ModelPrice(4.00, 20.00),
    "claude-opus-5": ModelPrice(5.00, 25.00),

    # ---------- Google Gemini ----------
    "gemini-4-argon": ModelPrice(2.00, 10.00, note="tăng lên 4.00/20.00 từ 01/12/2026"),
    "gemini-3.8-flash": ModelPrice(0.75, 3.75),
    "gemini-3.5-flash-lite": ModelPrice(0.30, 2.50, note="chạy được trên free tier"),
    "gemini-3.5-flash": ModelPrice(1.50, 9.00),
    "gemini-3.1-flash-lite": ModelPrice(0.30, 2.50, note="giá suy từ bậc flash-lite, cần xác minh"),
    "gemini-3-flash": ModelPrice(0.50, 3.00, note="chạy được trên free tier"),
    "gemini-3.1-pro": ModelPrice(
        2.00, 12.00,
        input_usd_long=4.00, output_usd_long=24.00, long_context_threshold=200_000,
        note="free tier KHÔNG dùng được, trả 429 quota",
    ),
    "gemini-2.5-flash-lite": ModelPrice(0.10, 0.40, note="đã khoá với người dùng mới (404)"),
    "gemini-2.5-flash": ModelPrice(0.30, 2.50, note="đã khoá với người dùng mới (404)"),

    # ---------- Model chạy local (Ollama / LM Studio) ----------
    "local": ModelPrice(0.0, 0.0, note="chạy máy mình, không tốn tiền API"),
}

# Giá ước lượng khi không tra được model trong bảng — cố tình đặt cao để
# không vô tình báo chi phí thấp hơn thực tế trong báo cáo.
FALLBACK_PRICE = ModelPrice(1.00, 5.00, note="model chưa có trong bảng giá — ĐANG DÙNG GIÁ ƯỚC LƯỢNG")


def lookup_price(model: str) -> Tuple[ModelPrice, bool]:
    """
    Tra giá của một model.

    Trả về `(price, is_estimated)`. `is_estimated=True` nghĩa là không tìm thấy
    model trong bảng và đang dùng `FALLBACK_PRICE` — cần cập nhật bảng giá.

    So khớp theo tiền tố dài nhất, nên "claude-haiku-5.5-20261001" vẫn khớp
    với khoá "claude-haiku-5.5".
    """
    if not model:
        return FALLBACK_PRICE, True

    name = model.strip().lower()
    # Bỏ tiền tố kiểu "models/gemini-..." hoặc "anthropic/claude-..." (OpenRouter)
    for sep in ("/",):
        if sep in name:
            name = name.split(sep)[-1]

    if name in PRICING:
        return PRICING[name], False

    # So khớp tiền tố dài nhất để ăn được cả tên có hậu tố ngày phát hành
    candidates = [key for key in PRICING if name.startswith(key)]
    if candidates:
        best = max(candidates, key=len)
        return PRICING[best], False

    return FALLBACK_PRICE, True


def estimate_cost_usd(model: str, prompt_tokens: int, completion_tokens: int) -> Tuple[float, bool]:
    """
    Quy đổi số token thành chi phí USD.

    Returns:
        (cost_usd, price_is_estimated)
    """
    price, is_estimated = lookup_price(model)

    threshold = price.long_context_threshold
    if threshold and prompt_tokens > threshold and price.input_usd_long is not None:
        # Toàn bộ request bị tính theo bậc giá cao (cách tính của Anthropic/Google)
        in_rate = price.input_usd_long
        out_rate = price.output_usd_long if price.output_usd_long is not None else price.output_usd
    else:
        in_rate = price.input_usd
        out_rate = price.output_usd

    cost = (prompt_tokens / MTOK) * in_rate + (completion_tokens / MTOK) * out_rate
    return round(cost, 8), is_estimated


def estimate_tokens(text: str) -> int:
    """
    Ước lượng số token khi nhà cung cấp không trả về `usage`
    (hoặc khi chạy ở chế độ mock).

    Heuristic: tiếng Việt có dấu tốn nhiều token hơn tiếng Anh,
    xấp xỉ 1 token ≈ 3 ký tự. Chỉ dùng để ước lượng, không dùng để đối chiếu hoá đơn.
    """
    if not text:
        return 0
    return max(1, len(text) // 3)


def describe_pricing(model: str) -> str:
    """Mô tả giá của model dạng chuỗi ngắn, dùng cho log và dashboard."""
    price, is_estimated = lookup_price(model)
    tag = " (ước lượng)" if is_estimated else ""
    desc = f"{model}: ${price.input_usd}/1M in, ${price.output_usd}/1M out{tag}"
    if price.note:
        desc += f" — {price.note}"
    return desc
