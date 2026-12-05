# Module 1 — Research Insight Service

Dịch vụ nhận đầu vào linh hoạt (URL, văn bản, từ khoá, file CSV/JSON, hoặc kết
hợp) và sinh **Content Brief `brief.v2`** có nguồn truy vết cho Module 2.

Kế hoạch và nhật ký chi tiết từng bước: `KE_HOACH_TRIEN_KHAI.docx`.
**Cách vận hành từng bước (gửi yêu cầu, duyệt, lỗi thường gặp, kịch bản demo):
`HUONG_DAN_VAN_HANH.md`.**

## Chạy nhanh

Cần Python 3.10+ (đã chạy với 3.14) và môi trường ảo `.venv` ở thư mục gốc repo.

```powershell
py -m venv .venv
.venv\Scripts\python.exe -m pip install -r module_1\requirements.txt
Copy-Item module_1\.env.example module_1\.env      # rồi dán API key vào .env
.venv\Scripts\python.exe module_1\scripts\check_config.py
```

| Việc | Lệnh |
|---|---|
| API + dashboard | `run_server.bat` → http://localhost:8000/dashboard |
| Demo không tốn tiền | `run_server.bat mock` |
| Một phiên nghiên cứu từ dòng lệnh | `run_research.bat` |
| Toàn bộ phép thử (mock, $0, ~30 giây) | `.venv\Scripts\python.exe run_all_selftests.py` |
| Báo cáo đánh giá | `.venv\Scripts\python.exe module_1\eval\run_eval.py` → `eval/REPORT.md` |

`LLM_MODE=live` trong `.env` nghĩa là **mỗi yêu cầu nghiên cứu tốn tiền LLM thật**
(đo được $0,011–0,018 mỗi brief). Mọi script sinh dữ liệu hàng loạt mặc định chạy
mock và đòi cờ `--live` mới gọi API thật.

## Cấu trúc

```
module_1/
  main.py                 API FastAPI: /v1/research, /v1/briefs, duyệt brief, webhook, /dashboard
  agents/                 5 vai của Research Deep Agent + bộ điều phối
  graph/research_graph.py điều phối bằng LangGraph, todo list theo thời gian thực
  core/                   state dùng chung, ngân sách, EvidenceValidator (G2)
  services/               normalizer 5 chế độ, đọc file, search, OpenClaw, robots.txt, webhook
  storage/                SQLite: task, brief, cache trang, chi phí, lịch sử duyệt, nhật ký webhook
  api/routes_brief.py     duyệt / từ chối brief
  dashboard/index.html    màn hình duyệt brief (prototype_mockup.html là bản vẽ cũ)
  n8n/                    flow n8n 3 nhánh — xem n8n/README.md
  eval/                   bộ đánh giá B4.2 — xem eval/dataset.md
  docs/                   openapi.json, WEBHOOK.md — bàn giao cho Module 2
  scripts/                chạy, kiểm cấu hình, sinh brief mẫu, xuất spec
shared/
  schemas/                research_request.v1, brief.v2 — hợp đồng với Module 2
  mock_data/briefs/       22 brief mẫu + INDEX.md
```

## Bàn giao cho Module 2

| | |
|---|---|
| Hợp đồng API | `module_1/docs/openapi.json` (sinh client được) |
| Webhook | `module_1/docs/WEBHOOK.md` — 4 sự kiện, ký HMAC, chỉ `brief.approved` là lúc bắt đầu viết |
| Brief mẫu | `shared/mock_data/briefs/` — đọc `INDEX.md` trước: 18/22 là mock |
| Lấy brief đã duyệt | `GET /v1/briefs?review_status=approved` |

## Kiểm tra

| Lệnh | Kiểm gì | Cần |
|---|---|---|
| `run_all_selftests.py` | 25 bộ tự kiểm tra | không cần mạng, $0 |
| `scripts/check_config.py` | cấu hình, gọi thử LLM + search thật | key, ~$0,00002 |
| `scripts/check_webhook_e2e.py` | webhook qua server HTTP thật | mở cổng loopback |
| `n8n/check_flow_e2e.py` | flow n8n chạy thật với Module 1 | đã cài n8n, ~4 phút |
| `scripts/export_openapi.py --check` | spec trong repo khớp code | |
| `n8n/build_flow.py --check` | flow trong repo khớp `n8n/code/*.js` | |

Ảnh chụp dashboard: `docs/screenshots/` — chụp lại bằng
`.venv\Scripts\python.exe module_1\scripts\screenshot_dashboard.py`.

## Kết quả đánh giá (B4.2)

Trên 60 nhận xét điện thoại thật có nhãn người gán (UIT-ViSFD, 5 tập), chạy LLM
thật, tìm web tắt: precision **0,722**, recall **0,426**, F1 **0,536**. Hệ thống tìm ra
**65%** lời chê nhưng chỉ **26%** lời khen. Chi tiết và bảng ghép: `eval/REPORT.md`.

`run_eval.py` mặc định chạy mock và **không ghi đè** kết quả live; chấm lại đầu ra
đã lưu mà không gọi LLM: `run_eval.py --rescore`.

## Việc còn lại

**Bộ brief live đầy đủ.** 4/22 brief là live; chế độ B và D chưa có brief live nào nên
chưa so sánh được giữa các chế độ:
`.venv\Scripts\python.exe module_1\scripts\generate_sample_briefs.py --live --max-total-cost 0.5`
(≈ $0,29, 15 phút).
