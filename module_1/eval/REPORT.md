# Báo cáo đánh giá Module 1 — Research Insight Service (B4.2)

Sinh tự động bởi `module_1/eval/run_eval.py` (eval.v1) lúc 27/11/2026 16:47. **Đừng sửa tay** — chạy lại lệnh để cập nhật.

## 0. Dữ liệu dùng để đánh giá — đọc trước khi đọc số

- Bộ brief: **22** brief ở `shared/mock_data/briefs/`, trong đó **4 live** (LLM thật) và **18 mock** (giả lập).
- Nhãn pain point của người: **5** chủ đề đã gán, 5 file còn trống (dien-thoai-pin-trau.json, ghe-cong-thai-hoc.json, noi-com-dien-tu.json, robot-hut-bui.json, tai-nghe-chong-on.json).

> Brief **mock** sinh nội dung tiền định có nhãn `[MOCK]`. Chúng đo được đường ống có chạy đúng không, nhưng **không** đo được chất lượng insight. Mọi kết luận về chất lượng chỉ dựa trên cột **live**. Với 4 brief live, các con số dưới đây là **quan sát trên mẫu nhỏ**, chưa đủ để khẳng định khác biệt giữa các chế độ.

## 1. Độ chính xác insight so với nhãn người gán

Ngưỡng ghép: chung nguồn và phủ ≥ 34% âm tiết của nhãn, hoặc phủ ≥ 60% khi không chung nguồn. Xem bảng ghép ở cuối để kiểm lại bằng mắt.

**Nguồn nhãn:** UIT-ViSFD (Luc Phan và cs., KSEM 2021) — nhận xét điện thoại thật trên sàn TMĐT Việt Nam, nhãn khía cạnh gán tay; tập Test, chọn ngẫu nhiên seed=2026

| Tập | Nhận xét | Nhãn | Insight | Ghép | Precision | Recall | F1 | Đúng loại | Đúng chiều | Đúng nguồn | Chi phí |
|---|---|---|---|---|---|---|---|---|---|---|---|
| visfd_tap_1 | 12 | 13 | 7 | 6 | 0.857 | 0.462 | 0.600 | 0.833 | 1.000 | 0.861 | $0.006174 |
| visfd_tap_2 | 12 | 9 | 6 | 3 | 0.500 | 0.333 | 0.400 | 1.000 | 1.000 | 0.889 | $0.005946 |
| visfd_tap_3 | 12 | 13 | 8 | 5 | 0.625 | 0.385 | 0.476 | 1.000 | 1.000 | 0.900 | $0.006679 |
| visfd_tap_4 | 12 | 13 | 8 | 6 | 0.750 | 0.462 | 0.572 | 1.000 | 1.000 | 0.861 | $0.006409 |
| visfd_tap_5 | 12 | 13 | 7 | 6 | 0.857 | 0.462 | 0.600 | 1.000 | 1.000 | 0.861 | $0.006755 |
| **Gộp (micro)** | | **61** | **36** | **26** | **0.722** | **0.426** | **0.536** | | | | |

**Recall theo loại nhãn:** lời khen (desire) 9/35 = 0.257 · lời chê (pain) 17/26 = 0.654

> Nhãn UIT-ViSFD ở **mức khía cạnh** (pin, camera, hiệu năng… × khen/chê), thô hơn pain point: nhãn “pin bị chê” không phân biệt “tụt nhanh” với “sạc chậm”. Bỏ khía cạnh GENERAL/OTHERS và nhãn trung tính. Chỉ có một nhóm sản phẩm (điện thoại).

- **Precision**: trong các insight hệ thống đưa ra, bao nhiêu khớp một nhãn. Insight không khớp có thể là sai, hoặc là ý người gán bỏ sót — xem danh sách bên dưới.
- **Recall**: trong các ý người gán, hệ thống tìm ra bao nhiêu.
- **Đúng nguồn**: trong các cặp đã ghép, tỉ lệ nhận xét được trích dẫn thật sự chứa ý đó. G2 chỉ đo *có nguồn*; chỉ số này đo *nguồn có đúng không*.

<details><summary>visfd_tap_1 — bảng ghép, ý bị sót, insight không khớp</summary>

| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |
|---|---|---|---|
| A1: pin kém / bị chê | Thời lượng pin thực tế rất yếu, không đủ dùng trong một ngày hoặc tụt nhanh chóng khiến người dùng phải sạc li | 1.00 | pain/pain |
| A2: pin tốt / được khen | Mong muốn sở hữu chiếc điện thoại có hiệu năng chiến game tốt, tác vụ mượt mà và thời lượng pin trâu trong tầm | 1.00 | desire/desire |
| A4: tính năng kém / bị chê | Kết nối bluetooth bị lỗi chập chờn khiến âm thanh nghe nhạc bị gián đoạn liên tục cùng với cảm ứng không chuẩn | 1.00 | pain/pain |
| A5: tính năng tốt / được khen | Tìm kiếm sản phẩm có màn hình hiển thị đẹp, sắc nét kèm theo tính năng sạc nhanh và cảm biến vân tay nhạy. | 1.00 | desire/desire |
| A6: hiệu năng kém / bị chê | Máy bị hiện tượng nóng lên khi mới mua sử dụng khiến người dùng lo lắng về độ bền lâu dài. | 1.00 | pain/pain |
| A8: giá kém / bị chê | Người mua cảm thấy tiếc nuối và hụt hẫng khi giá sản phẩm giảm ngay sau khi vừa mới mua vài ngày. | 1.00 | pain/objection |

**Hệ thống bỏ sót:** A3 (desire): camera tốt / được khen; A7 (desire): hiệu năng tốt / được khen; A9 (desire): giá tốt / được khen; A10 (pain): màn hình kém / bị chê; A11 (desire): màn hình tốt / được khen; A12 (pain): dịch vụ và phụ kiện kém / bị chê; A13 (desire): dịch vụ và phụ kiện tốt / được khen

**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): [pain] Máy bị lỗi phần mềm nghiêm trọng như đơ, tự tắt nguồn, tự khởi động lại liên tục và màn hì

</details>

<details><summary>visfd_tap_2 — bảng ghép, ý bị sót, insight không khớp</summary>

| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |
|---|---|---|---|
| A1: pin kém / bị chê | Điện thoại bị lỗi sạc nóng, thời lượng pin tụt nhanh hoặc dung lượng pin chỉ ở mức chấp nhận được. | 1.00 | pain/pain |
| A4: tính năng kém / bị chê | Thiết bị gặp tình trạng kết nối mạng kém với sóng di động yếu và wifi không ổn định, hay bị ngắt kết nối. | 1.00 | pain/pain |
| A6: hiệu năng kém / bị chê | Hiệu năng khi chơi game bị giật lag, cảm ứng không nhạy và máy hay bị đơ chậm. | 1.00 | pain/pain |

**Hệ thống bỏ sót:** A2 (desire): pin tốt / được khen; A3 (desire): thiết kế tốt / được khen; A5 (desire): tính năng tốt / được khen; A7 (desire): hiệu năng tốt / được khen; A8 (desire): màn hình tốt / được khen; A9 (desire): dịch vụ và phụ kiện tốt / được khen

**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): [pain] Các tính năng bảo mật sinh học như nhận diện khuôn mặt và vân tay hoạt động còn chậm.; [desire] Mong muốn nhà sản xuất sớm phát hành bản cập nhật phần mềm để khắc phục lỗi wifi và tối ưu; [objection] Người dùng đắn đo về chất lượng sóng và khả năng kết nối tại khu vực sinh sống trước khi q

</details>

<details><summary>visfd_tap_3 — bảng ghép, ý bị sót, insight không khớp</summary>

| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |
|---|---|---|---|
| A1: pin kém / bị chê | Thời lượng pin thực tế rất kém, hao pin nhanh dù thông số dung lượng cao. | 1.00 | pain/pain |
| A3: camera kém / bị chê | Chất lượng hiển thị kém, màn hình tối, xem phim hoặc chụp ảnh bị mờ và xấu. | 1.00 | pain/pain |
| A6: tính năng kém / bị chê | Lỗi kết nối mạng di động, sóng yếu hoặc nhận sim chập chờn. | 1.00 | pain/pain |
| A7: tính năng tốt / được khen | Mong muốn trải nghiệm âm thanh sống động và loa có âm lượng lớn. | 1.00 | desire/desire |
| A9: hiệu năng tốt / được khen | Mong muốn thiết bị hoạt động mượt mà, chơi game tốt và cấu hình mạnh. | 1.00 | desire/desire |

