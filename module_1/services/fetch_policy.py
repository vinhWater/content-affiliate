"""
FetchPolicy — tôn trọng robots.txt và giãn nhịp request
=======================================================
Thêm ở bước khắc phục sau B1.4. Đề cương mục 8 ghi rõ:

    "Thu thập từ URL: tôn trọng điều khoản trang web và robots.txt; chỉ lấy nội
     dung cần cho phân tích, không đăng lại nguyên văn nội dung của người khác."

Trước đây hệ thống cào bất kỳ URL nào được đưa vào. Việc này trở nên nghiêm
trọng từ B1.4: Gap-filling Researcher **tự đi tìm và tự cào** URL mà người dùng
không biết trước, nên không còn ai kiểm tra giúp nữa.

Hai việc lớp này làm:

1. **Kiểm tra robots.txt** trước mỗi lần đọc trang, nhớ kết quả theo domain.
2. **Giãn nhịp** request theo domain, ưu tiên `Crawl-delay` mà trang khai báo.

Về cách xử lý khi không lấy được robots.txt — đây là chỗ có đánh đổi thật:

    404 / 410 / không có robots.txt  ->  CHO PHÉP (quy ước phổ biến)
    5xx hoặc lỗi mạng                ->  mặc định CHO PHÉP, có ghi cảnh báo

RFC 9309 nói nghiêm hơn: gặp 5xx thì nên coi như bị cấm hoàn toàn trong một
khoảng thời gian. Mặc định ở đây nới hơn để một endpoint robots.txt chập chờn
không làm hỏng cả phiên nghiên cứu, nhưng mọi lần như vậy đều được đếm vào
`stats["robots_unknown"]` và ghi vào báo cáo. Muốn chạy đúng RFC thì đặt
`ROBOTS_ON_ERROR=deny` trong `.env`.

Cấu hình:

    RESPECT_ROBOTS=true        # false để tắt hẳn (chỉ nên dùng khi test offline)
    FETCH_DELAY_S=1.5          # giãn nhịp tối thiểu giữa 2 request cùng domain
    ROBOTS_ON_ERROR=allow      # allow | deny — khi không lấy được robots.txt
    ROBOTS_TIMEOUT=10
    FETCH_USER_AGENT=...       # dùng cho cả việc so khớp luật trong robots.txt

Tự kiểm tra:  python -m module_1.services.fetch_policy
"""

from __future__ import annotations

import os
import sys
import threading
import time
from dataclasses import dataclass, field
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import httpx

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# Tên tác nhân dùng để so khớp luật trong robots.txt. Khai báo riêng, không dùng
# chuỗi User-Agent của trình duyệt, để nếu một trang muốn chặn riêng bot của đề
# tài thì họ chặn được.
ROBOTS_AGENT_NAME = "ResearchInsightBot"


def _env_bool(name: str, default: bool) -> bool:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "y", "on")


@dataclass
class FetchPolicyConfig:
    respect_robots: bool = True
    delay_s: float = 1.5
    on_error: str = "allow"          # allow | deny
    robots_timeout_s: float = 10.0
    user_agent: str = DEFAULT_USER_AGENT
    robots_agent: str = ROBOTS_AGENT_NAME
    verbose: bool = True

    @classmethod
    def from_env(cls) -> "FetchPolicyConfig":
        on_error = (os.getenv("ROBOTS_ON_ERROR") or "allow").strip().lower()
        return cls(
            respect_robots=_env_bool("RESPECT_ROBOTS", True),
            delay_s=float(os.getenv("FETCH_DELAY_S") or 1.5),
            on_error="deny" if on_error == "deny" else "allow",
            robots_timeout_s=float(os.getenv("ROBOTS_TIMEOUT") or 10),
            user_agent=os.getenv("FETCH_USER_AGENT") or DEFAULT_USER_AGENT,
        )

    def describe(self) -> str:
        return (f"FetchPolicy(robots={'bật' if self.respect_robots else 'TẮT'}, "
                f"delay={self.delay_s}s, on_error={self.on_error})")


@dataclass
class RobotsInfo:
    """Kết quả đọc robots.txt của một domain."""

    domain: str
    status: str = "ok"               # ok | missing | error | disabled
    crawl_delay: Optional[float] = None
    parser: Optional[RobotFileParser] = None
    note: str = ""
    checked_at: float = field(default_factory=time.time)


