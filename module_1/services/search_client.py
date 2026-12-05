"""
SearchClient — tìm kiếm web cho SERP Analyst và Gap-filling Researcher
======================================================================
Bước B1.3. Dùng chung cho B1.4.

Ba nhà cung cấp, đổi bằng một biến môi trường:

    duckduckgo  KHÔNG cần key, miễn phí. Mặc định. Chất lượng kém hơn, và vì
                dùng trang HTML không chính thức nên có thể thay đổi bất ngờ.
    tavily      Có free tier, thiết kế riêng cho agent, kết quả sạch nhất.
    serper      Rẻ, trả kết quả Google thật.

Cấu hình trong `module_1/.env`:

    SEARCH_PROVIDER=duckduckgo      # duckduckgo | tavily | serper | mock
    SEARCH_API_KEY=                 # tavily/serper mới cần
    SEARCH_MAX_RESULTS=8

Có cache theo (provider, truy vấn) nên cùng một truy vấn trong một phiên không
gọi mạng hai lần — yêu cầu tiết kiệm chi phí ở README mục 4.4.

Tự kiểm tra:  python -m module_1.services.search_client
"""

from __future__ import annotations

import hashlib
import os
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
from urllib.parse import quote_plus, unquote, urlparse

import httpx

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print

PROVIDERS = ("duckduckgo", "tavily", "serper", "mock")

# Những domain không phải nội dung đối thủ thật — bỏ khi phân tích SERP
_SKIP_DOMAINS = (
    "youtube.com", "facebook.com", "tiktok.com", "pinterest.com",
    "duckduckgo.com", "google.com", "bing.com",
)


class SearchError(RuntimeError):
    """Lỗi khi gọi dịch vụ tìm kiếm."""


@dataclass
class SearchResult:
    title: str
    url: str
    snippet: str = ""
    rank: int = 0
    provider: str = ""

    @property
    def domain(self) -> str:
        try:
            return urlparse(self.url).netloc.lower().removeprefix("www.")
        except ValueError:
            return ""

    def to_dict(self) -> Dict[str, Any]:
        return {"title": self.title, "url": self.url, "snippet": self.snippet,
                "rank": self.rank, "domain": self.domain, "provider": self.provider}

    def __str__(self) -> str:
        return f"#{self.rank} [{self.domain}] {self.title[:60]}"


@dataclass
class SearchConfig:
    provider: str = "duckduckgo"
    api_key: Optional[str] = None
    max_results: int = 8
    timeout_s: float = 30.0
    region: str = "vn-vi"       # DuckDuckGo: ưu tiên kết quả tiếng Việt
    verbose: bool = True

    @classmethod
    def from_env(cls) -> "SearchConfig":
        provider = (os.getenv("SEARCH_PROVIDER") or "duckduckgo").strip().lower()
        if provider not in PROVIDERS:
            raise SearchError(
                f"SEARCH_PROVIDER='{provider}' không hợp lệ. Chọn: {', '.join(PROVIDERS)}"
            )
        return cls(
            provider=provider,
            api_key=os.getenv("SEARCH_API_KEY") or None,
            max_results=int(os.getenv("SEARCH_MAX_RESULTS") or 8),
            timeout_s=float(os.getenv("SEARCH_TIMEOUT") or 30),
            region=os.getenv("SEARCH_REGION") or "vn-vi",
        )

    def describe(self) -> str:
        return (f"SearchConfig(provider={self.provider}, "
                f"key={'có' if self.api_key else 'không cần/không có'}, "
                f"max_results={self.max_results})")


