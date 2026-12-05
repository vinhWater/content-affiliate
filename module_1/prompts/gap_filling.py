"""
Prompt cho Gap-filling Researcher (B1.4)
========================================
Nhiệm vụ: nhìn vào danh sách bằng chứng còn thiếu, sinh ra **truy vấn tìm kiếm
cụ thể** để đi bù.

Điểm khác với SERP Analyst: SERP Analyst tìm bài đối thủ để so sánh nội dung.
Gap-filling tìm **bằng chứng còn thiếu** — giá, bảo hành, review người dùng thật.
Nên truy vấn phải nhắm vào nguồn khác: diễn đàn, trang hỏi đáp, Reddit, trang
chính hãng. Đề cương nêu ví dụ cụ thể là "tìm thêm review từ Reddit".

Vì sao prompt này nhận cả danh sách truy vấn đã dùng: để LLM không sinh lại
truy vấn cũ ở vòng sau. Không có cái đó thì vòng lặp quay tại chỗ và đốt ngân
sách mà không thêm được nguồn nào.
"""

VERSION = "gap_filling.v1"

SYSTEM_PROMPT = (
    "Bạn là trợ lý nghiên cứu, nhiệm vụ là sinh truy vấn tìm kiếm để bù những bằng "
    "chứng còn thiếu cho một bài đánh giá sản phẩm.\n\n"
    "NGUYÊN TẮC:\n"
    "1. Mỗi truy vấn phải nhắm vào MỘT thiếu sót cụ thể trong danh sách được đưa.\n"
    "2. Truy vấn phải cụ thể, viết như người thật gõ vào Google. Không viết câu hỏi "
    "dài dòng, không dùng dấu ngoặc kép trừ khi cần cụm chính xác.\n"
    "3. Để tìm review và trải nghiệm thật, ưu tiên nhắm vào diễn đàn và mạng xã hội "
    "(thêm site:reddit.com, site:voz.vn, hoặc từ như \"review sau 6 tháng\", "
    "\"nhược điểm\", \"có nên mua\").\n"
    "4. Để tìm giá và bảo hành, nhắm vào trang bán hàng và trang chính hãng.\n"
    "5. KHÔNG sinh lại truy vấn đã dùng ở vòng trước.\n"
    "6. Viết truy vấn bằng tiếng Việt, trừ khi tên sản phẩm là tiếng Anh."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "queries": {
            "type": "array",
            "minItems": 1,
            "items": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "truy vấn tìm kiếm"},
                    "fills": {
                        "type": "string",
                        "description": "thiếu sót mà truy vấn này nhắm bù, lấy nguyên văn "
                                       "từ danh sách thiếu sót",
                    },
                    "source_kind": {
                        "type": "string",
                        "enum": ["product_page", "review", "url"],
                        "description": "loại nguồn mong đợi tìm được: product_page cho "
                                       "giá/bảo hành, review cho nhận xét người dùng",
                    },
                },
            },
        },
    },
}


def build_prompt(
    topic: str,
    missing: list[str],
    products: list[str],
    used_queries: list[str],
    max_queries: int = 3,
) -> str:
    """
    Dựng prompt sinh truy vấn bù bằng chứng.

    Args:
        topic:        chủ đề đang nghiên cứu
        missing:      danh sách thiếu sót, mỗi dòng một mục
        products:     tên các sản phẩm đã biết, để đặt tên vào truy vấn
        used_queries: truy vấn đã dùng ở các vòng trước, để không lặp lại
        max_queries:  số truy vấn tối đa mỗi vòng, chặn chi phí
    """
    missing_block = "\n".join(f"  - {m}" for m in missing) or "  (không có)"
    product_block = "\n".join(f"  - {p}" for p in products) or "  (chưa xác định được sản phẩm nào)"
    used_block = (
        "\n".join(f"  - {q}" for q in used_queries)
        if used_queries else "  (chưa dùng truy vấn nào)"
    )
    return (
        f"Chủ đề đang nghiên cứu: {topic}\n\n"
        f"Sản phẩm đã xác định được:\n{product_block}\n\n"
        f"BẰNG CHỨNG CÒN THIẾU:\n{missing_block}\n\n"
        f"Truy vấn đã dùng ở vòng trước (KHÔNG được lặp lại):\n{used_block}\n\n"
        f"Hãy sinh tối đa {max_queries} truy vấn tìm kiếm để bù những thiếu sót trên. "
        f"Ưu tiên thiếu sót quan trọng nhất trước. Mỗi truy vấn ghi rõ nó bù mục nào "
        f"và loại nguồn mong đợi."
    )
