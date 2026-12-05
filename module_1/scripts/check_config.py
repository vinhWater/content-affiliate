"""
Kiểm tra cấu hình module_1/.env bằng một lệnh
==============================================

    python module_1\\scripts\\check_config.py            # kiểm cả LLM và search
    python module_1\\scripts\\check_config.py --no-llm   # bỏ qua phần gọi LLM
    python module_1\\scripts\\check_config.py --no-net    # chỉ đọc cấu hình, không gọi mạng

Script này KHÔNG BAO GIỜ in ra API key, chỉ in độ dài và 6 ký tự đầu để bạn
nhận ra mình đang dùng key nào. Chạy sau mỗi lần đổi key hoặc đổi nhà cung cấp.

Chi phí: phần kiểm LLM gọi thật 1 lần với prompt ngắn nhất có thể, khoảng
$0.000006 (sáu phần triệu đô). Dùng --no-llm nếu không muốn tốn gì.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from module_1.llm import enable_utf8_console, safe_print  # noqa: E402

ENV_PATH = ROOT / "module_1" / ".env"

# Những biến chứa bí mật — chỉ in dạng đã che
SECRET_KEYS = ("LLM_API_KEY", "SEARCH_API_KEY", "OPENCLAW_GATEWAY_TOKEN")

# Giá trị giữ chỗ: có nghĩa là người dùng chưa dán key thật vào
PLACEHOLDERS = (
    "DAN_KEY_TAVILY_VAO_DAY", "DAN_KEY_VAO_DAY", "your-api-key", "changeme",
    "xxx", "...",
)

OK = "DAT "
WARN = "LUU Y"
FAIL = "LOI "


class Check:
    """Gom kết quả để in một bảng tổng kết ở cuối."""

    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, status: str, name: str, detail: str = "") -> None:
        self.rows.append((status, name, detail))
        safe_print(f"  [{status}] {name}" + (f" — {detail}" if detail else ""))

    @property
    def failed(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == FAIL)

    @property
    def warned(self) -> int:
        return sum(1 for s, _, _ in self.rows if s == WARN)


def mask(value: str) -> str:
    """Che một bí mật, chỉ để lại dấu hiệu nhận dạng."""
    if not value:
        return "<trống>"
    if value in PLACEHOLDERS:
        return f"<GIỮ CHỖ: {value}>"
    if len(value) <= 12:
        return f"<{len(value)} ký tự>"
    return f"<{len(value)} ký tự: {value[:6]}...{value[-4:]}>"


def is_placeholder(value: str) -> bool:
    return (value or "").strip() in PLACEHOLDERS


# ============================================================
# 1. Đọc file .env
# ============================================================

def check_env_file(check: Check) -> dict[str, str]:
    safe_print("\n[1] File cấu hình")

    if not ENV_PATH.exists():
        check.add(FAIL, "module_1/.env không tồn tại",
                  "copy từ .env.example: Copy-Item module_1\\.env.example module_1\\.env")
        return {}

    values: dict[str, str] = {}
    for line in ENV_PATH.read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        values[key.strip()] = value.strip()

    check.add(OK, f"module_1/.env đọc được", f"{len(values)} thiết lập")

    # Biến môi trường của shell ghi đè .env — đã từng làm brief chạy mock mà không ai biết
    overridden = [k for k in values if os.environ.get(k) not in (None, values[k])]
    if overridden:
        check.add(WARN, "biến môi trường của shell đang ghi đè .env",
                  f"{overridden} — mở terminal mới hoặc Remove-Item Env:<TÊN>")

    for key in sorted(values):
        value = values[key]
        shown = mask(value) if key in SECRET_KEYS else value
        safe_print(f"        {key:<20} = {shown}")

    return values


# ============================================================
# 2. Tầng LLM
# ============================================================

def check_llm(check: Check, call_api: bool) -> None:
    safe_print("\n[2] Tầng LLM")

    from dotenv import load_dotenv
    load_dotenv(ENV_PATH, override=False)

    from module_1.llm import LLMConfig, LLMError, LLMProvider

    try:
        config = LLMConfig.from_env()
    except LLMError as exc:
        check.add(FAIL, "cấu hình LLM không hợp lệ", str(exc)[:140])
        return

    check.add(OK, "cấu hình LLM đọc được",
              f"mode={config.mode} provider={config.provider} "
              f"cheap={config.model_for('cheap')} strong={config.model_for('strong')}")

    if config.mode == "mock":
        check.add(WARN, "LLM_MODE=mock",
                  "đang chạy giả lập, không gọi API thật. Đặt LLM_MODE=live để chạy thật")
        return

    key = os.getenv("LLM_API_KEY") or ""
    if not key:
        check.add(FAIL, "LLM_API_KEY trống", "điền key vào module_1/.env")
        return
    if is_placeholder(key):
        check.add(FAIL, "LLM_API_KEY vẫn là giá trị giữ chỗ", "dán key thật vào")
        return
    check.add(OK, "LLM_API_KEY có giá trị", mask(key))

    if not call_api:
        check.add(WARN, "bỏ qua gọi thử LLM", "chạy lại không có --no-llm để kiểm key")
        return

    try:
        provider = LLMProvider()
        res = provider.complete(
            "Trả về đúng một từ: OK",
            tier="cheap",
            system="Trả lời thật ngắn.",
            agent="check_config",
            purpose="kiểm tra API key còn dùng được",
        )
    except Exception as exc:                      # noqa: BLE001 - báo lại nguyên văn cho người dùng
        check.add(FAIL, "gọi LLM thất bại", f"{type(exc).__name__}: {str(exc)[:200]}")
        return

    usage = res.usage
    check.add(OK, "gọi LLM thật thành công",
              f"trả về {res.text.strip()[:30]!r} · {usage.total_tokens} token · "
              f"${usage.cost_usd:.6f} · {usage.latency_s:.2f}s")

    # Tier strong dùng model khác, phải kiểm riêng vì free tier hay chặn model mạnh
    try:
        res2 = provider.complete(
            "Trả về đúng một từ: OK", tier="strong",
            system="Trả lời thật ngắn.", agent="check_config",
            purpose="kiểm tra model tier strong",
        )
        check.add(OK, f"model tier strong dùng được",
                  f"{config.model_for('strong')} · ${res2.usage.cost_usd:.6f}")
    except Exception as exc:                      # noqa: BLE001
        check.add(FAIL, f"model tier strong KHÔNG dùng được",
                  f"{config.model_for('strong')} · {str(exc)[:160]}")


# ============================================================
# 3. Nhà cung cấp tìm kiếm
# ============================================================

def check_search(check: Check, call_api: bool) -> None:
    safe_print("\n[3] Nhà cung cấp tìm kiếm")

    from module_1.services.search_client import SearchClient, SearchConfig, SearchError

    try:
        config = SearchConfig.from_env()
    except SearchError as exc:
        check.add(FAIL, "cấu hình search không hợp lệ", str(exc)[:140])
        return

    check.add(OK, "cấu hình search đọc được",
              f"provider={config.provider} max_results={config.max_results} "
              f"region={config.region}")

    needs_key = config.provider in ("tavily", "serper")
    key = config.api_key or ""

    if needs_key and not key:
        check.add(FAIL, f"{config.provider} cần SEARCH_API_KEY nhưng đang trống",
                  "dán key vào module_1/.env")
        return
    if needs_key and is_placeholder(key):
        check.add(FAIL, "SEARCH_API_KEY vẫn là giá trị giữ chỗ",
                  f"mở module_1/.env, thay {key} bằng key Tavily thật")
        return
    if needs_key:
        check.add(OK, f"SEARCH_API_KEY có giá trị", mask(key))

    if config.provider == "mock":
        check.add(WARN, "SEARCH_PROVIDER=mock", "kết quả giả lập, không gọi mạng")
        return
    if not call_api:
        check.add(WARN, "bỏ qua gọi thử search", "chạy lại không có --no-net để kiểm")
        return

    client = SearchClient(config)
    query = "điện thoại pin trâu dưới 25 triệu"
    results = client.search(query, max_results=5)

    if not results:
        check.add(FAIL, f"{config.provider} không trả kết quả nào",
                  f"lỗi={client.stats['errors']} — key sai, hết hạn mức, hoặc bị chặn")
        return

    domains = ", ".join(sorted({r.domain for r in results}))
    check.add(OK, f"{config.provider} trả {len(results)} kết quả thật", domains[:120])
    for r in results[:5]:
        safe_print(f"        #{r.rank} [{r.domain}] {r.title[:62]}")


# ============================================================
# 4. OpenClaw (không bắt buộc)
# ============================================================

def check_openclaw(check: Check, call_api: bool) -> None:
    safe_print("\n[4] OpenClaw (tuỳ chọn — chỉ cần cho trang dựng bằng JavaScript)")

    mode = (os.getenv("OPENCLAW_MODE") or "live").strip().lower()
    if mode == "mock":
        check.add(WARN, "OPENCLAW_MODE=mock", "trả trang giả lập")
        return
    if not call_api:
        check.add(WARN, "bỏ qua kiểm OpenClaw", "")
        return

    from module_1.services.openclaw_client import OpenClawClient, OpenClawConfig

    import dataclasses

    try:
        # Phải đi qua from_env(): chỉ nó đọc token từ OPENCLAW_GATEWAY_TOKEN
        # hoặc từ file ~/.openclaw_gateway_token.txt. Bản trước dựng thẳng
        # OpenClawConfig(...) nên token LUÔN rỗng — mục này báo "Chưa có token
        # gateway" ngay cả khi file token có sẵn và gateway đang chạy, tức là
        # nó không bao giờ có thể báo đạt. Tìm ra 27/11/2026.
        config = dataclasses.replace(OpenClawConfig.from_env(), verbose=False,
                                     timeout_s=8, max_retries=0)
        client = OpenClawClient(config)
        token = "có" if client.config.token else "KHÔNG CÓ"
        if not client.config.token:
            check.add(WARN, "chưa có token gateway OpenClaw",
                      "đặt OPENCLAW_GATEWAY_TOKEN hoặc tạo file "
                      "~/.openclaw_gateway_token.txt (hệ thống vẫn chạy được bằng httpx)")
            return
        client.navigate("https://example.com")
        check.add(OK, "gateway OpenClaw phản hồi", f"token={token}")
    except Exception as exc:                      # noqa: BLE001
        check.add(WARN, "gateway OpenClaw không chạy",
                  f"{str(exc)[:120]} · bật bằng: openclaw gateway --port 18789 "
                  f"(hệ thống vẫn chạy được bằng httpx)")


# ============================================================
# 5. Tuân thủ khi cào trang
# ============================================================

def check_fetch_policy(check: Check) -> None:
    safe_print("\n[5] Tuân thủ khi cào trang")

    respect = (os.getenv("RESPECT_ROBOTS") or "true").strip().lower()
    delay = os.getenv("FETCH_DELAY_S") or "1.5"
    on_error = (os.getenv("ROBOTS_ON_ERROR") or "allow").strip().lower()

    if respect in ("false", "0", "no"):
        check.add(FAIL, "RESPECT_ROBOTS=false",
                  "chạy thật mà bỏ qua robots.txt là vi phạm đề cương mục 8")
    else:
        check.add(OK, "RESPECT_ROBOTS=true", "kiểm robots.txt trước mỗi lần đọc trang")

    try:
        if float(delay) <= 0:
            check.add(WARN, f"FETCH_DELAY_S={delay}", "không giãn nhịp, dễ bị chặn IP")
        else:
            check.add(OK, f"FETCH_DELAY_S={delay}", "giãn nhịp theo từng domain")
    except ValueError:
        check.add(FAIL, f"FETCH_DELAY_S={delay} không phải số", "")

    check.add(OK, f"ROBOTS_ON_ERROR={on_error}",
              "deny là đúng RFC 9309 hơn, allow thì bền hơn khi mạng lỗi")


# ============================================================
# Webhook (B3.3)
# ============================================================

def check_webhook(check: Check) -> None:
    """
    Kiểm cấu hình webhook. KHÔNG gọi mạng và KHÔNG in secret.

    Lỗi im lặng mà mục này nhắm tới: đặt WEBHOOK_URL nhưng quên
    WEBHOOK_SECRET. Khi đó gói tin gửi đi KHÔNG KÝ, nên bên nhận không có cách
    nào biết nó đến từ Module 1 — ai biết URL cũng đẩy được dữ liệu giả vào
    Module 2. Mọi thứ vẫn "chạy", nên không ai phát hiện.
    """
    safe_print("\n[6] Webhook (tuỳ chọn — thay cho việc Module 2 phải poll)")

    from module_1.services.webhook import ALL_EVENTS, WebhookConfig

    config = WebhookConfig.from_env()

    if not config.enabled:
        check.add(WARN, f"webhook tắt (mode={config.mode})",
                  "Module 2 sẽ phải poll GET /v1/research/{id}; "
                  "đặt WEBHOOK_URL để bật")
        return

    if config.mode == "mock":
        check.add(OK, "WEBHOOK_MODE=mock", "không ra mạng, vẫn ghi nhật ký")
    else:
        check.add(OK, f"WEBHOOK_URL -> {config.describe()['url_host']}",
                  "chỉ in host, không in đường dẫn (URL thường chứa token)")

    if config.secret:
        check.add(OK, f"WEBHOOK_SECRET đã đặt ({len(config.secret)} ký tự)",
                  "gói tin được ký HMAC-SHA256 trên timestamp.body")
        if len(config.secret) < 16:
            check.add(WARN, "WEBHOOK_SECRET ngắn hơn 16 ký tự",
                      "dễ dò; sinh bằng secrets.token_urlsafe(32)")
    else:
        check.add(FAIL, "WEBHOOK_SECRET để trống nhưng webhook đang BẬT",
                  "gói tin gửi đi KHÔNG KÝ — bên nhận không biết nó đến từ đâu, "
                  "ai biết URL cũng gửi được dữ liệu giả vào Module 2")

    unknown = [e for e in config.events if e not in ALL_EVENTS]
    if unknown:
        check.add(FAIL, f"WEBHOOK_EVENTS có sự kiện lạ: {unknown}",
                  f"chỉ nhận: {', '.join(ALL_EVENTS)}")
    else:
        check.add(OK, f"{len(config.events)}/{len(ALL_EVENTS)} sự kiện đăng ký",
                  ", ".join(config.events))

    if config.mode == "live" and config.url.startswith("http://") \
            and "localhost" not in config.url and "127.0.0.1" not in config.url:
        check.add(WARN, "WEBHOOK_URL dùng http:// (không phải https)",
                  "gói tin đi qua mạng dưới dạng chữ rõ; chữ ký chống sửa đổi "
                  "nhưng KHÔNG chống đọc")

    if config.max_attempts < 2:
        check.add(WARN, f"WEBHOOK_MAX_ATTEMPTS={config.max_attempts}",
                  "không thử lại thì bên nhận chỉ cần sập 1 giây là mất sự kiện")


# ============================================================

def main() -> int:
    parser = argparse.ArgumentParser(description="Kiểm tra cấu hình Module 1")
    parser.add_argument("--no-llm", action="store_true", help="không gọi thử LLM")
    parser.add_argument("--no-net", action="store_true", help="không gọi mạng gì cả")
    args = parser.parse_args()

    enable_utf8_console()
    safe_print("=" * 72)
    safe_print("Module 1 — kiểm tra cấu hình (không in API key ra màn hình)")
    safe_print("=" * 72)

    check = Check()
    check_env_file(check)
    check_llm(check, call_api=not (args.no_llm or args.no_net))
    check_search(check, call_api=not args.no_net)
    check_openclaw(check, call_api=not args.no_net)
    check_fetch_policy(check)
    check_webhook(check)

    safe_print("\n" + "=" * 72)
    total = len(check.rows)
    safe_print(f"Tổng: {total} mục kiểm · {check.failed} lỗi · {check.warned} lưu ý")

    if check.failed:
        safe_print("\nCần sửa:")
        for status, name, detail in check.rows:
            if status == FAIL:
                safe_print(f"  - {name}" + (f": {detail}" if detail else ""))
    else:
        safe_print("Cấu hình dùng được. Chạy thật: "
                   "python module_1\\scripts\\run_research.py")
    safe_print("=" * 72)

    return 1 if check.failed else 0


if __name__ == "__main__":
    sys.exit(main())
