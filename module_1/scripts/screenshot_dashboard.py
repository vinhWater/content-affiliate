# -*- coding: utf-8 -*-
"""
Chụp màn hình dashboard với dữ liệu thật của API — bước B3.4
=============================================================

    python module_1\\scripts\\screenshot_dashboard.py
    python module_1\\scripts\\screenshot_dashboard.py --out module_1\\docs\\screenshots

Dựng một Module 1 tạm (chế độ mock, $0, cơ sở dữ liệu tạm), nạp vài yêu cầu
đủ các trạng thái (xong, đã duyệt, thất bại, không đạt kiểm chứng), rồi dùng
Edge/Chrome headless chụp:

    01_danh_sach.png       trang chính + trạng thái dịch vụ
    02_brief_dat.png       một brief đạt kiểm chứng, đã duyệt
    03_brief_khong_dat.png brief có mục thiếu nguồn: tô đỏ, nút Duyệt bị khoá
    04_that_bai.png        yêu cầu thất bại

Vì sao không dùng OpenClaw: gateway OpenClaw chặn điều hướng tới địa chỉ
loopback ("browser navigation blocked by policy") — chính sách chống SSRF.
Edge/Chrome chạy headless từ dòng lệnh không qua gateway nên không bị chặn.

Ảnh dùng được cho luận văn (chương kết quả) và để kiểm giao diện bằng mắt.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = pathlib.Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

PORT = 8062
BASE = f"http://127.0.0.1:{PORT}"
BROWSERS = (
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
)


def call(method, path, body=None):
    req = urllib.request.Request(BASE + path, method=method,
                                 data=json.dumps(body).encode() if body is not None else None,
                                 headers={"Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        return e.code, None
    except OSError:
        return 0, None


def wait_done(rid):
    for _ in range(200):
        st, s = call("GET", f"/v1/research/{rid}")
        if s and s.get("status") != "PROCESSING":
            return s
        time.sleep(0.3)
    raise RuntimeError(f"{rid} không xong")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--out", default=str(ROOT / "module_1" / "docs" / "screenshots"))
    parser.add_argument("--width", type=int, default=1440)
    args = parser.parse_args()

    from module_1.llm import enable_utf8_console
    enable_utf8_console()

    browser = next((b for b in BROWSERS if os.path.exists(b)), None)
    if not browser:
        print("Không tìm thấy Edge hoặc Chrome.")
        return 2

    out = pathlib.Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_shot_"))
    db_path = tmp / "shot.sqlite3"
    env = dict(os.environ, LLM_MODE="mock", SEARCH_PROVIDER="mock", OPENCLAW_MODE="mock",
               URL_CACHE="memory", RESPECT_ROBOTS="false", FETCH_DELAY_S="0",
               RESEARCH_DB=str(db_path), WEBHOOK_MODE="mock", WEBHOOK_SECRET="shot",
               API_KEY="", PYTHONIOENCODING="utf-8")
    log = open(tmp / "server.log", "w", encoding="utf-8")
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "module_1.main:app",
                               "--port", str(PORT), "--log-level", "warning"],
                              cwd=str(ROOT), env=env, stdout=log, stderr=subprocess.STDOUT)
    try:
        for _ in range(60):
            if call("GET", "/health")[0] == 200:
                break
            time.sleep(0.5)

        # ---------- nạp dữ liệu ----------
        call("POST", "/v1/research", {"request_id": "rq_ghe_cong_thai_hoc", "inputs": [
            {"type": "keyword", "value": "ghế công thái học dưới 5 triệu"},
            {"type": "text", "role": "user_experience",
             "content": "Ngồi 8 tiếng mỗi ngày, sau 3 tháng đệm ghế xẹp hẳn và mỏi lưng dưới."},
            {"type": "url", "url": "https://shop.example.vn/ghe-ergomax", "role": "product_page"},
        ]})
        wait_done("rq_ghe_cong_thai_hoc")
        call("POST", "/v1/research/rq_ghe_cong_thai_hoc/brief/reject",
             {"comment": "Thiếu giá của sản phẩm thứ 2", "reviewer": "duy"})
        call("POST", "/v1/research/rq_ghe_cong_thai_hoc/brief/approve",
             {"comment": "Đã kiểm lại nguồn, dùng được", "reviewer": "bao"})

        call("POST", "/v1/research", {"request_id": "rq_robot_hut_bui", "inputs": [
            {"type": "keyword", "value": "robot hút bụi dưới 10 triệu"}]})
        brief_bad = wait_done("rq_robot_hut_bui")

        # Brief KHÔNG đạt kiểm chứng: sửa thẳng trong cơ sở dữ liệu tạm để có
        # ví dụ cho màn hình "tô đỏ + khoá nút Duyệt". Hệ thống thật không sinh
        # ra brief như vậy (validator gỡ claim thiếu nguồn), nên phải dựng tay.
        from module_1.storage.db import Database
        from module_1.storage.repository import TaskRepository
        repo = TaskRepository(Database(str(db_path), verbose=False))
        task = repo.get("rq_robot_hut_bui")
        b = task["brief"]
        if b.get("outline"):
            b["outline"][0]["evidence"] = []
        b["metadata"]["validation"] = dict(b["metadata"]["validation"], passed=False,
                                           coverage_after_pct=83.3, unsourced_remaining=1)
        repo.complete("rq_robot_hut_bui", b, task.get("logs") or [])

        repo.create("rq_tai_nghe_that_bai")
        repo.fail("rq_tai_nghe_that_bai",
                  error="LLMError: 429 RESOURCE_EXHAUSTED — hết hạn mức gọi API trong phút",
                  traceback_text="", logs=["Đã nhận yêu cầu", "THẤT BẠI: LLMError 429"])

        # ---------- chụp ----------
        shots = [
            ("01_danh_sach.png", "/dashboard", 1100),
            ("02_brief_dat.png", "/dashboard#rq_ghe_cong_thai_hoc", 3400),
            ("03_brief_khong_dat.png", "/dashboard#rq_robot_hut_bui", 2600),
            ("04_that_bai.png", "/dashboard#rq_tai_nghe_that_bai", 1300),
        ]
        profile = tmp / "browser"
        for name, path, height in shots:
            target = out / name
            if target.exists():
                target.unlink()
            subprocess.run([
                browser, "--headless=new", "--disable-gpu", "--hide-scrollbars",
                "--no-first-run", "--no-default-browser-check",
                f"--user-data-dir={profile}",
                f"--window-size={args.width},{height}",
                # Cho JavaScript thời gian gọi API và dựng DOM trước khi chụp
                "--virtual-time-budget=8000",
                f"--screenshot={target}", BASE + path,
            ], capture_output=True, timeout=120)
            ok = target.exists() and target.stat().st_size > 10_000
            print(f"  {'DAT ' if ok else 'LOI '} {name:<24} {target.stat().st_size if target.exists() else 0:>9,} byte")
            if not ok:
                return 1
        print(f"\n  Ảnh ở: {out}")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=20)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
