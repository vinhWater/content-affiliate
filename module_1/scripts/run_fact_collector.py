"""
Chạy Product Fact Collector từ dòng lệnh
========================================
Sub-agent thu thập thông tin sản phẩm: cào URL -> trích xuất facts có nguồn
-> đóng gói thành research_request.v1.

Ba chế độ chạy:
    1 (live)    Cào URL thật trên internet, in chi tiết facts/review và kiểm tra cache
    2 (request) Cào URL thật rồi đóng gói thành research_request.v1 và ghi ra file
    3 (sample)  Kiểm tra bộ trích xuất trên HTML mẫu kèm sẵn — không cần internet

Cách dùng:
    python module_1\\scripts\\run_fact_collector.py                      # chế độ 3 (mặc định)
    python module_1\\scripts\\run_fact_collector.py --mode 1
    python module_1\\scripts\\run_fact_collector.py --mode 1 --url https://tiki.vn/...
    python module_1\\scripts\\run_fact_collector.py --mode 2 --out duong_dan.json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import uuid
from datetime import datetime, timezone
from typing import Any, Dict, List

# Cho phép chạy trực tiếp file này từ bất kỳ thư mục nào
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from module_1.llm import enable_utf8_console
from module_1.services.product_fact_collector import ProductFact, ProductFactCollector

# URL mặc định cho chế độ cào thật — đổi bằng tham số --url
DEFAULT_URLS = [
    "https://tiki.vn/",
    "https://www.amazon.com/dp/B0D5CJ7SJ7",
]

# HTML mẫu cho chế độ 3: dùng để kiểm tra bộ regex/JSON-LD mà không phụ thuộc mạng
SAMPLE_HTML = """
<html>
<head><title>Ghế công thái học ErgoMax Pro - Shopee</title></head>
<body>
    <h1>Ghế công thái học ErgoMax Pro</h1>
    <div class="price">4.890.000đ</div>
    <div class="product-info">
        <p>Bảo hành: 36 tháng chính hãng</p>
        <p>Chất liệu: Lưới mesh cao cấp</p>
        <p>Trọng lượng: 15.5 kg</p>
        <p>Kích thước: 68 x 65 x 115-125 cm</p>
        <p>Màu sắc: Đen, Xám</p>
    </div>
    <div class="reviews">
        <div class="review-item">Ngồi rất êm, đệm lưng ôm sát. Mình ngồi 10 tiếng không mỏi.</div>
        <div class="review-item">Ghế tốt trong tầm giá nhưng tay vịn hơi cứng, chưa điều chỉnh được 4D.</div>
        <div class="review-item">Giao hàng nhanh, lắp ráp dễ. Chỉ tiếc không có gác chân.</div>
    </div>
    <script type="application/ld+json">
    {
        "@type": "Product",
        "name": "Ghế công thái học ErgoMax Pro",
        "brand": {"@type": "Brand", "name": "ErgoMax"},
        "offers": {"price": "4890000", "priceCurrency": "VND"},
        "aggregateRating": {"ratingValue": "4.6", "reviewCount": "342"}
    }
    </script>