**Hệ thống bỏ sót:** A2 (desire): pin tốt / được khen; A4 (desire): camera tốt / được khen; A5 (desire): thiết kế tốt / được khen; A8 (pain): hiệu năng kém / bị chê; A10 (desire): giá tốt / được khen; A11 (pain): màn hình kém / bị chê; A12 (pain): dịch vụ và phụ kiện kém / bị chê; A13 (desire): dịch vụ và phụ kiện tốt / được khen

**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): [pain] Cảm ứng bị đơ hoặc ứng dụng tự động văng khi đang sử dụng.; [pain] Kết nối wifi rất chậm, thường xuyên bị rớt mạng.; [objection] Lo lắng về chất lượng thực tế không đúng như thông số quảng cáo và e ngại chính sách bảo h

</details>

<details><summary>visfd_tap_4 — bảng ghép, ý bị sót, insight không khớp</summary>

| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |
|---|---|---|---|
| A1: pin kém / bị chê | Thời lượng pin sử dụng nhanh hết và tụt pin nhanh khi lướt mạng xã hội | 1.00 | pain/pain |
| A3: camera kém / bị chê | Camera chụp ảnh không rõ nét, bị nhòe và kém chất lượng khi chụp xa | 1.00 | pain/pain |
| A5: thiết kế tốt / được khen | Mong muốn thiết kế máy đẹp mắt, sang trọng cùng màn hình cong ấn tượng | 1.00 | desire/desire |
| A6: tính năng kém / bị chê | Chất lượng kết nối mạng wifi và 4G kém, thường xuyên bị rớt mạng | 1.00 | pain/pain |
| A7: tính năng tốt / được khen | Mong muốn hệ thống âm thanh loa kép nghe nhạc chất lượng và sống động | 1.00 | desire/desire |
| A8: hiệu năng tốt / được khen | Mong muốn trải nghiệm hiệu năng mạnh mẽ, chơi game mượt mà và không bị giật lag | 1.00 | desire/desire |

**Hệ thống bỏ sót:** A2 (desire): pin tốt / được khen; A4 (desire): camera tốt / được khen; A9 (pain): giá kém / bị chê; A10 (desire): giá tốt / được khen; A11 (pain): dịch vụ và phụ kiện kém / bị chê; A12 (desire): dịch vụ và phụ kiện tốt / được khen; A13 (desire): bộ nhớ tốt / được khen

**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): [pain] Điện thoại gặp lỗi màn hình bị đơ, loạn cảm ứng và tự nhảy lung tung gây khó chịu khi sử d; [objection] Chất lượng chụp ảnh của camera chưa được đẹp và rực rỡ như kỳ vọng

</details>

<details><summary>visfd_tap_5 — bảng ghép, ý bị sót, insight không khớp</summary>

| Nhãn | Insight của hệ thống | Phủ | Loại (nhãn/hệ thống) |
|---|---|---|---|
| A1: pin kém / bị chê | Điện thoại nhanh tụt pin sau một thời gian ngắn sử dụng hoặc bị nóng và giật lag khi chơi game nặng như PUBG. | 1.00 | pain/pain |
| A2: pin tốt / được khen | Kỳ vọng sản phẩm có cấu hình mượt mà, pin trâu và hỗ trợ sạc nhanh để phục vụ tốt nhu cầu giải trí và chơi gam | 1.00 | desire/desire |
| A3: camera kém / bị chê | Camera trước chụp ảnh hoặc gọi video call trong điều kiện thiếu sáng rất tối. | 1.00 | pain/pain |
| A5: thiết kế kém / bị chê | Chất lượng phần cứng kém với thiết kế thân máy dày, khay sim và nắp lưng lỏng lẻo. | 1.00 | pain/pain |
| A8: hiệu năng kém / bị chê | Máy gặp tình trạng đơ cảm ứng, giật lag nặng và bị văng ứng dụng liên tục trong quá trình sử dụng. | 1.00 | pain/pain |
| A10: giá tốt / được khen | Mong muốn sở hữu chiếc điện thoại có giá thành rẻ nhưng đáp ứng tốt các tác vụ cơ bản và xem video ổn định. | 1.00 | desire/desire |

