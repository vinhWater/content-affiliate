# -*- coding: utf-8 -*-
"""
Chạy flow n8n THẬT, nối với Module 1 THẬT và một Module 2 giả — bước B4.3
==========================================================================

    python module_1\\n8n\\check_flow_e2e.py
    python module_1\\n8n\\check_flow_e2e.py --n8n C:\\Users\\Acer\\tools\\n8n --keep

Vì sao cần, khi build_flow.py --self-test đã xanh
--------------------------------------------------
build_flow.py kiểm CẤU TRÚC: nối đúng node, đủ cổng, cú pháp JS hợp lệ. Nó
KHÔNG chứng minh được tên tham số của từng node đúng với n8n — đặt sai tên
tham số thì n8n vẫn import được, chỉ lặng lẽ dùng giá trị mặc định. Ví dụ: gõ
sai tên tuỳ chọn rawBody thì flow import ngon, rồi mọi sự kiện đều bị từ chối
vì "chưa bật Raw Body". Chỉ chạy thật mới bắt được loại lỗi này.

Script này dựng mọi thứ trong thư mục tạm, KHÔNG đụng vào dữ liệu n8n thật:
  * n8n với N8N_USER_FOLDER tạm, cổng 5679
  * Module 1 (uvicorn, chế độ mock — $0) với cơ sở dữ liệu tạm, cổng 8098
  * Module 2 giả: server HTTP ghi lại mọi brief nhận được, cổng 8199

Không nằm trong run_all_selftests.py: cần cài n8n (~1 GB) và mất 2–4 phút.
"""

from __future__ import annotations

import argparse
import hashlib
import hmac
import io
import json
import os
import pathlib
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(HERE))

import build_flow  # noqa: E402

DEFAULT_N8N_DIR = pathlib.Path(r"C:\Users\Acer\tools\n8n")
NODE_DIR = pathlib.Path(r"C:\Users\Acer\tools\node")

# KHÔNG dùng 5679: đó là cổng MẶC ĐỊNH của Task Broker của n8n 2.x (nơi Code
# node chạy). Đặt N8N_PORT=5679 thì n8n báo "Task Broker's port 5679 is already
# in use" rồi thoát — với N8N_LOG_LEVEL=warn thì thoát IM LẶNG, không dòng log
# nào. Mất 5 phút chờ timeout mới tìm ra.
PORT_N8N = 5688
PORT_BROKER = 5689
PORT_M1 = 8098
PORT_M2 = 8199
SECRET = "bi-mat-phep-thu-e2e-0123456789abcdef"

received: list = []          # brief Module 2 giả nhận được
m2_state = {"down": False}


# ============================================================
# Module 2 giả
# ============================================================

class Module2(BaseHTTPRequestHandler):
    def do_POST(self):                                    # noqa: N802
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if m2_state["down"]:
            self.send_response(503)
            self.end_headers()
            return
        try:
            body = json.loads(raw.decode("utf-8"))
        except ValueError:
            body = {"_raw": raw[:200].decode("utf-8", "replace")}
        received.append({
            "path": self.path,
            "idempotency_key": self.headers.get("X-Idempotency-Key"),
            "body": body,
        })
        self.send_response(201)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(b'{"ok":true}')

    def log_message(self, *args):                         # noqa: A003
        pass


# ============================================================
# Tiện ích
# ============================================================

def http(method: str, url: str, body=None, headers=None, raw: bytes | None = None,
         timeout: float = 60):
    data = raw if raw is not None else (json.dumps(body).encode() if body is not None else None)
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=dict({"Content-Type": "application/json"},
                                              **(headers or {})))
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            text = r.read().decode("utf-8", "replace")
            status = r.status
    except urllib.error.HTTPError as e:
        text = e.read().decode("utf-8", "replace")
        status = e.code
    except (urllib.error.URLError, ConnectionError, TimeoutError, socket.timeout) as e:
        # Server chưa lên hoặc đã sập: trả mã 0 để vòng chờ thử lại
        return 0, {"error": str(e)}
    try:
        return status, json.loads(text) if text else None
    except ValueError:
        return status, text


def wait_port(port: int, timeout: float) -> bool:
    deadline = time.time() + timeout
    while time.time() < deadline:
        with socket.socket() as s:
            s.settimeout(1)
            if s.connect_ex(("127.0.0.1", port)) == 0:
                return True
        time.sleep(0.5)
    return False