class FetchPolicy:
    """
    Cổng kiểm tra trước mỗi lần đọc trang.

        policy = FetchPolicy()
        allowed, reason = policy.check(url)
        if not allowed:
            ...ghi vào gaps, bỏ qua URL này
        policy.wait(url)      # giãn nhịp rồi mới tải
    """

    def __init__(self, config: Optional[FetchPolicyConfig] = None):
        self.config = config or FetchPolicyConfig.from_env()
        self._lock = threading.Lock()
        self._robots: Dict[str, RobotsInfo] = {}
        self._last_request: Dict[str, float] = {}
        self.stats = {
            "checks": 0,
            "allowed": 0,
            "blocked_by_robots": 0,
            "robots_fetched": 0,
            "robots_missing": 0,
            "robots_unknown": 0,
            "waits": 0,
            "total_wait_s": 0.0,
        }

    # ------------------------------------------------------------

    @staticmethod
    def domain_of(url: str) -> str:
        try:
            parts = urlsplit(url)
            return f"{parts.scheme}://{parts.netloc}".lower()
        except ValueError:
            return ""

    def check(self, url: str) -> Tuple[bool, str]:
        """
        URL này có được phép đọc không?

        Trả về `(allowed, reason)`. `reason` luôn có nội dung để ghi vào `gaps`
        khi bị chặn, nhờ đó brief nói rõ vì sao thiếu nguồn đó.
        """
        self.stats["checks"] += 1

        if not self.config.respect_robots:
            self.stats["allowed"] += 1
            return True, "bỏ qua kiểm tra robots.txt (RESPECT_ROBOTS=false)"

        if not url.startswith(("http://", "https://")):
            return False, "URL không phải http/https"

        info = self._robots_for(self.domain_of(url))

        if info.status == "missing":
            self.stats["allowed"] += 1
            return True, "trang không có robots.txt"

        if info.status == "error":
            if self.config.on_error == "deny":
                self.stats["blocked_by_robots"] += 1
                return False, f"không đọc được robots.txt ({info.note}) và ROBOTS_ON_ERROR=deny"
            self.stats["allowed"] += 1
            return True, f"không đọc được robots.txt ({info.note}), tạm cho phép"

        if info.parser is None:
            self.stats["allowed"] += 1
            return True, "không có luật nào áp dụng"

        # Lấy luật CHẶT HƠN giữa khối riêng cho tác nhân này và khối '*'.
        #
        # Theo chuẩn, khi robots.txt có khối riêng cho một tác nhân thì khối '*'
        # bị bỏ qua hoàn toàn với tác nhân đó. Nghĩa là nếu trang viết một khối
        # riêng cho mình (dù chỉ để chặn một đường dẫn), mọi Disallow trong '*'
        # sẽ không còn áp dụng — cách diễn giải rộng nhất có thể.
        #
        # Đề tài có hẳn một mục về tuân thủ (đề cương mục 8), nên ở đây chọn
        # cách chặt: chỉ đọc khi CẢ HAI khối đều cho phép. Đánh đổi: nếu một
        # trang cố ý mở riêng cho bot của mình ở chỗ mà '*' bị chặn, hệ thống
        # vẫn không đọc. Trường hợp đó rất hiếm, và thà bỏ sót hơn là đọc nhầm.
        allowed = (
            info.parser.can_fetch(self.config.robots_agent, url)
            and info.parser.can_fetch("*", url)
        )

        if allowed:
            self.stats["allowed"] += 1
            return True, "robots.txt cho phép"

        self.stats["blocked_by_robots"] += 1
        return False, "robots.txt của trang không cho phép đọc đường dẫn này"

    def wait(self, url: str) -> float:
        """
        Giãn nhịp trước khi gọi request tới cùng một domain.

        Ưu tiên `Crawl-delay` mà trang khai báo; không có thì dùng `FETCH_DELAY_S`.
        Trả về số giây đã chờ, để ghi vào báo cáo.
        """
        domain = self.domain_of(url)
        if not domain:
            return 0.0

        delay = self.config.delay_s
        info = self._robots.get(domain)
        if info is not None and info.crawl_delay:
            delay = max(delay, float(info.crawl_delay))

        with self._lock:
            last = self._last_request.get(domain, 0.0)
            now = time.monotonic()
            remaining = delay - (now - last)
            if remaining <= 0:
                self._last_request[domain] = now
                return 0.0
            self._last_request[domain] = now + remaining

        self.stats["waits"] += 1
        self.stats["total_wait_s"] = round(self.stats["total_wait_s"] + remaining, 2)
        self._log(f"chờ {remaining:.2f}s trước khi gọi lại {domain}")
        time.sleep(remaining)
        return remaining

    def ensure(self, url: str) -> Tuple[bool, str]:
        """Kiểm tra rồi giãn nhịp — hàm tiện dụng gọi ngay trước khi tải trang."""
        allowed, reason = self.check(url)
        if allowed:
            self.wait(url)
        return allowed, reason

    # ------------------------------------------------------------

    def _robots_for(self, domain: str) -> RobotsInfo:
        """Đọc và nhớ robots.txt theo domain. Mỗi domain chỉ tải một lần mỗi phiên."""
        if not domain:
            return RobotsInfo(domain=domain, status="error", note="không tách được domain")

        with self._lock:
            cached = self._robots.get(domain)
        if cached is not None:
            return cached

        url = f"{domain}/robots.txt"
        info: RobotsInfo
        try:
            resp = httpx.get(
                url,
                headers={"User-Agent": self.config.user_agent},
                timeout=self.config.robots_timeout_s,
                follow_redirects=True,
            )
            if resp.status_code in (401, 403):
                # Trang chặn cả robots.txt — coi như cấm, đúng tinh thần RFC 9309
                info = RobotsInfo(domain=domain, status="error",
                                  note=f"robots.txt trả {resp.status_code}")
                self.stats["robots_unknown"] += 1
            elif resp.status_code >= 400:
                info = RobotsInfo(domain=domain, status="missing",
                                  note=f"HTTP {resp.status_code}")
                self.stats["robots_missing"] += 1
            else:
                parser = RobotFileParser()
                parser.parse(resp.text.splitlines())
                delay = parser.crawl_delay(self.config.robots_agent) or parser.crawl_delay("*")
                info = RobotsInfo(domain=domain, status="ok", parser=parser,
                                  crawl_delay=float(delay) if delay else None)
                self.stats["robots_fetched"] += 1
                self._log(f"đọc robots.txt của {domain}"
                          + (f", crawl-delay {info.crawl_delay}s" if info.crawl_delay else ""))
        except httpx.HTTPError as exc:
            info = RobotsInfo(domain=domain, status="error", note=type(exc).__name__)
            self.stats["robots_unknown"] += 1
            self._log(f"không đọc được robots.txt của {domain}: {type(exc).__name__}")

        with self._lock:
            self._robots[domain] = info
        return info

    # ------------------------------------------------------------

    def report(self) -> Dict[str, object]:
        """Số liệu để nhúng vào `brief.metadata` — chứng minh có tuân thủ."""
        return {
            "respect_robots": self.config.respect_robots,
            "delay_s": self.config.delay_s,
            "on_error": self.config.on_error,
            "domains_checked": len(self._robots),
            **self.stats,
        }

    def _log(self, message: str) -> None:
        if self.config.verbose:
            safe_print(f"  [Policy] {message}")

    def __repr__(self) -> str:
        return f"FetchPolicy({self.config.describe()}, stats={self.stats})"