**Hệ thống bỏ sót:** A4 (desire): camera tốt / được khen; A6 (desire): thiết kế tốt / được khen; A7 (pain): tính năng kém / bị chê; A9 (desire): hiệu năng tốt / được khen; A11 (desire): màn hình tốt / được khen; A12 (pain): dịch vụ và phụ kiện kém / bị chê; A13 (desire): dịch vụ và phụ kiện tốt / được khen

**Insight không khớp nhãn nào** (sai, hoặc ý người gán bỏ sót): [objection] Lo ngại về độ bền và chất lượng thực tế của sản phẩm không tương xứng với kỳ vọng.

</details>

## 2. Tỉ lệ claim có nguồn (G2)

- Sau chốt kiểm: **100% ở cả 22 brief**; validator đạt ở mọi brief: **có**.
- Trước chốt kiểm (chất lượng của chính các sub-agent), trung bình brief live: **100.0%**.
- Tổng claim bị gỡ vì nguồn không tra được: **6** trên 145 claim.

G2 = 100% nghĩa là mọi claim còn lại đều trỏ tới một nguồn **có thật trong sổ nguồn**. Nó KHÔNG nói nguồn đó có đúng là chứa ý đó không — đó là chỉ số *đúng nguồn* ở mục 1, cần nhãn.

## 3. Chi phí và thời gian mỗi brief

Trên 4 brief live:

| | Nhỏ nhất | Trung bình | Lớn nhất |
|---|---|---|---|
| Chi phí LLM | $0.010533 | $0.014882 | $0.017586 |
| Thời gian (giây) | 27.8 | 57.9 | 81.7 |
| Lượt gọi LLM | 5 | 6.8 | 9 |

Ước tính cho 100 brief: khoảng **$1.49**.

Brief mock có `cost_usd = 0`; cột `projected_cost_usd` của chúng là ước tính theo bảng giá cho số token giả lập, không phải số đo.

## 4. Độ phủ content gap

| Chế độ | Brief (live) | Content gap TB | Phân tích SERP có nguồn |
|---|---|---|---|
| A | 1 | 0.0 | 0/0 |
| B | 0 | — | — |
| C | 2 | 2.0 | 2/2 |
| D | 0 | — | — |
| E | 1 | 1.0 | 1/1 |

Content gap chỉ sinh khi có từ khoá để phân tích đối thủ (chế độ C, E). Chế độ A chỉ có URL nên không có SERP — số 0 ở đây là đúng thiết kế, không phải lỗi.

## 5. So sánh giữa các chế độ đầu vào

| Chế độ | Brief live | Insight TB | Pain TB | Brief ≥5 insight | SP có giá TB | Outline TB | Chi phí TB | Thời gian TB |
|---|---|---|---|---|---|---|---|---|
| A | 1 | 3.00 | 0.00 | 0/1 | 1.00 | 3.00 | $0.010533 | 27.84s |
| B | 0 | — | — | — | — | — | — | — |
| C | 2 | 5.00 | 1.00 | 2/2 | 1.00 | 5.00 | $0.016650 | 73.15s |
| D | 0 | — | — | — | — | — | — | — |
| E | 1 | 4.00 | 2.00 | 0/1 | 1.00 | 4.00 | $0.015696 | 57.60s |

**Chưa có brief live cho chế độ B, D** — chưa so sánh được. Sinh bộ live đầy đủ: `python module_1\scripts\generate_sample_briefs.py --live --max-total-cost 0.5` (≈ $0,29, 15 phút).

## 6. Từng brief

