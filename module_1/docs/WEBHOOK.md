# Webhook của Module 1 — hướng dẫn cho nhóm Module 2

Bước **B3.3**. Tài liệu này đi kèm `module_1/docs/openapi.json`.

## Vì sao có webhook

Không có webhook thì Module 2 phải gọi `GET /v1/research/{id}` lặp lại cho tới
khi thấy `COMPLETED`. Một brief chạy **70–86 giây** (số đo thật), nên poll 2
giây/lần là khoảng **40 lượt gọi rỗng mỗi brief**. Webhook đảo chiều: Module 1
gọi sang Module 2 đúng một lần khi có việc.

## Bốn sự kiện

| Sự kiện | Khi nào | Module 2 nên làm gì |
|---|---|---|
| `research.completed` | Nghiên cứu xong, brief đang **chờ người duyệt** | Hiện lên dashboard. **ĐỪNG viết bài** — brief chưa duyệt |
| `research.failed` | Phiên thất bại | Dừng chờ, báo lại người tạo yêu cầu |
| `brief.approved` | Người duyệt đã chấp nhận | **ĐÂY là lúc Writer Agent bắt đầu** |
| `brief.rejected` | Người duyệt từ chối (kèm lý do) | Báo lại, không viết |

Quy tắc của B3.2: brief chưa duyệt không bao giờ chảy sang bước viết. Nếu
Module 2 bắt đầu viết khi nhận `research.completed`, quy tắc đó bị phá. Muốn
chỉ nhận đúng sự kiện mình cần thì đặt `WEBHOOK_EVENTS=brief.approved` phía
Module 1.

## Gói tin

`POST` tới `WEBHOOK_URL`, `Content-Type: application/json`.

```json
{
  "payload_version": "webhook.v1",
  "event": "brief.approved",
  "event_id": "evt_48d5e376ac7d40da",
  "occurred_at": "2026-11-24T09:42:36.757926+00:00",
  "request_id": "rq_abc",
  "status": "COMPLETED",
  "brief": {
    "brief_id": "br_324e589f",
    "schema_version": "brief.v2",
    "topic": "Hướng dẫn chọn mua ghế công thái học dưới 5 triệu",
    "pain_point_count": 1,
    "product_count": 2,
    "outline_section_count": 5,
    "gap_count": 13,
    "g2_coverage_pct": 100.0,
    "validation_passed": true,
    "cost_usd": 0.017586,
    "stop_reason": "no_progress"
  },
  "review": {
    "review_status": "approved",
    "reviewed_by": "bao",
    "reviewed_at": "2026-11-24T09:42:36+00:00",
    "review_comment": "dùng được"
  },
  "links": {
    "status": "http://localhost:8000/v1/research/rq_abc",
    "brief":  "http://localhost:8000/v1/research/rq_abc/brief",
    "review": "http://localhost:8000/v1/research/rq_abc/brief/review"
  }
}
```

Trường `brief` chỉ là **bản tóm tắt**. Lấy brief đầy đủ ở `links.brief`. Lý do
không nhúng sẵn: một brief đầy đủ là 20–60 KB JSON, nhân với số lần gửi lại và
với nhật ký thì mỗi sự kiện phình lên vài trăm KB, trong khi bên nhận hầu như
luôn muốn bản mới nhất (brief có thể đã bị từ chối rồi sửa). Cần tự chứa thì
Module 1 đặt `WEBHOOK_INCLUDE_BRIEF=true`, khi đó có thêm trường `brief_full`.

`g2_coverage_pct` và `validation_passed` nằm ngay trong gói tin để Module 2 tự
đặt ngưỡng và bỏ qua brief không đạt **mà không cần tải cả brief về**.

## Header

| Header | Ví dụ | Dùng để |
|---|---|---|
| `X-Module1-Event` | `brief.approved` | Định tuyến |
| `X-Module1-Event-Id` | `evt_48d5e376ac7d40da` | **Khử trùng lặp** — giữ nguyên qua mọi lần gửi lại |
| `X-Module1-Timestamp` | `1795512461` | Epoch giây; từ chối gói tin quá cũ |
| `X-Module1-Signature` | `sha256=23861a…` | HMAC-SHA256; chỉ có khi Module 1 đã đặt secret |
| `X-Module1-Delivery-Attempt` | `1` | Lần thử thứ mấy |

## Ba việc bên nhận phải làm

### 1. Xác minh chữ ký trên RAW BODY

Chữ ký được ký trên `<timestamp>.<raw_body>`, **không phải chỉ body**. Ký kèm
dấu thời gian để gói tin bị chặn và phát lại không dùng được mãi mãi.

