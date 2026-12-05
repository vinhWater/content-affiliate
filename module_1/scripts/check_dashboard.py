# -*- coding: utf-8 -*-
"""
Kiểm tra file dashboard — bước B3.4
====================================

    python module_1\\scripts\\check_dashboard.py
    python module_1\\scripts\\check_dashboard.py --self-test

Vì sao cần script riêng
------------------------
Dashboard là một file HTML 40 KB có khoảng 500 dòng JavaScript. Một lỗi cú pháp
duy nhất trong khối <script> làm TOÀN BỘ trang chết lặng: HTML vẫn hiện, nhưng
không ô nào có dữ liệu và console không ai mở lúc demo. Phép thử của `main.py`
kiểm được rằng trang trả về 200 và gọi đúng endpoint, nhưng KHÔNG kiểm được
JavaScript có chạy nổi hay không.

Script này kiểm ba thứ mà một bài kiểm HTTP không thấy:

1. **Cú pháp JavaScript** — bóc khối <script> ra file tạm rồi gọi `node --check`.
   Có Node thì kiểm thật; không có Node thì bỏ qua và nói rõ là đã bỏ qua, chứ
   không báo đạt.
2. **Thẻ HTML có cân** — thẻ mở thiếu thẻ đóng làm bố cục vỡ.
3. **Mọi id mà JavaScript gọi đều có trong HTML** — `$("abc")` trỏ vào một id
   không tồn tại thì `document.getElementById` trả `null` và dòng sau ném
   `TypeError`, dừng luôn phần còn lại của script. Đây là lỗi hay gặp nhất khi
   sửa tay một file HTML lớn, và là thứ `node --check` KHÔNG bắt được.
"""

from __future__ import annotations

import argparse
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module_1.llm import enable_utf8_console, safe_print   # noqa: E402

DASHBOARD = ROOT / "module_1" / "dashboard" / "index.html"

#  Thẻ HTML không cần thẻ đóng
VOID_TAGS = frozenset({
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link",
    "meta", "param", "source", "track", "wbr", "!doctype",
})


def scripts_of(html: str) -> list:
    return re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)