def port_free(port: int) -> bool:
    with socket.socket() as s:
        return s.connect_ex(("127.0.0.1", port)) != 0


def sign(timestamp: str, body: bytes, secret: str = SECRET) -> str:
    return "sha256=" + hmac.new(secret.encode(), timestamp.encode() + b"." + body,
                                hashlib.sha256).hexdigest()


def wait_until(fn, timeout: float, every: float = 0.5):
    deadline = time.time() + timeout
    last = None
    while time.time() < deadline:
        last = fn()
        if last:
            return last
        time.sleep(every)
    return last


class Step:
    def __init__(self):
        self.n = 0

    def __call__(self, title: str):
        self.n += 1
        print(f"\n[{self.n}] {title}")


# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--n8n", default=str(DEFAULT_N8N_DIR),
                        help="thư mục đã `npm install n8n`")
    parser.add_argument("--keep", action="store_true",
                        help="giữ thư mục tạm để mở n8n xem lịch sử thực thi")
    args = parser.parse_args()

    from module_1.llm import enable_utf8_console
    enable_utf8_console()

    n8n_bin = pathlib.Path(args.n8n) / "node_modules" / "n8n" / "bin" / "n8n"
    node_exe = shutil.which("node") or str(NODE_DIR / "node.exe")
    if not n8n_bin.exists():
        print(f"Không tìm thấy n8n tại {n8n_bin}. Cài: npm install n8n --prefix {args.n8n}")
        return 2
    for p in (PORT_N8N, PORT_BROKER, PORT_M1, PORT_M2):
        if not port_free(p):
            print(f"Cổng {p} đang bị chiếm — tắt tiến trình đó rồi chạy lại.")
            return 2

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_n8n_e2e_"))
    procs: list = []
    step = Step()
    print("=" * 70)
    print("B4.3 — flow n8n chạy thật với Module 1 thật")
    print("=" * 70)
    print(f"  thư mục tạm: {tmp}")

    m2 = ThreadingHTTPServer(("127.0.0.1", PORT_M2), Module2)
    threading.Thread(target=m2.serve_forever, daemon=True).start()

    try:
        # ---------------- dựng flow cho cổng tạm ----------------
        flow = build_flow.build(config={
            "module1_base_url": f"http://127.0.0.1:{PORT_M1}",
            "module2_url": f"http://127.0.0.1:{PORT_M2}/v1/briefs/incoming",
            # Phép thử tạo brief rồi chờ quét bù trong vài phút — lùi 1 giờ là đủ
            "quet_bu_lui_gio": "1",
        }, scan_minutes=1)
        assert not build_flow.validate(flow), build_flow.validate(flow)
        flow_file = tmp / "flow.json"
        flow_file.write_text(json.dumps(flow, ensure_ascii=False), encoding="utf-8")

        cred_file = tmp / "cred.json"
        cred_id = build_flow._uid("cred-crypto")
        cred_file.write_text(json.dumps([{
            "id": cred_id, "name": build_flow.CRYPTO_CREDENTIAL_NAME, "type": "crypto",
            "data": {"hmacSecret": SECRET},
        }]), encoding="utf-8")

        env_n8n = dict(os.environ)
        env_n8n["PATH"] = str(NODE_DIR) + os.pathsep + env_n8n.get("PATH", "")
        env_n8n.update({
            "N8N_USER_FOLDER": str(tmp / "n8n"),
            "N8N_PORT": str(PORT_N8N),
            "N8N_RUNNERS_BROKER_PORT": str(PORT_BROKER),
            "N8N_LISTEN_ADDRESS": "127.0.0.1",
            "N8N_DIAGNOSTICS_ENABLED": "false",
            "N8N_VERSION_NOTIFICATIONS_ENABLED": "false",
            "N8N_PERSONALIZATION_ENABLED": "false",
            "N8N_SECURE_COOKIE": "false",
            "N8N_TEMPLATES_ENABLED": "false",
            "WEBHOOK_URL": f"http://127.0.0.1:{PORT_N8N}/",
            "GENERIC_TIMEZONE": "Asia/Ho_Chi_Minh",
            # info, không phải warn: ở mức warn n8n thoát vì lỗi khởi động mà
            # không ghi một dòng nào (xem chú thích ở PORT_N8N)
            "N8N_LOG_LEVEL": "info",
        })

        # Lệnh CLI của n8n in KẾT QUẢ qua logger mức info — đặt "warn" thì
        # list:workflow chạy thành công mà in ra chuỗi rỗng. Tìm ra khi chạy thật.
        env_cli = dict(env_n8n, N8N_LOG_LEVEL="info")

        def n8n(*cli, check=True):
            p = subprocess.run([node_exe, str(n8n_bin), *cli], env=env_cli,
                               capture_output=True, text=True, encoding="utf-8",
                               errors="replace", timeout=600)
            if check and p.returncode != 0:
                raise RuntimeError(f"n8n {' '.join(cli)} thất bại:\n{p.stdout[-1500:]}\n{p.stderr[-1500:]}")
            return p

        step("import workflow + credential vào n8n (thư mục tạm)")
        t0 = time.time()
        n8n("import:credentials", f"--input={cred_file}")
        n8n("import:workflow", f"--input={flow_file}")
        n8n("publish:workflow", f"--id={build_flow.WORKFLOW_ID}")
        # n8n in danh sách ra stderr hay stdout tuỳ phiên bản — đọc cả hai
        p = n8n("list:workflow", "--active=true")
        listed = (p.stdout + "\n" + p.stderr).strip().splitlines()
        active = [line for line in listed if line.startswith(build_flow.WORKFLOW_ID + "|")]
        print(f"    import + publish: {time.time() - t0:.1f}s · đang kích hoạt: {active}")
        assert active, f"workflow không ở trạng thái kích hoạt sau publish: {listed[-5:]}"
        print("    -> OK")

        step("khởi động n8n và Module 1")
        log_n8n = open(tmp / "n8n.log", "w", encoding="utf-8")
        procs.append(subprocess.Popen([node_exe, str(n8n_bin), "start"], env=env_n8n,
                                      stdout=log_n8n, stderr=subprocess.STDOUT))

        env_m1 = dict(os.environ)
        env_m1.update({
            "LLM_MODE": "mock", "SEARCH_PROVIDER": "mock", "OPENCLAW_MODE": "mock",
            "URL_CACHE": "memory", "RESPECT_ROBOTS": "false", "FETCH_DELAY_S": "0",
            "RESEARCH_DB": str(tmp / "m1.sqlite3"),
            "WEBHOOK_URL": f"http://127.0.0.1:{PORT_N8N}/webhook/{build_flow.PATH_EVENTS}",
            "WEBHOOK_SECRET": SECRET,
            "WEBHOOK_MODE": "live",
            "WEBHOOK_MAX_ATTEMPTS": "2",
            "WEBHOOK_BACKOFF_BASE_S": "0.2",
            "WEBHOOK_TIMEOUT_S": "20",
            "PUBLIC_BASE_URL": f"http://127.0.0.1:{PORT_M1}",
            "API_KEY": "",
            "PYTHONIOENCODING": "utf-8",
        })
        log_m1 = open(tmp / "m1.log", "w", encoding="utf-8")
        procs.append(subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "module_1.main:app",
             "--host", "127.0.0.1", "--port", str(PORT_M1), "--log-level", "warning"],
            cwd=str(ROOT), env=env_m1, stdout=log_m1, stderr=subprocess.STDOUT))

        t0 = time.time()
        ok_m1 = wait_port(PORT_M1, 60)
        def n8n_up():
            if procs[0].poll() is not None:
                # Tiến trình đã thoát: dừng chờ ngay, đừng đợi hết 300 giây
                raise AssertionError(f"n8n thoát với mã {procs[0].returncode}")
            return http("GET", f"http://127.0.0.1:{PORT_N8N}/healthz", timeout=3)[0] == 200

        ok_n8n = wait_until(n8n_up, 300, 2)
        print(f"    Module 1: {'chạy' if ok_m1 else 'KHÔNG LÊN'} · n8n: "
              f"{'chạy' if ok_n8n else 'KHÔNG LÊN'} ({time.time() - t0:.0f}s)")
        assert ok_m1 and ok_n8n, (tmp / "n8n.log").read_text(encoding="utf-8")[-3000:]
        # n8n báo healthz trước khi đăng ký xong webhook của workflow đã publish
        hook = f"http://127.0.0.1:{PORT_N8N}/webhook/{build_flow.PATH_REQUEST}"
        ready = wait_until(lambda: http("POST", hook, {}, timeout=10)[0] != 404, 120, 2)
        assert ready, "webhook của workflow không được đăng ký — publish thất bại?"
        print("    -> OK")

        M1 = f"http://127.0.0.1:{PORT_M1}"

        def deliveries(**q):
            qs = "&".join(f"{k}={v}" for k, v in q.items())
            return http("GET", f"{M1}/v1/webhooks/deliveries?{qs}")[1]["deliveries"]

        def wait_completed(rid: str) -> dict:
            return wait_until(lambda: (lambda s: s if s and s.get("status") != "PROCESSING" else None)(
                http("GET", f"{M1}/v1/research/{rid}")[1]), 120, 0.5) or {}

        # ---------------- Nhánh A ----------------
        step("nhánh A: gửi yêu cầu DẠNG GỌN qua n8n -> Module 1 nhận research_request.v1")
        st, body = http("POST", hook, {"keyword": "ghế công thái học dưới 5 triệu",
                                       "request_id": "rq_e2e_1"})
        print(f"    n8n trả {st}: {body}")
        assert st == 202, body
        assert body["ok"] is True and body["request_id"] == "rq_e2e_1"
        state = wait_completed("rq_e2e_1")
        print(f"    Module 1: {state.get('status')} · {len(state.get('todos') or [])} todo")
        assert state.get("status") == "COMPLETED", state
        print("    -> OK")

        step("nhánh A: yêu cầu sai và request_id trùng -> mã lỗi đúng nguyên nhân")
        st_bad, b_bad = http("POST", hook, {"url": "ftp://sai-giao-thuc"})
        st_empty, _ = http("POST", hook, {})
        st_dup, b_dup = http("POST", hook, {"keyword": "x", "request_id": "rq_e2e_1"})
        print(f"    URL sai giao thức -> {st_bad}: {(b_bad or {}).get('message', b_bad)}")
        print(f"    không có đầu vào  -> {st_empty}")
        print(f"    request_id trùng  -> {st_dup}: {str((b_dup or {}).get('message'))[:70]}")
        assert st_bad == 400 and st_empty == 400
        # 400 mà không nói vì sao thì người gọi không sửa được gì
        assert "ftp://" in str((b_bad or {}).get("message")), \
            f"400 phải kèm lý do, nhận {b_bad}"
        assert st_dup == 409, f"409 của Module 1 phải được chuyển nguyên, nhận {st_dup}"
        print("    -> OK")

        # ---------------- Nhánh B: research.completed ----------------
        step("nhánh B: research.completed -> n8n xác minh chữ ký và trả 200")
        rows = wait_until(lambda: [d for d in deliveries(request_id="rq_e2e_1")
                                   if d["event"] == "research.completed"], 30)
        d = rows[0] if rows else {}
        print(f"    Module 1 ghi: event={d.get('event')} ok={d.get('ok')} "
              f"HTTP {d.get('status_code')} · {d.get('attempt_count')} lần gửi")
        assert d.get("ok") is True and d.get("status_code") == 200, d
        assert not received, "research.completed KHÔNG được đẩy gì sang Module 2"
        print("    -> OK (brief chưa duyệt không chảy sang bước viết)")

        # ---------------- Nhánh B: brief.approved ----------------
        step("nhánh B: duyệt brief -> brief.approved -> n8n đẩy brief sang Module 2")
        st, rv = http("POST", f"{M1}/v1/research/rq_e2e_1/brief/approve",
                      {"comment": "dùng được", "reviewer": "bao"})
        assert st == 200, rv
        got = wait_until(lambda: [r for r in received if r["body"].get("request_id") == "rq_e2e_1"], 30)
        assert got, "Module 2 không nhận được brief"
        r = got[0]
        brief_id = http("GET", f"{M1}/v1/research/rq_e2e_1/brief")[1]["brief_id"]
        print(f"    Module 2 nhận: event={r['body'].get('event')} brief_id={r['body'].get('brief_id')} "
              f"qua={r['body'].get('delivered_via')}")
        print(f"    X-Idempotency-Key={r['idempotency_key']} · duyệt bởi "
              f"{r['body']['review'].get('reviewed_by')}")
        print(f"    brief đầy đủ: {len(json.dumps(r['body']['brief'])):,} byte, "
              f"schema {r['body']['brief'].get('schema_version')}")
        assert r["body"]["brief_id"] == brief_id
        assert r["idempotency_key"] == brief_id
        assert r["body"]["delivered_via"] == "webhook"
        assert r["body"]["brief"]["schema_version"] == "brief.v2"
        assert r["body"]["review"]["reviewed_by"] == "bao"
        d = wait_until(lambda: [x for x in deliveries(request_id="rq_e2e_1")
                                if x["event"] == "brief.approved"], 20)[0]
        print(f"    Module 1 ghi brief.approved: ok={d['ok']} HTTP {d['status_code']}")
        assert d["ok"] is True
        print("    -> OK")

        # ---------------- chống giả mạo ----------------
        step("chống giả mạo: không ký / ký sai / quá cũ / header lệch -> 401")
        ev_hook = f"http://127.0.0.1:{PORT_N8N}/webhook/{build_flow.PATH_EVENTS}"
        before = len(received)

        def event_bytes(event_id: str, event: str = "brief.approved") -> bytes:
            return json.dumps({
                "payload_version": "webhook.v1", "event": event, "event_id": event_id,
                "request_id": "rq_e2e_1", "status": "COMPLETED",
                "brief": {"brief_id": "br_gia_mao"}, "review": {"review_status": "approved"},
            }, ensure_ascii=False, sort_keys=True).encode("utf-8")

        now = str(int(time.time()))
        b1 = event_bytes("evt_fake_1")
        cases = {
            "không ký": ({"X-Module1-Event": "brief.approved", "X-Module1-Event-Id": "evt_fake_1",
                          "X-Module1-Timestamp": now}, b1),
            "ký bằng secret sai": ({"X-Module1-Event": "brief.approved", "X-Module1-Event-Id": "evt_fake_1",
                                    "X-Module1-Timestamp": now,
                                    "X-Module1-Signature": sign(now, b1, "secret-khac")}, b1),
            "sửa body sau khi ký": ({"X-Module1-Event": "brief.approved", "X-Module1-Event-Id": "evt_fake_1",
                                     "X-Module1-Timestamp": now,
                                     "X-Module1-Signature": sign(now, b1)}, b1 + b" "),
        }
        old = str(int(time.time()) - 3600)
        cases["ký đúng nhưng 1 giờ trước"] = (
            {"X-Module1-Event": "brief.approved", "X-Module1-Event-Id": "evt_fake_1",
             "X-Module1-Timestamp": old, "X-Module1-Signature": sign(old, b1)}, b1)
        cases["đổi header X-Module1-Event"] = (
            {"X-Module1-Event": "research.failed", "X-Module1-Event-Id": "evt_fake_1",
             "X-Module1-Timestamp": now, "X-Module1-Signature": sign(now, b1)}, b1)
        for label, (headers, raw) in cases.items():
            st, body = http("POST", ev_hook, headers=headers, raw=raw)
            print(f"    {label:<28} -> {st} {(body or {}).get('reason', '') if isinstance(body, dict) else ''}")
            assert st == 401, f"{label}: phải 401, nhận {st} {body}"
        assert len(received) == before, "gói tin giả lọt sang Module 2"
        print("    -> OK (không gói tin giả nào tới được Module 2)")

        # ---------------- trùng lặp ----------------
        step("trùng lặp: gửi lại ĐÚNG sự kiện brief.approved đã xử lý -> 200, Module 2 không nhận lần 2")
        real = [x for x in deliveries(request_id="rq_e2e_1") if x["event"] == "brief.approved"][0]
        # Dựng lại gói tin hợp lệ với CÙNG event_id, ký mới (dấu thời gian mới)
        replay = json.dumps({
            "payload_version": "webhook.v1", "event": "brief.approved",
            "event_id": real["event_id"], "request_id": "rq_e2e_1", "status": "COMPLETED",
            "brief": {"brief_id": brief_id}, "review": {"review_status": "approved"},
        }, ensure_ascii=False, sort_keys=True).encode("utf-8")
        ts = str(int(time.time()))
        before = len(received)
        st, body = http("POST", ev_hook, raw=replay, headers={
            "X-Module1-Event": "brief.approved", "X-Module1-Event-Id": real["event_id"],
            "X-Module1-Timestamp": ts, "X-Module1-Signature": sign(ts, replay)})
        time.sleep(1)
        print(f"    gửi lại event_id={real['event_id']} -> {st} {body}")
        print(f"    Module 2 nhận thêm: {len(received) - before}")
        assert st == 200 and len(received) == before, "Module 2 nhận trùng"
        print("    -> OK (kho khử trùng lặp static data có tác dụng giữa hai lần thực thi)")

        # ---------------- Module 2 sập ----------------
        step("Module 2 sập -> n8n trả lỗi, Module 1 GHI THẤT BẠI, brief CHƯA bị đánh dấu")
        st, _ = http("POST", hook, {"keyword": "robot hút bụi dưới 10 triệu", "request_id": "rq_e2e_2"})
        assert st == 202
        assert wait_completed("rq_e2e_2").get("status") == "COMPLETED"
        m2_state["down"] = True
        before = len(received)
        http("POST", f"{M1}/v1/research/rq_e2e_2/brief/approve", {"comment": "ok", "reviewer": "duy"})
        rows = wait_until(lambda: [x for x in deliveries(request_id="rq_e2e_2")
                                   if x["event"] == "brief.approved"], 60)
        d = rows[0] if rows else {}
        print(f"    Module 1 ghi: ok={d.get('ok')} HTTP {d.get('status_code')} "
              f"· {d.get('attempt_count')} lần gửi")
        assert d.get("ok") is False, "Module 2 sập mà Module 1 lại ghi là đã giao"
        assert (d.get("status_code") or 0) >= 500, d
        assert d.get("attempt_count") == 2, "5xx phải được Module 1 gửi lại"
        assert len(received) == before
        print("    -> OK (lỗi không bị nuốt — đây là chỗ lưới an toàn C phải bù)")

        # ---------------- Nhánh C: quét bù ----------------
        step("nhánh C: Module 2 sống lại -> quét bù chuyển brief bị lỡ (chờ tối đa ~2 phút)")
        m2_state["down"] = False
        t0 = time.time()
        got = wait_until(lambda: [r for r in received if r["body"].get("request_id") == "rq_e2e_2"], 150, 2)
        assert got, "quét bù không chuyển brief bị lỡ"
        print(f"    sau {time.time() - t0:.0f}s Module 2 nhận rq_e2e_2 qua "
              f"'{got[0]['body'].get('delivered_via')}'")
        assert got[0]["body"]["delivered_via"] == "quet_bu"
        print("    -> OK")

        step("quét bù KHÔNG chuyển lại brief đã chuyển (chờ thêm 1 chu kỳ)")
        count_1 = len([r for r in received if r["body"].get("request_id") == "rq_e2e_1"])
        count_2 = len([r for r in received if r["body"].get("request_id") == "rq_e2e_2"])
        time.sleep(75)
        count_1b = len([r for r in received if r["body"].get("request_id") == "rq_e2e_1"])
        count_2b = len([r for r in received if r["body"].get("request_id") == "rq_e2e_2"])
        print(f"    rq_e2e_1: {count_1} -> {count_1b} · rq_e2e_2: {count_2} -> {count_2b}")
        assert count_1b == count_1 == 1, "brief chuyển qua webhook bị quét bù chuyển lại"
        assert count_2b == count_2 == 1, "brief chuyển qua quét bù bị chuyển lại"
        print("    -> OK (webhook và quét bù dùng chung một kho forwarded[brief_id])")

        print("\n" + "=" * 70)
        print(f"TẤT CẢ PHÉP THỬ n8n END-TO-END ĐẠT · Module 2 nhận {len(received)} brief, "
              f"không trùng, không giả mạo")
        print("=" * 70)
        return 0

    except AssertionError as exc:
        print(f"\n  PHÉP THỬ HỎNG: {exc}")
        for name in ("n8n.log", "m1.log"):
            f = tmp / name
            if f.exists():
                print(f"\n----- {name} (cuối) -----")
                print(f.read_text(encoding="utf-8", errors="replace")[-2500:])
        return 1
    finally:
        for p in procs:
            p.terminate()
        for p in procs:
            try:
                p.wait(timeout=20)
            except subprocess.TimeoutExpired:
                p.kill()
        m2.shutdown()
        if args.keep:
            print(f"\n  giữ thư mục tạm: {tmp}")
        else:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
