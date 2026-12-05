"""
ProductFactCollectorAgent — sub-agent 1 của Research Deep Agent
===============================================================
Bước B1.1. Đây là sub-agent đầu tiên chạy bằng dữ liệu **thật**, thay cho
`services/crawler.py` vốn trả sản phẩm gán cứng bất kể URL.

Luồng xử lý:

    URL trong evidence registry
        ↓  ProductFactCollector (auto: httpx → leo lên OpenClaw khi thiếu giá)
    text phẳng + facts bằng regex
        ↓  LLM tier "cheap" chuẩn hoá
    ProductItem (tên sạch, giá, bảo hành, specs) + danh sách review
        ↓  mỗi giá trị được đối chiếu lại với text gốc
    state.products + evidence "review:N" cho Pain-point Analyst dùng ở B1.2

Ba lớp chống bịa dữ liệu:

1. Nội dung trang được bọc `as_untrusted_block()` trước khi vào prompt, nên
   trang web không điều khiển được agent (prompt injection).
2. Mọi giá trị LLM trả về đều phải **xuất hiện trong text gốc** mới được nhận;
   không thì bị loại và ghi vào `validation_errors`. Riêng giá và bảo hành còn
   phải nằm **gần tên sản phẩm** trong trang (B2.2) — chỉ "có mặt đâu đó trên
   trang" là chưa đủ, vì trang có thể chứa giá của sản phẩm khác.
3. Sản phẩm không có `fact_sources` bị `state.add_product()` từ chối (B0.2).
4. `core/validator.py` kiểm lại toàn bộ brief ở dạng cuối trước khi xuất (B2.2).

Sub-agent này chạy được **không cần LLM** (chỉ dùng regex, kém chính xác hơn)
và **không cần OpenClaw** (`OPENCLAW_MODE=mock`), đúng nguyên tắc số 2 của kế hoạch.
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import BaseSubAgent
from module_1.core.state import EvidenceItem, ResearchState
from module_1.core.validator import (
    GROUND_FAR,
    GROUND_OK,
    GROUND_UNKNOWN,
    MONEY_FACTS,
    PROXIMITY_FACTS,
    check_value_in_source,
    has_clean_money_context,
    normalize_for_match,
)
from module_1.services.openclaw_client import as_untrusted_block, is_ui_label
from module_1.services.product_fact_collector import CrawlResult, ProductFactCollector
from shared.schemas.brief import ProductItem

# Loại nguồn mà sub-agent này chịu trách nhiệm đọc
URL_KINDS = ("product_page", "url", "competitor_article", "review")

# Nguồn thuộc các loại này được đăng ký để LẤY TEXT cho Pain-point Analyst đọc,
# không phải để trích thông tin sản phẩm. Đọc xong là xong, không gọi LLM.
#
# Vì sao cần tách: Gap-filling Researcher (B1.4) đăng ký nguồn mới với
# source_kind="review" (bài diễn đàn, bài đánh giá). Bản trước đối xử với chúng
# y như trang sản phẩm nên gọi LLM trích xuất cho từng cái. Đo được khi chạy
# thật: một brief có 20 nguồn review làm fact_collector gọi LLM 10 lần,
# $0,0145 — hơn nửa chi phí cả brief — để trích "sản phẩm" từ bài diễn đàn.
# Pain-point Analyst chỉ cần `item.content`, nên chỉ cần tải trang là đủ.
TEXT_ONLY_KINDS = ("review", "competitor_article")

# Số ký tự nội dung trang được lưu vào EvidenceRegistry. Đây cũng chính là
# phần văn bản duy nhất mà mọi lớp kiểm chứng sau này được phép đối chiếu —
# những gì không lưu thì coi như không chứng minh được.
MAX_EVIDENCE_CHARS = 20000


def _persistent_cache():
    """
    Cache trang lưu trong SQLite, dùng chung giữa các request (B3.1).

    Trả `None` nếu không dựng được, khi đó `ProductFactCollector` quay về cache
    trong RAM — mất tác dụng chia sẻ giữa các phiên nhưng không ai bị chặn. Tắt
    hẳn bằng `URL_CACHE=memory`.
    """
    if (os.getenv("URL_CACHE") or "sqlite").strip().lower() != "sqlite":
        return None
    try:
        from module_1.storage.repository import SqliteURLCache

        return SqliteURLCache()
    except Exception:                            # noqa: BLE001
        return None

# Trang có từ bấy nhiêu mức giá khác nhau trở lên thì là trang danh sách /
# tìm kiếm / danh mục, không phải trang của một sản phẩm cụ thể.
# Phát hiện khi chạy thật: trang tìm kiếm Tiki có hàng chục giá, và nếu không
# chặn thì sub-agent dựng ra "sản phẩm" tên là "Giao đến:" giá "120.000"
# (thực ra là ngưỡng freeship).
# Ngưỡng để 15, không để 5: trang sản phẩm thật cũng có nhiều mức giá hợp lệ
# (giá bán, giá gốc, giá từng bản dung lượng, giá trả góp, giá phụ kiện kèm).
# Chạy thật trên thegioididong.com/dtdd/iphone-16 với ngưỡng 5 thì bắt oan.
LISTING_PRICE_THRESHOLD = 15

_PRICE_IN_TEXT = re.compile(
    r"\d{1,3}(?:[.,]\d{3}){1,3}\s*(?:₫|đ|VNĐ|VND)|\d{1,3}(?:[.,]\d{3}){2,}",
    re.IGNORECASE,
)

SYSTEM_PROMPT = (
    "Bạn là bộ trích xuất thông tin sản phẩm cho một hệ thống nghiên cứu nội dung affiliate.\n"
    "Nguyên tắc tuyệt đối:\n"
    "1. CHỈ trích xuất thông tin xuất hiện nguyên văn trong dữ liệu được cung cấp.\n"
    "2. KHÔNG suy đoán, KHÔNG bổ sung kiến thức bên ngoài, KHÔNG làm tròn hay đổi đơn vị.\n"
    "3. Trường nào không tìm thấy trong dữ liệu thì để chuỗi rỗng.\n"
    "4. Review phải là trích dẫn nguyên văn nhận xét của người mua, không phải mô tả của shop.\n"
    "5. GIÁ: chỉ lấy GIÁ BÁN của chính sản phẩm. Trang bán hàng có rất nhiều con số "
    "tiền khác KHÔNG phải giá bán — tuyệt đối không lấy: số tiền giảm giá, giá trị "
    "khuyến mãi, trợ giá thu cũ đổi mới, phiếu mua hàng, gói bảo hiểm hay gói an tâm, "
    "tiền hoàn, và giá trả góp mỗi tháng. Nếu không chắc con số nào là giá bán thì để "
    "trường price rỗng."
)

PRODUCT_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "is_product_page": {
            "type": "boolean",
            "description": "true nếu đây là trang bán một sản phẩm cụ thể",
        },
        "product_name": {"type": "string", "description": "tên sản phẩm, bỏ phần quảng cáo"},
        "brand": {"type": "string"},
        "price": {"type": "string", "description": "giá nguyên văn, ví dụ '4.890.000 ₫'"},
        "warranty": {"type": "string", "description": "thời hạn bảo hành nguyên văn"},
        "specs": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "field": {"type": "string"},
                    "value": {"type": "string"},
                },
            },
        },
        "reviews": {
            "type": "array",
            "items": {"type": "string", "description": "trích dẫn nguyên văn nhận xét người mua"},
        },
    },
}


class ProductFactCollectorAgent(BaseSubAgent):
    """Sub-agent thu thập thông tin sản phẩm có nguồn từ các URL trong request."""

    name = "fact_collector"
    description = "Thu thập thông số, giá, bảo hành và review từ trang sản phẩm (OpenClaw + httpx)"
    tier = "cheap"
    estimated_cost_usd = 0.005
    requires_llm = False   # chạy được bằng regex khi chưa cấu hình LLM

    def __init__(
        self,
        llm=None,
        collector: Optional[ProductFactCollector] = None,
        *,
        engine: str = "auto",
        max_reviews_per_page: int = 8,
        **kwargs: Any,
    ):
        super().__init__(llm, **kwargs)
        self.collector = collector or ProductFactCollector(
            engine=engine, cache=_persistent_cache(),
        )
        self.max_reviews_per_page = max_reviews_per_page

    # ------------------------------------------------------------

    def precheck(self, state: ResearchState) -> Optional[str]:
        if not self._pending_urls(state):
            return "request không có URL nào để đọc"
        return None

    def _execute(self, state: ResearchState) -> None:
        targets = self._pending_urls(state)
        text_only = 0
        self._log(state, f"có {len(targets)} URL cần đọc")

        for item in targets:
            if not self.consume_source(state, item.locator):
                state.add_gap(
                    f"Hết ngân sách nguồn, chưa đọc được: {item.locator}"
                )
                break

            result = self.collector.collect_from_url(item.locator, role=item.kind)

            if result.status == "error":
                self._log(state, f"đọc thất bại {item.id}: {result.error_message[:90]}")
                state.add_gap(f"Không đọc được nguồn {item.locator}: {result.error_message[:120]}")
                continue

            # Gắn nội dung trang vào evidence để các sub-agent sau dùng chung.
            # Phải gán TRƯỚC khi dựng sản phẩm: `_build_product` đối chiếu đúng
            # bản văn này, không phải bản đầy đủ.
            item.content = result.page_text[:MAX_EVIDENCE_CHARS]
            item.title = result.page_title or item.title
            item.meta.update({
                "engine": result.engine,
                "page_chars": len(result.page_text),
                "facts_regex": len(result.facts),
            })
            self._log(
                state,
                f"{item.id} đọc bằng {result.engine}: {len(result.page_text)} ký tự, "
                f"{len(result.facts)} fact từ regex",
            )

            # Nguồn dạng văn bản: đã có nội dung là đủ, không trích sản phẩm,
            # không gọi LLM. Xem chú thích ở TEXT_ONLY_KINDS.
            if item.kind in TEXT_ONLY_KINDS:
                text_only += 1
                self._log(state, f"{item.id} là nguồn dạng '{item.kind}' — chỉ lấy nội dung "
                                 f"cho Pain-point Analyst, không gọi LLM trích sản phẩm")
                continue

            product, reviews, reason = self._build_product(state, item, result)

            if product is not None:
                state.add_product(product, agent=self.name)
                self._log(state, f"sản phẩm '{product.name[:60]}' với {len(product.facts)} fact")
                self._check_missing_facts(state, product)
            else:
                self._log(state, f"{item.id} không dựng được sản phẩm — {reason}")
                item.meta["not_a_product"] = reason
                if "danh sách" in reason:
                    state.add_gap(
                        f"{item.locator} là trang danh sách, không lấy được giá/bảo hành của "
                        f"sản phẩm cụ thể — cần người dùng đưa URL trang sản phẩm"
                    )
                else:
                    state.add_gap(f"Không lấy được thông tin sản phẩm từ {item.locator}: {reason}")

            self._register_reviews(state, item, reviews)

        self._log(state, f"thống kê engine: {self.collector.engine_report()}")
        report = dict(self.collector.engine_report())
        report["text_only_sources"] = text_only
        state.metadata["fact_collector"] = report

    # ------------------------------------------------------------
    # Dựng ProductItem
    # ------------------------------------------------------------

    @classmethod
    def _looks_like_listing(cls, text: str) -> bool:
        """
        Trang này là danh sách sản phẩm hay trang của một sản phẩm?

        Đếm số **mức giá khác nhau**: trang danh mục/tìm kiếm có rất nhiều giá,
        trang một sản phẩm thường chỉ có một hai mức (giá bán và giá gốc).
        """
        prices = {m.group(0).strip() for m in _PRICE_IN_TEXT.finditer(text or "")}
        return len(prices) >= LISTING_PRICE_THRESHOLD

    def _build_product(
        self, state: ResearchState, item: EvidenceItem, result: CrawlResult
    ) -> tuple[Optional[ProductItem], List[str], str]:
        """
        Gộp fact từ regex và fact do LLM chuẩn hoá thành một `ProductItem`.

        Trả về `(product, reviews, reason)`. `product=None` kèm `reason` giải
        thích vì sao không dựng được sản phẩm từ trang này.
        """
        facts: Dict[str, Any] = {f.field_name: f.value for f in result.facts}
        reviews: List[str] = list(result.reviews)
        name = result.product_name or item.title or ""

        # Chỉ làm việc trên phần văn bản ĐƯỢC LƯU vào evidence, không phải toàn
        # bộ trang. Trang dài hơn MAX_EVIDENCE_CHARS thì phần dư bị cắt khi lưu;
        # nếu ở đây vẫn đối chiếu với bản đầy đủ thì một giá trị nằm ở phần bị cắt
        # sẽ được nhận, nhưng sau đó không ai kiểm lại được — kể cả chốt kiểm
        # B2.2, kể cả người duyệt brief. Phát hiện khi chạy thật: giá 4.990.000đ
        # được Fact Collector nhận (có ở cuối trang) rồi bị validator gỡ (không
        # có trong evidence đã lưu). Hai lớp kiểm phải soi cùng một văn bản.
        source_text = item.content or result.page_text or ""

        # Trang rỗng (bị chặn, 404, hoặc JS chưa render) thì không có gì để trích.
        # Không chặn ở đây thì LLM vẫn "sáng tác" ra sản phẩm từ hư không.
        if len(source_text.strip()) < 50:
            return None, [], f"trang không có nội dung đọc được ({len(source_text)} ký tự)"

        # Đếm giá chỉ là suy đoán. Khi có LLM thì LLM mới là bên quyết định, vì
        # nó đọc được nội dung trang; suy đoán này chỉ dùng để chặn khi không có LLM,
        # hoặc để xác nhận khi LLM cũng nói đây không phải trang sản phẩm.
        is_listing = self._looks_like_listing(source_text)

        if is_listing and self.llm is None:
            return None, reviews[:self.max_reviews_per_page], \
                "trang danh sách/tìm kiếm, không phải một sản phẩm cụ thể"

        if self.llm is None:
            # Không có LLM: chỉ dùng regex. Cần có giá VÀ tên trông như tên sản phẩm.
            if not facts.get("price"):
                return None, reviews[:self.max_reviews_per_page], "không tìm thấy giá trên trang"
            if is_ui_label(name):
                return None, reviews[:self.max_reviews_per_page], f"không xác định được tên sản phẩm (chỉ thấy nhãn '{name}')"
            return ProductItem(
                name=name,
                affiliate_url=item.locator,
                facts=facts,
                fact_sources=[item.id],
            ), reviews[:self.max_reviews_per_page], ""

        prompt = (
            "Trích xuất thông tin sản phẩm từ dữ liệu trang web dưới đây.\n"
            "Nếu đây không phải trang bán một sản phẩm cụ thể, đặt is_product_page = false.\n\n"
            + as_untrusted_block(source_text, source=item.locator)
        )
        data = self.ask_llm(
            state, prompt,
            json_schema=PRODUCT_SCHEMA,
            system=SYSTEM_PROMPT,
            purpose=f"chuẩn hoá thông tin sản phẩm từ {item.id}",
        )

        if not isinstance(data, dict):
            self._log(state, f"LLM trả về sai định dạng cho {item.id}, giữ kết quả regex")
            usable = bool(facts.get("price")) and not is_ui_label(name)
            return (ProductItem(name=name, affiliate_url=item.locator, facts=facts,
                                fact_sources=[item.id]) if usable else None), reviews, \
                ("" if usable else "LLM trả về sai định dạng và regex không đủ dữ liệu")

        # --- đối chiếu từng giá trị với text gốc ---
        # `name` (từ regex/title) làm mốc định vị cho giá và bảo hành, để giá của
        # sản phẩm khác trên cùng trang không bị nhận nhầm.
        verified, rejected = self._verify_fields(data, source_text, product_name=name)
        if rejected:
            message = f"{item.id}: loại {len(rejected)} giá trị không có trong trang gốc: {rejected}"
            self._log(state, message)
            state.validation_errors.append(f"{self.name} {message}")

        if verified.get("product_name"):
            name = verified["product_name"]
        for key in ("price", "warranty", "brand"):
            if verified.get(key):
                facts[key] = verified[key]
        for spec in verified.get("specs", []):
            field_name, value = spec.get("field"), spec.get("value")
            if not field_name or not value:
                continue
            # Khử trùng lặp theo CẢ tên trường và giá trị: regex đặt tên tiếng Anh
            # ("material"), LLM đặt tên tiếng Việt ("Chất liệu") cho cùng một giá
            # trị — nếu không lọc thì brief có hai dòng y hệt nhau.
            if field_name in facts or value in facts.values():
                continue
            facts[field_name] = value

        llm_reviews = verified.get("reviews", [])
        if llm_reviews:
            reviews = llm_reviews

        # Tên phải trông như tên sản phẩm, không phải nhãn giao diện
        if is_ui_label(name):
            return None, reviews[:self.max_reviews_per_page], \
                f"không xác định được tên sản phẩm (chỉ thấy nhãn '{name[:40]}')"

        # Không có fact nào đối chiếu được thì không dựng sản phẩm: một ProductItem
        # rỗng vào brief còn tệ hơn là không có, vì nó trông như đã xác minh.
        if not facts:
            return None, reviews[:self.max_reviews_per_page], \
                "không trích được thông số nào có căn cứ trong trang"

        llm_says_product = bool(data.get("is_product_page"))

        # Cả LLM và phép đếm giá đều nói không phải trang sản phẩm -> là trang danh sách
        if is_listing and not llm_says_product:
            return None, reviews[:self.max_reviews_per_page], \
                "trang danh sách/tìm kiếm, không phải một sản phẩm cụ thể"

        # LLM nói là trang sản phẩm, hoặc có giá đã đối chiếu được với trang gốc
        if not (llm_says_product or facts.get("price")):
            return None, reviews[:self.max_reviews_per_page], "trang không có dấu hiệu là trang bán sản phẩm"

        product = ProductItem(
            name=name, affiliate_url=item.locator, facts=facts, fact_sources=[item.id],
        )
        return product, reviews[:self.max_reviews_per_page], ""

    # ------------------------------------------------------------
    # Đối chiếu giá trị LLM với text gốc
    # ------------------------------------------------------------

    @staticmethod
    def _normalize_for_match(text: str) -> str:
        """Bỏ dấu cách, dấu câu và hạ chữ thường để so khớp nới lỏng."""
        return normalize_for_match(text)

    @classmethod
    def _appears_in(cls, value: str, source: str) -> bool:
        """
        Giá trị có thật nằm trong text gốc không?

        So khớp nới lỏng vì LLM hay đổi "4.890.000₫" thành "4.890.000 ₫".
        Chuỗi quá ngắn (< 3 ký tự) thì bỏ qua kiểm tra để tránh báo sai.

        Chỉ kiểm "có mặt trên trang". Với giá và bảo hành thì như vậy là **chưa
        đủ** — xem `_appears_near` ngay dưới.
        """
        return check_value_in_source(value, source).status in (GROUND_OK, GROUND_UNKNOWN)

    @classmethod
    def _appears_near(cls, value: str, source: str, product_name: str) -> tuple[bool, str]:
        """
        Giá trị có nằm trong text gốc **và gần tên sản phẩm** không?

        Đây là bản sửa cho lỗ hổng phát hiện ở B1.1: phép kiểm cũ chỉ hỏi "giá
        trị này có xuất hiện trên trang", nên một mức giá của sản phẩm khác trên
        cùng trang (phụ kiện, sản phẩm gợi ý, một dòng khác trong trang danh mục)
        vẫn được nhận. Nay giá và bảo hành phải nằm trong cùng vùng văn bản với
        tên sản phẩm.

        Trả `(nhận hay không, lý do nếu bị loại)`. Không định vị được tên sản
        phẩm thì **vẫn nhận** — không bắt oan khi không có căn cứ.
        """
        grounding = check_value_in_source(value, source, anchor=product_name)
        if grounding.status == GROUND_FAR:
            return False, f"cách tên sản phẩm {grounding.distance} ký tự"
        if grounding.status not in (GROUND_OK, GROUND_UNKNOWN):
            return False, "không có trong trang"

        # Vị trí gần tên sản phẩm là chưa đủ với số tiền: trang bán hàng nhồi
        # đầy con số khuyến mãi, trợ giá, trả góp ngay cạnh tên máy. Xem chú
        # thích PRICE_NOISE_MARKERS trong core/validator.py — lỗi đo được trên
        # trang Samsung Galaxy S25 ngày 22/11/2026.
        clean, markers = has_clean_money_context(value, source)
        if not clean:
            return False, f"nằm trong khối {markers}, không phải giá bán"
        return True, ""

    @classmethod
    def _verify_fields(
        cls, data: Dict[str, Any], source: str, product_name: str = ""
    ) -> tuple[Dict[str, Any], List[str]]:
        """
        Giữ lại các trường có căn cứ trong text gốc, trả về cả danh sách bị loại.

        Đây là lớp chặn hallucination ở mức dữ liệu: LLM bịa giá rẻ hơn thực tế
        hay bịa thời hạn bảo hành đều bị gỡ tại đây.

        `product_name` dùng làm mốc định vị cho giá và bảo hành (xem
        `_appears_near`). Để rỗng thì quay về phép kiểm cũ "có mặt trên trang".
        """
        verified: Dict[str, Any] = {}
        rejected: List[str] = []

        # Tên sản phẩm do LLM trả về, nếu có căn cứ thì dùng luôn làm mốc định vị
        anchor = product_name or ""
        candidate = data.get("product_name")
        if isinstance(candidate, str) and candidate.strip() and cls._appears_in(candidate, source):
            anchor = candidate.strip()

        for key in ("product_name", "brand", "price", "warranty"):
            value = data.get(key)
            if not isinstance(value, str) or not value.strip():
                continue

            # Giá phải qua cả hai cửa (vị trí + ngữ cảnh) kể cả khi không định vị
            # được tên sản phẩm, vì cửa ngữ cảnh không cần mốc định vị
            if key in PROXIMITY_FACTS and (anchor or key in MONEY_FACTS):
                ok, why = cls._appears_near(value, source, anchor)
                if ok:
                    verified[key] = value.strip()
                else:
                    rejected.append(f"{key}={value[:40]} ({why})")
                continue

            if cls._appears_in(value, source):
                verified[key] = value.strip()
            else:
                rejected.append(f"{key}={value[:40]}")

        specs = []
        for spec in data.get("specs") or []:
            if not isinstance(spec, dict):
                continue
            value = str(spec.get("value") or "")
            if value and cls._appears_in(value, source):
                specs.append({"field": str(spec.get("field") or "").strip(), "value": value.strip()})
            elif value:
                rejected.append(f"spec:{spec.get('field')}={value[:30]}")
        if specs:
            verified["specs"] = specs

        reviews = []
        for review in data.get("reviews") or []:
            if isinstance(review, str) and review.strip() and cls._appears_in(review, source):
                reviews.append(review.strip())
            elif isinstance(review, str) and review.strip():
                rejected.append(f"review={review[:30]}")
        if reviews:
            verified["reviews"] = reviews

        return verified, rejected

    # ------------------------------------------------------------
    # Phụ trợ
    # ------------------------------------------------------------

    def _pending_urls(self, state: ResearchState) -> List[EvidenceItem]:
        """URL đã đăng ký nhưng chưa có nội dung (chưa được đọc)."""
        return [
            item for item in state.evidence.all(URL_KINDS)
            if item.locator.startswith(("http://", "https://")) and not item.content
        ]

    def _register_reviews(self, state: ResearchState, page: EvidenceItem, reviews: List[str]) -> None:
        """
        Đăng ký từng review thành một evidence riêng (`review:1`, `review:2`...)
        để Pain-point Analyst ở B1.2 trích dẫn được chính xác từng câu.

        Khi chạy không có LLM, đây mới chỉ là **ứng viên** review (lọc theo độ dài
        câu), nên có thể lẫn dòng thông số. Có LLM thì danh sách đã được chọn lọc.
        """
        for idx, text in enumerate(reviews, start=1):
            # Locator KHÔNG được là URL có fragment: `normalize_url` cắt fragment nên
            # mọi review của cùng một trang sẽ bị gộp thành một nguồn. Dùng id trang
            # làm tiền tố và lưu URL thật trong meta để vẫn truy vết được.
            state.evidence.register(
                "review",
                f"{page.id}#review-{idx}",
                content=text,
                title=f"Nhận xét #{idx} trên {page.title or page.locator}",
                parent=page.id,
                source_url=page.locator,
            )
        if reviews:
            self._log(state, f"đăng ký {len(reviews)} review từ {page.id}")
        else:
            state.add_gap(f"Chưa lấy được nhận xét người mua từ {page.locator}")

    def _check_missing_facts(self, state: ResearchState, product: ProductItem) -> None:
        """Thiếu giá hay bảo hành thì ghi vào `gaps` — Gap-filling Researcher (B1.4) sẽ bù."""
        if not product.facts.get("price"):
            state.add_gap(f"Chưa xác minh được giá của {product.name}")
        if not product.facts.get("warranty"):
            state.add_gap(f"Chưa xác minh được chính sách bảo hành của {product.name}")


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.agents.fact_collector_agent
# ============================================================

def _self_test() -> int:
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from module_1.services.openclaw_client import OpenClawClient, OpenClawConfig
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B1.1 — Kiểm tra ProductFactCollectorAgent")
    print("=" * 70)

    def make_state(max_sources: int = 10):
        request = ResearchRequest(
            request_id="rq_b11_selftest",
            inputs=[
                InputItem(type="url", url="https://shopee.vn/ghe-ergomax-pro", role="product_page"),
                InputItem(type="text", content="Ngồi 8 tiếng/ngày, đau lưng dưới.",
                          role="user_experience"),
            ],
            budget=BudgetConfig(max_sources=max_sources, max_llm_cost_usd=0.5),
        )
        return new_research_state(request)

    # Collector dùng OpenClaw ở chế độ mock -> không cần gateway, không cần mạng
    def mock_collector():
        return ProductFactCollector(
            engine="openclaw",
            openclaw=OpenClawClient(OpenClawConfig(mode="mock", verbose=False)),
        )

    # ---------- 1. Không có LLM: vẫn lấy được fact bằng regex ----------
    print("\n[1] chạy không có LLM (chỉ regex)")
    state = make_state()
    agent = ProductFactCollectorAgent(llm=None, collector=mock_collector(), verbose=False)
    state = agent.run(state)
    print(f"    sản phẩm: {len(state.products)} | review đăng ký: "
          f"{state.evidence.count_by_kind().get('review', 0)}")
    assert len(state.products) == 1, "phải dựng được 1 sản phẩm từ regex"
    product = state.products[0]
    print(f"    tên   : {product.name}")
    print(f"    facts : {product.facts}")
    print(f"    nguồn : {product.fact_sources}")
    assert product.facts.get("price", "").startswith("4.890.000")
    assert "36 tháng" in product.facts.get("warranty", "")
    assert product.fact_sources == ["product_page:1"]

    review_items = state.evidence.all(["review"])
    review_texts = " || ".join(r.content for r in review_items)
    print(f"    review (ứng viên): {len(review_items)}")
    for r in review_items[:4]:
        print(f"      {r.id}: {r.content[:60]}")
    assert len(review_items) >= 3, "mỗi review phải là một evidence riêng"
    assert len({r.id for r in review_items}) == len(review_items), "id review không được trùng"
    for expected in ("Ngồi rất êm", "tay vịn hơi cứng", "gác chân"):
        assert expected in review_texts, f"thiếu review chứa '{expected}'"
    assert all(r.meta.get("parent") == "product_page:1" for r in review_items)
    print("    -> OK")

    # ---------- 2. Có LLM: chuẩn hoá thêm, review đi vào evidence ----------
    print("\n[2] chạy có LLM (mock) — chuẩn hoá + đối chiếu nguồn")
    state2 = make_state()
    llm = provider_for(state2, config=LLMConfig(mode="mock", provider="openai", verbose=False))
    agent2 = ProductFactCollectorAgent(
        llm, collector=mock_collector(), verbose=False,
    )
    state2 = agent2.run(state2)
    print(f"    lời gọi LLM        : {state2.ledger.calls}")
    print(f"    sản phẩm           : {len(state2.products)}")
    print(f"    validation_errors  : {len(state2.validation_errors)}")
    assert state2.ledger.calls == 1, "chi phí phải vào sổ của state"
    assert state2.ledger.group_by("agent").get("fact_collector")
    print(f"    facts: {state2.products[0].facts if state2.products else None}")
    print("    -> OK")

    # ---------- 3. Lớp chặn hallucination ----------
    print("\n[3] loại giá trị LLM bịa (không có trong text gốc)")
    source = 'heading "Ghế ErgoMax Pro"\n4.890.000 ₫\nBảo hành: 36 tháng chính hãng'
    fake = {
        "product_name": "Ghế ErgoMax Pro",
        "price": "1.000.000 ₫",                 # bịa: không có trong text
        "warranty": "36 tháng",                 # thật
        "specs": [{"field": "cpu", "value": "Snapdragon 8 Gen 5"}],   # bịa
        "reviews": ["Ghế này tốt nhất thế giới"],                      # bịa
    }
    verified, rejected = ProductFactCollectorAgent._verify_fields(fake, source)
    print(f"    giữ lại : {verified}")
    print(f"    loại bỏ : {rejected}")
    assert "price" not in verified, "giá bịa phải bị loại"
    assert verified.get("warranty") == "36 tháng"
    assert "specs" not in verified and "reviews" not in verified
    assert len(rejected) == 3
    print("    -> OK")

    print("\n[4] so khớp nới lỏng không chặn oan giá đúng")
    assert ProductFactCollectorAgent._appears_in("4.890.000 ₫", "giá: 4.890.000₫ tại shop")
    assert ProductFactCollectorAgent._appears_in("36 tháng", "Bảo hành:36 Tháng chính hãng")
    assert not ProductFactCollectorAgent._appears_in("12 tháng", "Bảo hành: 36 tháng")
    print("    -> OK")

    # ---------- 4b. B2.2: giá phải nằm GẦN tên sản phẩm ----------
    print("\n[4b] giá của sản phẩm khác trên cùng trang bị loại (lỗ hổng sửa ở B2.2)")
    # Trang có 2 sản phẩm, cách nhau rất xa
    far_page = (
        'heading "Ghế ErgoMax Pro"\n4.890.000 ₫\nBảo hành 36 tháng\n'
        + "nội dung phụ, chính sách giao hàng và phụ kiện gợi ý. " * 90
        + '\nheading "Ghế xoay Basic"\n1.290.000 ₫\n'
    )
    ok_near, _ = ProductFactCollectorAgent._appears_near(
        "4.890.000 ₫", far_page, "Ghế ErgoMax Pro")
    ok_far, why_far = ProductFactCollectorAgent._appears_near(
        "1.290.000 ₫", far_page, "Ghế ErgoMax Pro")
    print(f"    giá đúng của ErgoMax : nhận={ok_near}")
    print(f"    giá của ghế Basic    : nhận={ok_far} ({why_far})")
    assert ok_near, "giá đúng nằm cạnh tên sản phẩm -> phải nhận"
    assert not ok_far, "giá của sản phẩm khác -> phải loại"

    # Qua cả đường _verify_fields, đúng như khi chạy thật
    tricked = {"product_name": "Ghế ErgoMax Pro", "price": "1.290.000 ₫",
               "warranty": "36 tháng"}
    verified2, rejected2 = ProductFactCollectorAgent._verify_fields(
        tricked, far_page, product_name="Ghế ErgoMax Pro")
    print(f"    _verify_fields giữ : {verified2}")
    print(f"    _verify_fields loại: {rejected2}")
    assert "price" not in verified2, "giá sai chỗ phải bị loại ngay ở Fact Collector"
    assert verified2.get("warranty") == "36 tháng", "bảo hành đúng chỗ vẫn phải được giữ"
    assert any("cách tên sản phẩm" in r for r in rejected2)

    # Không định vị được tên sản phẩm -> không bắt oan
    verified3, _ = ProductFactCollectorAgent._verify_fields(
        {"price": "4.890.000 ₫"}, far_page, product_name="Tên Không Có Trên Trang")
    print(f"    không thấy tên sản phẩm -> giữ giá: {verified3}")
    assert verified3.get("price"), "không có mốc định vị thì không được loại"
    print("    -> OK")

    # ---------- 5. Ngân sách nguồn chặn đúng lúc ----------
    print("\n[5] hết ngân sách nguồn -> dừng đọc, ghi gap")
    state3 = make_state(max_sources=0)
    state3 = ProductFactCollectorAgent(llm=None, collector=mock_collector(),
                                       verbose=False).run(state3)
    print(f"    sản phẩm: {len(state3.products)} | stop_reason: {state3.budget.stop_reason}")
    assert len(state3.products) == 0
    assert state3.budget.stop_reason == "budget_sources_exhausted"
    assert any("Hết ngân sách nguồn" in g for g in state3.gaps)
    print("    -> OK")

    # ---------- 6. Gateway chết -> ghi gap, không sập ----------
    print("\n[6] OpenClaw không chạy -> ghi gap, phiên vẫn sống")
    dead = ProductFactCollector(
        engine="openclaw",
        openclaw=OpenClawClient(OpenClawConfig(base_url="http://127.0.0.1:9", token="x",
                                               timeout_s=3, max_retries=0, verbose=False)),
    )
    state4 = make_state()
    state4 = ProductFactCollectorAgent(llm=None, collector=dead, verbose=False).run(state4)
    print(f"    sản phẩm: {len(state4.products)} | gaps: {len(state4.gaps)}")
    assert len(state4.products) == 0
    assert any("Không đọc được nguồn" in g for g in state4.gaps)
    print(f"    gap: {[g for g in state4.gaps if 'Không đọc được' in g][0][:90]}")
    print("    -> OK")

    # ---------- 6b. Nhận diện trang danh sách (lỗi phát hiện khi chạy thật) ----------
    print("\n[6b] trang danh sách/tìm kiếm không được dựng thành sản phẩm")
    # Trang danh sách thật có rất nhiều mức giá khác nhau (mỗi sản phẩm một giá)
    listing_text = "Giao đến:\n" + "\n".join(
        f"San pham {i}\n{i}.{i}90.000 ₫\n{i}.{i}50.000 ₫" for i in range(1, 10)
    )
    assert ProductFactCollectorAgent._looks_like_listing(listing_text), \
        "nhiều mức giá -> phải nhận ra là trang danh sách"
    single_text = "Ghế công thái học ErgoMax Pro\n4.890.000 ₫\nGiá gốc 5.500.000 ₫\nBảo hành 36 tháng"
    assert not ProductFactCollectorAgent._looks_like_listing(single_text), \
        "trang 1 sản phẩm (giá bán + giá gốc) không được coi là danh sách"

    class _ListingCollector(ProductFactCollector):
        def collect_from_url(self, url, role="product_page", engine=None):
            return CrawlResult(source_url=url, page_title="Giao đến:", product_name="Giao đến:",
                               page_text=listing_text, engine="openclaw",
                               collected_at="2026-11-21T00:00:00Z")

    state5 = make_state()
    state5 = ProductFactCollectorAgent(llm=None, collector=_ListingCollector(),
                                       verbose=False).run(state5)
    print(f"    sản phẩm dựng ra: {len(state5.products)} (kỳ vọng 0)")
    print(f"    gap: {[g for g in state5.gaps if 'danh sách' in g][0][:110]}")
    assert len(state5.products) == 0, "không được dựng sản phẩm rác từ trang danh sách"
    assert any("trang danh sách" in g for g in state5.gaps)
    print("    -> OK")

    print("\n[6c] nhãn giao diện không được lấy làm tên sản phẩm")
    from module_1.services.openclaw_client import is_ui_label
    for label in ("Giao đến:", "Tìm kiếm", "Giỏ hàng", "Kết quả tìm kiếm",
                  "iPhone 13", "Ghế công thái học ErgoMax Pro"):
        print(f"    '{label}' là nhãn giao diện? {is_ui_label(label)}")
    assert is_ui_label("Giao đến:"), "chuỗi kết thúc bằng ':' là nhãn"
    assert is_ui_label("Tìm kiếm") and is_ui_label("Giỏ hàng")
    assert not is_ui_label("iPhone 13"), "tên sản phẩm ngắn không được loại oan"
    assert not is_ui_label("Ghế công thái học ErgoMax Pro")
    print("    -> OK")

    # ---------- 7. Số liệu engine cho báo cáo ----------
    print("\n[7] thống kê engine đi vào metadata")
    report = state2.metadata.get("fact_collector")
    print("   ", json.dumps(report, ensure_ascii=False))
    assert report and report["openclaw_pages"] == 1
    print("    -> OK")

    print("\n" + state2.summary())
    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B1.1 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