class SearchClient:
    """
    Cổng tìm kiếm duy nhất của Module 1.

        client = SearchClient()
        for r in client.search("ghế công thái học dưới 5 triệu"):
            print(r)
    """

    def __init__(self, config: Optional[SearchConfig] = None):
        self.config = config or SearchConfig.from_env()
        self._cache: Dict[str, List[SearchResult]] = {}
        self.stats = {"queries": 0, "cache_hits": 0, "errors": 0, "results": 0}

    # ------------------------------------------------------------

    @property
    def is_mock(self) -> bool:
        return self.config.provider == "mock"

    def search(self, query: str, max_results: Optional[int] = None) -> List[SearchResult]:
        """
        Tìm kiếm và trả danh sách kết quả đã lọc.

        Không ném lỗi khi nhà cung cấp hỏng: trả danh sách rỗng và tăng
        `stats["errors"]`, để sub-agent ghi vào `gaps` rồi đi tiếp.
        """
        query = (query or "").strip()
        if not query:
            return []

        limit = max_results or self.config.max_results
        key = self._cache_key(query, limit)
        if key in self._cache:
            self.stats["cache_hits"] += 1
            self._log(f"cache hit: \"{query[:50]}\"")
            return self._cache[key]

        self.stats["queries"] += 1
        self._log(f"[{self.config.provider}] tìm: \"{query[:60]}\"")

        try:
            if self.config.provider == "mock":
                results = self._mock_results(query, limit)
            elif self.config.provider == "duckduckgo":
                results = self._duckduckgo(query, limit)
            elif self.config.provider == "tavily":
                results = self._tavily(query, limit)
            else:
                results = self._serper(query, limit)
        except SearchError as exc:
            self.stats["errors"] += 1
            self._log(f"lỗi: {exc}")
            return []
        except httpx.HTTPError as exc:
            self.stats["errors"] += 1
            self._log(f"lỗi mạng: {exc}")
            return []

        results = self._postprocess(results, limit)
        self.stats["results"] += len(results)
        self._cache[key] = results
        return results

    # ------------------------------------------------------------
    # Adapter từng nhà cung cấp
    # ------------------------------------------------------------

    def _duckduckgo(self, query: str, limit: int) -> List[SearchResult]:
        """
        Dùng trang HTML của DuckDuckGo (bản `lite`, nhẹ và dễ bóc nhất).

        Lưu ý: đây KHÔNG phải API chính thức, markup có thể đổi bất cứ lúc nào.
        Nếu phần này hỏng thì chuyển SEARCH_PROVIDER sang tavily hoặc serper.
        """
        from bs4 import BeautifulSoup

        url = f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}&kl={self.config.region}"
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
        }
        resp = httpx.get(url, headers=headers, timeout=self.config.timeout_s,
                         follow_redirects=True)
        if resp.status_code != 200:
            raise SearchError(f"duckduckgo trả HTTP {resp.status_code}")

        soup = BeautifulSoup(resp.text, "lxml")
        results: List[SearchResult] = []

        for rank, anchor in enumerate(soup.select("a.result-link"), start=1):
            href = self._clean_ddg_url(anchor.get("href", ""))
            title = anchor.get_text(strip=True)
            if not href or not title:
                continue
            # Đoạn mô tả nằm ở hàng kế tiếp trong bảng của bản lite
            snippet = ""
            row = anchor.find_parent("tr")
            if row is not None:
                nxt = row.find_next_sibling("tr")
                if nxt is not None:
                    snippet = nxt.get_text(" ", strip=True)
            results.append(SearchResult(title=title, url=href, snippet=snippet[:400],
                                        rank=rank, provider="duckduckgo"))
            if len(results) >= limit * 2:   # lấy dư để còn chỗ lọc
                break

        if not results:
            raise SearchError("duckduckgo không trả kết quả nào — markup có thể đã đổi, "
                              "thử SEARCH_PROVIDER=tavily")
        return results

    @staticmethod
    def _clean_ddg_url(href: str) -> str:
        """DuckDuckGo bọc link qua `/l/?uddg=<url đã encode>`; gỡ lớp bọc đó."""
        if not href:
            return ""
        if "uddg=" in href:
            raw = href.split("uddg=", 1)[1].split("&", 1)[0]
            return unquote(raw)
        if href.startswith("//"):
            return "https:" + href
        return href

    def _tavily(self, query: str, limit: int) -> List[SearchResult]:
        if not self.config.api_key:
            raise SearchError("tavily cần SEARCH_API_KEY trong module_1/.env")
        resp = httpx.post(
            "https://api.tavily.com/search",
            json={"api_key": self.config.api_key, "query": query,
                  "max_results": limit, "search_depth": "basic"},
            timeout=self.config.timeout_s,
        )
        if resp.status_code != 200:
            raise SearchError(f"tavily trả HTTP {resp.status_code}: {resp.text[:200]}")
        return [
            SearchResult(title=item.get("title", ""), url=item.get("url", ""),
                         snippet=(item.get("content") or "")[:400],
                         rank=rank, provider="tavily")
            for rank, item in enumerate(resp.json().get("results", []), start=1)
        ]

    def _serper(self, query: str, limit: int) -> List[SearchResult]:
        if not self.config.api_key:
            raise SearchError("serper cần SEARCH_API_KEY trong module_1/.env")
        resp = httpx.post(
            "https://google.serper.dev/search",
            headers={"X-API-KEY": self.config.api_key, "Content-Type": "application/json"},
            json={"q": query, "num": limit, "gl": "vn", "hl": "vi"},
            timeout=self.config.timeout_s,
        )
        if resp.status_code != 200:
            raise SearchError(f"serper trả HTTP {resp.status_code}: {resp.text[:200]}")
        return [
            SearchResult(title=item.get("title", ""), url=item.get("link", ""),
                         snippet=(item.get("snippet") or "")[:400],
                         rank=item.get("position", rank), provider="serper")
            for rank, item in enumerate(resp.json().get("organic", []), start=1)
        ]

    def _mock_results(self, query: str, limit: int) -> List[SearchResult]:
        """Kết quả giả lập để chạy thử không cần mạng."""
        samples = [
            ("Top 10 {q} tốt nhất 2026", "https://example-blog.vn/top-10",
             "Bài tổng hợp 10 sản phẩm, so sánh giá và thông số cơ bản."),
            ("Review chi tiết {q} sau 6 tháng dùng", "https://example-review.vn/review-6-thang",
             "Trải nghiệm thực tế sau 6 tháng, nêu ưu nhược điểm."),
            ("Mua {q} ở đâu rẻ nhất?", "https://example-shop.vn/mua-o-dau",
             "So sánh giá giữa các sàn, mã giảm giá."),
            ("Hướng dẫn chọn {q} cho người mới", "https://example-guide.vn/huong-dan",
             "Giải thích các tiêu chí chọn mua cho người chưa có kinh nghiệm."),
        ]
        return [
            SearchResult(title=t.format(q=query), url=u, snippet=s, rank=i, provider="mock")
            for i, (t, u, s) in enumerate(samples[:limit], start=1)
        ]

    # ------------------------------------------------------------

    def _postprocess(self, results: List[SearchResult], limit: int) -> List[SearchResult]:
        """Bỏ domain không phải nội dung đối thủ, khử trùng domain, cắt theo limit."""
        seen_domains: set[str] = set()
        out: List[SearchResult] = []
        for item in results:
            if not item.url.startswith(("http://", "https://")):
                continue
            domain = item.domain
            if any(skip in domain for skip in _SKIP_DOMAINS):
                continue
            if domain in seen_domains:      # mỗi domain lấy 1 bài, để phủ nhiều đối thủ
                continue
            seen_domains.add(domain)
            item.rank = len(out) + 1
            out.append(item)
            if len(out) >= limit:
                break
        return out

    def _cache_key(self, query: str, limit: int) -> str:
        raw = f"{self.config.provider}|{limit}|{query.lower().strip()}"
        return hashlib.md5(raw.encode("utf-8")).hexdigest()

    def report(self) -> Dict[str, Any]:
        return {"provider": self.config.provider, **self.stats,
                "cache_size": len(self._cache)}

    def _log(self, message: str) -> None:
        if self.config.verbose:
            safe_print(f"  [Search] {message}")

    def __repr__(self) -> str:
        return f"SearchClient({self.config.provider}, stats={self.stats})"


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    from module_1.llm import enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("B1.3 — Kiểm tra SearchClient")
    print("=" * 70)

    # ---------- 1. Mock ----------
    print("\n[1] chế độ mock (không cần mạng)")
    mock = SearchClient(SearchConfig(provider="mock", verbose=False))
    results = mock.search("ghế công thái học dưới 5 triệu")
    for r in results:
        print(f"    {r}")
    assert len(results) == 4
    assert all(r.url.startswith("https://") for r in results)
    assert len({r.domain for r in results}) == 4, "mỗi domain chỉ lấy 1 bài"
    print("    -> OK")

    # ---------- 2. Cache ----------
    print("\n[2] cache: truy vấn trùng không gọi lại")
    before = mock.stats["queries"]
    mock.search("ghế công thái học dưới 5 triệu")
    print(f"    queries {before} -> {mock.stats['queries']} | cache_hits={mock.stats['cache_hits']}")
    assert mock.stats["queries"] == before
    assert mock.stats["cache_hits"] == 1
    print("    -> OK")

    # ---------- 3. Lọc domain rác ----------
    print("\n[3] lọc domain không phải nội dung đối thủ")
    client = SearchClient(SearchConfig(provider="mock", verbose=False))
    raw = [
        SearchResult("Video review", "https://www.youtube.com/watch?v=abc", rank=1),
        SearchResult("Bài blog A", "https://blog-a.vn/bai-1", rank=2),
        SearchResult("Bài blog A khác", "https://blog-a.vn/bai-2", rank=3),
        SearchResult("Bài blog B", "https://blog-b.vn/bai-1", rank=4),
        SearchResult("Link xấu", "javascript:void(0)", rank=5),
    ]
    filtered = client._postprocess(raw, limit=10)
    print(f"    5 kết quả vào -> {len(filtered)} ra: {[r.domain for r in filtered]}")
    assert [r.domain for r in filtered] == ["blog-a.vn", "blog-b.vn"]
    assert [r.rank for r in filtered] == [1, 2], "rank phải được đánh lại"
    print("    -> OK (bỏ youtube, bỏ domain trùng, bỏ link không hợp lệ)")

    # ---------- 4. Gỡ lớp bọc link của DuckDuckGo ----------
    print("\n[4] gỡ lớp bọc link DuckDuckGo")
    wrapped = "//duckduckgo.com/l/?uddg=https%3A%2F%2Fblog.vn%2Fghe-cong-thai-hoc&rut=abc"
    got = SearchClient._clean_ddg_url(wrapped)
    print(f"    {got}")
    assert got == "https://blog.vn/ghe-cong-thai-hoc"
    print("    -> OK")

    # ---------- 5. Thiếu key -> báo lỗi rõ, không sập ----------
    print("\n[5] tavily/serper thiếu key -> trả rỗng và ghi lỗi, không ném ra ngoài")
    for provider in ("tavily", "serper"):
        c = SearchClient(SearchConfig(provider=provider, api_key=None, verbose=False))
        out = c.search("test")
        assert out == [] and c.stats["errors"] == 1
        print(f"    {provider}: trả rỗng, errors={c.stats['errors']}")
    print("    -> OK")

    # ---------- 6. Cấu hình sai -> báo ngay ----------
    print("\n[6] provider không hợp lệ -> báo lỗi")
    saved = os.environ.get("SEARCH_PROVIDER")
    os.environ["SEARCH_PROVIDER"] = "khong-ton-tai"
    try:
        SearchConfig.from_env()
        print("    -> SAI: lẽ ra phải báo lỗi")
        return 1
    except SearchError as exc:
        print(f"    -> OK ({str(exc)[:70]})")
    finally:
        if saved is None:
            os.environ.pop("SEARCH_PROVIDER", None)
        else:
            os.environ["SEARCH_PROVIDER"] = saved

    # ---------- 7. DuckDuckGo thật ----------
    print("\n[7] DuckDuckGo thật (cần mạng)")
    live = SearchClient(SearchConfig(provider="duckduckgo", max_results=5))
    live_results = live.search("ghế công thái học dưới 5 triệu")
    if live_results:
        for r in live_results:
            print(f"    {r}")
            print(f"       {r.url[:80]}")
        assert all(r.title and r.url.startswith("http") for r in live_results)
        print(f"    -> OK ({len(live_results)} kết quả, {len({r.domain for r in live_results})} domain)")
    else:
        print("    -> KHÔNG CÓ KẾT QUẢ: DuckDuckGo chặn hoặc đổi markup. "
              "Chuyển SEARCH_PROVIDER=tavily và thêm SEARCH_API_KEY.")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ SearchClient ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
