# Bộ dữ liệu đánh giá Module 1 — hướng dẫn gán nhãn (B4.2)

## Đã có: 5 tập từ UIT-ViSFD (nhãn người gán, đã đo)

`labels/visfd_tap_1.json` … `visfd_tap_5.json`: 5 tập × 12 nhận xét điện thoại
thật, lấy ngẫu nhiên (seed 2026) từ tập Test của **UIT-ViSFD** — bộ dữ liệu công bố
của Trường ĐH CNTT – ĐHQG TP.HCM, 11.122 nhận xét gán tay theo 10 khía cạnh ×
3 cực tính. Nhãn là nhãn **gốc** của bộ dữ liệu, không do nhóm luận văn viết.

> Luc Phan, L. và cs. (2021). *SA2SL: From Aspect-Based Sentiment Analysis to Social
> Listening System for Business Intelligence.* KSEM 2021, Springer, tr. 647–658.
> https://github.com/LuongPhan/UIT-ViSFD — miễn phí cho mục đích nghiên cứu.

Dựng lại: `python module_1\eval\build_visfd_sets.py` (tự tải bộ dữ liệu, kiểm SHA256;
bộ gốc nằm trong `.gitignore`, không commit). Kết quả đo ở `REPORT.md` mục 1.

Giới hạn: đây là đánh giá **mức khía cạnh** (pin / camera / hiệu năng… × khen /
chê), thô hơn pain point, và chỉ có **một** nhóm sản phẩm.

## Tuỳ chọn: tự gán cho nhóm sản phẩm khác

Năm file dưới đây vẫn trống và bị bỏ qua. Điền chúng nếu muốn đo trên ghế, robot
hút bụi, tai nghe, nồi cơm — những nhóm UIT-ViSFD không có. Việc này **chỉ người
làm được**, khoảng 30–45 phút mỗi chủ đề.

## Vì sao phải là người

Chỉ số "độ chính xác pain point" so insight của hệ thống với một chuẩn đối chiếu.
Nếu chuẩn đó cũng do LLM viết, hệ thống tự chấm điểm cho chính nó: bộ nhãn mang
đúng thiên kiến của bộ sinh, và con số đẹp nhưng không đo được gì. Hội đồng hỏi
"nhãn này ở đâu ra" thì câu trả lời phải là "nhóm tự đọc và tự gán".

`labels/_vi_du_tong_hop.json` là ví dụ **tổng hợp** chỉ để kiểm code. Mọi file
bắt đầu bằng `_` bị loại khỏi báo cáo. Đừng dùng số từ file đó trong luận văn.

## Năm file tuỳ chọn

```
module_1/eval/labels/ghe-cong-thai-hoc.json
module_1/eval/labels/dien-thoai-pin-trau.json
module_1/eval/labels/robot-hut-bui.json
module_1/eval/labels/tai-nghe-chong-on.json
module_1/eval/labels/noi-com-dien-tu.json
```

Chưa có thì tạo: `python module_1\eval\run_eval.py --make-templates`.
Lệnh này **không bao giờ ghi đè** file đã có.

## Cách điền một file

**Bước 1 — chép nhận xét thật** (khoảng 10 cái) vào `reviews`. Lấy từ trang sản
phẩm Shopee / Tiki / Lazada / thegioididong, hoặc nhóm Facebook, bằng tay. Hệ
thống không tự cào được các trang này (B1.1b: chúng chặn bot), đó cũng là lý do
nhãn phải chép tay.

- Chọn nhận xét **có nội dung**, bỏ loại "hàng ok, giao nhanh 5 sao".
- Trộn khen và chê; đừng chỉ chọn nhận xét xấu.
- Ghi nguồn vào `nguon_nhan_xet` để người đọc luận văn kiểm lại được.

**Bước 2 — gán nhãn** vào `nhan`, mỗi ý một dòng:

```json
{"id": "P1", "loai": "pain", "text": "đệm ghế xẹp nhanh", "reviews": [1, 4]}
```

| Trường | Cách điền |
|---|---|
| `loai` | `pain` = vấn đề người mua gặp · `desire` = điều họ mong muốn · `objection` = lý do họ chần chừ không mua |
| `text` | **Ngắn, 3–8 chữ**, dùng chữ của chính nhận xét. "pin tụt nhanh", không phải "Thời lượng pin không đáp ứng nhu cầu sử dụng" |
| `reviews` | id các nhận xét nói ý này. Nhiều nhận xét cùng nói một ý thì gộp vào **một** nhãn |

Quy tắc gộp: hai nhận xét "pin tụt nhanh" và "chiều là hết pin" là **một** ý →
một nhãn với `reviews: [1, 2]`. Hệ thống cũng được chấm theo cách đó — nó nói
trùng một ý hai lần thì lần thứ hai tính là sai.

**Bước 3** — điền `nguoi_gan_nhan`, `ngay_gan`, rồi đổi `"trang_thai": "da_gan"`.
File còn `chua_gan` thì bị bỏ qua, không báo lỗi.

## Chạy đánh giá

```
python module_1\eval\run_eval.py            # kiểm file nhãn + đường ống, mock, $0
python module_1\eval\run_eval.py --live     # số thật, khoảng $0,005 mỗi chủ đề
```

Chạy bản mock trước: nó báo lỗi file nhãn (trỏ tới nhận xét không tồn tại, loại
sai, thiếu nội dung...) mà không tốn tiền. Kết quả ghi vào `module_1/eval/REPORT.md`
và `module_1/eval/results.json`.

Khi chạy, hệ thống **tắt tìm kiếm web** (`allow_web_research=false`) và chỉ đọc
đúng các nhận xét trong file. Nếu nó được tìm thêm nguồn, nó sẽ đưa ra ý từ những
trang bạn chưa đọc, và mọi ý đó bị tính là sai oan.

## Cách chấm

Mỗi nhãn được ghép với tối đa một insight của hệ thống khi:

- insight trích ít nhất một nhận xét mà nhãn cũng trỏ tới, **và** chứa ≥ 34% âm
  tiết của nhãn; hoặc
- không chung nhận xét nào nhưng chứa ≥ 60% âm tiết của nhãn.

So sánh bỏ dấu và bỏ từ dừng ("rất", "bị", "máy"...). Vì vậy nhãn nên dùng chữ
có trong nhận xét: "pin yếu" và "nhanh hết điện" cùng nghĩa nhưng không chung âm
tiết nào, nên **không** được ghép. Báo cáo in bảng ghép để bạn kiểm lại bằng mắt.

| Chỉ số | Nghĩa |
|---|---|
| Precision | Trong insight hệ thống đưa ra, bao nhiêu khớp một nhãn |
| Recall | Trong ý bạn gán, hệ thống tìm ra bao nhiêu |
| F1 | Trung bình điều hoà của hai số trên |
| Đúng loại | Trong cặp đã ghép, hệ thống gọi đúng pain/desire/objection bao nhiêu |
| Đúng nguồn | Trong cặp đã ghép, nhận xét được trích có thật sự chứa ý đó không |

**Đúng nguồn** là chỉ số G2 không đo được: G2 kiểm "có nguồn tra được trong sổ
nguồn", còn đây kiểm "nguồn đó có nói đúng ý không".

Insight **không khớp nhãn nào** được liệt kê riêng. Đọc kỹ danh sách đó: một số
là hệ thống sai, một số có thể là ý bạn bỏ sót khi gán. Nếu là bạn bỏ sót, thêm
nhãn rồi chạy lại. Ghi lại việc này trong luận văn, vì nó là một phát hiện thật.