</body>
</html>
"""

SAMPLE_PAGE_URL = "https://shopee.vn/ghe-ergomax-pro"


def print_header(text: str) -> None:
    print(f"\n{'=' * 70}")
    print(f"  {text}")
    print(f"{'=' * 70}")


def print_section(text: str) -> None:
    print(f"\n{'─' * 50}")
    print(f"  {text}")
    print(f"{'─' * 50}")


# ============================================================
# CHẾ ĐỘ 1 — Cào URL thật
# ============================================================

def crawl_urls_live(urls: List[str]) -> None:
    """Cào từng URL, in facts/review tìm được, rồi kiểm tra cơ chế cache."""
    print_header("CHẾ ĐỘ 1: Cào URL sản phẩm thật")

    collector = ProductFactCollector()

    for url in urls:
        print(f"\n→ Đang cào: {url}")
        result = collector.collect_from_url(url, role="product_page")

        if result.status == "error":
            print(f"  ✗ Lỗi: {result.error_message}")
            continue

        print(f"  ✓ Trạng thái: {result.status}")
        print(f"  ✓ Tiêu đề trang: {result.page_title[:80]}")
        print(f"  ✓ Tên sản phẩm: {result.product_name[:80]}")
        print(f"  ✓ Số facts tìm được: {len(result.facts)}")

        for fact in result.facts:
            conf_icon = "●" if fact.confidence >= 0.9 else "○"
            print(f"    {conf_icon} {fact.field_name}: {fact.value}")

        if result.reviews:
            print(f"  ✓ Số review tìm được: {len(result.reviews)}")
            for r in result.reviews[:3]:
                print(f"    💬 \"{r[:80]}...\"")

    # Kiểm tra cache: cào lại URL đầu tiên phải trả về status "cached", không gọi mạng
    print_section("KIỂM TRA CACHE: cào lại URL đã xử lý")
    print("→ Cào lại URL đầu tiên (lần 2)...")
    repeated = collector.collect_from_url(urls[0])
    print(f"  → Trạng thái: {repeated.status}   (kỳ vọng: cached)")
    print(f"  → Số entry trong cache: {collector.cache.size}")
    print(f"  → Thống kê: {collector.stats}")


# ============================================================
# CHẾ ĐỘ 2 — Đóng gói thành research_request.v1
# ============================================================

def build_research_request_from_urls(urls: List[str], out_path: str | None = None) -> Dict[str, Any]:
    """
    Cào URL thật rồi đóng gói kết quả thành research_request.v1 —
    đúng định dạng mà Research Deep Agent nhận vào.
    """
    print_header("CHẾ ĐỘ 2: Đóng gói kết quả cào thành research_request.v1")

    collector = ProductFactCollector()
    urls_with_roles = [{"url": u, "role": "product_page"} for u in urls]

    print("\n[Bước 1] Product Fact Collector đang cào các URL...")
    crawl_results = collector.collect_many(urls_with_roles=urls_with_roles, budget_max_sources=10)

    print("\n[Bước 2] Đóng gói thành research_request.v1...")
    inputs: List[Dict[str, Any]] = []

    for result in crawl_results:
        inputs.append({
            "type": "url",
            "url": result.source_url,
            "role": "product_page",
            # Dữ liệu đã trích xuất, kèm nguồn và thời điểm thu thập
            "_extracted": {
                "product_name": result.product_name,
                "facts_count": len(result.facts),
                "facts": [
                    {
                        "field": f.field_name,
                        "value": f.value,
                        "source": f.source_url,
                        "collected_at": f.collected_at,
                        "confidence": f.confidence,
                    }
                    for f in result.facts
                ],
                "reviews_count": len(result.reviews),
                "reviews_sample": result.reviews[:5],
                "status": result.status,
            },
        })

    # Trải nghiệm thật của người dùng — nguồn duy nhất cho chữ "Experience" trong E-E-A-T
    inputs.append({
        "type": "text",
        "content": "Mình dùng ghế công thái học được 6 tháng, ngồi 8 tiếng/ngày. "
                   "Đau lưng giảm hẳn nhưng tay vịn bắt đầu lỏng sau tháng thứ 4.",
        "role": "user_experience",
    })

    inputs.append({
        "type": "keyword",
        "value": "ghế công thái học dưới 5 triệu cho dân văn phòng",
    })

    now = datetime.now(timezone.utc)
    research_request = {
        "schema_version": "research_request.v1",
        "request_id": f"rq_{now.strftime('%Y_%m_%d')}_{uuid.uuid4().hex[:4]}",
        "inputs": inputs,
        "goal": "affiliate buying guide",
        "budget": {"max_sources": 25, "max_llm_cost_usd": 0.5},
        "allow_web_research": True,
        "lang": "vi",
    }

    print_section("KẾT QUẢ: research_request.v1")
    output_json = json.dumps(research_request, ensure_ascii=False, indent=2)
    print(output_json)

    target = os.path.abspath(out_path) if out_path else os.path.join(
        _ROOT, "shared", "mock_data", "research_request_from_urls.json"
    )
    os.makedirs(os.path.dirname(target), exist_ok=True)
    with open(target, "w", encoding="utf-8") as f:
        f.write(output_json)
    print(f"\n✓ Đã ghi ra file: {target}")

    print_section("THỐNG KÊ FACT COLLECTOR")
    print(f"  URL đã xử lý : {collector.stats['urls_processed']}")
    print(f"  Cache hit    : {collector.stats['cache_hits']}")
    print(f"  Lỗi          : {collector.stats['errors']}")
    print(f"  Cache size   : {collector.cache.size} entry")

    return research_request


# ============================================================
# CHẾ ĐỘ 3 — Kiểm tra bộ trích xuất trên HTML mẫu (không cần mạng)
# ============================================================

def check_extraction_with_sample_html() -> Dict[str, Any]:
    """
    Kiểm tra bộ trích xuất (regex giá/bảo hành/thông số + JSON-LD + review)
    trên HTML mẫu kèm sẵn. Dùng khi không có mạng hoặc khi URL bị chặn.
    """
    print_header("CHẾ ĐỘ 3: Kiểm tra bộ trích xuất trên HTML mẫu")

    from bs4 import BeautifulSoup

    collector = ProductFactCollector()
    soup = BeautifulSoup(SAMPLE_HTML, "lxml")
    page_title = soup.title.string.strip() if soup.title and soup.title.string else ""
    clean_text = soup.get_text(separator="\n", strip=True)
    now = datetime.now(timezone.utc).isoformat()

    print(f"  Tiêu đề: {page_title}")

    facts: List[ProductFact] = []

    for pattern in collector.PRICE_PATTERNS:
        matches = re.findall(pattern, clean_text, re.IGNORECASE)
        if matches:
            facts.append(ProductFact("price", matches[0] + "đ", SAMPLE_PAGE_URL, now))
            break

    for pattern in collector.WARRANTY_PATTERNS:
        matches = re.findall(pattern, clean_text, re.IGNORECASE)
        if matches:
            facts.append(ProductFact("warranty", matches[0], SAMPLE_PAGE_URL, now))
            break

    for spec_name, patterns in collector.SPEC_KEYWORDS.items():
        for pattern in patterns:
            matches = re.findall(pattern, clean_text, re.IGNORECASE)
            if matches:
                facts.append(ProductFact(spec_name, matches[0].strip(), SAMPLE_PAGE_URL, now, 0.8))
                break

    # JSON-LD chính xác hơn regex nên chỉ bổ sung trường còn thiếu
    ld_facts = collector._extract_json_ld(soup, SAMPLE_PAGE_URL, now)
    existing = {f.field_name for f in facts}
    for lf in ld_facts:
        if lf.field_name not in existing:
            facts.append(lf)

    reviews = collector._extract_reviews(soup)

    print(f"\n  📦 Facts trích xuất được ({len(facts)}):")
    for f in facts:
        print(f"     • {f.field_name}: {f.value}")
        print(f"       └─ nguồn: {f.source_url} | lúc: {f.collected_at[:16]}")

    print(f"\n  💬 Review ({len(reviews)}):")
    for r in reviews:
        print(f"     \"{r[:70]}...\"")

    research_request = {
        "schema_version": "research_request.v1",
        "request_id": f"rq_{uuid.uuid4().hex[:8]}",
        "inputs": [
            {
                "type": "url",
                "url": SAMPLE_PAGE_URL,
                "role": "product_page",
                "_extracted": {
                    "product_name": collector._guess_product_name(soup, page_title),
                    "facts": [
                        {"field": f.field_name, "value": f.value, "source": f.source_url}
                        for f in facts
                    ],
                    "reviews_sample": reviews[:3],
                },
            },
            {
                "type": "text",
                "content": "Mình dùng ErgoMax Pro 6 tháng rồi, ngồi 8 tiếng không đau lưng.",
                "role": "user_experience",
            },
            {
                "type": "keyword",
                "value": "ghế công thái học dưới 5 triệu",
            },
        ],
        "goal": "affiliate buying guide",
        "budget": {"max_sources": 15, "max_llm_cost_usd": 0.3},
        "allow_web_research": True,
        "lang": "vi",
    }

    print_section("ĐẦU RA: research_request.v1 (sẵn sàng gửi cho Research Deep Agent)")
    print(json.dumps(research_request, ensure_ascii=False, indent=2))

    # Kiểm tra tối thiểu: phải lấy được giá và bảo hành từ HTML mẫu
    found = {f.field_name for f in facts}
    missing = {"price", "warranty"} - found
    print()
    if missing:
        print(f"  ✗ Bộ trích xuất bỏ sót trường: {', '.join(sorted(missing))}")
    else:
        print(f"  ✓ Trích xuất đủ giá và bảo hành, tổng {len(facts)} fact, {len(reviews)} review")

    return research_request


# ============================================================
# ĐIỂM VÀO
# ============================================================

def main() -> int:
    enable_utf8_console()

    parser = argparse.ArgumentParser(
        description="Chạy sub-agent Product Fact Collector của Module 1."
    )
    parser.add_argument(
        "--mode", default="3", choices=["1", "live", "2", "request", "3", "sample"],
        help="1/live = cào URL thật; 2/request = cào rồi đóng gói research_request.v1; "
             "3/sample = kiểm tra trên HTML mẫu (mặc định)",
    )
    parser.add_argument("--url", action="append", help="URL cần cào (lặp lại được). Dùng cho chế độ 1 và 2")
    parser.add_argument("--out", help="File ghi research_request.v1 (chế độ 2)")
    args = parser.parse_args()

    print("PRODUCT FACT COLLECTOR — sub-agent của Module 1")
    print("Cào URL → trích xuất facts có nguồn → research_request.v1")

    urls = args.url or DEFAULT_URLS

    if args.mode in ("1", "live"):
        crawl_urls_live(urls)
    elif args.mode in ("2", "request"):
        build_research_request_from_urls(urls, args.out)
    else:
        check_extraction_with_sample_html()

    return 0


if __name__ == "__main__":
    sys.exit(main())
