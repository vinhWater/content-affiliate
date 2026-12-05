# Hướng dẫn vận hành Module 1

Mọi lệnh chạy trong **PowerShell**, tại thư mục `d:\content-affiliate`.
Mở PowerShell đúng chỗ: trong Explorer vào thư mục đó → gõ `powershell` vào thanh
địa chỉ → Enter.

---

## 0. Hai chế độ chạy — đọc trước

| | **mock** | **live** |
|---|---|---|
| Gọi Gemini, Tavily | Không | Có |
| Chi phí | $0 | ≈ $0,011–0,018 mỗi yêu cầu |
| Thời gian một yêu cầu | 1–5 giây | 30–80 giây |
| Nội dung brief | Giả lập, có nhãn `[MOCK]` | Nghiên cứu thật |
| Dùng để | Xem giao diện, tập demo, kiểm luồng | Lấy kết quả thật, demo cho hội đồng |

Chế độ mặc định đọc từ `module_1\.env` (dòng `LLM_MODE=live`). `run_server.bat mock`
ép mock bất kể `.env` ghi gì.

---

## 1. Chuẩn bị (làm một lần)

```powershell
.venv\Scripts\python.exe module_1\scripts\check_config.py
```

Kết quả đúng: dòng cuối `0 lỗi`. Các dòng `[LUU Y]` về OpenClaw và webhook là bình
thường — hai thứ đó không bắt buộc.

| Báo lỗi | Sửa |
|---|---|
| Không tìm thấy `.venv` | `py -m venv .venv` rồi `.venv\Scripts\python.exe -m pip install -r module_1\requirements.txt` |
| `LLM_API_KEY` trống | Mở `module_1\.env`, dán key Gemini vào dòng `LLM_API_KEY=` |
| Gọi LLM thất bại 401/403 | Key sai hoặc đã bị xoá trên AI Studio — tạo key mới |
| Tavily thất bại | Key Tavily sai, hoặc hết 1.000 lượt miễn phí của tháng |

---

## 2. Khởi động server

```powershell
.\run_server.bat mock      # tập dượt, $0
.\run_server.bat           # chạy thật, tốn tiền theo .env
```

Cửa sổ hiện:
```
INFO:     Uvicorn running on http://127.0.0.1:8000
```
và trình duyệt tự mở **http://localhost:8000/dashboard**.

**Giữ cửa sổ này mở** suốt lúc dùng. Tắt server: bấm vào cửa sổ đó → `Ctrl + C`.

| Địa chỉ | Là gì |
|---|---|
| http://localhost:8000/dashboard | Màn hình duyệt brief |
| http://localhost:8000/docs | Trang thử API (gửi yêu cầu nghiên cứu ở đây) |
| http://localhost:8000/health | Trạng thái dịch vụ dạng JSON |

> `/docs` tải giao diện Swagger từ internet. Máy không có mạng thì trang này trắng —
> dùng cách gửi yêu cầu ở mục 3.3.

---

## 3. Gửi một yêu cầu nghiên cứu

Dashboard **chỉ để xem và duyệt**, không có nút tạo yêu cầu. Tạo yêu cầu bằng một
trong ba cách dưới.

### 3.1. Qua trang `/docs` (dễ nhất)

1. Mở http://localhost:8000/docs
2. Bấm dòng xanh lá **POST /v1/research** → nút **Try it out** (góc phải)
3. Ngay trên ô **Request body** có ô chọn **Examples** — chọn một trong 5 ví dụ có sẵn
   (A–E), hoặc dán một mẫu ở mục 3.2. **Đừng giữ ví dụ mặc định của Swagger**
   (`"inputs": []`, `"request_id": "string"`) — nó rỗng nên luôn nhận 422.
4. **Đổi `request_id`** nếu đã gửi ví dụ đó rồi (ví dụ `demo_c_1` → `demo_c_2`)
5. Bấm **Execute** (nút xanh dương to)
6. Kéo xuống phần **Server response**:
   - `Code 200` kèm `"status": "PROCESSING"` → đã nhận, đang chạy
   - `409` → `request_id` đã dùng rồi, đổi tên khác
   - `422` → JSON sai (thiếu dấu phẩy, ngoặc...) hoặc đầu vào không dùng được; đọc `detail`

### 3.2. Năm mẫu đầu vào — ứng với 5 chế độ của đề tài

Mỗi lần gửi **đổi `request_id`** (ví dụ thêm số 2, 3...).

