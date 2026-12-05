# Bộ brief mẫu Module 1 giao cho Module 2

Cập nhật 27/11/2026 16:46 · schema **brief.v2**

- Tổng: **22** chủ đề, 22 thành công, 0 thất bại
- Chế độ LLM: **4 brief live** (dữ liệu thật), **18 brief mock** (giả lập)
- Chi phí: **$0.059529** · thời gian 4.0 phút
- Phủ chế độ đầu vào: {'C': 8, 'A': 3, 'B': 3, 'D': 2, 'E': 6}
- Phủ nhóm sản phẩm: 10 nhóm

> **CẢNH BÁO: 18 brief trong bộ này sinh ở chế độ `mock`** (cột `LLM` ghi `mock`).
> Nội dung văn bản của chúng là dữ liệu giả lập có gắn nhãn `[MOCK]`. Dùng
> được để **tích hợp** — đúng schema, đúng kiểu dữ liệu, phủ đủ 5 chế độ đầu
> vào — nhưng KHÔNG dùng được để **đánh giá chất lượng insight**.
>
> Sinh bộ thật: `python module_1\scripts\generate_sample_briefs.py --live`

## Cách Module 2 dùng bộ này

1. Mỗi file `br_NN_slug.json` là một `ContentBrief` đúng schema `brief.v2`,
   đọc được bằng `shared/schemas/brief.py`.
2. **Phải xử lý được brief không có `products`.** Brief sinh từ chế độ C (chỉ
   từ khoá) thường không có sản phẩm nào có giá, vì không có URL để cào. Writer
   Agent vỡ ở đây là lỗi hay gặp nhất.
3. `gaps[]` là những gì Module 1 **không xác minh được** — đừng viết như thể đã
   xác minh. Mục có tiền tố "Câu hỏi bài viết cần trả lời" là việc bài viết
   phải làm.
4. Mọi `pain_points[].evidence` và `products[].fact_sources` đều là id tra được
   trong `metadata.evidence_by_kind`; `metadata.validation` nói tỉ lệ G2 đo được.

## Bảng tra

Cột **Insight** là `vấn đề / mong muốn / phản đối`. Đọc cả ba, đừng chỉ đọc
số pain point: bài hướng dẫn mua hàng tiếng Việt viết theo giọng tích cực nên
insight rút ra thường là *mong muốn* chứ không phải *vấn đề*, và cả hai đều
dùng được để viết bài.

