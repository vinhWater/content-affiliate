"""
So sánh các nhà cung cấp tìm kiếm trên cùng một bộ truy vấn
============================================================

    python module_1\\scripts\\compare_search.py
    python module_1\\scripts\\compare_search.py --providers duckduckgo tavily
    python module_1\\scripts\\compare_search.py --out module_1/eval/search_compare.md

Vì sao cần: đề cương không chỉ định dùng công cụ tìm kiếm nào, nên lựa chọn này
phải tự biện minh được. Script đo bằng số liệu thay vì cảm giác, và xuất ra
bảng Markdown dán thẳng vào luận văn.

Bốn chỉ số, chọn theo đúng việc mà SERP Analyst (B1.3) cần làm:

1. Số kết quả trả về — có đủ bài để phân tích không.
2. Số domain Việt Nam khác nhau — đối thủ thật trên SERP Việt, không phải
   trang nước ngoài hay trang tổng hợp rác.
3. Số bài đọc được dàn ý (H2/H3) — có kết quả mà không đọc được tiêu đề thì
   SERP Analyst vẫn không tìm ra khoảng trống nội dung.
4. Thời gian và chi phí mỗi truy vấn.

Chỉ số 3 là chỉ số quan trọng nhất và cũng là chỉ số hay bị bỏ qua: nó đo thứ
hệ thống thật sự dùng được, không phải thứ API hứa trả về.

Lưu ý: script gọi API thật và đọc trang thật nên tốn hạn mức tìm kiếm
(số truy vấn = số nhà cung cấp × số từ khoá). Không gọi LLM nên không tốn
tiền token.
"""

from __future__ import annotations

import argparse
import os
import pathlib
import statistics
import sys
import time
from dataclasses import dataclass, field
from typing import Dict, List

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import load_dotenv  # noqa: E402

load_dotenv(ROOT / "module_1" / ".env", override=False)

from module_1.llm import enable_utf8_console, safe_print  # noqa: E402
from module_1.services.fetch_policy import FetchPolicy  # noqa: E402
from module_1.services.search_client import SearchClient, SearchConfig  # noqa: E402

# Bộ từ khoá đại diện cho các loại chủ đề affiliate mà Module 1 phải xử lý
DEFAULT_QUERIES = [
    "điện thoại pin trâu dưới 25 triệu",
    "ghế công thái học dưới 5 triệu",
    "robot hút bụi loại nào tốt",
    "tai nghe chống ồn tầm giá 3 triệu",
]

# Domain Việt Nam = có .vn, hoặc là báo/diễn đàn Việt quen biết
VN_HINTS = (".vn", "vnexpress", "voz", "tinhte", "genk")

# Số bài đầu mỗi truy vấn sẽ thử đọc dàn ý — đúng như SERP Analyst làm
READ_TOP_N = 3


#  Truy vấn dùng cho phép đo độ bền: đây là dạng câu mà Gap-filling Researcher
#  (B1.4) tự sinh ra khi thiếu bằng chứng — nhiều truy vấn liên tiếp trong một
#  phiên, đúng kiểu làm nhà cung cấp tìm kiếm bật giới hạn nhịp.
STRESS_QUERIES = [
    "tai nghe chống ồn review người dùng thật",
    "ghế công thái học nhược điểm sau 1 năm sử dụng",
    "robot hút bụi có nên mua không trải nghiệm",
    "điện thoại pin trâu đánh giá sau 6 tháng",
    "máy lọc không khí review thật sự hữu ích",
    "bàn nâng hạ điện có bền không người dùng kể",
]


@dataclass
class StressResult:
    provider: str
    attempted: int = 0
    succeeded: int = 0
    results: int = 0
    elapsed_s: float = 0.0
    first_empty_at: int = 0      # truy vấn thứ mấy bắt đầu trả rỗng, 0 = không có

    @property
    def success_pct(self) -> float:
        if not self.attempted:
            return 0.0
        return round(self.succeeded * 100.0 / self.attempted, 1)