**A. Từ URL trang sản phẩm**
```json
{
  "request_id": "demo_a",
  "inputs": [
    {"type": "url", "url": "https://www.thegioididong.com/dtdd/iphone-16", "role": "product_page"}
  ]
}
```
Trang đã kiểm đọc được: `thegioididong.com`. Tiki, Shopee, Lazada, dienmayxanh
**chặn bot** — gửi URL của chúng thì brief sẽ ghi vào gaps là không đọc được, không
phải lỗi hệ thống.

**B. Từ văn bản / trải nghiệm người dùng**
```json
{
  "request_id": "demo_b",
  "inputs": [
    {"type": "text", "role": "user_experience",
     "content": "Mình làm văn phòng, ngồi 8 tiếng mỗi ngày. Mua ghế 3 triệu được 3 tháng thì đệm xẹp hẳn, ngồi lâu mỏi lưng dưới. Tựa đầu chỉnh được nhưng tay vịn lỏng. Đang muốn đổi sang loại có đỡ thắt lưng chỉnh được, ngân sách dưới 5 triệu."}
  ]
}
```
`role` nhận: `user_experience` (trải nghiệm của chính mình), `review` (nhận xét của
người mua khác), `user_text` (ghi chú chung). Văn bản dài hơn 400 ký tự thì hệ thống
dùng LLM rút chủ đề và câu hỏi.

**C. Từ khoá**
```json
{
  "request_id": "demo_c",
  "inputs": [
    {"type": "keyword", "value": "robot hút bụi dưới 10 triệu"}
  ]
}
```

**D. Từ file CSV / JSON**
```json
{
  "request_id": "demo_d",
  "inputs": [
    {"type": "file", "value": "shared/mock_data/input_file_sample.csv"}
  ]
}
```
Hai cách đưa file:
- **Đường dẫn** — chỉ nhận file nằm trong `shared\mock_data\` hoặc `module_1\data\uploads\`.
  Muốn dùng file của mình thì chép vào `module_1\data\uploads\` (tự tạo thư mục) rồi
  ghi `"value": "module_1/data/uploads/ten_file.csv"`. Đường dẫn ngoài hai thư mục đó
  bị từ chối (422) để không ai đọc trộm được `.env`.
- **Nội dung** — dán toàn bộ nội dung file vào `"content"` thay cho `"value"`.

Cột trong CSV được tự nhận dạng, tiếng Việt hay tiếng Anh đều được: tên sản phẩm,
giá, URL, nhận xét, số sao... Xem mẫu: `shared\mock_data\input_file_sample.csv`.

**E. Kết hợp** — gộp nhiều loại trong cùng một `inputs`:
```json
{
  "request_id": "demo_e",
  "inputs": [
    {"type": "url", "url": "https://www.thegioididong.com/dtdd/iphone-16", "role": "product_page"},
    {"type": "text", "role": "user_experience",
     "content": "Điện thoại cũ dùng 2 năm pin tụt rất nhanh, sáng đầy mà chiều phải sạc."},
    {"type": "keyword", "value": "điện thoại pin trâu dưới 25 triệu"}
  ],
  "budget": {"max_sources": 10, "max_llm_cost_usd": 0.05}
}
```

**Các trường tuỳ chọn**

| Trường | Mặc định | Nghĩa |
|---|---|---|
| `budget.max_sources` | 15 | Số nguồn tối đa hệ thống được đọc |
| `budget.max_llm_cost_usd` | 0.5 | Trần chi phí LLM của yêu cầu này — chạm trần thì dừng, vẫn ra brief |
| `allow_web_research` | `true` | `false` = không tìm thêm nguồn trên web, chỉ dùng đúng những gì bạn đưa |
| `goal` | `affiliate buying guide` | Mục đích bài viết |
| `lang` | `vi` | Ngôn ngữ brief |

Khi demo live nên đặt `"budget": {"max_sources": 8, "max_llm_cost_usd": 0.05}` để
mỗi yêu cầu không quá 5 cent.

### 3.3. Không cần trình duyệt — bằng dòng lệnh

Lưu một mẫu ở 3.2 vào file, ví dụ `yeu_cau.json`, rồi:
```powershell
curl.exe -X POST http://localhost:8000/v1/research -H "Content-Type: application/json" --data-binary "@yeu_cau.json"
```
Dùng `curl.exe`, không dùng `curl` (trong PowerShell 5, `curl` là tên khác của
`Invoke-WebRequest` và gửi sai bảng mã tiếng Việt).

---

## 4. Theo dõi trên dashboard

Quay lại tab http://localhost:8000/dashboard → bấm **Tải lại** (góc dưới cột trái).

### Cột trái — danh sách yêu cầu

- Lọc bằng các nút **Tất cả / Đang chạy / Xong / Lỗi**
- Mỗi thẻ: chủ đề · `request_id` · trạng thái (`PROCESSING` xanh dương, `COMPLETED`
  xanh lá, `FAILED` đỏ) · trạng thái duyệt · chi phí
- Có yêu cầu đang chạy thì dashboard **tự cập nhật mỗi 2 giây** (góc dưới ghi
  "tự cập nhật 2s"). Không có thì nó dừng, không gửi gì.

### Cột phải — bấm một thẻ để mở

| Khung | Đọc thế nào |
|---|---|
| 4 ô số trên cùng | Chi phí · G2 (phải là 100% mới duyệt được) · số nguồn đã dùng · thời gian |
| **Todo list của agent** | 7 bước. Chấm xanh = xong, chấm cam = bỏ qua (kèm lý do, ví dụ "không có URL"), vòng xoay = đang chạy |
| **Duyệt brief** | Xem mục 5 |
| **Nội dung brief** | Khung xanh/đỏ đầu tiên: brief có đạt kiểm chứng không |
| — Outline, Insight, Sản phẩm | Viền **xanh** = có nguồn (dòng `nguồn: review:3` cho biết lấy từ đâu) · viền **đỏ** + "THIẾU NGUỒN" · viền **vàng** = mục kết được miễn nguồn có chủ ý |
| — Gaps | Viền **vàng** = điều hệ thống KHÔNG xác minh được — người viết đừng viết như thể đã xác minh. Viền **xanh dương** = câu hỏi bài viết cần trả lời |
| — Chi phí & ngân sách | Số lượt gọi LLM, token, lý do dừng |
| **Nhật ký chạy** | Từng bước agent đã làm |
| **Webhook đã gửi** | Sự kiện đã báo sang Module 2 / n8n (nếu bật) |

Nút **Xem JSON gốc** hiện đúng dữ liệu Module 2 nhận được.

Gửi link một yêu cầu cho người khác: `http://localhost:8000/dashboard#demo_c`.

