# Flow n8n của Module 1 — bước B4.3

File import vào n8n: **`research_flow.json`**. Đã chạy thật với n8n **2.49.7**
(xem mục "Đã kiểm chứng").

```
nhận yêu cầu ──> POST /v1/research ──> (Module 1 chạy 70–86 giây)
                                              │
                        research.completed ◄──┘  webhook có ký HMAC
                              │
                     người duyệt trên /dashboard
                              │
                        brief.approved ──> lấy brief đầy đủ ──> Module 2
                              ▲
     quét bù mỗi 15 phút ─────┘  (khi webhook bị mất)
```

## Ba nhánh trong một workflow

| Nhánh | Kích hoạt | Làm gì |
|---|---|---|
| **A. Nhận yêu cầu** | `POST /webhook/m1-research-request` | Dựng `research_request.v1`, gửi `POST /v1/research`, trả `202` kèm `request_id` |
| **B. Nhận sự kiện** | `POST /webhook/m1-events` (Module 1 gọi) | Xác minh chữ ký → khử trùng lặp → `brief.approved` thì đẩy brief sang Module 2; ba sự kiện còn lại thì soạn thông báo |
| **C. Quét bù** | Mỗi 15 phút | Hỏi `GET /v1/briefs?review_status=approved`, chuyển brief đã duyệt mà webhook bị mất |

### Vì sao có nhánh C, và vì sao không có bước "poll trạng thái"

Kế hoạch ban đầu vẽ: nhận input → POST → **poll** → chờ duyệt → nhận webhook → đẩy
sang Module 2. Webhook ở B3.3 đã thay cho việc poll trạng thái từng yêu cầu, nên
flow không poll nữa.

Nhưng B3.3 ghi rõ một giới hạn: Module 1 **không có hàng đợi bền**. Nếu Module 1
tắt giữa lúc đang gửi lại, hoặc n8n tắt đúng lúc sự kiện tới, thì sự kiện
`brief.approved` đó mất, và Module 2 không bao giờ nhận được một brief đã duyệt.
Nhánh C quét bù đúng một thứ có hậu quả khi mất. Webhook và quét bù dùng chung
một kho `forwarded[brief_id]`, nên một brief không bao giờ được chuyển hai lần.

### Vì sao chỉ `brief.approved` mới đẩy sang Module 2

Quy tắc của B3.2: brief chưa người duyệt thì không chảy sang bước viết.
`research.completed` nghĩa là brief **đang chờ duyệt**, nên nó chỉ sinh thông báo
cho người duyệt. Node "Gửi thông báo (thay bằng Slack/Email)" là chỗ thay bằng
kênh của nhóm. Flow không chọn sẵn kênh nào, vì một node Slack chưa có credential
làm hỏng cả flow ngay khi import.

## Cài đặt (5 bước)

**1. Import.** n8n → *Workflows* → *Import from File* → chọn `research_flow.json`.
Hoặc dùng dòng lệnh:

```
n8n import:workflow --input=module_1/n8n/research_flow.json
```

**2. Tạo credential cho secret HMAC.** *Credentials* → *New* → **Crypto** → đặt tên
đúng là **`Module 1 webhook secret`** → ô **Hmac Secret** dán **cùng giá trị** với
`WEBHOOK_SECRET` trong `module_1/.env`. Mở node *Tính HMAC-SHA256* và chọn credential đó.

Sinh một secret: `python -c "import secrets; print(secrets.token_urlsafe(32))"`

**3. Sửa ba node cấu hình** *Cấu hình A*, *Cấu hình B*, *Cấu hình C*:

| Trường | Mặc định | Nghĩa |
|---|---|---|
| `module1_base_url` | `http://127.0.0.1:8000` | Địa chỉ Module 1 **nhìn từ n8n**. n8n chạy trong Docker thì đổi thành `http://host.docker.internal:8000` |
| `module2_url` | `http://127.0.0.1:8100/v1/briefs/incoming` | Nơi nhận brief đã duyệt |
| `ngan_sach_usd_mac_dinh` | `0.05` | Trần chi phí LLM mỗi yêu cầu nếu người gọi không khai |
| `ngan_sach_nguon_mac_dinh` | `8` | Trần số nguồn mỗi yêu cầu |
| `quet_bu_lui_gio` | `24` | Lần quét đầu tiên chỉ nhận brief duyệt trong N giờ gần đây |
| `quet_bu_toi_da_moi_lan` | `10` | Số brief tối đa chuyển mỗi lần quét |

Giá trị chung (`module1_base_url`, `module2_url`) phải **giống nhau** ở cả ba node.
`build_flow.py` kiểm điều này; sửa tay trong n8n thì phải tự giữ.

**4. Trỏ Module 1 sang n8n**, trong `module_1/.env`:

```
WEBHOOK_URL=http://127.0.0.1:5678/webhook/m1-events
WEBHOOK_SECRET=<cùng giá trị ở bước 2>
WEBHOOK_TIMEOUT_S=20
```

`WEBHOOK_TIMEOUT_S=20` vì nhánh B trả lời **sau khi** đã đẩy brief sang Module 2
(xem mục "Mã trả về"). Mặc định 10 giây có thể không đủ nếu Module 2 chậm.

**5. Kích hoạt** (nút *Publish* trong n8n 2.x), rồi kiểm:

```
curl -X POST "http://127.0.0.1:8000/v1/webhooks/test?event=research.completed"
```

Phản hồi có `"ok": true` và `"status_code": 200` là n8n đã xác minh được chữ ký.
`401` là secret hai bên chưa khớp.

## Gửi một yêu cầu qua n8n

Nhánh A nhận **dạng gọn**, để nối form hoặc Google Sheet vào mà không phải tự viết
mảng `inputs` lồng nhau:

```
curl -X POST http://127.0.0.1:5678/webhook/m1-research-request \
     -H "Content-Type: application/json" \
     -d '{"keyword": "ghế công thái học dưới 5 triệu"}'
```

| Trường | Kiểu | Thành |
|---|---|---|
| `keyword` | chuỗi | `{"type": "keyword"}` |
| `url` / `urls` | chuỗi / mảng | `{"type": "url", "role": "product_page"}` |
| `text` | chuỗi | `{"type": "text", "role": "user_experience"}` (đổi bằng `text_role`) |
| `request_id` | chuỗi | không có thì tự sinh `rq_n8n_<thời gian>_<ngẫu nhiên>` |
| `budget`, `goal`, `lang`, `allow_web_research` | | chuyển nguyên |

Gửi `research_request.v1` đầy đủ (có mảng `inputs`) cũng được; flow chuyển nguyên.

**Ngân sách mặc định thấp có chủ ý** ($0,05 thay vì $0,5 của schema): ai gọi được
webhook này là tiêu được tiền LLM. Muốn chặn hẳn người lạ thì bật *Authentication*
của node *Nhận yêu cầu nghiên cứu* (Header Auth).

Mã trả về của nhánh A: `202` đã nhận · `400` yêu cầu sai (kèm lý do) · `409`
`request_id` trùng (chuyển nguyên từ Module 1) · `502` không gọi được Module 1.

## Bảo mật nhánh B

Nhánh B làm đúng ba việc mà `module_1/docs/WEBHOOK.md` đòi bên nhận phải làm:

1. **Xác minh chữ ký trên raw body.** Webhook node bật *Raw Body*; chữ ký tính trên
   `<X-Module1-Timestamp>.<những byte gốc>`, không tính trên JSON đã parse rồi
   serialise lại. So sánh không rò thời gian.
2. **Từ chối gói tin quá 300 giây** — chống phát lại một gói tin hợp lệ bị chặn được.
3. **Khử trùng lặp theo `event_id`** trong static data của workflow.

Thêm một kiểm tra mà tài liệu B3.3 chưa đòi: header `X-Module1-Event` phải khớp
`event` trong thân. Chữ ký phủ **thân** nhưng không phủ **header**, nên kẻ chặn được
gói tin có thể đổi header. Flow luôn định tuyến theo thân đã ký, và từ chối nếu
hai bên lệch.

### Vì sao secret nằm trong credential Crypto, không trong Code node

n8n 2.x chặn `$env` trong Code node (`N8N_BLOCK_ENV_ACCESS_IN_NODE=true` mặc định),
và chặn `require('crypto')` nếu không đặt `NODE_FUNCTION_ALLOW_BUILTIN`. Muốn đọc
secret trong Code node thì phải mở `N8N_BLOCK_ENV_ACCESS_IN_NODE=false`, tức là lộ
**mọi** biến môi trường của n8n cho mọi biểu thức của mọi workflow. Node Crypto
đọc secret từ credential, nên secret không nằm trong file workflow, không nằm
trong biến môi trường, và không phải nới lỏng gì. Flow **không cần** đặt thêm biến
môi trường nào cho n8n.

## Mã trả về của nhánh B — quyết định Module 1 có gửi lại không

| Tình huống | Trả | Module 1 làm gì |
|---|---|---|
| Xử lý xong (đã thông báo, hoặc đã đẩy sang Module 2) | `200` | Ghi là đã giao |
| Sự kiện đã xử lý rồi | `200` | Ghi là đã giao, Module 2 không nhận lần hai |
| Không ký / ký sai / quá cũ / header lệch thân | `401` | **Không** gửi lại, ghi là THẤT BẠI |
| Chưa bật Raw Body (cấu hình n8n sai) | `500` | Gửi lại, ghi là THẤT BẠI |
| Module 2 sập / không lấy được brief | `500` | Gửi lại; hết lượt thì nhánh C bù sau |