| File | Chế độ | LLM | Insight (v/m/p) | SP có giá | Outline | Gap SERP | G2 trước→sau | Chi phí | Giây | Lý do dừng |
|---|---|---|---|---|---|---|---|---|---|---|
| br_01_ghe-cong-thai-hoc-5-trieu.js | C | live | 5 (1/3/1) | 0/0 | 5 | 2 | 100.0%→100.0% | $0.015714 | 64.56 | no_progress |
| br_02_tai-nghe-chong-on-3-trieu.js | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 2.01 | no_new_source_found |
| br_03_robot-hut-bui-duoi-10-trieu. | C | live | 5 (1/3/1) | 2/2 | 5 | 2 | 100.0%→100.0% | $0.017586 | 81.75 | no_progress |
| br_04_may-loc-khong-khi-phong-ngu. | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 0.07 | no_new_source_found |
| br_05_ban-nang-ha-dien.json | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 0.07 | no_new_source_found |
| br_06_noi-com-dien-tu-gia-dinh.jso | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 0.06 | no_new_source_found |
| br_07_dong-ho-thong-minh-the-thao. | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 0.07 | no_new_source_found |
| br_08_may-chay-bo-tai-nha.json | C | mock | 0 (0/0/0) | 0/0 | 1 | 2 | 50.0%→100.0% | $0.000000 | 0.06 | no_new_source_found |
| br_09_iphone-16-url.json | A | live | 3 (0/1/2) | 1/1 | 3 | 0 | 100.0%→100.0% | $0.010533 | 27.84 | no_progress |
| br_10_samsung-galaxy-s25-url.json | A | mock | 4 (2/1/1) | 0/1 | 3 | 0 | 87.5%→100.0% | $0.000000 | 0.18 | no_new_source_found |
| br_11_laptop-macbook-air-url.json | A | mock | 4 (2/1/1) | 1/1 | 3 | 0 | 87.5%→100.0% | $0.000000 | 0.52 | no_progress |
| br_12_ghe-cong-thai-hoc-tu-trai-ng | B | mock | 4 (2/1/1) | 0/0 | 3 | 2 | 85.7%→100.0% | $0.000000 | 0.06 | no_new_source_found |
| br_13_dien-thoai-pin-trau-tu-trai- | B | mock | 4 (2/1/1) | 0/0 | 3 | 2 | 85.7%→100.0% | $0.000000 | 0.07 | no_new_source_found |
| br_14_robot-hut-bui-tu-trai-nghiem | B | mock | 4 (2/1/1) | 0/0 | 3 | 2 | 85.7%→100.0% | $0.000000 | 0.09 | no_new_source_found |
| br_15_dien-thoai-tu-file-csv.json | D | mock | 4 (2/1/1) | 2/3 | 3 | 0 | 90.0%→100.0% | $0.000000 | 0.26 | no_progress |
| br_16_ghe-tu-file-json.json | D | mock | 4 (2/1/1) | 1/1 | 3 | 0 | 88.9%→100.0% | $0.000000 | 0.72 | no_progress |
| br_17_iphone-16-ket-hop.json | E | live | 4 (2/1/1) | 1/1 | 4 | 1 | 100.0%→100.0% | $0.015696 | 57.60 | budget_sources_exhausted |
| br_18_ghe-cong-thai-hoc-ket-hop.js | E | mock | 4 (2/1/1) | 0/0 | 3 | 4 | 85.7%→100.0% | $0.000000 | 0.11 | no_new_source_found |
| br_19_dien-thoai-file-va-trai-nghi | E | mock | 4 (2/1/1) | 2/3 | 3 | 2 | 90.0%→100.0% | $0.000000 | 0.14 | no_new_source_found |
| br_20_robot-hut-bui-ket-hop.json | E | mock | 4 (2/1/1) | 0/0 | 3 | 4 | 85.7%→100.0% | $0.000000 | 0.13 | no_new_source_found |
| br_21_may-tinh-bang-hoc-tap.json | E | mock | 4 (2/1/1) | 1/1 | 3 | 2 | 87.5%→100.0% | $0.000000 | 0.42 | no_new_source_found |
| br_22_ban-chai-dien-nieng-rang.jso | E | mock | 4 (2/1/1) | 0/0 | 3 | 2 | 85.7%→100.0% | $0.000000 | 0.06 | no_new_source_found |

## 7. Giới hạn của chính bộ đánh giá

- **Ghép bằng âm tiết, không bằng nghĩa.** Hai câu cùng nghĩa mà không chung âm tiết nào không được ghép, nên recall có thể bị đánh giá thấp hơn thật. Bảng ghép được in ra để người kiểm lại.
- **Một người gán nhãn.** Chưa đo độ đồng thuận giữa hai người gán, nên chưa biết bản thân nhãn chắc chắn tới đâu.
- **Chỉ số 1 cô lập Pain-point Analyst** (tìm web tắt). Nó không đo chất lượng khi hệ thống tự đi tìm nguồn — phần đó được thể hiện gián tiếp ở mục 5.
- **Mẫu live nhỏ.** Chênh lệch giữa các chế độ ở mục 5 là quan sát, chưa phải kết luận thống kê.