---

## 5. Duyệt brief

Brief mới sinh ở trạng thái **chờ duyệt**. Module 2 chỉ lấy brief **đã duyệt**.

1. Đọc brief, nhất là phần **Gaps** và các khối viền đỏ
2. Ghi tên vào ô **Tên người duyệt**
3. Chọn một trong hai:
   - **Duyệt** → brief sang trạng thái *đã duyệt*
   - **Từ chối** → **bắt buộc** ghi lý do vào ô *Nhận xét*, không ghi thì dashboard chặn

| Quy tắc | Vì sao |
|---|---|
| Từ chối phải có lý do | Không có lý do thì không ai sửa được gì |
| Brief không đạt kiểm chứng (G2 < 100%) → nút Duyệt bị khoá | Duyệt brief còn claim thiếu nguồn là phá cam kết G2 với Module 2 |
| Đổi ý được: từ chối rồi duyệt lại | Lịch sử ai đổi gì, lúc nào, vì sao hiện ngay dưới hai nút |

Module 2 lấy brief đã duyệt ở:
http://localhost:8000/v1/briefs?review_status=approved

---

## 6. Lấy brief ra file

- Trên dashboard: **Xem JSON gốc** → chọn hết → chép
- Hoặc mở trình duyệt: `http://localhost:8000/v1/research/demo_c/brief`
- Hoặc dòng lệnh:
  ```powershell
  curl.exe http://localhost:8000/v1/research/demo_c/brief -o brief_demo_c.json
  ```

---

## 7. Chạy một lần từ dòng lệnh, không cần server

```powershell
.\run_research.bat                                   # dùng bộ đầu vào ví dụ (iPhone 16)
.\run_research.bat --input yeu_cau.json --out brief.json
.\run_research.bat --input yeu_cau.json --quiet      # chỉ in kết quả, bỏ log
```
Chế độ theo `.env`. Muốn mock thì trước đó gõ: `$env:LLM_MODE="mock"`.
Kết quả **không** vào dashboard — chỉ in ra màn hình và ghi file `--out`.

---

## 8. Đánh giá và số liệu cho luận văn