def check_js_syntax(html: str) -> tuple:
    """
    Trả về (trạng thái, thông điệp). Trạng thái: 'ok' | 'skip' | 'fail'.

    Dùng `node --check`. Không có Node thì trả 'skip' — KHÔNG trả 'ok', vì báo
    đạt khi chưa kiểm gì là thông tin sai.
    """
    node = shutil.which("node")
    if not node:
        return "skip", "không tìm thấy node trên PATH, bỏ qua bước kiểm cú pháp"

    blocks = scripts_of(html)
    if not blocks:
        return "fail", "không tìm thấy khối <script> nào"

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_dash_"))
    try:
        for idx, code in enumerate(blocks, start=1):
            target = tmp / f"block{idx}.js"
            target.write_text(code, encoding="utf-8")
            proc = subprocess.run([node, "--check", str(target)],
                                  capture_output=True, text=True,
                                  encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                detail = (proc.stderr or proc.stdout or "").strip().splitlines()
                return "fail", f"khối <script> #{idx}: " + " | ".join(detail[:5])
        total = sum(len(b.splitlines()) for b in blocks)
        return "ok", f"{len(blocks)} khối <script>, {total} dòng — cú pháp hợp lệ"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def check_tags(html: str) -> list:
    """Thẻ mở không có thẻ đóng, hoặc thẻ đóng không có thẻ mở."""
    body = re.sub(r"<!--.*?-->", "", html, flags=re.S)
    body = re.sub(r"<script[^>]*>.*?</script>", "", body, flags=re.S)
    body = re.sub(r"<style[^>]*>.*?</style>", "", body, flags=re.S)

    stack, problems = [], []
    for match in re.finditer(r"<(/?)([a-zA-Z!][\w!-]*)([^>]*?)(/?)>", body):
        closing, name, attrs, self_closed = match.groups()
        name = name.lower()
        if name in VOID_TAGS or self_closed:
            continue
        if closing:
            if not stack:
                problems.append(f"</{name}> không có thẻ mở")
            elif stack[-1] != name:
                problems.append(f"</{name}> nhưng đang mở <{stack[-1]}>")
                if name in stack:
                    while stack and stack.pop() != name:
                        pass
            else:
                stack.pop()
        else:
            stack.append(name)
    for name in stack:
        problems.append(f"<{name}> thiếu thẻ đóng")
    return problems


def check_ids(html: str) -> list:
    """
    Mọi id mà JavaScript gọi phải có trong HTML.

    `$("abc")` với id không tồn tại cho `null`, và dòng sau ném TypeError làm
    dừng cả script. `node --check` không bắt được vì cú pháp vẫn đúng.
    """
    declared = set(re.findall(r'\bid\s*=\s*"([^"]+)"', html))
    used = set(re.findall(r'\$\(\s*"([^"]+)"\s*\)', html))
    used |= set(re.findall(r'getElementById\(\s*"([^"]+)"\s*\)', html))
    return sorted(used - declared)


def run_checks() -> int:
    enable_utf8_console()
    safe_print("=" * 68)
    safe_print("B3.4 — kiểm tra file dashboard")
    safe_print("=" * 68)

    if not DASHBOARD.exists():
        safe_print(f"  LỖI: không có file {DASHBOARD}")
        return 1

    html = DASHBOARD.read_text(encoding="utf-8")
    safe_print(f"  {DASHBOARD.relative_to(ROOT)} · {len(html):,} byte · "
               f"{len(html.splitlines())} dòng")

    errors = 0

    status, message = check_js_syntax(html)
    label = {"ok": "[DAT ]", "skip": "[BO QUA]", "fail": "[LOI ]"}[status]
    safe_print(f"\n  {label} Cú pháp JavaScript: {message}")
    if status == "fail":
        errors += 1

    tag_problems = check_tags(html)
    if tag_problems:
        safe_print(f"\n  [LOI ] Thẻ HTML không cân ({len(tag_problems)}):")
        for item in tag_problems[:10]:
            safe_print(f"           - {item}")
        errors += 1
    else:
        safe_print("\n  [DAT ] Thẻ HTML cân đối")

    missing = check_ids(html)
    declared = len(set(re.findall(r'\bid\s*=\s*"([^"]+)"', html)))
    used = len(set(re.findall(r'\$\(\s*"([^"]+)"\s*\)', html)))
    if missing:
        safe_print(f"\n  [LOI ] JavaScript gọi {len(missing)} id không có trong HTML:")
        for item in missing:
            safe_print(f"           - {item}")
        errors += 1
    else:
        safe_print(f"\n  [DAT ] {used} id JavaScript gọi đều có trong "
                   f"{declared} id đã khai")

    safe_print("\n" + "=" * 68)
    if errors:
        safe_print(f"{errors} lỗi — sửa trước khi demo.")
    else:
        safe_print("Dashboard dùng được. Mở: uvicorn module_1.main:app "
                   "rồi http://localhost:8000/dashboard")
    safe_print("=" * 68)
    return 1 if errors else 0


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    enable_utf8_console()
    print("=" * 68)
    print("B3.4 — kiểm tra bộ kiểm dashboard")
    print("=" * 68)

    # ---------- 1. File thật phải đạt ----------
    print("\n[1] file dashboard thật đạt cả ba phép kiểm")
    assert DASHBOARD.exists(), f"thiếu {DASHBOARD}"
    html = DASHBOARD.read_text(encoding="utf-8")
    status, message = check_js_syntax(html)
    print(f"    cú pháp JS : {status} — {message}")
    print(f"    thẻ HTML   : {check_tags(html) or 'cân đối'}")
    print(f"    id thiếu   : {check_ids(html) or 'không có'}")
    assert status in ("ok", "skip"), message
    assert not check_tags(html)
    assert not check_ids(html)
    print("    -> OK")

    # ---------- 2. Bắt được lỗi cú pháp JS ----------
    print("\n[2] bộ kiểm BẮT ĐƯỢC lỗi cú pháp (không phải luôn trả đạt)")
    if shutil.which("node"):
        broken = html.replace('const $ = (id) =>', 'const $ = (id) ==>')
        status2, message2 = check_js_syntax(broken)
        print(f"    sau khi làm hỏng -> {status2}: {message2[:70]}")
        assert status2 == "fail", "làm hỏng cú pháp mà vẫn báo đạt"
    else:
        print("    bỏ qua: không có node")
    print("    -> OK")

    # ---------- 3. Bắt được thẻ lệch ----------
    print("\n[3] bộ kiểm BẮT ĐƯỢC thẻ HTML lệch")
    cases = {
        "thiếu thẻ đóng": "<div><span>a</span>",
        "đóng không có mở": "<div>a</div></section>",
        "lồng sai": "<div><p>a</div></p>",
    }
    for label, snippet in cases.items():
        found = check_tags("<html><body>" + snippet + "</body></html>")
        print(f"    {label:<20} -> {found[:2]}")
        assert found, f"không bắt được: {label}"
    ok_cases = ["<div><span>a</span></div>", "<br><img src=x><input>",
                "<div/><hr/>"]
    for snippet in ok_cases:
        assert not check_tags("<html><body>" + snippet + "</body></html>"), snippet
    print("    -> OK (và không báo oan thẻ rỗng như <br>, <img>)")

    # ---------- 4. Bắt được id không tồn tại ----------
    print("\n[4] bộ kiểm BẮT ĐƯỢC id JavaScript gọi mà HTML không có")
    sample = '<div id="co-that"></div><script>$("co-that");$("khong-co");</script>'
    found = check_ids(sample)
    print(f"    id thiếu: {found}")
    assert found == ["khong-co"], found
    assert not check_ids('<div id="a"></div><script>$("a")</script>')
    print("    -> OK (lỗi này node --check không bắt được vì cú pháp vẫn đúng)")

    # ---------- 5. Không có node -> BỎ QUA, không báo đạt ----------
    print("\n[5] không có node -> trả 'skip', KHÔNG trả 'ok'")
    real_which = shutil.which
    try:
        shutil.which = lambda name: None          # type: ignore[assignment]
        status5, message5 = check_js_syntax(html)
        print(f"    {status5}: {message5}")
        assert status5 == "skip", "phải nói rõ là đã bỏ qua"
    finally:
        shutil.which = real_which                 # type: ignore[assignment]
    print("    -> OK (báo đạt khi chưa kiểm gì là thông tin sai)")

    print("\n" + "=" * 68)
    print("TẤT CẢ PHÉP THỬ check_dashboard ĐẠT")
    print("=" * 68)
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Kiểm tra file dashboard (B3.4)")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    return _self_test() if args.self_test else run_checks()


if __name__ == "__main__":
    sys.exit(main())