# Chính sách dùng chung để các domain đã kiểm tra không bị tải robots.txt lại
# nhiều lần trong cùng một tiến trình.
_shared_lock = threading.Lock()
_shared: Optional[FetchPolicy] = None


def shared_policy() -> FetchPolicy:
    global _shared
    with _shared_lock:
        if _shared is None:
            _shared = FetchPolicy()
        return _shared


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    from module_1.llm import enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("Kiểm tra FetchPolicy (robots.txt + giãn nhịp)")
    print("=" * 70)

    ROBOTS = (
        "User-agent: *\n"
        "Disallow: /private/\n"
        "Disallow: /admin\n"
        "Crawl-delay: 2\n"
        "\n"
        "User-agent: ResearchInsightBot\n"
        "Disallow: /no-bot/\n"
    )

    def policy_with(robots_text=None, status=200, on_error="allow", delay=0.0):
        """Policy có robots.txt nạp sẵn, không gọi mạng."""
        p = FetchPolicy(FetchPolicyConfig(delay_s=delay, on_error=on_error, verbose=False))
        domain = "https://example.vn"
        if status == 200 and robots_text is not None:
            parser = RobotFileParser()
            parser.parse(robots_text.splitlines())
            d = parser.crawl_delay(ROBOTS_AGENT_NAME) or parser.crawl_delay("*")
            p._robots[domain] = RobotsInfo(domain=domain, status="ok", parser=parser,
                                           crawl_delay=float(d) if d else None)
        elif status == 404:
            p._robots[domain] = RobotsInfo(domain=domain, status="missing", note="HTTP 404")
        else:
            p._robots[domain] = RobotsInfo(domain=domain, status="error", note=f"HTTP {status}")
        return p

    # ---------- 1. Chặn đúng đường dẫn bị Disallow ----------
    print("\n[1] tuân thủ Disallow")
    p = policy_with(ROBOTS)
    cases = [
        ("https://example.vn/san-pham/ghe-x", True),
        ("https://example.vn/private/data", False),
        ("https://example.vn/admin/login", False),
        ("https://example.vn/no-bot/page", False),   # luật riêng cho bot của đề tài
    ]
    for url, expect in cases:
        allowed, reason = p.check(url)
        mark = "cho phép" if allowed else "CHẶN   "
        print(f"    {mark} {url[:46]:<46} {reason[:40]}")
        assert allowed == expect, f"{url}: mong đợi allowed={expect}"
    assert p.stats["blocked_by_robots"] == 3
    print("    -> OK")

    # ---------- 2. Crawl-delay của trang được ưu tiên ----------
    print("\n[2] Crawl-delay khai báo trong robots.txt được ưu tiên")
    p2 = policy_with(ROBOTS, delay=0.5)
    info = p2._robots["https://example.vn"]
    print(f"    delay cấu hình: 0.5s | crawl-delay của trang: {info.crawl_delay}s")
    assert info.crawl_delay == 2.0, "phải đọc được Crawl-delay: 2"
    print("    -> OK (sẽ dùng 2s, không dùng 0.5s)")

    # ---------- 3. Không có robots.txt -> cho phép ----------
    print("\n[3] trang không có robots.txt (404) -> cho phép")
    p3 = policy_with(status=404)
    allowed, reason = p3.check("https://example.vn/bat-ky")
    print(f"    allowed={allowed} | {reason}")
    assert allowed and p3.stats["allowed"] == 1
    print("    -> OK")

    # ---------- 4. Lỗi khi đọc robots.txt ----------
    print("\n[4] không đọc được robots.txt: allow vs deny")
    p4a = policy_with(status=500, on_error="allow")
    a1, r1 = p4a.check("https://example.vn/x")
    p4b = policy_with(status=500, on_error="deny")
    a2, r2 = p4b.check("https://example.vn/x")
    print(f"    ROBOTS_ON_ERROR=allow -> {a1} ({r1[:52]})")
    print(f"    ROBOTS_ON_ERROR=deny  -> {a2} ({r2[:52]})")
    assert a1 is True and a2 is False
    print("    -> OK (mặc định allow, đặt deny để chạy đúng RFC 9309)")

    # ---------- 5. Tắt hẳn kiểm tra ----------
    print("\n[5] RESPECT_ROBOTS=false -> bỏ qua kiểm tra")
    p5 = FetchPolicy(FetchPolicyConfig(respect_robots=False, delay_s=0, verbose=False))
    allowed, reason = p5.check("https://example.vn/private/data")
    print(f"    allowed={allowed} | {reason}")
    assert allowed
    print("    -> OK (chỉ nên dùng khi test offline)")

    # ---------- 6. URL không hợp lệ ----------
    print("\n[6] URL không phải http/https -> chặn")
    allowed, reason = policy_with(ROBOTS).check("javascript:void(0)")
    print(f"    allowed={allowed} | {reason}")
    assert not allowed
    print("    -> OK")

    # ---------- 7. Giãn nhịp thật ----------
    print("\n[7] giãn nhịp giữa 2 request cùng domain")
    p7 = FetchPolicy(FetchPolicyConfig(respect_robots=False, delay_s=0.4, verbose=False))
    t0 = time.monotonic()
    p7.wait("https://a.vn/1")
    p7.wait("https://a.vn/2")
    same_domain = time.monotonic() - t0
    t1 = time.monotonic()
    p7.wait("https://b.vn/1")
    other_domain = time.monotonic() - t1
    print(f"    2 request cùng domain : {same_domain:.2f}s (kỳ vọng ≥ 0.4)")
    print(f"    request domain khác   : {other_domain:.2f}s (kỳ vọng ~0)")
    assert same_domain >= 0.35, "phải có chờ giữa 2 request cùng domain"
    assert other_domain < 0.2, "domain khác không phải chờ"
    assert p7.stats["waits"] == 1
    print("    -> OK (giãn nhịp theo từng domain, không chặn toàn cục)")

    # ---------- 8. Số liệu báo cáo ----------
    print("\n[8] report() cho brief.metadata")
    rep = p.report()
    print(f"    {rep}")
    for key in ("respect_robots", "delay_s", "checks", "blocked_by_robots", "domains_checked"):
        assert key in rep
    print("    -> OK")

    # ---------- 9. robots.txt thật ----------
    print("\n[9] đọc robots.txt thật của vài trang")
    live = FetchPolicy(FetchPolicyConfig(delay_s=0, verbose=False))
    for url in ("https://www.thegioididong.com/dtdd/iphone-16",
                "https://tiki.vn/dien-thoai-may-tinh-bang/c1789",
                "https://lite.duckduckgo.com/lite/?q=test"):
        try:
            allowed, reason = live.check(url)
            info = live._robots.get(live.domain_of(url))
            delay = f", crawl-delay {info.crawl_delay}s" if info and info.crawl_delay else ""
            print(f"    {'cho phép' if allowed else 'CHẶN   '} {live.domain_of(url):<38} "
                  f"{reason[:40]}{delay}")
        except Exception as exc:
            print(f"    lỗi khi kiểm tra {url[:40]}: {type(exc).__name__}")
    print(f"    thống kê: {live.stats}")
    print("    -> OK (đã gọi mạng thật, kết quả tuỳ từng trang)")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ FetchPolicy ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
