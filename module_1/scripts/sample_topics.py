"""
Bộ chủ đề affiliate dùng để sinh brief mẫu cho Module 2
========================================================
Bước B4.1.

README mục 4.7 yêu cầu bàn giao "≥ 20 brief mẫu", và mục 4.2 yêu cầu cả 5 chế
độ đầu vào. Danh sách dưới đây phủ **cả hai**: 22 chủ đề, mỗi chế độ A–E đều có
ít nhất 2 chủ đề, và trải trên 10 nhóm sản phẩm khác nhau (điện thoại, laptop,
nội thất, gia dụng, âm thanh, đồng hồ, máy tính bảng, chăm sóc cá nhân, bếp,
thể thao).

Vì sao cần đa dạng cả hai chiều
--------------------------------
* **Đa dạng chủ đề** để Module 2 không chỉ thấy brief về điện thoại rồi viết
  Writer Agent chỉ chạy đúng với điện thoại.
* **Đa dạng chế độ đầu vào** vì brief sinh từ mỗi chế độ có hình dạng khác
  nhau: chế độ C (chỉ từ khoá) cho brief không có `products` nào có giá, còn
  chế độ A và E thì có. Module 2 phải xử lý được cả hai, nếu không thì Writer
  Agent sẽ vỡ ngay khi gặp brief đầu tiên thiếu `products`.

README mục 4.7 cũng đòi báo cáo đánh giá "so sánh chất lượng giữa các chế độ
đầu vào" — có bộ này mới so sánh được.

Về URL dùng trong bộ chủ đề
---------------------------
Chỉ dùng `thegioididong.com`. Không phải vì thiên vị mà vì đó là site duy nhất
đã đo được là đọc được trang sản phẩm: Tiki, Shopee, Lazada và dienmayxanh.com
đều chặn bot, chỉ trả về vỏ trang (xem bảng đo ở bước B1.1b). Dùng URL bị chặn
trong bộ brief mẫu sẽ cho ra 20 brief không có fact nào, và nhóm Module 2 sẽ
tưởng hệ thống hỏng.
"""

from typing import Any, Dict, List

# Đường dẫn file mẫu cho chế độ D, tương đối so với gốc repo
CSV_SAMPLE = "shared/mock_data/input_file_sample.csv"
JSON_SAMPLE = "shared/mock_data/input_file_sample.json"

# Văn bản dài cho chế độ B. Đủ dài (> 400 ký tự) để kích hoạt bước rút chủ đề
# bằng LLM, và viết như người dùng thật kể trải nghiệm chứ không phải mô tả sản phẩm.
TEXT_CHAIR = (
    "Mình làm việc tại nhà từ năm 2024, mỗi ngày ngồi khoảng 9 đến 10 tiếng trước máy "
    "tính. Ban đầu dùng ghế xoay văn phòng loại rẻ khoảng 1 triệu, được chừng 4 tháng "
    "thì đệm xẹp hẳn và lưng dưới đau âm ỉ mỗi buổi chiều. Sau đó đổi sang ghế công "
    "thái học giá khoảng 4,9 triệu có tựa đầu và tay vịn điều chỉnh được, sau 7 tháng "
    "thì lưng đỡ hẳn nhưng tay vịn khá cứng nên khuỷu tay vẫn mỏi khi đánh máy lâu. "
    "Mình chưa rõ loại đệm lưới này dùng được bao lâu trước khi võng, và không biết "
    "bảo hành có bao gồm phần đệm hay chỉ khung ghế."
)

TEXT_PHONE = (
    "Điện thoại mình đang dùng mua đầu năm 2024, mỗi ngày đi làm bật 5G cả buổi và "
    "nghe nhạc trên đường. Khoảng tháng thứ 14 pin bắt đầu tụt rõ: sáng sạc đầy mà "
    "tới 3 giờ chiều đã dưới 20%, phải mang sạc dự phòng. Chơi game 30 phút là phần "
    "trên máy nóng rõ và tốc độ sạc chậm lại. Mình chưa rõ mức chai pin như vậy là "
    "bình thường hay do sạc nhanh làm hỏng pin, và không biết bảo hành có đổi pin "
    "miễn phí khi chai dưới 80% hay không. Lần tới muốn máy pin thật trâu, dưới 25 "
    "triệu, không cần camera quá xuất sắc."
)

