# -*- coding: utf-8 -*-
"""
Kiểm tra webhook end-to-end bằng MỘT SERVER HTTP THẬT
======================================================
Bước B3.3.

    python module_1\\scripts\\check_webhook_e2e.py

Vì sao cần script riêng khi phép thử của `main.py` đã xanh
-----------------------------------------------------------
Phép thử trong `main.py` và `services/webhook.py` chạy ở chế độ mock hoặc tiêm
transport giả. Cái đó chứng minh được LOGIC (thử lại đúng mã nào, ký đúng nội
dung nào), nhưng KHÔNG chứng minh được ba thứ chỉ sai khi ra mạng thật:

1. `httpx.post` gửi được với `content=bytes` và header tự đặt.
2. Header đi qua nguyên vẹn tới bên nhận.
3. Bên nhận xác minh được chữ ký trên **raw body thật** — đây là chỗ hay sai
   nhất, vì ai cũng dễ parse JSON rồi serialise lại để ký, và thứ tự khoá đổi
   là chữ ký sai.

Script này dựng một server HTTP thật trên loopback (cổng tự chọn), chạy cả
luồng API, rồi kiểm cả bốn tình huống. Không gọi LLM thật, không tốn tiền.

KHÔNG nằm trong `run_all_selftests.py`: nó mở cổng mạng, và trên máy có tường
lửa chặt thì việc đó thất bại vì lý do không liên quan tới code. Chạy tay khi
sửa phần webhook hoặc khi tích hợp với nhóm Module 2.
"""

from __future__ import annotations

import io
import json
import os
import pathlib
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ép mock TRƯỚC khi import: script này không được gọi LLM thật.
os.environ.update(
    LLM_MODE="mock", SEARCH_PROVIDER="mock", OPENCLAW_MODE="mock",
    URL_CACHE="memory", RESPECT_ROBOTS="false", FETCH_DELAY_S="0",
    RESEARCH_DB=":memory:",
    WEBHOOK_MODE="live",
    WEBHOOK_SECRET="bi-mat-dung-chung-cho-phep-thu",
    WEBHOOK_MAX_ATTEMPTS="3",
    WEBHOOK_BACKOFF_BASE_S="0.05",
    WEBHOOK_TIMEOUT_S="5",
    PUBLIC_BASE_URL="http://localhost:8000",
)

SECRET = os.environ["WEBHOOK_SECRET"]

received: list = []
fail_times = {"n": 0}


class Handler(BaseHTTPRequestHandler):
    """Bên nhận giả lập, làm ĐÚNG ba việc mà tài liệu đòi Module 2 phải làm."""

    def do_POST(self):                                    # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        from module_1.services.webhook import verify_signature

        ok = verify_signature(
            SECRET,
            self.headers.get("X-Module1-Timestamp", ""),
            raw,                                  # RAW BODY, không parse lại
            self.headers.get("X-Module1-Signature", ""),
        )
        received.append({
            "path": self.path,
            "event": self.headers.get("X-Module1-Event"),
            "event_id": self.headers.get("X-Module1-Event-Id"),
            "attempt": self.headers.get("X-Module1-Delivery-Attempt"),
            "signature_valid": ok,
            "body": json.loads(raw.decode("utf-8")),
            "raw_len": len(raw),
        })
        # /flaky: thất bại 2 lần đầu để kiểm cơ chế thử lại trên mạng thật
        if self.path.startswith("/flaky") and fail_times["n"] < 2:
            fail_times["n"] += 1
            self.send_response(503)
            self.end_headers()
            return
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):                         # noqa: A003
        pass        # tắt log mặc định của http.server