Gói tin sai nhận **401 chứ không phải 200**. Trả 200 thì nhật ký của Module 1 báo
"đã giao" cho một gói tin bị vứt — đúng kiểu lỗi im lặng mà B3.3 đã chống.

Nhánh B trả lời **sau** khi đã đẩy sang Module 2, không trả ngay. Đánh đổi có chủ ý:
trả ngay thì nhanh hơn, nhưng Module 2 sập sẽ không ai biết, vì Module 1 đã ghi
"đã giao". Trả sau thì lỗi của Module 2 hiện ra ở
`GET /v1/webhooks/deliveries?only_failed=true` của Module 1.

## Sửa flow

**Sửa code trong `module_1/n8n/code/*.js`, rồi chạy:**

```
python module_1\n8n\build_flow.py            # ghi research_flow.json
python module_1\n8n\build_flow.py --check    # báo lệch nếu quên build lại
python module_1\n8n\build_flow.py --self-test
```

Đừng sửa code trong giao diện n8n: lần build sau sẽ ghi đè mất. Mã của Code node
nằm trong file `.js` riêng để kiểm được bằng `node --check` và diff được trong Git;
trong file workflow, cả đoạn code là một chuỗi một dòng.

`build_flow.py --self-test` (có trong `run_all_selftests.py`) kiểm cấu trúc mà
**không cần cài n8n**: mọi kết nối trỏ vào node có thật, Switch đủ cổng, mọi đường
đi từ webhook đều kết thúc ở node trả lời (thiếu một đường là Module 1 chờ hết
timeout rồi gửi lại một sự kiện đã xử lý xong), Raw Body đang bật, ba node cấu hình
không lệch nhau, không có secret trong file, và cú pháp JavaScript hợp lệ.

## Đã kiểm chứng — chạy thật

```
python module_1\n8n\check_flow_e2e.py
```

Script dựng n8n 2.49.7 thật, Module 1 thật (chế độ mock, $0) và một Module 2 giả,
tất cả trong thư mục tạm, không đụng dữ liệu n8n thật. Cần cài n8n trước
(`npm install n8n --prefix C:\Users\Acer\tools\n8n`, khoảng 1 GB). Mất khoảng 4 phút.

Kết quả lần chạy cuối:

| # | Kiểm | Kết quả |
|---|---|---|
| 1 | Import + publish bằng CLI | workflow ở trạng thái kích hoạt |
| 3 | Nhánh A, dạng gọn | `202`, Module 1 nhận đúng `research_request.v1`, chạy xong 7 todo |
| 4 | Yêu cầu sai / trùng id | URL `ftp://` → `400` kèm lý do · rỗng → `400` · trùng → `409` chuyển nguyên |
| 5 | `research.completed` | Module 1 ghi `200`, Module 2 **không** nhận gì |
| 6 | `brief.approved` | Module 2 nhận brief đầy đủ 14 KB, `brief.v2`, đúng `brief_id`, `X-Idempotency-Key` |
| 7 | Năm kiểu giả mạo | không ký / secret sai / sửa body / ký đúng nhưng 1 giờ trước / đổi header → cả năm `401`, Module 2 nhận 0 |
| 8 | Gửi lại sự kiện đã xử lý | `200`, Module 2 nhận thêm 0 |
| 9 | Module 2 sập | n8n trả `500`, Module 1 gửi lại 2 lần và ghi **THẤT BẠI** |
| 10 | Module 2 sống lại | quét bù chuyển brief bị lỡ sau 54 giây, `delivered_via=quet_bu` |
| 11 | Thêm một chu kỳ quét | không brief nào bị chuyển lần hai |

## Giới hạn đã biết

- **Hai sự kiện trùng tới CÙNG LÚC vẫn có thể lọt.** Static data của n8n được đọc
  đầu lượt và ghi cuối lượt, nên hai lượt chạy song song đều thấy "chưa xử lý".
  Module 1 gửi lại tuần tự, không song song, nên trường hợp này hiếm. Module 2 vẫn
  nên khử trùng lặp theo `X-Idempotency-Key` (= `brief_id`).
- **Static data chỉ lưu ở lượt chạy production** (workflow đã publish). Bấm
  *Execute workflow* để thử trong giao diện thì kho khử trùng lặp không được lưu.
- **Brief bị từ chối SAU KHI đã chuyển** không được thu hồi ở Module 2. Flow gửi
  thông báo `brief.rejected`, nhưng việc gỡ bài đã viết là việc của Module 2.
- **Lần quét đầu tiên chỉ nhìn lại `quet_bu_lui_gio` giờ.** Brief duyệt trước mốc
  đó mà webhook bị mất thì không được bù.
- **Không chạy được trên n8n Cloud** nếu Module 1 chạy trên máy cá nhân: n8n Cloud
  không gọi được `127.0.0.1`. Cần Module 1 có địa chỉ công khai, hoặc chạy n8n
  self-host cùng máy.
