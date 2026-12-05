"""
Mock Engine — sinh câu trả lời giả lập khi không gọi LLM thật
=============================================================
Vì sao cần: chạy thử và kiểm thử không được tốn tiền API, và nhóm phải chạy được
toàn bộ luồng khi chưa có API key (nguyên tắc số 2 trong kế hoạch triển khai).

Cách hoạt động: nếu lời gọi có kèm `json_schema`, engine đọc schema và sinh ra
một object **hợp lệ theo schema** với dữ liệu mẫu tiếng Việt đúng ngữ cảnh
affiliate (pain point, giá, bảo hành, URL nguồn...). Nhờ vậy các sub-agent ở
bước B1.x có thể chạy end-to-end ở chế độ mock mà không cần sửa code.

Schema hỗ trợ (tập con của JSON Schema):
    type: object | array | string | number | integer | boolean
    properties, items, required, enum, minItems, maxItems
    description      — dùng làm gợi ý sinh dữ liệu
    mock             — khoá riêng: cho sẵn giá trị mẫu, engine trả về nguyên văn

Dữ liệu sinh ra có tính tiền định (deterministic): cùng một schema + seed
luôn cho cùng kết quả, để test không bị "nhảy" kết quả giữa các lần chạy.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional

# ============================================================
# Thư viện câu mẫu theo ngữ cảnh affiliate (tiếng Việt)
# ============================================================

_SAMPLE_PAINS = [
    "Ngồi làm việc hơn 4 tiếng là bắt đầu đau lưng dưới",
    "Mua về mới biết không có chế độ bảo hành tại Việt Nam",
    "Giá rẻ nhưng dùng 2 tháng là phần đệm bị xẹp",
    "Mô tả sản phẩm không ghi rõ thông số thật, phải tự đo lại",
    "Không biết chọn size nào cho người cao dưới 1m60",
]

_SAMPLE_DESIRES = [
    "Muốn loại dùng được cả ngày mà không mỏi vai cổ",
    "Cần sản phẩm có bảo hành chính hãng trên 12 tháng",
    "Muốn so sánh được 3-5 lựa chọn trong cùng tầm giá",
]

_SAMPLE_OBJECTIONS = [
    "Sợ hàng không giống ảnh khi mua online",
    "Ngại chi phí đổi trả nếu không vừa ý",
    "Không tin review 5 sao vì nghi là review thuê",
]

_SAMPLE_PRODUCTS = [
    "Ghế công thái học ErgoX Pro 300",
    "Bàn chải sóng âm SonicCare X5",
    "Màn hình 27 inch ViewMax QHD",
]

_SAMPLE_TOPICS = [
    "Hướng dẫn chọn ghế công thái học dưới 7 triệu cho người đau lưng",
    "So sánh bàn chải điện cho người niềng răng",
]

_SAMPLE_SENTENCES = [
    "Đây là nội dung mẫu do chế độ mock sinh ra, không phải kết quả từ LLM thật.",
    "Dữ liệu mẫu phục vụ chạy thử luồng nghiên cứu mà không tốn chi phí API.",
]


def _seeded_index(seed: str, size: int) -> int:
    """Chọn phần tử theo hash của seed → cùng seed cho cùng kết quả."""
    if size <= 0:
        return 0
    digest = hashlib.md5(seed.encode("utf-8")).hexdigest()
    return int(digest[:8], 16) % size


def _pick(pool: List[str], seed: str) -> str:
    return pool[_seeded_index(seed, len(pool))]


def _fake_string(key: str, seed: str, description: str = "") -> str:
    """Sinh chuỗi mẫu dựa trên tên trường — đoán ý nghĩa qua từ khoá."""
    k = (key + " " + description).lower()

    if "url" in k or "link" in k or "href" in k:
        return "https://example.com/san-pham/mau-" + hashlib.md5(seed.encode()).hexdigest()[:6]
    if "evidence" in k or "source" in k:
        return "url:1"
    if "id" in k and "evidence" not in k:
        return "mock_" + hashlib.md5(seed.encode()).hexdigest()[:6]
    if "price" in k or "gia" in k:
        return "4.990.000đ"
    if "warranty" in k or "bao_hanh" in k:
        return "12 tháng"
    if "objection" in k:
        return _pick(_SAMPLE_OBJECTIONS, seed)
    if "desire" in k or "mong" in k:
        return _pick(_SAMPLE_DESIRES, seed)
    if "pain" in k:
        return _pick(_SAMPLE_PAINS, seed)
    if "product" in k or "name" in k or "title" in k:
        return _pick(_SAMPLE_PRODUCTS, seed)
    if "topic" in k or "subject" in k:
        return _pick(_SAMPLE_TOPICS, seed)
    if "persona" in k or "audience" in k:
        return "Người đi làm 25-40 tuổi, làm việc tại nhà, ưu tiên review thật"
    if "intent" in k:
        return "commercial investigation"
    if "angle" in k:
        return "comparison + buying guide"
    if "lang" in k:
        return "vi"
    if "query" in k or "keyword" in k or "search" in k:
        return "ghế công thái học dưới 7 triệu"
    if "gap" in k or "missing" in k:
        return "Chưa xác minh được chính sách bảo hành chính hãng"
    if "reason" in k or "note" in k or "comment" in k:
        return "Đã đủ bằng chứng cho các mục chính"
    if "type" in k or "category" in k or "status" in k:
        return "pain"
    if "text" in k or "content" in k or "summary" in k or "description" in k:
        return _pick(_SAMPLE_PAINS + _SAMPLE_SENTENCES, seed)

    return f"[MOCK] giá trị mẫu cho '{key}'"


def _fake_number(key: str, seed: str, as_int: bool) -> Any:
    k = key.lower()
    idx = _seeded_index(seed, 100)
    if as_int:
        if "count" in k or "frequency" in k or "total" in k:
            return 3 + (idx % 8)
        if "year" in k:
            return 2026
        return 1 + (idx % 5)
    if "weight" in k or "score" in k or "confidence" in k or "severity" in k or "relevance" in k:
        return round(0.6 + (idx % 40) / 100, 2)
    if "cost" in k or "usd" in k:
        return 0.0
    return round(1 + idx / 10, 2)


def generate_from_schema(schema: Optional[Dict[str, Any]], seed: str = "", key: str = "root") -> Any:
    """
    Sinh một giá trị hợp lệ theo schema.

    Args:
        schema: schema kiểu JSON Schema (tập con, xem docstring đầu file)
        seed:   chuỗi để cố định kết quả (thường là prompt hoặc tên agent)
        key:    tên trường hiện tại, dùng để đoán loại dữ liệu mẫu
    """
    if not schema:
        return _pick(_SAMPLE_SENTENCES, seed)

    # Cho phép schema chỉ định sẵn dữ liệu mẫu
    if "mock" in schema:
        return schema["mock"]
    if "example" in schema:
        return schema["example"]

    stype = schema.get("type")
    # Suy ra type nếu schema không ghi rõ
    if stype is None:
        if "properties" in schema:
            stype = "object"
        elif "items" in schema:
            stype = "array"
        else:
            stype = "string"

    if isinstance(stype, list):  # ví dụ ["string", "null"]
        stype = next((t for t in stype if t != "null"), "string")

    if "enum" in schema and schema["enum"]:
        options = schema["enum"]
        return options[_seeded_index(seed + key, len(options))]

    if stype == "object":
        props: Dict[str, Any] = schema.get("properties", {}) or {}
        if not props:
            return {"note": "[MOCK] object không khai báo properties"}
        return {
            name: generate_from_schema(sub or {}, seed=f"{seed}|{key}.{name}", key=name)
            for name, sub in props.items()
        }

    if stype == "array":
        item_schema = schema.get("items", {"type": "string"}) or {"type": "string"}
        n = int(schema.get("minItems") or 0)
        if n <= 0:
            n = 2  # Mặc định sinh 2 phần tử: đủ để test gom cụm, không làm log dài
        if schema.get("maxItems"):
            n = min(n, int(schema["maxItems"]))
        return [
            generate_from_schema(item_schema, seed=f"{seed}|{key}[{i}]", key=key)
            for i in range(n)
        ]

    if stype == "boolean":
        return _seeded_index(seed + key, 2) == 1

    if stype in ("number", "integer"):
        return _fake_number(key, seed + key, as_int=(stype == "integer"))

    return _fake_string(key, seed + key, schema.get("description", ""))


def mock_json_text(schema: Optional[Dict[str, Any]], seed: str = "") -> str:
    """Sinh JSON hợp lệ (dạng chuỗi) theo schema — dùng khi LLM_MODE=mock."""
    value = generate_from_schema(schema, seed=seed)
    return json.dumps(value, ensure_ascii=False, indent=2)


def mock_text(prompt: str, system: Optional[str] = None) -> str:
    """
    Sinh câu trả lời văn bản giả lập (khi lời gọi không yêu cầu JSON).
    Có lặp lại dòng đầu của prompt để log dễ truy vết agent nào đang gọi.
    """
    first_line = (prompt or "").strip().splitlines()[0] if prompt else ""
    head = first_line[:120]
    body = _pick(_SAMPLE_SENTENCES, prompt or "seed")
    return f"[MOCK] Phản hồi giả lập cho yêu cầu: \"{head}\"\n{body}"