| Lệnh | Làm gì | Tốn |
|---|---|---|
| `.venv\Scripts\python.exe run_all_selftests.py` | 25 bộ tự kiểm tra, dòng cuối phải là `25/25 bo dat` | $0, 30–60 giây |
| `.venv\Scripts\python.exe module_1\eval\run_eval.py --rescore` | Dựng lại `module_1\eval\REPORT.md` từ kết quả live đã lưu | $0 |
| `.venv\Scripts\python.exe module_1\eval\run_eval.py --live` | Đo lại độ chính xác trên 5 tập UIT-ViSFD | ≈ $0,03 |
| `.venv\Scripts\python.exe module_1\scripts\screenshot_dashboard.py` | Chụp lại 4 ảnh dashboard vào `module_1\docs\screenshots\` | $0 |
| `.venv\Scripts\python.exe module_1\scripts\generate_sample_briefs.py --live --max-total-cost 0.5` | Sinh lại 22 brief mẫu bằng LLM thật | ≈ $0,29, 15 phút |

`run_eval.py` không kèm `--live` chạy mock và **không ghi đè** kết quả live (ghi sang
`REPORT.mock.md`).

---

## 9. Dữ liệu nằm ở đâu

| Thứ | Chỗ | Xoá làm lại |
|---|---|---|
| Yêu cầu, brief, lịch sử duyệt, chi phí | `module_1\data\research.sqlite3` | Tắt server rồi xoá file đó |
| Cache trang đã đọc (7 ngày) | cùng file trên | như trên |
| Brief mẫu giao Module 2 | `shared\mock_data\briefs\` | sinh lại bằng lệnh ở mục 8 |
| Kết quả đánh giá | `module_1\eval\REPORT.md`, `results.json` | — |

Yêu cầu tạo lúc mock và lúc live **nằm chung** một cơ sở dữ liệu. Phân biệt bằng nhãn
`[MOCK]` trong chủ đề và dòng *Chế độ LLM* trong khung chi phí.

---

## 10. Lỗi thường gặp

| Hiện tượng | Nguyên nhân | Cách sửa |
|---|---|---|
| `run_server.bat` báo `address already in use` / `10048` | Cổng 8000 đang bị server cũ chiếm | Đóng cửa sổ server cũ, hoặc mở Task Manager tắt `python.exe` |
| Dashboard trống | Chưa gửi yêu cầu nào, hoặc đã xoá cơ sở dữ liệu | Gửi yêu cầu (mục 3) rồi bấm Tải lại |
| Dashboard báo "Không kết nối được API" | Cửa sổ server đã tắt | Chạy lại `run_server.bat` |
| Mọi ô báo `401` | Trong `.env` có đặt `API_KEY` | Mở `http://localhost:8000/dashboard?key=<giá trị API_KEY>` |
| `409` khi gửi | `request_id` đã tồn tại | Đổi `request_id` |
| `422` khi gửi | JSON sai cú pháp, hoặc đường dẫn file ngoài thư mục cho phép | Đọc `detail` trong phản hồi |
| Yêu cầu `FAILED`, lỗi `429 RESOURCE_EXHAUSTED` | Hết hạn mức gọi Gemini trong phút | Chờ 1 phút, gửi lại với `request_id` mới |
| Brief live không có sản phẩm, gaps ghi "không đọc được nguồn" | Trang chặn bot (Tiki, Shopee...) | Dùng URL thegioididong, hoặc đưa dữ liệu qua file CSV (chế độ D) |
| Chạy live mà brief vẫn có `[MOCK]` | Shell còn sót `LLM_MODE=mock` từ lần trước | Mở cửa sổ PowerShell mới. `check_config.py` cũng cảnh báo trường hợp này |
| Chữ tiếng Việt trong PowerShell bị vỡ | PowerShell 5 dùng bảng mã cũ | Chỉ là hiển thị. Muốn đúng: chạy `chcp 65001` trước |
| `/docs` trắng trang | Máy không có internet (Swagger tải từ CDN) | Dùng `curl.exe` ở mục 3.3 |

---

## 11. Kịch bản demo trước hội đồng (khoảng 5 phút)

**Trước giờ demo:**
- Chạy `run_server.bat` (live), gửi sẵn 2 yêu cầu: `demo_c` (từ khoá) và `demo_e` (kết hợp)
- Duyệt `demo_c`, để `demo_e` ở trạng thái chờ duyệt
- Chạy `check_config.py` một lần để chắc key còn dùng được

