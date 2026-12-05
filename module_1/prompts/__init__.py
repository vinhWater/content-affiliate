"""
Gói `module_1.prompts` — prompt của từng sub-agent
==================================================
Tách prompt ra khỏi code agent vì ba lý do thực dụng cho luận văn:

1. **Sửa prompt không phải sửa logic.** Tinh chỉnh câu chữ là việc làm nhiều
   lần nhất khi đánh giá chất lượng; để lẫn trong agent thì mỗi lần sửa lại
   phải đọc lại cả luồng.
2. **So sánh được giữa các phiên bản prompt.** Mỗi prompt có `VERSION`, ghi vào
   `brief.metadata` nên báo cáo đánh giá biết brief nào sinh bằng prompt nào.
3. **Kiểm tra được riêng.** Có thể test prompt bằng cách gọi trực tiếp, không
   cần dựng cả `ResearchState`.
"""