TEXT_ROBOT = (
    "Nhà mình 70m2 có hai con mèo nên lông rụng khắp nhà, tuần nào cũng phải hút bụi "
    "ba bốn lần. Tháng trước mua một con robot hút bụi tầm 6 triệu, chạy được hai "
    "tuần thì thấy nó bị kẹt ở chân ghế sofa khá thường xuyên và hộp rác nhỏ nên phải "
    "đổ gần như mỗi lần chạy. Lực hút với lông mèo thì ổn trên sàn gỗ nhưng trên thảm "
    "mỏng thì còn sót. Mình đang tính đổi sang loại có chức năng tự đổ rác nhưng chưa "
    "biết giá chênh bao nhiêu và có thật sự đỡ việc hay không, cũng không rõ chi phí "
    "thay túi rác mỗi năm là bao nhiêu."
)

# Mỗi mục: id, slug, mode (A–E), category, goal, inputs
SAMPLE_TOPICS: List[Dict[str, Any]] = [
    # ---------- Chế độ C: chỉ từ khoá (agent tự lập kế hoạch từ đầu) ----------
    {"id": 1, "slug": "ghe-cong-thai-hoc-5-trieu", "mode": "C", "category": "nội thất",
     "inputs": [{"type": "keyword", "value": "ghế công thái học dưới 5 triệu"}]},
    {"id": 2, "slug": "tai-nghe-chong-on-3-trieu", "mode": "C", "category": "âm thanh",
     "inputs": [{"type": "keyword", "value": "tai nghe chống ồn tầm giá 3 triệu"}]},
    {"id": 3, "slug": "robot-hut-bui-duoi-10-trieu", "mode": "C", "category": "gia dụng",
     "inputs": [{"type": "keyword", "value": "robot hút bụi dưới 10 triệu loại nào tốt"}]},
    {"id": 4, "slug": "may-loc-khong-khi-phong-ngu", "mode": "C", "category": "gia dụng",
     "inputs": [{"type": "keyword", "value": "máy lọc không khí cho phòng ngủ 20m2"}]},
    {"id": 5, "slug": "ban-nang-ha-dien", "mode": "C", "category": "nội thất",
     "inputs": [{"type": "keyword", "value": "bàn nâng hạ điện có đáng mua không"}]},
    {"id": 6, "slug": "noi-com-dien-tu-gia-dinh", "mode": "C", "category": "bếp",
     "inputs": [{"type": "keyword", "value": "nồi cơm điện tử cho gia đình 4 người"}]},
    {"id": 7, "slug": "dong-ho-thong-minh-the-thao", "mode": "C", "category": "đồng hồ",
     "inputs": [{"type": "keyword", "value": "đồng hồ thông minh đo nhịp tim chạy bộ"}]},
    {"id": 8, "slug": "may-chay-bo-tai-nha", "mode": "C", "category": "thể thao",
     "inputs": [{"type": "keyword", "value": "máy chạy bộ tại nhà dưới 15 triệu"}]},

    # ---------- Chế độ A: chỉ URL ----------
    {"id": 9, "slug": "iphone-16-url", "mode": "A", "category": "điện thoại",
     "inputs": [{"type": "url", "role": "product_page",
                 "url": "https://www.thegioididong.com/dtdd/iphone-16"}]},
    {"id": 10, "slug": "samsung-galaxy-s25-url", "mode": "A", "category": "điện thoại",
     "inputs": [{"type": "url", "role": "product_page",
                 "url": "https://www.thegioididong.com/dtdd/samsung-galaxy-s25"}]},
    {"id": 11, "slug": "laptop-macbook-air-url", "mode": "A", "category": "laptop",
     "inputs": [{"type": "url", "role": "product_page",
                 "url": "https://www.thegioididong.com/laptop/apple-macbook-air-m4-13-inch"}]},

    # ---------- Chế độ B: văn bản dài ----------
    {"id": 12, "slug": "ghe-cong-thai-hoc-tu-trai-nghiem", "mode": "B",
     "category": "nội thất",
     "inputs": [{"type": "text", "role": "user_experience", "content": TEXT_CHAIR}]},
    {"id": 13, "slug": "dien-thoai-pin-trau-tu-trai-nghiem", "mode": "B",
     "category": "điện thoại",
     "inputs": [{"type": "text", "role": "user_experience", "content": TEXT_PHONE}]},
    {"id": 14, "slug": "robot-hut-bui-tu-trai-nghiem", "mode": "B", "category": "gia dụng",
     "inputs": [{"type": "text", "role": "user_experience", "content": TEXT_ROBOT}]},

    # ---------- Chế độ D: file dữ liệu ----------
    {"id": 15, "slug": "dien-thoai-tu-file-csv", "mode": "D", "category": "điện thoại",
     "inputs": [{"type": "file", "content": CSV_SAMPLE}]},
    {"id": 16, "slug": "ghe-tu-file-json", "mode": "D", "category": "nội thất",
     "inputs": [{"type": "file", "content": JSON_SAMPLE}]},

    # ---------- Chế độ E: kết hợp ----------
    {"id": 17, "slug": "iphone-16-ket-hop", "mode": "E", "category": "điện thoại",
     "inputs": [
         {"type": "url", "role": "product_page",
          "url": "https://www.thegioididong.com/dtdd/iphone-16"},
         {"type": "text", "role": "user_experience", "content": TEXT_PHONE},
         {"type": "keyword", "value": "điện thoại pin trâu dưới 25 triệu"},
     ]},
    {"id": 18, "slug": "ghe-cong-thai-hoc-ket-hop", "mode": "E", "category": "nội thất",
     "inputs": [
         {"type": "text", "role": "user_experience", "content": TEXT_CHAIR},
         {"type": "keyword", "value": "ghế công thái học dưới 5 triệu"},
     ]},
    {"id": 19, "slug": "dien-thoai-file-va-trai-nghiem", "mode": "E",
     "category": "điện thoại",
     "inputs": [
         {"type": "file", "content": CSV_SAMPLE},
         {"type": "text", "role": "user_experience", "content": TEXT_PHONE},
     ]},
    {"id": 20, "slug": "robot-hut-bui-ket-hop", "mode": "E", "category": "gia dụng",
     "inputs": [
         {"type": "text", "role": "user_experience", "content": TEXT_ROBOT},
         {"type": "keyword", "value": "robot hút bụi tự đổ rác có đáng tiền"},
     ]},
    {"id": 21, "slug": "may-tinh-bang-hoc-tap", "mode": "E", "category": "máy tính bảng",
     "inputs": [
         {"type": "url", "role": "product_page",
          "url": "https://www.thegioididong.com/dtdd-tablet/ipad-11-wifi-128gb"},
         {"type": "keyword", "value": "máy tính bảng cho học sinh dưới 10 triệu"},
     ]},
    {"id": 22, "slug": "ban-chai-dien-nieng-rang", "mode": "E",
     "category": "chăm sóc cá nhân",
     "inputs": [
         {"type": "keyword", "value": "bàn chải điện cho người niềng răng"},
         {"type": "text", "role": "user_experience",
          "content": "Mình niềng răng mắc cài kim loại được 8 tháng, dùng bàn chải "
                     "thường thì rất khó làm sạch quanh mắc cài và nướu hay bị chảy "
                     "máu khi chải mạnh. Nha sĩ khuyên đổi sang bàn chải điện nhưng "
                     "mình lo đầu chải cứng sẽ làm bung dây cung. Đã thử một loại "
                     "sóng âm giá khoảng 900 nghìn, sạch hơn rõ nhưng pin chỉ được "
                     "khoảng 10 ngày mỗi lần sạc và đầu chải thay thế khá khó mua."},
     ]},
]


def topics_by_mode() -> Dict[str, int]:
    out: Dict[str, int] = {}
    for topic in SAMPLE_TOPICS:
        out[topic["mode"]] = out.get(topic["mode"], 0) + 1
    return out


def topics_by_category() -> Dict[str, int]:
    out: Dict[str, int] = {}
    for topic in SAMPLE_TOPICS:
        out[topic["category"]] = out.get(topic["category"], 0) + 1
    return out