**Trong buổi demo:**
1. **Dashboard** — cột trái có các yêu cầu với trạng thái và chi phí từng cái
2. **Mở `demo_e`** — todo list 7 bước, chỉ ra bước bị bỏ qua và lý do
3. **Truy vết nguồn** — một insight có `nguồn: review:3`; khung gaps là thứ hệ thống
   *thừa nhận* không xác minh được (mục tiêu G2)
4. **Duyệt sống** — bấm Từ chối không ghi lý do → bị chặn; ghi lý do → từ chối; rồi
   Duyệt → lịch sử 2 bước
5. **Gửi yêu cầu mới trong lúc demo** qua `/docs` (chế độ C, ngân sách $0,05) → quay
   lại dashboard xem todo list chạy theo thời gian thực (30–80 giây)
6. **Số liệu** — mở `module_1\eval\REPORT.md`: precision 0,722, recall 0,426 trên nhãn
   người gán UIT-ViSFD; hệ thống tìm ra 65% lời chê nhưng chỉ 26% lời khen

**Phương án dự phòng** khi mạng hoặc Gemini lỗi giữa buổi: tắt server, chạy
`run_server.bat mock` — toàn bộ luồng vẫn chạy, chỉ nội dung là giả lập.

---

## 12. Giải thích các dòng trên trang `/docs`

Mỗi dòng trên trang `/docs` là một **endpoint**: một địa chỉ mà chương trình khác
(Module 2, n8n, dashboard) gọi để làm một việc. Dashboard thực chất cũng chỉ gọi
các endpoint này rồi vẽ kết quả ra màn hình.

### 12.1. Màu và chữ ở đầu dòng

| Nhãn | Màu | Nghĩa |
|---|---|---|
| `GET` | xanh dương | **Đọc** dữ liệu, không thay đổi gì. Bấm thử bao nhiêu lần cũng an toàn |
| `POST` | xanh lá | **Tạo** hoặc **thực hiện** một việc: gửi yêu cầu, duyệt, từ chối |
| `DELETE` | đỏ | **Xoá** dữ liệu. Không hoàn tác được |

Phần `{research_id}` trong đường dẫn là chỗ điền **`request_id`** của yêu cầu bạn
muốn xem (ví dụ `iphone16_1`). Sau khi bấm **Try it out**, trang hiện ô
`research_id` để bạn gõ vào.

### 12.2. Cách thử một endpoint

1. Bấm vào dòng muốn thử → dòng mở rộng ra
2. Bấm **Try it out** (góc phải)
3. Điền các ô hiện ra (`research_id`, bộ lọc, hoặc Request body)
4. Bấm **Execute**
5. Đọc **Code** và **Response body** trong phần *Server response*

| Code | Nghĩa |
|---|---|
| 200 | Thành công |
| 400 | Yêu cầu chưa hợp lệ ở thời điểm này (ví dụ: xin brief khi agent còn đang chạy) |
| 401 | Thiếu hoặc sai khoá `X-API-Key` (chỉ khi `.env` có đặt `API_KEY`) |
| 404 | Không có `request_id` đó |
| 409 | Xung đột: id đã tồn tại, task đang chạy, task đã thất bại, hoặc brief không đạt kiểm chứng |
| 422 | Dữ liệu gửi lên sai hoặc thiếu — đọc `detail` để biết sai chỗ nào |

### 12.3. Nhóm "Nghiên cứu"

