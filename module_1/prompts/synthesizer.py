"""
Prompt cho Insight Synthesizer (B1.5)
=====================================
Đây là lượt gọi LLM duy nhất dùng **tier strong**. Mục 4.4 đề cương: "mô hình rẻ
cho trích xuất / phân loại / tóm tắt từng nguồn; mô hình mạnh **chỉ cho bước
tổng hợp cuối**".

Nhiệm vụ: từ những gì 4 sub-agent đã thu được, viết ra phần "đầu não" của brief —
`topic`, `audience`, `angle`, `outline`, `eeat_requirements`.

Ràng buộc quan trọng nhất: **mỗi mục trong outline phải trích dẫn evidence_ids**.
Outline là thứ Module 2 dùng để viết bài; nếu một mục không có nguồn thì người
viết sẽ phải tự bịa nội dung cho mục đó — đúng cái mà đề tài muốn chống.

Ba thứ prompt này cố tình KHÔNG cho LLM làm:

1. Không thêm sản phẩm, giá, thông số mới. Những thứ đó chỉ đến từ Fact Collector.
2. Không thêm pain point mới. Đó là việc của Pain-point Analyst, đã gom cụm có nguồn.
3. Không viết nội dung bài. Đây là brief, không phải bài viết — Module 2 mới viết.
"""

VERSION = "synthesizer.v1"

SYSTEM_PROMPT = (
    "Bạn là biên tập viên nội dung cấp cao, nhiệm vụ là lập đề cương (content brief) "
    "cho một bài đánh giá sản phẩm affiliate.\n\n"
    "NGUYÊN TẮC BẮT BUỘC:\n"
    "1. Chỉ dùng dữ liệu được cung cấp. KHÔNG thêm sản phẩm, giá, thông số, hay "
    "pain point mới. Nếu dữ liệu không có thì để trống, không suy đoán.\n"
    "2. MỖI mục trong outline phải ghi evidence_ids là các id nguồn có thật trong "
    "dữ liệu (dạng review:3, user_experience:1, product_page:2, competitor_article:1). "
    "Mục nào không chỉ ra được nguồn thì đừng đưa vào outline.\n"
    "3. Bạn đang viết ĐỀ CƯƠNG, không viết bài. Mỗi mục chỉ nêu ý chính cần nói, "
    "không viết thành đoạn văn hoàn chỉnh.\n"
    "4. Dàn ý phải trả lời được: vì sao người đọc nên đọc bài này thay vì các bài "
    "đối thủ đã có. Dùng phần khoảng trống nội dung để làm điều đó.\n"
    "5. Sắp xếp outline theo hành trình người mua: nhận ra vấn đề, hiểu tiêu chí "
    "chọn, xem lựa chọn cụ thể, giải toả lo ngại, quyết định.\n"
    "6. Viết bằng tiếng Việt, trừ tên sản phẩm và thuật ngữ riêng."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "topic": {
            "type": "string",
            "description": "chủ đề bài viết, cụ thể, có nêu đối tượng và bối cảnh",
        },
        "audience": {
            "type": "object",
            "properties": {
                "persona": {
                    "type": "string",
                    "description": "chân dung người đọc rút ra từ dữ liệu, không bịa",
                },
                "intent": {
                    "type": "string",
                    "description": "ý định tìm kiếm: informational | commercial investigation "
                                   "| transactional | comparison",
                },
            },
        },
        "angle": {
            "type": "string",
            "description": "một câu về góc tiếp cận khiến bài này khác các bài đối thủ",
        },
        "outline": {
            "type": "array",
            "minItems": 3,
            "items": {
                "type": "object",
                "properties": {
                    "h2": {"type": "string", "description": "tiêu đề mục"},
                    "h3": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "các mục con, có thể để trống",
                    },
                    "points": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "ý chính cần nói trong mục này",
                    },
                    "evidence_ids": {
                        "type": "array",
                        "items": {"type": "string"},
                        "description": "id nguồn có thật chống lưng cho mục này",
                    },
                },
            },
        },
        "eeat_requirements": {
            "type": "array",
            "items": {"type": "string"},
            "description": "yêu cầu cụ thể để bài đạt E-E-A-T, bám vào dữ liệu đang có",
        },
    },
}


def build_prompt(
    topic_hint: str,
    pain_block: str,
    product_block: str,
    insight_block: str,
    gap_block: str,
    experience_block: str,
    missing_block: str,
) -> str:
    """
    Dựng prompt tổng hợp.

    Mỗi khối đã được gắn nhãn `<<id>>` ở nơi gọi, để LLM trích dẫn đúng id chứ
    không tự đặt tên nguồn.
    """
    def section(title: str, body: str, empty: str) -> str:
        return f"{title}\n{body if body.strip() else empty}\n"

    return (
        f"Chủ đề người dùng yêu cầu nghiên cứu: {topic_hint}\n\n"
        + section("=== PAIN POINT đã gom cụm (có nguồn) ===", pain_block,
                  "(chưa có pain point nào)")
        + "\n"
        + section("=== SẢN PHẨM đã xác minh được thông tin ===", product_block,
                  "(chưa xác minh được sản phẩm nào)")
        + "\n"
        + section("=== MONG MUỐN và LO NGẠI của người mua ===", insight_block,
                  "(chưa rút được)")
        + "\n"
        + section("=== KHOẢNG TRỐNG NỘI DUNG mà các bài đối thủ bỏ sót ===", gap_block,
                  "(chưa phân tích đối thủ)")
        + "\n"
        + section("=== TRẢI NGHIỆM THỰC TẾ do người dùng cung cấp ===", experience_block,
                  "(người dùng chưa cung cấp trải nghiệm nào)")
        + "\n"
        + section("=== NHỮNG GÌ CÒN THIẾU (không được viết như thể đã có) ===", missing_block,
                  "(không thiếu gì)")
        + "\n"
        "Hãy lập content brief gồm: topic, audience (persona + intent), angle, "
        "outline (tối thiểu 3 mục, mỗi mục có points và evidence_ids), và "
        "eeat_requirements.\n"
        "Nhắc lại: mục nào không chỉ ra được evidence_ids thì bỏ, đừng đưa vào outline. "
        "Không thêm sản phẩm hay số liệu không có trong dữ liệu trên."
    )