@dataclass
class ProviderStats:
    provider: str
    queries: int = 0
    results_total: int = 0
    vn_domains: set = field(default_factory=set)
    all_domains: set = field(default_factory=set)
    pages_tried: int = 0
    pages_readable: int = 0
    headings_total: int = 0
    blocked_by_robots: int = 0
    errors: int = 0
    latencies: List[float] = field(default_factory=list)

    @property
    def avg_results(self) -> float:
        return round(self.results_total / self.queries, 1) if self.queries else 0.0

    @property
    def avg_latency(self) -> float:
        return round(statistics.mean(self.latencies), 2) if self.latencies else 0.0

    @property
    def readable_pct(self) -> float:
        if not self.pages_tried:
            return 0.0
        return round(self.pages_readable * 100.0 / self.pages_tried, 1)

    @property
    def avg_headings(self) -> float:
        if not self.pages_readable:
            return 0.0
        return round(self.headings_total / self.pages_readable, 1)


def is_vn(domain: str) -> bool:
    return any(hint in domain for hint in VN_HINTS)


def read_outline(url: str, policy: FetchPolicy) -> tuple[int, str]:
    """
    Thử đọc dàn ý (H1/H2/H3) của một bài đối thủ.

    Trả `(số_heading, trạng_thái)`. Dùng đúng đường mà SERP Analyst dùng:
    kiểm robots.txt trước, rồi tải bằng httpx.
    """
    import httpx
    from bs4 import BeautifulSoup

    allowed, reason = policy.check(url)
    if not allowed:
        return 0, "robots_block"

    policy.wait(url)
    try:
        resp = httpx.get(
            url, timeout=20, follow_redirects=True,
            headers={"User-Agent": policy.config.user_agent},
        )
        if resp.status_code != 200:
            return 0, f"http_{resp.status_code}"
        soup = BeautifulSoup(resp.text, "lxml")
        headings = [
            h.get_text(" ", strip=True)
            for h in soup.find_all(["h1", "h2", "h3"])
            if h.get_text(strip=True)
        ]
        return len(headings), "ok" if headings else "no_heading"
    except Exception as exc:                      # noqa: BLE001
        return 0, type(exc).__name__


def run_provider(provider: str, queries: List[str], read_pages: bool) -> ProviderStats:
    stats = ProviderStats(provider=provider)
    api_key = os.getenv("SEARCH_API_KEY") if provider in ("tavily", "serper") else None

    client = SearchClient(SearchConfig(
        provider=provider, api_key=api_key, max_results=8, verbose=False,
    ))
    # FetchPolicy tự đọc cấu hình robots/nhịp từ môi trường
    policy = FetchPolicy()

    safe_print(f"\n{'=' * 72}\n{provider.upper()}\n{'=' * 72}")

    for query in queries:
        stats.queries += 1
        started = time.perf_counter()
        results = client.search(query, max_results=8)
        stats.latencies.append(time.perf_counter() - started)

        if not results:
            stats.errors += 1
            safe_print(f"  \"{query[:48]}\" -> KHÔNG CÓ KẾT QUẢ")
            continue

        stats.results_total += len(results)
        for r in results:
            stats.all_domains.add(r.domain)
            if is_vn(r.domain):
                stats.vn_domains.add(r.domain)

        vn_count = sum(1 for r in results if is_vn(r.domain))
        safe_print(f"  \"{query[:48]}\" -> {len(results)} kết quả, "
                   f"{vn_count} domain VN, {stats.latencies[-1]:.2f}s")

        if not read_pages:
            continue

        for r in results[:READ_TOP_N]:
            stats.pages_tried += 1
            count, status = read_outline(r.url, policy)
            if status == "robots_block":
                stats.blocked_by_robots += 1
            if count:
                stats.pages_readable += 1
                stats.headings_total += count
            safe_print(f"      [{r.domain:<22}] {count:>3} heading · {status}")

    return stats


