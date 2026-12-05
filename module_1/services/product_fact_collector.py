"""
Product Fact Collector — Sub-agent của Research Deep Agent
==========================================================
Nhiệm vụ: Cào dữ liệu từ URL để đọc thông tin thực tế của sản phẩm
           (giá cả, bảo hành, thông số) và trích xuất nguồn.

Luồng hoạt động:
    URL (từ research_request.v1)
        ↓
    [1] Tải nội dung HTML từ URL (dùng httpx)
        ↓
    [2] Bóc tách text sạch (dùng BeautifulSoup)
        ↓
    [3] Trích xuất thông tin sản phẩm (regex + heuristics)
        ↓
    [4] Đóng gói kết quả có gắn nguồn (source_url + collected_at)

Công nghệ: httpx (HTTP client) + BeautifulSoup (HTML parser)
Tương lai: thay bằng OpenClaw / Crawl4AI / Playwright cho trang JS-rendered
"""

import re
import json
import hashlib
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field, asdict

import httpx
from bs4 import BeautifulSoup


# ============================================================
# 1. DATA MODELS — Định nghĩa cấu trúc dữ liệu đầu ra
# ============================================================

@dataclass
class ProductFact:
    """Một thông tin thực tế (fact) đã trích xuất từ trang web."""
    field_name: str          # Tên trường: price, warranty, weight, ...
    value: str               # Giá trị: "5.490.000đ", "12 tháng", ...
    source_url: str          # URL nguồn gốc
    collected_at: str        # Thời điểm thu thập (ISO 8601)
    confidence: float = 1.0  # Mức tin cậy (1.0 = chắc chắn, 0.5 = có thể sai)


@dataclass
class CrawlResult:
    """Kết quả sau khi cào 1 URL."""
    source_url: str
    page_title: str = ""
    product_name: str = ""
    facts: List[ProductFact] = field(default_factory=list)
    raw_text_snippet: str = ""    # Đoạn text đầu trang (để debug)
    reviews: List[str] = field(default_factory=list)
    status: str = "success"       # success | error | cached
    error_message: str = ""
    collected_at: str = ""
    cache_key: str = ""
    engine: str = "httpx"         # httpx | openclaw | openclaw-mock (B1.1)
    page_text: str = ""           # Text phẳng của cả trang, để sub-agent đưa cho LLM


# ============================================================
# 2. CACHE — Không cào lại URL đã xử lý (tiết kiệm chi phí)
# ============================================================

class URLCache:
    """
    Cache đơn giản lưu trong bộ nhớ (RAM).
    Trong thực tế: dùng PostgreSQL hoặc Redis.
    
    Mục đích: Cùng 1 URL không phân tích hai lần (yêu cầu bắt buộc từ đề tài).
    """
    def __init__(self):
        self._store: Dict[str, CrawlResult] = {}

    def _make_key(self, url: str, engine: str = "") -> str:
        """
        Tạo cache key từ URL + engine (hash MD5).

        Phải tách theo engine: cùng một URL đọc bằng httpx và bằng OpenClaw cho
        kết quả khác nhau. Nếu dùng chung key thì lúc leo từ httpx lên OpenClaw
        sẽ nhận lại đúng kết quả rỗng của httpx (lỗi đã gặp khi chạy thật).
        """
        return hashlib.md5(f"{engine}|{url.strip().lower()}".encode()).hexdigest()

    def get(self, url: str, engine: str = "") -> Optional[CrawlResult]:
        key = self._make_key(url, engine)
        result = self._store.get(key)
        if result:
            result.status = "cached"  # Đánh dấu là lấy từ cache
        return result

    def put(self, url: str, result: CrawlResult, engine: str = ""):
        key = self._make_key(url, engine or result.engine)
        result.cache_key = key
        self._store[key] = result

    @property
    def size(self) -> int:
        return len(self._store)


# ============================================================
# 3. PRODUCT FACT COLLECTOR — Agent chính
# ============================================================