| # | File | Chủ đề | Chế độ | LLM | Nhóm | Insight (v/m/p) | SP (có giá) | Outline | Gaps | G2 sau | Chi phí | Giây |
|---|------|--------|--------|-----|------|-----------------|-------------|---------|------|--------|---------|------|
| 1 | [`br_01_ghe-cong-thai-hoc-5-trieu.json`](br_01_ghe-cong-thai-hoc-5-trieu.json) | Hướng dẫn chọn mua ghế công thái học dưới 5  | C | live | nội thất | **5** (1/3/1) | 0 (0) | 5 | 10 | 100.0% | $0.015714 | 64.559 |
| 2 | [`br_02_tai-nghe-chong-on-3-trieu.json`](br_02_tai-nghe-chong-on-3-trieu.json) | Hướng dẫn chọn mua: tai nghe chống ồn tầm gi | C | mock | âm thanh | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 2.0 |
| 3 | [`br_03_robot-hut-bui-duoi-10-trieu.json`](br_03_robot-hut-bui-duoi-10-trieu.json) | Tư vấn mua robot hút bụi dưới 10 triệu: Ưu t | C | live | gia dụng | **5** (1/3/1) | 2 (2) | 5 | 13 | 100.0% | $0.017586 | 81.746 |
| 4 | [`br_04_may-loc-khong-khi-phong-ngu.json`](br_04_may-loc-khong-khi-phong-ngu.json) | Hướng dẫn chọn mua: máy lọc không khí cho ph | C | mock | gia dụng | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 0.1 |
| 5 | [`br_05_ban-nang-ha-dien.json`](br_05_ban-nang-ha-dien.json) | Hướng dẫn chọn mua: bàn nâng hạ điện có đáng | C | mock | nội thất | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 0.1 |
| 6 | [`br_06_noi-com-dien-tu-gia-dinh.json`](br_06_noi-com-dien-tu-gia-dinh.json) | Hướng dẫn chọn mua: nồi cơm điện tử cho gia  | C | mock | bếp | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 0.1 |
| 7 | [`br_07_dong-ho-thong-minh-the-thao.json`](br_07_dong-ho-thong-minh-the-thao.json) | Hướng dẫn chọn mua: đồng hồ thông minh đo nh | C | mock | đồng hồ | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 0.1 |
| 8 | [`br_08_may-chay-bo-tai-nha.json`](br_08_may-chay-bo-tai-nha.json) | Hướng dẫn chọn mua: máy chạy bộ tại nhà dưới | C | mock | thể thao | **0** (0/0/0) | 0 (0) | 1 | 7 | 100.0% | $0.000000 | 0.1 |
| 9 | [`br_09_iphone-16-url.json`](br_09_iphone-16-url.json) | Đánh giá iPhone 16 128GB: Lựa chọn cân bằng  | A | live | điện thoại | **3** (0/1/2) | 1 (1) | 3 | 11 | 100.0% | $0.010533 | 27.84 |
| 10 | [`br_10_samsung-galaxy-s25-url.json`](br_10_samsung-galaxy-s25-url.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | A | mock | điện thoại | **4** (2/1/1) | 1 (0) | 3 | 8 | 100.0% | $0.000000 | 0.2 |
| 11 | [`br_11_laptop-macbook-air-url.json`](br_11_laptop-macbook-air-url.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | A | mock | laptop | **4** (2/1/1) | 1 (1) | 3 | 6 | 100.0% | $0.000000 | 0.5 |
| 12 | [`br_12_ghe-cong-thai-hoc-tu-trai-nghiem.json`](br_12_ghe-cong-thai-hoc-tu-trai-nghiem.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | B | mock | nội thất | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |
| 13 | [`br_13_dien-thoai-pin-trau-tu-trai-nghiem.json`](br_13_dien-thoai-pin-trau-tu-trai-nghiem.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | B | mock | điện thoại | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |
| 14 | [`br_14_robot-hut-bui-tu-trai-nghiem.json`](br_14_robot-hut-bui-tu-trai-nghiem.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | B | mock | gia dụng | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |
| 15 | [`br_15_dien-thoai-tu-file-csv.json`](br_15_dien-thoai-tu-file-csv.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | D | mock | điện thoại | **4** (2/1/1) | 3 (2) | 3 | 12 | 100.0% | $0.000000 | 0.3 |
| 16 | [`br_16_ghe-tu-file-json.json`](br_16_ghe-tu-file-json.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | D | mock | nội thất | **4** (2/1/1) | 1 (1) | 3 | 7 | 100.0% | $0.000000 | 0.7 |
| 17 | [`br_17_iphone-16-ket-hop.json`](br_17_iphone-16-ket-hop.json) | Đánh giá điện thoại pin trâu dưới 25 triệu:  | E | live | điện thoại | **4** (2/1/1) | 1 (1) | 4 | 3 | 100.0% | $0.015696 | 57.596 |
| 18 | [`br_18_ghe-cong-thai-hoc-ket-hop.json`](br_18_ghe-cong-thai-hoc-ket-hop.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | E | mock | nội thất | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |
| 19 | [`br_19_dien-thoai-file-va-trai-nghiem.json`](br_19_dien-thoai-file-va-trai-nghiem.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | E | mock | điện thoại | **4** (2/1/1) | 3 (2) | 3 | 9 | 100.0% | $0.000000 | 0.1 |
| 20 | [`br_20_robot-hut-bui-ket-hop.json`](br_20_robot-hut-bui-ket-hop.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | E | mock | gia dụng | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |
| 21 | [`br_21_may-tinh-bang-hoc-tap.json`](br_21_may-tinh-bang-hoc-tap.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | E | mock | máy tính bảng | **4** (2/1/1) | 1 (1) | 3 | 5 | 100.0% | $0.000000 | 0.4 |
| 22 | [`br_22_ban-chai-dien-nieng-rang.json`](br_22_ban-chai-dien-nieng-rang.json) | [MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đ | E | mock | chăm sóc cá nhân | **4** (2/1/1) | 0 (0) | 3 | 5 | 100.0% | $0.000000 | 0.1 |

## Phủ theo chế độ đầu vào

- **A**: 3 brief · trung bình 3.7 insight (trong đó 1.3 là vấn đề), 0.7 sản phẩm có giá, $0.003511 mỗi brief
- **B**: 3 brief · trung bình 4.0 insight (trong đó 2.0 là vấn đề), 0.0 sản phẩm có giá, $0.000000 mỗi brief
- **C**: 8 brief · trung bình 1.2 insight (trong đó 0.2 là vấn đề), 0.2 sản phẩm có giá, $0.004162 mỗi brief
- **D**: 2 brief · trung bình 4.0 insight (trong đó 2.0 là vấn đề), 1.5 sản phẩm có giá, $0.000000 mỗi brief
- **E**: 6 brief · trung bình 4.0 insight (trong đó 2.0 là vấn đề), 0.7 sản phẩm có giá, $0.002616 mỗi brief

## Sinh lại bộ này

```
python module_1\scripts\generate_sample_briefs.py --live --max-total-cost 0.8
```

Chạy lại chỉ những chủ đề còn thiếu hoặc thất bại: thêm `--only-missing`.
