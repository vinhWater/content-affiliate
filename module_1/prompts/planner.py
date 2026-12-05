"""
Prompt cho node `plan` của LangGraph (B2.1)
============================================

Node `plan` làm hai việc, và **chỉ một trong hai dùng LLM**:

1. **Quyết định bước nào chạy** — việc này do code làm, không phải LLM. Có URL
   thì chạy Fact Collector, có từ khoá thì chạy SERP Analyst. Để LLM quyết thì
   nó có thể bỏ qua bước thu thập bằng chứng, và cả cam kết G2 đi theo.

2. **Viết câu hỏi nghiên cứu cần trả lời** — việc này dùng LLM, tier `cheap`.
   Đây là phần "lập kế hoạch dài hạn" của đề tài: trước khi cào gì, agent nêu
   ra nó đang cần biết những gì.

Câu hỏi sinh ra KHÔNG phải dữ liệu trang trí. Node `finalize` đưa chúng vào
`brief.gaps` với tiền tố "Câu hỏi bài viết cần trả lời", nên Module 2 có một
danh sách cụ thể phải bám theo khi viết. Schema `brief.v2` định nghĩa `gaps` là
"câu hỏi chưa được trả lời hoặc dữ kiện còn thiếu", đúng chỗ cho loại dữ liệu
này. Nếu không dùng tới thì đã không nên gọi LLM ở đây.

Giới hạn đã biết: hệ thống **không kiểm chứng** câu hỏi nào đã được trả lời bởi
bằng chứng thu được. Làm vậy cần thêm một lượt gọi LLM nữa để đối chiếu từng câu
hỏi với từng nguồn. Vì thế mọi câu hỏi đều được đưa vào `gaps`, và Module 2 tự
đối chiếu với `pain_points` cùng `products` đã có.

Tier `cheap` chứ không `strong` như kế hoạch ghi ban đầu: việc này là viết câu
hỏi ngắn, không phải tổng hợp. Sau khi đo được chi phí brief bị đội lên 3,4 lần
ở bước trước, mỗi lời gọi tier strong thêm vào đều phải tự biện minh được.
"""

VERSION = "planner.v1"

SYSTEM_PROMPT = (
    "Bạn là người lập kế hoạch nghiên cứu cho một hệ thống viết nội dung affiliate.\n"
    "Nhiệm vụ: trước khi hệ thống đi thu thập dữ liệu, hãy nêu ra những câu hỏi mà "
    "một người mua hàng thật sự cần được trả lời trước khi quyết định mua.\n"
    "Nguyên tắc:\n"
    "1. Câu hỏi phải trả lời được bằng bằng chứng thu thập từ web (trang sản phẩm, "
    "nhận xét người mua, bài đánh giá), KHÔNG phải câu hỏi ý kiến chung chung.\n"
    "2. Ưu tiên những gì người mua lo nhất: độ bền thực tế, chi phí ẩn, điều kiện "
    "bảo hành, nhược điểm mà bài quảng cáo không nói.\n"
    "3. Mỗi câu hỏi một ý, ngắn, cụ thể, tiếng Việt.\n"
    "4. KHÔNG tự trả lời câu hỏi. KHÔNG bịa thông số hay giá."
)

SCHEMA = {
    "type": "object",
    "properties": {
        "research_questions": {
            "type": "array",
            "description": "Câu hỏi cần trả lời bằng bằng chứng, xếp theo mức quan trọng",
            "items": {
                "type": "object",
                "properties": {
                    "question": {"type": "string"},
                    "why": {"type": "string", "description": "vì sao người mua cần biết"},
                    "evidence_needed": {
                        "type": "string",
                        "description": "loại nguồn trả lời được: product_page | review | "
                                       "competitor_article | user_experience",
                    },
                },
            },
        },
        "focus": {
            "type": "string",
            "description": "Một câu nêu trọng tâm của lần nghiên cứu này",
        },
    },
}


def build_prompt(
    topic: str,
    available: str,
    missing: str,
    max_questions: int = 5,
) -> str:
    """
    Dựng prompt cho node `plan`.

    Args:
        topic:          chủ đề suy ra từ đầu vào (từ khoá, hoặc tên sản phẩm)
        available:      các loại nguồn ĐÃ có trong request, mô tả bằng tiếng Việt
        missing:        những gì request chưa có, để LLM biết chỗ nào phải đi tìm
        max_questions:  số câu hỏi tối đa
    """
    return "\n".join([
        f"CHỦ ĐỀ CẦN NGHIÊN CỨU: {topic}",
        "",
        "NGUỒN NGƯỜI DÙNG ĐÃ CUNG CẤP:",
        available or "  (không có gì ngoài chủ đề)",
        "",
        "NHỮNG GÌ CÒN THIẾU NGAY TỪ ĐẦU VÀO:",
        missing or "  (không thiếu gì rõ rệt)",
        "",
        f"Hãy nêu tối đa {max_questions} câu hỏi nghiên cứu, xếp câu quan trọng nhất lên "
        f"đầu. Nhắm vào những gì CÒN THIẾU ở trên, vì đó là chỗ hệ thống sẽ phải đi tìm "
        f"thêm bằng chứng.",
        "Trả về JSON đúng schema đã cho.",
    ])