class ProductFactCollector:
    """
    Sub-agent: Product Fact Collector
    
    Giống như một "nhân viên cào data" — vào trang web sản phẩm,
    đọc HTML, tìm giá/bảo hành/thông số, rồi ghi lại kèm nguồn.
    
    So sánh với code web bạn đã biết:
    - httpx  = giống fetch() trong JavaScript hoặc Retrofit trong Android
    - BeautifulSoup = giống document.querySelector() trong JS
    - Kết quả trả về = giống một API response (JSON)
    """

    # Các từ khoá để nhận diện thông tin sản phẩm trong text
    PRICE_PATTERNS = [
        # Giá tiền Việt: 5.490.000đ, 790,000 VNĐ, 1.200.000 ₫
        r'(\d{1,3}(?:[.,]\d{3})+)\s*(?:đ|VNĐ|₫|vnđ|VND)',
        # Giá USD: $299, $189.99, USD 250
        r'\$\s*(\d{1,3}(?:[.,]\d{1,3})*)',
        r'USD\s*(\d{1,3}(?:[.,]\d{1,3})*)',
    ]

    WARRANTY_PATTERNS = [
        # "bảo hành 12 tháng", "warranty: 2 years"
        r'[Bb]ảo\s*hành[:\s]*(\d+\s*(?:tháng|năm|th|year|month)s?)',
        r'[Ww]arranty[:\s]*(\d+\s*(?:year|month|yr|mo)s?)',
        r'(\d+)\s*(?:năm|year)s?\s*[Bb]ảo\s*hành',
    ]

    # Thông số phụ: BẮT BUỘC có dấu hai chấm sau từ khoá.
    # Trước đây dùng [:\s]* nên khớp cả chữ trong văn xuôi — chạy thật trên
    # thegioididong.com cho ra color = "rực rỡ. Và chip A18." vì khớp chữ "màu"
    # trong câu quảng cáo. Yêu cầu dấu ':' loại được gần hết loại rác này.
    SPEC_KEYWORDS = {
        'weight': [r'(?:trọng lượng|khối lượng|weight)\s*:\s*([^\n,;]{3,30})'],
        'material': [r'(?:chất liệu|vật liệu|material)\s*:\s*([^\n,;]{3,40})'],
        'dimensions': [r'(?:kích thước|dimensions?|size)\s*:\s*([^\n,;]{5,50})'],
        'color': [r'(?:màu sắc|colou?r)\s*:\s*([^\n,;]{2,30})'],
        'battery': [r'(?:dung lượng pin|pin|battery)\s*:\s*([^\n,;]{3,40})'],
        'power': [r'(?:công suất|power|wattage)\s*:\s*([^\n,;]{3,30})'],
        'screen': [r'(?:màn hình|screen|display)\s*:\s*([^\n,;]{3,40})'],
        'cpu': [r'(?:chip|cpu|vi xử lý|processor)\s*:\s*([^\n,;]{3,40})'],
        'storage': [r'(?:bộ nhớ trong|dung lượng|storage|rom)\s*:\s*([^\n,;]{2,30})'],
    }

    def __init__(self, engine: str = "auto", openclaw: Optional[Any] = None,
                 policy: Optional[Any] = None, cache: Optional[Any] = None):
        """
        Args:
            engine:   "auto" | "httpx" | "openclaw" — xem `collect_from_url`
            openclaw: `OpenClawClient` dùng sẵn; để trống thì tự tạo khi cần
            policy:   `FetchPolicy` kiểm tra robots.txt và giãn nhịp; để trống
                      thì dùng chính sách chung của tiến trình
            cache:    chỗ lưu trang đã cào. Để trống thì dùng `URLCache` trong
                      RAM (mất khi tiến trình kết thúc). Bước B3.1 tiêm
                      `SqliteURLCache` vào đây để cache sống qua restart và dùng
                      chung giữa các request — chỉ cần có `get`, `put` và `size`.
        """
        self.cache = cache if cache is not None else URLCache()
        self.engine = (engine or "auto").lower()
        self._openclaw = openclaw
        self._policy = policy
        self.stats = {
            "urls_processed": 0,
            "cache_hits": 0,
            "errors": 0,
            "openclaw_pages": 0,
            "httpx_pages": 0,
            "escalated_to_openclaw": 0,
            "blocked_by_robots": 0,
        }

    @property
    def policy(self):
        """`FetchPolicy` dùng lazy, mặc định chia sẻ cả tiến trình để không tải
        lại robots.txt của cùng một domain nhiều lần."""
        if self._policy is None:
            from module_1.services.fetch_policy import shared_policy

            self._policy = shared_policy()
        return self._policy

    def _blocked_result(self, url: str, reason: str, engine: str) -> "CrawlResult":
        """Kết quả khi robots.txt không cho phép — ghi rõ lý do để vào `gaps`."""
        self.stats["blocked_by_robots"] += 1
        print(f"  [ROBOTS] Bỏ qua {url[:60]}... — {reason}")
        return CrawlResult(
            source_url=url, status="error", engine=engine,
            error_message=f"Không đọc trang vì {reason}",
            collected_at=datetime.now(timezone.utc).isoformat(),
        )

    def collect_from_url(
        self,
        url: str,
        role: str = "product_page",
        engine: Optional[str] = None,
    ) -> CrawlResult:
        """
        Cào 1 URL và trích xuất thông tin sản phẩm — bộ chọn engine (B1.1).

        Hai engine đọc trang:

        - **httpx**    : tải HTML thuần. Nhanh, miễn phí, đọc được JSON-LD.
                         Không thấy nội dung do JavaScript render.
        - **openclaw** : Chrome thật do OpenClaw điều khiển. Thấy được giá trên
                         Shopee/Tiki/Lazada. Chậm hơn vài giây mỗi trang.

        `engine="auto"` (mặc định) áp dụng **phân tầng công cụ**, cùng tinh thần
        với phân tầng mô hình LLM ở mục 4.4: thử httpx trước, chỉ leo lên
        OpenClaw khi httpx không lấy được giá. Trang tĩnh thì không phải trả
        giá cho việc mở browser.

        Parameters:
            url:    Link trang sản phẩm hoặc bài review
            role:   "product_page" | "competitor_article" | "review_video"
            engine: None (dùng mặc định của collector) | "auto" | "httpx" | "openclaw"
        """
        chosen = (engine or self.engine or "auto").lower()

        if chosen == "openclaw":
            return self._collect_via_openclaw(url, role)

        if chosen == "httpx":
            return self._collect_via_httpx(url, role)

        # ---- auto: httpx trước, leo lên OpenClaw khi thiếu dữ liệu ----
        result = self._collect_via_httpx(url, role)
        if self._has_price(result) or not self._openclaw_usable():
            return result

        print(f"  [AUTO] httpx không lấy được giá, chuyển sang OpenClaw: {url[:60]}...")
        self.stats["escalated_to_openclaw"] += 1
        # count_url=False: cùng một URL đọc bằng hai engine vẫn chỉ là MỘT nguồn
        upgraded = self._collect_via_openclaw(url, role, count_url=False)
        if not upgraded.facts and result.facts:
            return result  # OpenClaw cũng không khá hơn thì giữ kết quả cũ
        # Giữ lại các fact JSON-LD mà httpx lấy được nhưng OpenClaw không có
        known = {f.field_name for f in upgraded.facts}
        upgraded.facts.extend(f for f in result.facts if f.field_name not in known)
        if not upgraded.reviews:
            upgraded.reviews = result.reviews
        return upgraded

    def _collect_via_httpx(self, url: str, role: str = "product_page") -> CrawlResult:
        """
        Đường đọc trang bằng HTTP client thuần (bản gốc trước B1.1).
        
        Parameters:
            url:  Link trang sản phẩm hoặc bài review
            role: "product_page" | "competitor_article" | "review_video"
        
        Returns:
            CrawlResult chứa tên sản phẩm, facts (giá, bảo hành, ...), reviews
        """
        # ---- Bước 0: Kiểm tra cache TRƯỚC, rồi mới tới chính sách cào ----
        #
        # Thứ tự này quan trọng: `policy.ensure()` có cả bước giãn nhịp (sleep).
        # Bản trước gọi `ensure()` trước nên một lần cache hit vẫn phải chờ —
        # đo được 4,70 giây cho một trang đã có sẵn trong cache, vì
        # thegioididong.com khai Crawl-delay 5 giây. Cache hit không gửi request
        # nào nên không có lý do gì phải chờ.
        #
        # Đánh đổi đã chọn: trang được phục vụ từ cache KHÔNG kiểm lại
        # robots.txt. Nội dung đó đã được tải về lúc còn được phép, và việc đọc
        # lại từ cache không chạm tới máy chủ của họ. Cache có TTL nên dữ liệu
        # không sống mãi.
        cached = self.cache.get(url, engine="httpx")
        if cached:
            self.stats["cache_hits"] += 1
            print(f"  [CACHE HIT] Đã có trong cache: {url[:60]}...")
            return cached

        allowed, reason = self.policy.ensure(url)
        if not allowed:
            return self._blocked_result(url, reason, "httpx")

        self.stats["urls_processed"] += 1
        now = datetime.now(timezone.utc).isoformat()

        # ---- Bước 1: Tải HTML từ URL ----
        print(f"  [CRAWL] Đang tải: {url[:80]}...")
        try:
            html_content = self._fetch_html(url)
        except Exception as e:
            self.stats["errors"] += 1
            return CrawlResult(
                source_url=url,
                status="error",
                error_message=str(e),
                collected_at=now
            )

        # ---- Bước 2: Parse HTML → text sạch ----
        soup = BeautifulSoup(html_content, "lxml")
        page_title = soup.title.string.strip() if soup.title and soup.title.string else ""
        clean_text = self._extract_clean_text(soup)

        # ---- Bước 3: Trích xuất facts ----
        facts = []

        # 3a. Tìm giá
        prices = self._find_all_matches(clean_text, self.PRICE_PATTERNS)
        if prices:
            facts.append(ProductFact(
                field_name="price",
                value=prices[0],
                source_url=url,
                collected_at=now
            ))

        # 3b. Tìm bảo hành
        warranties = self._find_all_matches(clean_text, self.WARRANTY_PATTERNS)
        if warranties:
            facts.append(ProductFact(
                field_name="warranty",
                value=warranties[0],
                source_url=url,
                collected_at=now
            ))

        # 3c. Tìm các thông số khác (weight, material, dimensions, ...)
        for spec_name, patterns in self.SPEC_KEYWORDS.items():
            matches = self._find_all_matches(clean_text, patterns)
            if matches:
                facts.append(ProductFact(
                    field_name=spec_name,
                    value=matches[0],
                    source_url=url,
                    collected_at=now,
                    confidence=0.8  # Thông số phụ → confidence thấp hơn
                ))

        # 3d. Thử đọc structured data (JSON-LD) nếu trang có
        ld_facts = self._extract_json_ld(soup, url, now)
        # Merge: ưu tiên JSON-LD vì chính xác hơn
        existing_fields = {f.field_name for f in facts}
        for lf in ld_facts:
            if lf.field_name not in existing_fields:
                facts.append(lf)

        # ---- Bước 4: Tìm đoạn review/nhận xét (nếu có) ----
        reviews = self._extract_reviews(soup)

        # ---- Bước 5: Đóng gói kết quả ----
        self.stats["httpx_pages"] += 1
        result = CrawlResult(
            source_url=url,
            page_title=page_title,
            product_name=self._guess_product_name(soup, page_title),
            facts=facts,
            raw_text_snippet=clean_text[:500],
            reviews=reviews[:10],  # Giới hạn 10 review
            collected_at=now,
            engine="httpx",
            page_text=clean_text,
        )

        # Lưu cache
        self.cache.put(url, result, engine="httpx")
        return result

    def collect_many(self, urls_with_roles: List[Dict[str, str]], 
                     budget_max_sources: int = 25) -> List[CrawlResult]:
        """
        Cào nhiều URL cùng lúc, có kiểm soát ngân sách.
        Dừng khi hết ngân sách (không cào thêm).
        """
        results = []
        for i, item in enumerate(urls_with_roles):
            if i >= budget_max_sources:
                print(f"  [BUDGET] Đã đạt giới hạn {budget_max_sources} nguồn → DỪNG")
                break
            url = item.get("url", "")
            role = item.get("role", "product_page")
            result = self.collect_from_url(url, role)
            results.append(result)
        return results

    # ============================================================
    # PRIVATE METHODS — Các hàm hỗ trợ bên trong
    # ============================================================

    def _fetch_html(self, url: str, timeout: int = 15) -> str:
        """
        Tải HTML từ URL.
        Giống fetch() trong JS hoặc Retrofit.execute() trong Android.
        """
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
        }
        response = httpx.get(url, headers=headers, timeout=timeout, follow_redirects=True)
        response.raise_for_status()
        return response.text

    def _extract_clean_text(self, soup: BeautifulSoup) -> str:
        """
        Loại bỏ script, style, nav, footer → lấy text sạch.
        Giống document.body.innerText trong JS.
        """
        # Xoá các thẻ không cần thiết
        for tag in soup.find_all(["script", "style", "nav", "footer", "header", "noscript", "iframe"]):
            tag.decompose()

        text = soup.get_text(separator="\n", strip=True)
        # Gom nhiều dòng trống thành 1
        text = re.sub(r'\n{3,}', '\n\n', text)
        return text

    def _find_all_matches(self, text: str, patterns: List[str]) -> List[str]:
        """Tìm tất cả matches theo danh sách regex patterns."""
        results = []
        for pattern in patterns:
            matches = re.findall(pattern, text, re.IGNORECASE)
            results.extend(matches)
        return results

    def _extract_json_ld(self, soup: BeautifulSoup, url: str, now: str) -> List[ProductFact]:
        """
        Đọc JSON-LD (structured data) nếu trang web có.
        Nhiều trang e-commerce nhúng thông tin sản phẩm dạng JSON-LD
        trong thẻ <script type="application/ld+json">.
        """
        facts = []
        for script in soup.find_all("script", type="application/ld+json"):
            try:
                data = json.loads(script.string)
                # Xử lý trường hợp data là list
                if isinstance(data, list):
                    data = data[0] if data else {}

                # Schema.org Product
                if data.get("@type") == "Product" or "Product" in str(data.get("@type", "")):
                    if "name" in data:
                        facts.append(ProductFact("product_name_ld", data["name"], url, now))

                    # Giá từ offers
                    offers = data.get("offers", {})
                    if isinstance(offers, list):
                        offers = offers[0] if offers else {}
                    if "price" in offers:
                        currency = offers.get("priceCurrency", "")
                        facts.append(ProductFact(
                            "price", f"{offers['price']} {currency}".strip(), url, now
                        ))

                    # Rating
                    rating = data.get("aggregateRating", {})
                    if "ratingValue" in rating:
                        facts.append(ProductFact(
                            "rating",
                            f"{rating['ratingValue']}/5 ({rating.get('reviewCount', '?')} reviews)",
                            url, now, confidence=0.95
                        ))

                    # Brand
                    brand = data.get("brand", {})
                    if isinstance(brand, dict) and "name" in brand:
                        facts.append(ProductFact("brand", brand["name"], url, now))

            except (json.JSONDecodeError, TypeError, KeyError):
                continue
        return facts

    def _extract_reviews(self, soup: BeautifulSoup) -> List[str]:
        """
        Tìm các đoạn review/nhận xét trên trang.
        Dùng heuristics: tìm các thẻ có class chứa 'review', 'comment', 'feedback'.
        """
        reviews = []
        review_selectors = [
            {"class_": re.compile(r"review|comment|feedback|đánh.giá|nhận.xét", re.I)},
        ]
        for selector in review_selectors:
            elements = soup.find_all(["div", "p", "span", "li"], **selector)
            for el in elements:
                text = el.get_text(strip=True)
                if 20 < len(text) < 500:  # Lọc: quá ngắn = rác, quá dài = bài viết
                    reviews.append(text)

        return list(dict.fromkeys(reviews))  # Loại trùng lặp, giữ thứ tự

    def _guess_product_name(self, soup: BeautifulSoup, page_title: str) -> str:
        """Đoán tên sản phẩm từ thẻ h1 hoặc title."""
        h1 = soup.find("h1")
        if h1:
            return h1.get_text(strip=True)[:120]
        # Fallback: lấy phần đầu của page title
        if page_title:
            return page_title.split("|")[0].split("-")[0].strip()[:120]
        return ""

    # ============================================================
    # 4. ĐƯỜNG ĐỌC TRANG QUA OPENCLAW (B1.1)
    # ============================================================
    # Thêm ở bước B1.1. Dùng Chrome thật do OpenClaw điều khiển nên đọc được
    # trang render bằng JavaScript — điều kiện bắt buộc với Shopee/Tiki/Lazada.

    @property
    def openclaw(self):
        """`OpenClawClient` dùng lazy — chỉ khởi tạo khi thật sự cần."""
        if self._openclaw is None:
            from module_1.services.openclaw_client import OpenClawClient

            self._openclaw = OpenClawClient()
        return self._openclaw

    def _openclaw_usable(self) -> bool:
        """Gateway có bật và token có dùng được không (kết quả được nhớ lại)."""
        try:
            return bool(self.openclaw.is_available())
        except Exception:  # noqa: BLE001 — thiếu module/cấu hình thì coi như không dùng được
            return False

    @staticmethod
    def _has_price(result: "CrawlResult") -> bool:
        return any(f.field_name == "price" for f in result.facts)

    def _collect_via_openclaw(self, url: str, role: str = "product_page",
                              count_url: bool = True) -> CrawlResult:
        """
        Đọc trang bằng OpenClaw: `navigate` + `snapshot`, rồi bóc fact từ cây
        accessibility thay vì HTML thô.

        Không ném lỗi: thất bại thì trả `CrawlResult(status="error")` để
        sub-agent ghi vào `gaps` và đi tiếp nguồn khác.
        """
        from module_1.services.openclaw_client import SnapshotParser

        cached = self.cache.get(url, engine="openclaw")
        if cached:
            self.stats["cache_hits"] += 1
            print(f"  [CACHE HIT] Đã có trong cache: {url[:60]}...")
            return cached

        # Kiểm tra robots.txt và giãn nhịp TRƯỚC khi mở trang (đề cương mục 8)
        allowed, reason = self.policy.ensure(url)
        if not allowed:
            return self._blocked_result(url, reason, "openclaw")

        if count_url:
            self.stats["urls_processed"] += 1
        now = datetime.now(timezone.utc).isoformat()

        print(f"  [OPENCLAW] Đang mở trang: {url[:80]}...")
        snapshot = self.openclaw.read_page(url)

        if not snapshot.ok:
            self.stats["errors"] += 1
            return CrawlResult(
                source_url=url, status="error", engine="openclaw",
                error_message=snapshot.error_message or "OpenClaw không đọc được trang",
                collected_at=now,
            )

        flat_text = SnapshotParser.flatten(snapshot.text)
        facts = self._extract_facts_from_text(flat_text, url, now)
        review_candidates = SnapshotParser.text_blocks(snapshot.text)

        self.stats["openclaw_pages"] += 1
        result = CrawlResult(
            source_url=url,
            page_title=snapshot.title,
            product_name=snapshot.title,
            facts=facts,
            raw_text_snippet=flat_text[:500],
            reviews=review_candidates[:10],
            collected_at=now,
            engine=snapshot.engine,
            page_text=flat_text,
        )
        self.cache.put(url, result, engine="openclaw")
        return result

    def _extract_facts_from_text(self, text: str, url: str, now: str) -> List[ProductFact]:
        """
        Bóc giá / bảo hành / thông số từ **text phẳng** bằng bộ regex có sẵn.

        Dùng chung cho cả hai engine: httpx đưa vào text đã gỡ thẻ HTML,
        OpenClaw đưa vào text đã làm phẳng từ cây accessibility.
        """
        facts: List[ProductFact] = []

        prices = self._find_all_matches(text, self.PRICE_PATTERNS)
        if prices:
            facts.append(ProductFact("price", prices[0].strip(), url, now))

        warranties = self._find_all_matches(text, self.WARRANTY_PATTERNS)
        if warranties:
            facts.append(ProductFact("warranty", warranties[0].strip(), url, now))

        for spec_name, patterns in self.SPEC_KEYWORDS.items():
            matches = self._find_all_matches(text, patterns)
            if matches:
                facts.append(ProductFact(spec_name, matches[0].strip(), url, now, confidence=0.8))

        return facts

    def engine_report(self) -> Dict[str, Any]:
        """Thống kê để đưa vào báo cáo đánh giá: engine nào đọc bao nhiêu trang."""
        return {
            "engine_default": self.engine,
            "urls_processed": self.stats["urls_processed"],
            "httpx_pages": self.stats["httpx_pages"],
            "openclaw_pages": self.stats["openclaw_pages"],
            "escalated_to_openclaw": self.stats["escalated_to_openclaw"],
            "cache_hits": self.stats["cache_hits"],
            "errors": self.stats["errors"],
            "blocked_by_robots": self.stats["blocked_by_robots"],
            "cache_size": self.cache.size,
            "fetch_policy": self.policy.report(),
        }