```python
import hashlib, hmac, time

def verify(secret: str, timestamp: str, raw_body: bytes,
           signature: str, max_age_s: int = 300) -> bool:
    if not (secret and signature and timestamp):
        return False
    # Chống phát lại: gói tin quá cũ thì từ chối dù chữ ký đúng
    try:
        if abs(time.time() - float(timestamp)) > max_age_s:
            return False
    except ValueError:
        return False
    message = timestamp.encode() + b"." + raw_body
    expected = "sha256=" + hmac.new(secret.encode(), message,
                                    hashlib.sha256).hexdigest()
    # compare_digest, KHÔNG phải ==: so sánh chuỗi thường dừng ở byte đầu khác
    # nhau nên thời gian chạy tiết lộ chữ ký đúng dài tới đâu
    return hmac.compare_digest(expected, signature)
```

Trong FastAPI, lấy raw body bằng `await request.body()`. **Đừng** parse JSON rồi
serialise lại để ký: thứ tự khoá đổi là chữ ký sai, và lỗi đó rất khó tìm.

Bản chính thức của hàm này ở `module_1/services/webhook.py` → `verify_signature`
(cùng hàm mà phép thử của Module 1 dùng, nên nó không thể phân kỳ với bản đang
chạy).

### 2. Từ chối gói tin quá cũ

Gợi ý 300 giây. Ví dụ trong phép thử của Module 1: một gói tin có chữ ký **đúng**
nhưng tạo 1 giờ trước vẫn bị từ chối.

### 3. Khử trùng lặp theo `event_id`

Một sự kiện có thể tới nhiều lần vì cơ chế gửi lại — ví dụ Module 2 xử lý xong
nhưng phản hồi bị timeout. `event_id` giữ **nguyên** qua mọi lần thử, nên dùng
nó làm khoá là đủ.

## Mã trả về quyết định Module 1 có gửi lại hay không

| Module 2 trả về | Module 1 làm gì |
|---|---|
| `2xx` | Xong, không gửi lại |
| `429` | Gửi lại, **tôn trọng `Retry-After`** nếu có |
| `5xx`, `408`, `425` | Gửi lại |
| `4xx` khác (`400`, `404`, `422`…) | **KHÔNG gửi lại** |

Lý do phân biệt: `4xx` nghĩa là Module 2 đã đọc gói tin và từ chối nó. Gửi lại
y nguyên 3 lần chỉ là spam và làm chậm những sự kiện sau. Trả `5xx` nếu muốn
Module 1 thử lại.

Gửi lại tối đa **3 lần** (đổi bằng `WEBHOOK_MAX_ATTEMPTS`), backoff luỹ thừa 2
có jitter, trần 30 giây.

> **Mẹo:** trả `2xx` ngay rồi xử lý ở nền. Module 1 chờ tối đa
> `WEBHOOK_TIMEOUT_S` (mặc định 10 giây) mỗi lần; xử lý lâu hơn thế sẽ bị tính
> là timeout và sinh một lần gửi lại không cần thiết.

## Thử trước khi tích hợp

```powershell
# 1. Kiểm cấu hình (không gọi mạng, không in secret)
python module_1\scripts\check_config.py --no-net

# 2. Bắn một sự kiện thử tới WEBHOOK_URL — không chạy phiên nghiên cứu nào,
#    nên không tốn tiền LLM và không mất 70–86 giây
curl -X POST "http://localhost:8000/v1/webhooks/test?event=brief.approved"

# 3. Xem sự kiện nào chưa tới đích
curl "http://localhost:8000/v1/webhooks/deliveries?only_failed=true"
```

Phản hồi của `/v1/webhooks/test` là chi tiết **từng lần thử** (mã trạng thái,
lỗi, thời gian), nên biết được chính xác bên nhận trả về gì.

Nếu chưa có endpoint thật: đặt `WEBHOOK_MODE=mock` — Module 1 không ra mạng
nhưng vẫn ghi nhật ký đầy đủ, dùng được để chạy thử flow n8n ở B4.3.

## Giới hạn đã biết

- **Không có hàng đợi bền.** Việc gửi lại diễn ra trong tiến trình. Nếu Module 1
  bị tắt giữa lúc đang thử lại thì sự kiện đó mất; nhật ký ở
  `/v1/webhooks/deliveries` sẽ ghi là thất bại nhưng không ai gửi lại hộ. Với
  mức tải của đề tài (một người dùng, hàng chục brief) thì chấp nhận được; lên
  sản xuất thì cần hàng đợi riêng.
- **Không có nút gửi lại bằng tay.** Thấy thất bại thì cách duy nhất hiện nay là
  `POST /v1/webhooks/test` hoặc duyệt lại brief.
- Dữ liệu vẫn **luôn lấy được bằng cách poll** như trước, nên webhook mất một sự
  kiện không làm mất brief.