| Endpoint | Làm gì | Điền gì | Khi nào dùng |
|---|---|---|---|
| `POST /v1/research` | **Gửi một yêu cầu nghiên cứu.** Trả về ngay `request_id` và trạng thái `PROCESSING`; agent chạy ở nền | Request body: chọn ví dụ trong ô *Examples* (mục 3) | Mỗi khi muốn nghiên cứu một sản phẩm mới |
| `GET /v1/research` | **Danh sách mọi yêu cầu**, kèm chủ đề, chi phí, tỉ lệ G2, trạng thái duyệt. Đây là thứ cột trái của dashboard hiển thị | Tuỳ chọn: `status` = `PROCESSING` / `COMPLETED` / `FAILED` để lọc; `limit` = số dòng tối đa | Xem tổng quan; đếm bao nhiêu yêu cầu đang chạy hoặc đã lỗi |
| `GET /v1/research/{research_id}` | **Trạng thái và tiến độ** của một yêu cầu: `status`, `progress` (%), bước đang chạy (`current_node`), todo list, nhật ký, lỗi nếu có | `research_id` | Theo dõi yêu cầu đang chạy. Dashboard gọi cái này mỗi 2 giây |
| `DELETE /v1/research/{research_id}` | **Xoá** một yêu cầu cùng brief của nó, để dùng lại tên `request_id` | `research_id` | Muốn gửi lại đúng tên cũ. Không xoá được yêu cầu **đang chạy** (trả 409) |
| `GET /v1/research/{research_id}/brief` | **Lấy brief hoàn chỉnh** (`brief.v2`) — đúng dữ liệu Module 2 nhận | `research_id` | Lấy kết quả ra dùng. Trả 400 nếu còn đang chạy, 409 nếu yêu cầu đã thất bại |
| `GET /v1/webhooks/deliveries` | **Nhật ký gửi webhook**: sự kiện nào đã báo sang Module 2 / n8n, cái nào thất bại, thử lại mấy lần | Tuỳ chọn: `request_id`, `event`, `only_failed=true` để chỉ xem lượt thất bại | Kiểm tra Module 2 có nhận được thông báo không. Webhook đang tắt thì danh sách rỗng hoặc toàn lượt "bỏ qua" |
| `POST /v1/webhooks/test` | **Gửi một sự kiện thử** tới địa chỉ `WEBHOOK_URL` trong `.env`, không cần chạy nghiên cứu (không tốn tiền LLM) | Tuỳ chọn: `event` | Kiểm tra cấu hình webhook sau khi nhóm Module 2 đưa địa chỉ nhận. Webhook tắt thì trả `skipped_reason` — bình thường |

### 12.4. Nhóm "Duyệt brief (human-in-the-loop)"

"Human-in-the-loop" nghĩa là **có người kiểm** trước khi dữ liệu đi tiếp. Brief mới
sinh luôn ở trạng thái `pending_review` (chờ duyệt); Module 2 chỉ lấy brief
`approved` (đã duyệt). Các nút **Duyệt** / **Từ chối** trên dashboard gọi đúng các
endpoint dưới đây.

| Endpoint | Làm gì | Điền gì | Lưu ý |
|---|---|---|---|
| `POST …/brief/approve` | **Duyệt** brief → `approved` | `research_id`; body `{"comment": "...", "reviewer": "tên bạn"}` (comment có thể để trống) | Trả **409** nếu brief không đạt kiểm chứng (còn claim thiếu nguồn) — không duyệt được |
| `POST …/brief/reject` | **Từ chối** brief → `rejected` | `research_id`; body `{"comment": "lý do", "reviewer": "tên bạn"}` | `comment` **bắt buộc**, để trống thì trả **422** |
| `GET …/brief/review` | **Trạng thái duyệt hiện tại**: ai duyệt, lúc nào, nhận xét gì | `research_id` | Trả 409 nếu yêu cầu chưa có brief |
| `GET …/brief/history` | **Lịch sử duyệt**: mọi lần đổi trạng thái, ai đổi, lúc nào, vì sao | `research_id` | Đổi ý nhiều lần thì có nhiều dòng |
| `GET /v1/briefs` | **Danh sách brief** dạng tóm tắt | Tuỳ chọn: `review_status` = `pending_review` / `approved` / `rejected` | **Đây là chỗ Module 2 lấy brief**: gọi với `review_status=approved` |
| `GET /v1/briefs/stats` | **Đếm brief** theo trạng thái duyệt, và số brief đã sẵn sàng cho Module 2 | không | Xem nhanh còn bao nhiêu brief chờ duyệt |

Ví dụ body để thử duyệt trên trang `/docs`:
```json
{"comment": "Đã kiểm nguồn, dùng được", "reviewer": "Bảo"}
```

### 12.5. Dòng ngoài hai nhóm

| Endpoint | Làm gì |
|---|---|
| `GET /health` | Trạng thái dịch vụ: phiên bản API, có bật khoá API không, đếm task, cấu hình webhook, phiên bản cơ sở dữ liệu. Không cần khoá API — để công cụ giám sát gọi được |

### 12.6. Vì sao đường dẫn bắt đầu bằng `/v1`

`v1` là **phiên bản 1** của API. Nếu sau này đổi cách dữ liệu trả về, phiên bản mới
sẽ nằm ở `/v2` và chương trình đang dùng `/v1` (Module 2, n8n) không bị hỏng. Các
đường dẫn cũ không có `/v1` (ví dụ `/research`) vẫn chạy để không phá các tích hợp
làm trước, nhưng không hiện trên trang `/docs`.