def run_stress(provider: str, count: int, delay_s: float) -> StressResult:
    """
    Gọi nhiều truy vấn liên tiếp để xem nhà cung cấp có bật giới hạn nhịp không.

    Đây là phép đo quan trọng nhất đối với Module 1: một brief cần 4–8 truy vấn
    (SERP Analyst cộng vòng lặp Gap-filling), còn B4.1 phải sinh 20 brief liên
    tiếp. Nhà cung cấp nào trả rỗng giữa phiên sẽ làm vòng lặp Gap-filling dừng
    sớm với `no_new_source_found`, và brief mất phần phân tích đối thủ.
    """
    out = StressResult(provider=provider)
    api_key = os.getenv("SEARCH_API_KEY") if provider in ("tavily", "serper") else None
    queries = (STRESS_QUERIES * ((count // len(STRESS_QUERIES)) + 1))[:count]

    safe_print(f"\n  {provider}: {count} truy vấn liên tiếp, nghỉ {delay_s}s giữa mỗi lần")
    started = time.perf_counter()

    for idx, query in enumerate(queries, start=1):
        # Client mới mỗi lần để không ăn cache nội bộ
        client = SearchClient(SearchConfig(
            provider=provider, api_key=api_key, max_results=6, verbose=False,
        ))
        results = client.search(query, max_results=6)
        out.attempted += 1
        if results:
            out.succeeded += 1
            out.results += len(results)
        elif not out.first_empty_at:
            out.first_empty_at = idx
        safe_print(f"      #{idx:<2} {len(results):>2} kết quả  {query[:46]}")
        if idx < count:
            time.sleep(delay_s)

    out.elapsed_s = round(time.perf_counter() - started, 1)
    return out


def markdown_table(
    all_stats: List[ProviderStats],
    queries: List[str],
    stress: List[StressResult] | None = None,
) -> str:
    lines = [
        "# So sánh nhà cung cấp tìm kiếm cho SERP Analyst (Module 1)",
        "",
        f"Đo ngày {time.strftime('%d/%m/%Y')} · {len(queries)} từ khoá affiliate · "
        f"đọc dàn ý {READ_TOP_N} bài đầu mỗi từ khoá · không gọi LLM nên không tốn token.",
        "",
        "Từ khoá dùng để đo:",
        "",
    ]
    lines += [f"{i}. {q}" for i, q in enumerate(queries, start=1)]
    lines += [
        "",
        "| Chỉ số | " + " | ".join(s.provider for s in all_stats) + " |",
        "|---|" + "---|" * len(all_stats),
    ]

    rows = [
        ("Kết quả trung bình mỗi truy vấn", lambda s: f"{s.avg_results}"),
        ("Truy vấn không ra kết quả", lambda s: f"{s.errors}/{s.queries}"),
        ("Domain khác nhau (tổng)", lambda s: f"{len(s.all_domains)}"),
        ("Domain Việt Nam khác nhau", lambda s: f"{len(s.vn_domains)}"),
        ("Bài thử đọc dàn ý", lambda s: f"{s.pages_tried}"),
        ("Bài đọc được dàn ý", lambda s: f"{s.pages_readable} ({s.readable_pct}%)"),
        ("Heading trung bình mỗi bài đọc được", lambda s: f"{s.avg_headings}"),
        ("Bị robots.txt chặn", lambda s: f"{s.blocked_by_robots}"),
        ("Thời gian trung bình mỗi truy vấn", lambda s: f"{s.avg_latency}s"),
    ]
    for label, fn in rows:
        lines.append(f"| {label} | " + " | ".join(fn(s) for s in all_stats) + " |")

    lines += ["", "## Domain Việt Nam tìm được", ""]
    for s in all_stats:
        found = ", ".join(sorted(s.vn_domains)) or "(không có)"
        lines.append(f"- **{s.provider}**: {found}")

    if stress:
        lines += [
            "",
            "## Độ bền khi gọi nhiều truy vấn liên tiếp",
            "",
            "Đây là phép đo quyết định. Một brief cần 4–8 truy vấn (SERP Analyst cộng "
            "vòng lặp Gap-filling), và B4.1 phải sinh 20 brief liên tiếp.",
            "",
            "| Nhà cung cấp | Truy vấn thành công | Tổng kết quả | Bắt đầu trả rỗng từ truy vấn thứ | Thời gian |",
            "|---|---|---|---|---|",
        ]
        for s in stress:
            first = str(s.first_empty_at) if s.first_empty_at else "không trả rỗng"
            lines.append(
                f"| {s.provider} | {s.succeeded}/{s.attempted} ({s.success_pct}%) | "
                f"{s.results} | {first} | {s.elapsed_s}s |"
            )

    lines += [
        "",
        "## Cách đọc bảng này",
        "",
        "Chỉ số quan trọng nhất **không phải** số kết quả trả về, mà là **độ bền khi "
        "gọi liên tiếp**. Nhà cung cấp nào trả rỗng giữa phiên sẽ làm vòng lặp "
        "Gap-filling (B1.4) dừng sớm với `no_new_source_found`, và brief mất hẳn phần "
        "phân tích đối thủ — dù những truy vấn đầu tiên vẫn chạy tốt.",
        "",
        "Chỉ số quan trọng thứ hai là **số bài đọc được dàn ý**, không phải số kết quả. "
        "SERP Analyst cần tiêu đề H2/H3 của bài đối thủ để tìm khoảng trống nội dung; "
        "một kết quả không đọc được dàn ý thì không dùng được, dù API có trả về nó.",
        "",
        "Lưu ý khi đọc số của DuckDuckGo: nó dùng trang HTML không chính thức "
        "(`html.duckduckgo.com/html/`), không phải API có hợp đồng. Kết quả vì thế "
        "phụ thuộc vào markup trang và vào việc IP của mình có đang bị giới hạn nhịp "
        "hay không, nên hai lần đo cách nhau vài phút có thể cho số rất khác nhau.",
    ]
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(description="So sánh nhà cung cấp tìm kiếm")
    parser.add_argument("--providers", nargs="+", default=["duckduckgo", "tavily"])
    parser.add_argument("--queries", nargs="+", default=None)
    parser.add_argument("--no-read", action="store_true",
                        help="không đọc trang đối thủ, chỉ đo kết quả tìm kiếm")
    parser.add_argument("--stress", type=int, default=6,
                        help="số truy vấn liên tiếp để đo độ bền (0 = bỏ qua)")
    parser.add_argument("--stress-delay", type=float, default=1.0,
                        help="nghỉ bao nhiêu giây giữa các truy vấn khi đo độ bền")
    parser.add_argument("--out", default="module_1/eval/search_compare.md")
    args = parser.parse_args()

    enable_utf8_console()
    queries = args.queries or DEFAULT_QUERIES

    safe_print("=" * 72)
    safe_print("So sánh nhà cung cấp tìm kiếm — gọi API thật, đọc trang thật")
    safe_print("=" * 72)
    safe_print(f"Nhà cung cấp : {', '.join(args.providers)}")
    safe_print(f"Từ khoá      : {len(queries)}")
    safe_print(f"Tổng truy vấn: {len(args.providers) * len(queries)}")

    all_stats = [run_provider(p, queries, not args.no_read) for p in args.providers]

    stress: List[StressResult] = []
    if args.stress > 0:
        safe_print(f"\n{'=' * 72}\nĐỘ BỀN KHI GỌI LIÊN TIẾP\n{'=' * 72}")
        stress = [run_stress(p, args.stress, args.stress_delay) for p in args.providers]

    report = markdown_table(all_stats, queries, stress)
    safe_print("\n" + report)

    out = ROOT / args.out
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report + "\n", encoding="utf-8")
    safe_print(f"\nĐã ghi báo cáo ra: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