def main() -> int:
    from module_1.llm import enable_utf8_console

    enable_utf8_console()

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()

    print("=" * 66)
    print(f"B3.3 — webhook end-to-end (server nhận ở cổng {port})")
    print("=" * 66)

    os.environ["WEBHOOK_URL"] = f"http://127.0.0.1:{port}/hook"

    from module_1.services.webhook import (
        EVENT_BRIEF_APPROVED,
        EVENT_RESEARCH_COMPLETED,
        WebhookConfig,
        WebhookDeliverer,
    )

    SAMPLE = {
        "brief_id": "br_e2e", "schema_version": "brief.v2",
        "topic": "ghế công thái học", "pain_points": [{"text": "mỏi lưng"}],
        "products": [], "outline": [], "gaps": [],
        "metadata": {"validation": {"passed": True, "coverage_after_pct": 100.0}},
    }

    # ---------- 1. Gửi thật qua httpx ----------
    print("\n[1] gửi thật qua httpx tới server thật")
    deliverer = WebhookDeliverer(WebhookConfig.from_env(),
                                 base_url="http://localhost:8000")
    res = deliverer.deliver(EVENT_RESEARCH_COMPLETED, "rq_e2e",
                            task={"status": "COMPLETED"}, brief=SAMPLE)
    time.sleep(0.3)
    got = received[-1]
    print(f"    ok={res.ok} HTTP={res.status_code} số lần gửi={res.attempt_count}")
    print(f"    bên nhận: event={got['event']} attempt={got['attempt']} "
          f"raw={got['raw_len']} byte")
    print(f"    CHỮ KÝ HỢP LỆ: {got['signature_valid']}")
    assert res.ok and res.status_code == 204
    assert got["signature_valid"] is True, (
        "bên nhận KHÔNG xác minh được chữ ký trên raw body — đây là chỗ hay sai "
        "nhất và chế độ mock không bao giờ bắt được"
    )
    assert got["event_id"] == got["body"]["event_id"]
    assert got["body"]["brief"]["g2_coverage_pct"] == 100.0
    print("    -> OK")

    # ---------- 2. Thử lại trên mạng thật ----------
    print("\n[2] server trả 503 hai lần -> thử lại thật, chữ ký vẫn hợp lệ")
    received.clear()
    os.environ["WEBHOOK_URL"] = f"http://127.0.0.1:{port}/flaky"
    res2 = WebhookDeliverer(WebhookConfig.from_env()).deliver(
        EVENT_BRIEF_APPROVED, "rq_flaky",
        review={"review_status": "approved", "reviewed_by": "bao"})
    time.sleep(0.3)
    print(f"    ok={res2.ok} số lần gửi={res2.attempt_count} "
          f"mã nhận được={[a.status_code for a in res2.attempts]}")
    print(f"    bên nhận thấy {len(received)} request, "
          f"attempt={[r['attempt'] for r in received]}")
    print(f"    chữ ký mỗi lần: {[r['signature_valid'] for r in received]}")
    assert res2.ok is True and res2.attempt_count == 3
    assert len(received) == 3
    assert all(r["signature_valid"] for r in received), \
        "chữ ký phải hợp lệ ở MỌI lần thử, không chỉ lần đầu"
    assert len({r["event_id"] for r in received}) == 1, \
        "event_id phải giữ nguyên để bên nhận khử trùng lặp"
    assert len({json.dumps(r["body"], sort_keys=True) for r in received}) == 1, \
        "phải gửi đúng những byte đã ký"
    print("    -> OK")

    # ---------- 3. Cả luồng qua API ----------
    print("\n[3] cả luồng qua API: POST /v1/research -> webhook tự đến")
    received.clear()
    fail_times["n"] = 0
    os.environ["WEBHOOK_URL"] = f"http://127.0.0.1:{port}/hook"

    from fastapi.testclient import TestClient

    import module_1.main as m

    m.reset_webhook(None)          # buộc đọc lại cấu hình mới
    client = TestClient(m.app)

    def run_quiet(request_id: str, keyword: str) -> dict:
        """Chạy một phiên, nén log của sub-agent."""
        buf, old = io.StringIO(), sys.stdout
        sys.stdout = buf
        try:
            client.post("/v1/research", json={
                "request_id": request_id,
                "inputs": [{"type": "keyword", "value": keyword}],
                "budget": {"max_sources": 3, "max_llm_cost_usd": 0.1},
            })
            for _ in range(150):
                state = client.get(f"/v1/research/{request_id}").json()
                if state["status"] != "PROCESSING":
                    return state
                time.sleep(0.2)
            return state
        finally:
            sys.stdout = old

    run_quiet("rq_full", "ghế công thái học")
    time.sleep(0.5)
    print(f"    sự kiện tự đến: {[r['event'] for r in received]}")
    assert [r["event"] for r in received] == [EVENT_RESEARCH_COMPLETED]
    assert received[0]["signature_valid"] is True

    received.clear()
    approved = client.post("/v1/research/rq_full/brief/approve",
                           json={"comment": "ok", "reviewer": "bao"})
    time.sleep(0.6)
    print(f"    POST approve -> {approved.status_code} · sự kiện: "
          f"{[x['event'] for x in received]}")
    assert approved.status_code == 200
    assert [x["event"] for x in received] == [EVENT_BRIEF_APPROVED]
    assert received[0]["body"]["review"]["reviewed_by"] == "bao"

    log = client.get("/v1/webhooks/deliveries").json()
    print(f"    nhật ký: {log['stats']['delivered']}/{log['stats']['total']} "
          f"giao được, tỉ lệ {log['stats']['success_rate_pct']}%")
    assert log["stats"]["delivered"] == 2 and log["stats"]["failed"] == 0
    assert "bi-mat" not in json.dumps(log), "NHẬT KÝ LỘ SECRET"
    print("    -> OK")

    # ---------- 4. Bên nhận sập hoàn toàn ----------
    print("\n[4] bên nhận sập hoàn toàn -> brief vẫn COMPLETED")
    received.clear()
    os.environ["WEBHOOK_URL"] = "http://127.0.0.1:1/khong-ai-nghe"
    m.reset_webhook(None)

    state = run_quiet("rq_dead_hook", "bàn nâng hạ điện")
    brief = client.get("/v1/research/rq_dead_hook/brief")
    failed = client.get("/v1/webhooks/deliveries",
                        params={"only_failed": True}).json()
    print(f"    task -> {state['status']} · GET brief -> {brief.status_code}")
    print(f"    số lần đã thử: {[d['attempt_count'] for d in failed['deliveries']]}")
    print(f"    lỗi ghi lại: {failed['deliveries'][0]['error'][:56]}")
    assert state["status"] == "COMPLETED", (
        "webhook sập KHÔNG được biến một brief đã chạy xong (và đã tốn tiền) "
        "thành task thất bại"
    )
    assert brief.status_code == 200
    assert failed["deliveries"][0]["attempt_count"] == 3, "phải thử lại 3 lần"
    print("    -> OK")

    server.shutdown()
    print("\n" + "=" * 66)
    print("TẤT CẢ PHÉP THỬ WEBHOOK END-TO-END ĐẠT")
    print("=" * 66)
    return 0


if __name__ == "__main__":
    sys.exit(main())
