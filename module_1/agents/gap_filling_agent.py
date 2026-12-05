"""
GapFillingResearcherAgent — sub-agent 4 của Research Deep Agent
===============================================================
Bước B1.4. Đây là sub-agent duy nhất **chạy thành vòng lặp**, và là chỗ thể hiện
rõ nhất tính "lập kế hoạch dài hạn" mà tên đề tài nói tới.

Vòng lặp:

    đánh giá độ đủ bằng chứng  ──┐
        ↓ còn thiếu              │
    sinh truy vấn tìm kiếm       │
        ↓                        │
    tìm nguồn mới, đăng ký       │
        ↓                        │
    Fact Collector đọc nguồn mới │
        ↓                        │
    Pain-point Analyst gom lại   │
        └────────────────────────┘
        ↓ dừng khi: đủ bằng chứng / hết ngân sách / hết số vòng
    ghi stop_reason vào brief

Vì sao phải gọi lại hai sub-agent kia trong vòng lặp: tiêu chí "có ≥ 5 pain point
có nguồn" chỉ thoả được nếu nguồn mới thật sự **được phân tích**. Nếu chỉ đăng ký
URL rồi thôi thì vòng lặp không bao giờ hội tụ — đánh giá lại vẫn thiếu đúng chỗ
đó, và agent sẽ đốt hết ngân sách mà không tiến thêm.

Ba điều kiện dừng, đều ghi vào `brief.metadata.budget.stop_reason`:

    evidence_sufficient        đã đủ bằng chứng theo tiêu chí
    budget_sources_exhausted   hết ngân sách nguồn
    max_rounds_reached         hết số vòng cho phép

Đề cương nêu ví dụ "tìm thêm review từ Reddit" — prompt được viết để ưu tiên
diễn đàn và mạng xã hội khi thiếu review, chứ không chỉ tìm trang bán hàng.

Tự kiểm tra:  python -m module_1.agents.gap_filling_agent
"""

from __future__ import annotations

import os
import sys
import re
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import BaseSubAgent
from module_1.core.budget import STOP_EVIDENCE_SUFFICIENT
from module_1.core.state import ResearchState
from module_1.prompts import gap_filling as prompt_mod
from module_1.services.search_client import SearchClient

# Ngưỡng "đủ bằng chứng". Đặt ở đây để báo cáo đánh giá trích dẫn được con số.
#
# MIN_INSIGHTS đếm CẢ BA loại: pain point + mong muốn + phản đối. Hằng số này
# trước đây chỉ đếm pain point, dẫn tới việc vòng lặp đốt ngân sách đi
# tìm thêm nguồn dù brief đã có đủ 5 insight có nguồn — xem chú thích ở
# `GapFillingResearcherAgent.count_insights`.
MIN_INSIGHTS = 5
MIN_REVIEWS = 3
REQUIRED_PRODUCT_FACTS = ("price", "warranty")

# Lý do dừng khi client tắt tìm kiếm web (`allow_web_research=false`).
# Trường này có trong research_request.v1 từ đầu nhưng KHÔNG CHỖ NÀO ĐỌC —
# tìm ra 24/11/2026. Hệ quả: client tắt tìm kiếm web vẫn bị hệ thống đi tìm
# và cào trang, tức là hệ thống không tôn trọng hợp đồng nó tự công bố, và
# phá luôn cam kết tuân thủ khi cào dữ liệu ở README mục 8.
STOP_WEB_DISABLED = "web_research_disabled"

# Hậu tố truy vấn mẫu dùng khi không có LLM, mỗi dòng là `(hậu tố, mục nó bù)`.
# Nhắm vào diễn đàn và mạng xã hội vì đó là nơi có nhận xét thật của người mua,
# không phải bài SEO. Đề cương nêu ví dụ "tìm thêm review từ Reddit".
#  Bộ lọc liên quan cho nguồn mới
#  ------------------------------
#  Vì sao cần: khi nhà cung cấp tìm kiếm chạy ổn định, nó trả kết quả cho MỌI
#  truy vấn, kể cả những truy vấn lạc đề do LLM sinh ra. Đo được khi chạy thật
#  với Tavily: truy vấn "iPhone 16 cons problems reddit" mang về cnbc.com,
#  businessinsider.com, tradingkey.com, cryptorank.io — tin tài chính về cổ
#  phiếu Apple, không liên quan gì tới pin điện thoại. Chúng được đăng ký thành
#  review:17..20 rồi đẩy chi phí brief từ $0,008 lên $0,028.
#
#  Trước đây DuckDuckGo hay trả rỗng nên lỗi này bị che, không phải không có.

#  Domain nước ngoài vẫn nhận, vì đề cương nêu đích danh "tìm thêm review từ
#  Reddit" — đó là nguồn trải nghiệm thật, dù viết bằng tiếng Anh.
FOREIGN_ALLOWED = ("reddit.com", "quora.com")

#  Nhà bán lẻ và báo Việt Nam dùng tên miền .com/.net nên không bắt được bằng
#  đuôi `.vn`. Danh sách này ngắn và chỉ gồm những site đã thật sự gặp khi chạy.
KNOWN_VN_DOMAINS = frozenset({
    "thegioididong.com", "dienmayxanh.com", "nguyenkim.com", "hoanghamobile.com",
    "vnexpress.net", "dantri.com.vn", "vietnamnet.vn", "cafef.vn",
})

#  Ký tự chỉ có trong tiếng Việt — dùng để nhận ra kết quả có phải tiếng Việt
#  hay không mà không cần thư viện nhận dạng ngôn ngữ.
_VI_CHARS = set("ăâđêôơưàáảãạằắẳẵặầấẩẫậèéẻẽẹềếểễệìíỉĩịòóỏõọồốổỗộờớởỡợùúủũụ"
                "ừứửữựỳýỷỹỵ")

#  Từ quá chung, không dùng để xét độ liên quan
_TOPIC_STOPWORDS = frozenset({
    "dưới", "trên", "triệu", "nghìn", "giá", "loại", "nào", "tốt", "nhất", "mua",
    "review", "đánh", "giá", "của", "cho", "với", "không", "best", "good", "top",
})

_REVIEW_QUERY_SUFFIXES = (
    ("review nhược điểm site:reddit.com", "nhận xét người dùng thật"),
    ("đánh giá sau 6 tháng sử dụng", "trải nghiệm dài hạn"),
    ("có nên mua không site:voz.vn", "ý kiến trái chiều từ diễn đàn"),
    ("lỗi thường gặp người dùng phản ánh", "vấn đề thực tế khi dùng"),
    ("so sánh thực tế người dùng tinhte", "so sánh từ người dùng"),
    ("đánh giá thật từ người đã mua", "nhận xét người đã mua"),
    ("hỏng sau bao lâu độ bền thực tế", "độ bền thực tế"),
    ("khiếu nại bảo hành phản hồi", "trải nghiệm hậu mãi"),
)


@dataclass
class EvidenceAudit:
    """Kết quả đánh giá độ đủ bằng chứng của một vòng."""

    missing: List[str] = field(default_factory=list)
    products_missing_facts: Dict[str, List[str]] = field(default_factory=dict)
    pain_points: int = 0
    desires: int = 0
    objections: int = 0
    reviews: int = 0
    has_user_experience: bool = False
    has_competitor_analysis: bool = False

    @property
    def sufficient(self) -> bool:
        return not self.missing

    @property
    def total_insights(self) -> int:
        """Pain point + mong muốn + phản đối — cả ba đều dùng được để viết bài."""
        return self.pain_points + self.desires + self.objections

    def to_dict(self) -> Dict[str, Any]:
        return {
            "sufficient": self.sufficient,
            "missing": self.missing,
            "products_missing_facts": self.products_missing_facts,
            "pain_points": self.pain_points,
            "desires": self.desires,
            "objections": self.objections,
            "total_insights": self.total_insights,
            "reviews": self.reviews,
            "has_user_experience": self.has_user_experience,
            "has_competitor_analysis": self.has_competitor_analysis,
        }


class GapFillingResearcherAgent(BaseSubAgent):
    """Đánh giá độ đủ bằng chứng và tự đi bù trong giới hạn ngân sách."""

    name = "gap_filling"
    description = "Đánh giá độ đủ bằng chứng, tự tìm thêm nguồn khi thiếu, dừng sớm khi đủ"
    tier = "cheap"
    estimated_cost_usd = 0.01
    requires_llm = False   # không có LLM thì dùng truy vấn mẫu, vòng lặp vẫn chạy

    def __init__(
        self,
        llm=None,
        search: Optional[SearchClient] = None,
        *,
        max_rounds: int = 3,
        max_queries_per_round: int = 3,
        max_new_urls_per_round: int = 2,
        min_insights: int = MIN_INSIGHTS,
        min_reviews: int = MIN_REVIEWS,
        reanalyse: bool = True,
        fact_collector=None,
        pain_point_analyst=None,
        **kwargs: Any,
    ):
        super().__init__(llm, **kwargs)
        self.search = search or SearchClient()
        self.max_rounds = max_rounds
        self.max_queries_per_round = max_queries_per_round
        self.max_new_urls_per_round = max_new_urls_per_round
        self.min_insights = min_insights
        self.min_reviews = min_reviews
        self.reanalyse = reanalyse
        self._fact_collector = fact_collector
        self._pain_point_analyst = pain_point_analyst
        self.used_queries: List[str] = []
        self.rounds_log: List[Dict[str, Any]] = []
        self.rejected = 0          # số kết quả bị bộ lọc liên quan loại

    # ------------------------------------------------------------
    # Đánh giá độ đủ bằng chứng — tiêu chí rõ ràng, không mơ hồ
    # ------------------------------------------------------------

    @staticmethod
    def count_insights(state: ResearchState) -> tuple[int, int, int]:
        """
        Đếm cả BA loại insight: pain point, mong muốn, phản đối.

        Vì sao không chỉ đếm pain point — đây là lỗi đã sửa ở B4.1. Tiêu chí cũ
        đòi ≥ 5 **pain point**, nên khi chạy thật gặp tình huống này:

            [pain_point] phân tích 6 nguồn, 18595 ký tự ngữ cảnh
            [pain_point] gom được 0 pain / 4 desire / 1 objection

        Brief có 5 insight thật, mọi insight đều có nguồn tra được, nhưng gap
        vẫn ghi "Chỉ có 0 pain point có nguồn, cần ít nhất 5" — và vòng lặp
        tiếp tục đốt ngân sách đi tìm thêm. Nguyên nhân: bài hướng dẫn mua hàng
        tiếng Việt viết theo giọng tích cực ("nên chọn máy có lực hút mạnh") nên
        LLM phân loại là *mong muốn*, không phải *vấn đề*. Cả hai đều dùng được
        để viết bài, và README mục 4.1 đòi đúng cả ba loại.
        """
        raw = state.metadata.get("audience_insights") or {}
        desires = len(raw.get("desires") or [])
        objections = len(raw.get("objections") or [])
        return len(state.pain_points), desires, objections

    @staticmethod
    def _web_allowed(state: ResearchState) -> bool:
        """
        Client có cho phép đi tìm nguồn mới trên web không.

        Mặc định là CHO PHÉP, vì `research_request.v1` đặt mặc định
        `allow_web_research=True` và mọi request cũ đều dựa vào hành vi đó.
        Chỉ khi client khai rõ `false` thì mới tắt.
        """
        return bool(getattr(state.request, "allow_web_research", True))

    def assess(self, state: ResearchState) -> EvidenceAudit:
        """
        Kiểm tra đủ bằng chứng chưa theo 5 tiêu chí cụ thể.

        Tiêu chí viết thành hằng số ở đầu file để báo cáo đánh giá (B4.2) trích
        dẫn được, thay vì để LLM tự phán "đủ hay chưa".
        """
        pain, desires, objections = self.count_insights(state)
        audit = EvidenceAudit(
            pain_points=len(state.pain_points),
            desires=desires,
            objections=objections,
            reviews=len(state.evidence.all(["review"])),
            has_user_experience=bool(state.evidence.all(["user_experience"])),
            has_competitor_analysis=bool(state.serp_insights),
        )

        # 1. Mỗi sản phẩm phải có giá và bảo hành
        if not state.products:
            audit.missing.append("Chưa xác định được sản phẩm nào có thông tin xác minh")
        for product in state.products:
            lacking = [f for f in REQUIRED_PRODUCT_FACTS if not product.facts.get(f)]
            if lacking:
                audit.products_missing_facts[product.name] = lacking
                audit.missing.append(
                    f"Sản phẩm '{product.name[:60]}' thiếu: {', '.join(lacking)}"
                )

        # 2. Đủ số insight có nguồn, tính CẢ BA loại (xem `count_insights`)
        if audit.total_insights < self.min_insights:
            audit.missing.append(
                f"Chỉ có {audit.total_insights} insight có nguồn "
                f"({audit.pain_points} vấn đề, {audit.desires} mong muốn, "
                f"{audit.objections} phản đối), cần ít nhất {self.min_insights}"
            )

        # 3. Đủ nhận xét người mua
        if audit.reviews < self.min_reviews:
            audit.missing.append(
                f"Chỉ có {audit.reviews} nhận xét người mua, cần ít nhất {self.min_reviews}"
            )

        # 4. Trải nghiệm thật — nguồn duy nhất cho chữ Experience của E-E-A-T
        if not audit.has_user_experience:
            audit.missing.append(
                "Chưa có trải nghiệm thực tế của người dùng (role=user_experience)"
            )

        # 5. Đã phân tích đối thủ
        if not audit.has_competitor_analysis:
            audit.missing.append("Chưa phân tích đối thủ nên chưa biết khoảng trống nội dung")

        return audit

    # ------------------------------------------------------------
    # Vòng lặp
    # ------------------------------------------------------------

    def _execute(self, state: ResearchState) -> None:
        stop_reason = ""

        for round_no in range(1, self.max_rounds + 1):
            audit = self.assess(state)

            if audit.sufficient:
                stop_reason = STOP_EVIDENCE_SUFFICIENT
                state.budget.mark_stop(stop_reason)
                self._log(state, f"vòng {round_no}: đã đủ bằng chứng, dừng sớm")
                self.rounds_log.append({"round": round_no, "audit": audit.to_dict(),
                                        "action": "stop_sufficient"})
                break

            # Client tắt tìm kiếm web thì KHÔNG tìm, dù còn thiếu bằng chứng.
            # Thiếu gì vẫn ghi đủ vào gaps ở cuối hàm, nên người đọc brief biết
            # chính xác cái giá của việc tắt: brief mỏng hơn, chứ không phải
            # brief bịa thêm.
            if not self._web_allowed(state):
                stop_reason = STOP_WEB_DISABLED
                state.budget.mark_stop(stop_reason)
                self._log(state, "request đặt allow_web_research=false nên không "
                                 "tìm nguồn bù; ghi thẳng phần thiếu vào gaps")
                state.add_gap(
                    "Request tắt tìm kiếm web (allow_web_research=false) nên hệ "
                    "thống không bù được các mục thiếu bên dưới bằng nguồn mới"
                )
                self.rounds_log.append({"round": round_no, "audit": audit.to_dict(),
                                        "action": "stop_web_disabled"})
                break

            self._log(state, f"vòng {round_no}: còn thiếu {len(audit.missing)} mục "
                             f"({audit.total_insights} insight = {audit.pain_points} vấn đề"
                             f" + {audit.desires} mong muốn + {audit.objections} phản đối,"
                             f" {audit.reviews} review)")

            if not state.budget.try_consume_round():
                stop_reason = state.budget.stop_reason or "max_rounds_reached"
                self._log(state, f"hết số vòng cho phép ({state.budget.max_rounds}), dừng")
                self.rounds_log.append({"round": round_no, "audit": audit.to_dict(),
                                        "action": "stop_rounds"})
                break

            if not state.budget.can_fetch_source():
                stop_reason = state.budget.stop_reason or "budget_sources_exhausted"
                self._log(state, "hết ngân sách nguồn, không tìm thêm được")
                self.rounds_log.append({"round": round_no, "audit": audit.to_dict(),
                                        "action": "stop_budget"})
                break

            queries = self._make_queries(state, audit)
            if not queries:
                stop_reason = "no_query_generated"
                state.budget.mark_stop(stop_reason)
                self._log(state, "không sinh được truy vấn mới nào, dừng")
                self.rounds_log.append({"round": round_no, "audit": audit.to_dict(),
                                        "action": "stop_no_query"})
                break

            added = self._fetch_new_sources(state, queries)
            self.rounds_log.append({
                "round": round_no, "audit": audit.to_dict(),
                "queries": [q["query"] for q in queries], "new_sources": added,
                "action": "searched",
            })

            if added == 0:
                stop_reason = "no_new_source_found"
                state.budget.mark_stop(stop_reason)
                self._log(state, "tìm nhưng không thêm được nguồn mới nào, dừng")
                break

            before = self._progress_signature(state)
            self._reanalyse(state)
            after = self._progress_signature(state)

            self.rounds_log[-1]["progress"] = {
                "before": list(before), "after": list(after),
                "improved": after != before,
            }

            # Phanh chi phí: thêm nguồn mà không thu thêm được gì thì vòng sau
            # cũng vậy. Đi tiếp chỉ để đốt ngân sách.
            if after == before:
                stop_reason = "no_progress"
                state.budget.mark_stop(stop_reason)
                self._log(
                    state,
                    f"vòng {round_no} thêm {added} nguồn nhưng không tăng được insight, "
                    f"review hay fact nào (ảnh chụp {before} -> {after}) — dừng để "
                    f"không đốt thêm ngân sách"
                )
                self.rounds_log[-1]["action"] = "stop_no_progress"
                break
        else:
            stop_reason = state.budget.stop_reason or "max_rounds_reached"
            self._log(state, f"chạy hết {self.max_rounds} vòng mà chưa đủ bằng chứng")

        final = self.assess(state)
        for item in final.missing:
            state.add_gap(item)

        state.metadata["gap_filling"] = {
            "prompt_version": prompt_mod.VERSION,
            "criteria": {
                "min_insights": self.min_insights,
                "min_reviews": self.min_reviews,
                "required_product_facts": list(REQUIRED_PRODUCT_FACTS),
            },
            "rounds_used": state.budget.rounds_used,
            "max_rounds": self.max_rounds,
            "stop_reason": stop_reason,
            "queries_used": self.used_queries,
            "sources_rejected_as_irrelevant": self.rejected,
            "rounds": self.rounds_log,
            "final_audit": final.to_dict(),
        }
        self._log(state, f"dừng vì '{stop_reason}' sau {state.budget.rounds_used} vòng; "
                         f"còn thiếu {len(final.missing)} mục")

    # ------------------------------------------------------------
    # Sinh truy vấn
    # ------------------------------------------------------------

    def _make_queries(self, state: ResearchState, audit: EvidenceAudit) -> List[Dict[str, str]]:
        """Sinh truy vấn bằng LLM; không có LLM thì dùng truy vấn mẫu."""
        if self.llm is None:
            return self._template_queries(state, audit)

        topic = self._topic(state)
        data = self.ask_llm(
            state,
            prompt_mod.build_prompt(
                topic, audit.missing, [p.name for p in state.products],
                self.used_queries, self.max_queries_per_round,
            ),
            json_schema=prompt_mod.SCHEMA,
            system=prompt_mod.SYSTEM_PROMPT,
            purpose="sinh truy vấn bù bằng chứng",
            mock_response=self._mock_fixture(state, audit) if self.llm.is_mock else None,
        )

        queries: List[Dict[str, str]] = []
        for item in (data or {}).get("queries") or []:
            if not isinstance(item, dict):
                continue
            text = str(item.get("query") or "").strip()
            if not text or text.lower() in {q.lower() for q in self.used_queries}:
                continue
            kind = str(item.get("source_kind") or "url").strip()
            queries.append({
                "query": text,
                "fills": str(item.get("fills") or "").strip(),
                "source_kind": kind if kind in ("product_page", "review", "url") else "url",
            })
            if len(queries) >= self.max_queries_per_round:
                break

        return queries or self._template_queries(state, audit)

    def _template_queries(self, state: ResearchState, audit: EvidenceAudit) -> List[Dict[str, str]]:
        """
        Truy vấn mẫu khi không có LLM. Bám đúng từng loại thiếu sót nên vẫn hữu
        ích, chỉ kém linh hoạt hơn.
        """
        topic = self._topic(state)
        candidates: List[Dict[str, str]] = []

        for name, lacking in audit.products_missing_facts.items():
            if "warranty" in lacking:
                candidates.append({"query": f"{name} bảo hành chính hãng bao lâu",
                                   "fills": f"bảo hành của {name}",
                                   "source_kind": "product_page"})
            if "price" in lacking:
                candidates.append({"query": f"{name} giá bao nhiêu",
                                   "fills": f"giá của {name}",
                                   "source_kind": "product_page"})

        if audit.reviews < self.min_reviews or audit.total_insights < self.min_insights:
            # Bộ hậu tố đủ rộng để mỗi vòng có truy vấn mới. Nếu chỉ có 2-3 mẫu thì
            # sang vòng 2 là hết truy vấn chưa dùng, vòng lặp chết non dù còn ngân sách.
            # Nhắm vào diễn đàn và mạng xã hội — đúng gợi ý "review từ Reddit" của đề cương.
            for suffix, fills in _REVIEW_QUERY_SUFFIXES:
                candidates.append({"query": f"{topic} {suffix}", "fills": fills,
                                   "source_kind": "review"})

        if not audit.has_user_experience:
            candidates.append({"query": f"{topic} trải nghiệm thực tế người dùng",
                               "fills": "trải nghiệm thực tế",
                               "source_kind": "review"})

        used = {q.lower() for q in self.used_queries}
        fresh = [c for c in candidates if c["query"].lower() not in used]
        return fresh[: self.max_queries_per_round]

    # ------------------------------------------------------------
    # Đi tìm và nạp nguồn mới
    # ------------------------------------------------------------

    def _fetch_new_sources(self, state: ResearchState, queries: List[Dict[str, str]]) -> int:
        """
        Chạy từng truy vấn, đăng ký URL mới làm evidence (chưa có nội dung).

        Trả về số nguồn MỚI thật sự được thêm. URL đã có trong registry không
        tính, nhờ `EvidenceRegistry` khử trùng lặp theo URL đã chuẩn hoá.
        """
        added = 0
        known = {item.locator for item in state.evidence.all()}
        topic = self._topic(state)
        lang = getattr(state.request, "lang", "vi")

        for spec in queries:
            query = spec["query"]
            self.used_queries.append(query)
            # Lấy nhiều kết quả hơn mức cần vì một phần sẽ bị bộ lọc loại
            results = self.search.search(query, self.max_new_urls_per_round * 3)
            if not results:
                self._log(state, f"truy vấn không ra kết quả: \"{query[:60]}\"")
                continue

            taken = 0
            for result in results:
                if taken >= self.max_new_urls_per_round:
                    break
                if result.url in known:
                    continue

                relevant, why = self.is_relevant(result, topic, lang)
                if not relevant:
                    self.rejected += 1
                    self._log(state, f"bỏ [{result.domain}] — {why}")
                    continue
                if not state.budget.can_fetch_source():
                    self._log(state, "hết ngân sách nguồn giữa lúc bù bằng chứng")
                    return added

                ev = state.evidence.register(
                    spec["source_kind"], result.url,
                    content="",     # Fact Collector sẽ nạp nội dung ở bước sau
                    title=result.title[:140],
                    found_by="gap_filling", query=query, fills=spec["fills"],
                    domain=result.domain,
                )
                known.add(ev.locator)
                added += 1
                taken += 1
                self._log(state, f"thêm nguồn {ev.id} [{result.domain}] "
                                 f"để bù: {spec['fills'][:50]}")

        return added

    def _reanalyse(self, state: ResearchState) -> None:
        """
        Cho Fact Collector đọc nguồn mới và Pain-point Analyst gom lại.

        Không có bước này thì vòng lặp không hội tụ: nguồn mới chỉ là URL rỗng,
        đánh giá lại vẫn thiếu đúng những mục cũ.
        """
        if not self.reanalyse:
            return

        collector = self._fact_collector
        if collector is None:
            from module_1.agents.fact_collector_agent import ProductFactCollectorAgent

            collector = ProductFactCollectorAgent(self.llm, verbose=self.verbose)
        collector.run(state)

        if self.llm is None:
            return

        analyst = self._pain_point_analyst
        if analyst is None:
            from module_1.agents.pain_point_agent import PainPointAnalystAgent

            analyst = PainPointAnalystAgent(self.llm, verbose=self.verbose)

        # Pain-point Analyst gom cụm lại từ đầu trên TOÀN BỘ nguồn, nên phải xoá
        # kết quả cũ để không nhân đôi pain point.
        #
        # Nhưng xoá trước rồi gọi là nguy hiểm: `BaseSubAgent.run()` cố tình bắt
        # mọi lỗi để một sub-agent hỏng không làm sập cả phiên, nên nếu Analyst
        # lỗi giữa đường thì nó trả về state với pain_points RỖNG — mất sạch kết
        # quả của vòng trước. Vì vậy phải giữ bản sao và hoàn lại khi thất bại.
        previous = list(state.pain_points)
        state.pain_points.clear()
        analyst.run(state)

        if not state.pain_points and previous:
            state.pain_points.extend(previous)
            self._log(state, f"Pain-point Analyst không rút được gì ở vòng này, "
                             f"hoàn lại {len(previous)} pain point của vòng trước")
            state.validation_errors.append(
                f"{self.name}: gom cụm lại thất bại, giữ nguyên kết quả vòng trước"
            )

    # ------------------------------------------------------------
    # Phụ trợ
    # ------------------------------------------------------------

    # ------------------------------------------------------------
    # Lọc nguồn theo độ liên quan
    # ------------------------------------------------------------

    @staticmethod
    def _topic_tokens(topic: str) -> List[str]:
        """Các từ đặc trưng của chủ đề, dùng để xét kết quả tìm kiếm có đúng đề tài."""
        raw = re.findall(r"[0-9a-zA-ZÀ-ỹ]+", (topic or "").lower())
        return [t for t in raw if len(t) >= 3 and t not in _TOPIC_STOPWORDS]

    @staticmethod
    def _has_vietnamese(text: str) -> bool:
        return any(ch in _VI_CHARS for ch in (text or "").lower())

    def is_relevant(self, result: Any, topic: str, lang: str = "vi") -> tuple[bool, str]:
        """
        Kết quả tìm kiếm này có đáng đăng ký làm bằng chứng không?

        Với brief tiếng Việt (`lang="vi"`), nhận khi nguồn **dùng được cho người
        đọc Việt Nam**, tức thoả một trong ba:

        * domain Việt Nam (`.vn`, hoặc trong `KNOWN_VN_DOMAINS` — nhiều nhà bán
          lẻ lớn dùng `.com`: thegioididong.com, dienmayxanh.com),
        * nội dung có dấu tiếng Việt,
        * domain thuộc `FOREIGN_ALLOWED` — diễn đàn mà đề cương nêu đích danh.

        Với brief tiếng khác thì xét theo từ khoá chủ đề.

        Hai lần sửa trước khi đến quy tắc này, cả hai đều do đo trên dữ liệu thật
        -----------------------------------------------------------------------
        **Bản 1** đòi *đúng đề tài VÀ tiếng Việt*. Nó loại oan hàng loạt nhà bán
        lẻ Việt Nam: với chủ đề "điện thoại pin trâu dưới 25 triệu",
        cellphones.com.vn, viettelstore.vn, hungmobile.vn và clickbuy.com.vn đều
        bị loại, vì tiêu đề của họ ghi "iPhone 16 128GB" chứ không ghi chữ "điện
        thoại". Trong tiếng Việt, từ chỉ loại sản phẩm thường không có trong
        tiêu đề trang bán hàng.

        **Bản 2** đổi sang *đúng đề tài HOẶC tiếng Việt*. Lại quá rộng theo chiều
        ngược: cnbc.com với tiêu đề "Apple stock rises as iPhone 16 sales beat
        estimates" khớp từ "iphone" nên được nhận — đúng loại rác mà bộ lọc này
        sinh ra để chặn.

        **Kết luận**: từ khoá chủ đề không phải tín hiệu tốt. Tin tài chính về
        cổ phiếu Apple vẫn nhắc tên sản phẩm, còn trang bán hàng Việt Nam lại
        không nhắc tên loại sản phẩm. Tín hiệu thật là **ngôn ngữ và nơi đặt
        domain**, nên quy tắc cuối chỉ dùng hai thứ đó.

        Giới hạn đã biết, không che: trang tiếng Việt lạc đề vẫn lọt — đã quan
        sát `coingecko.com/vi/premium/pricing` đi qua được. Và trang đánh giá
        tiếng Anh có ích như gsmarena.com thì bị loại. Đánh đổi này là có ý:
        brief viết bằng tiếng Việt cho người đọc Việt Nam, nên nguồn tiếng Việt
        có giá trị cao hơn; còn nguồn lạc đề lọt vào thì phanh `no_progress` sẽ
        dừng vòng lặp ngay khi nó không mang lại pain point nào.
        """
        haystack = f"{getattr(result, 'title', '')} {getattr(result, 'snippet', '')}"
        domain = (getattr(result, "domain", "") or "").lower()

        if lang != "vi":
            tokens = self._topic_tokens(topic)
            searchable = f"{haystack} {getattr(result, 'url', '')}".lower()
            if tokens and not any(token in searchable for token in tokens):
                return False, f"không khớp chủ đề ({', '.join(tokens[:3])})"
            return True, ""

        if domain.endswith(".vn") or domain in KNOWN_VN_DOMAINS:
            return True, ""
        if any(domain == allowed or domain.endswith("." + allowed)
               for allowed in FOREIGN_ALLOWED):
            return True, ""
        if self._has_vietnamese(haystack):
            return True, ""

        return False, "domain nước ngoài, nội dung không phải tiếng Việt, không phải diễn đàn"

    # ------------------------------------------------------------
    # Đo tiến triển giữa các vòng
    # ------------------------------------------------------------

    @staticmethod
    def _progress_signature(state: ResearchState) -> tuple:
        """
        Ảnh chụp những gì vòng lặp đang cố tăng lên.

        So hai ảnh trước và sau một vòng để biết vòng đó có tiến triển thật hay
        chỉ tiêu tiền. Thiếu phép so này thì agent chạy hết 3 vòng và đốt hết
        ngân sách nguồn dù vòng nào cũng không thu thêm được gì — đo được khi
        chạy thật: 113 giây và $0,018 để đi từ 1 pain point lên 1 pain point.
        """
        facts_filled = sum(
            1 for p in state.products for f in REQUIRED_PRODUCT_FACTS if p.facts.get(f)
        )
        # Đếm CẢ BA loại insight, không chỉ pain point. Cùng loại lỗi với tiêu
        # chí `assess()` nhưng ở chỗ khác, và nó chỉ lộ ra khi chạy thật:
        #
        #     vòng 1: còn thiếu 4 mục (0 pain, 0 review)
        #     thêm nguồn review:3, review:4
        #     gom được 0 pain / 2 desire / 1 objection
        #     dừng vì 'no_progress' sau 1 vòng
        #
        # Insight đi từ 0 lên 3 — rõ ràng là có tiến triển — nhưng vì ảnh chụp
        # chỉ đếm pain point nên trước và sau đều bằng 0, và phanh `no_progress`
        # dừng vòng lặp oan.
        pain, desires, objections = GapFillingResearcherAgent.count_insights(state)
        return (
            pain + desires + objections,
            len(state.evidence.all(["review"])),
            len(state.products),
            facts_filled,
        )

    @staticmethod
    def _topic(state: ResearchState) -> str:
        for item in state.evidence.all(["keyword"]):
            if item.content:
                return item.content
        if state.products:
            return state.products[0].name[:100]
        return state.request.goal or "sản phẩm"

    def _mock_fixture(self, state: ResearchState, audit: EvidenceAudit) -> Dict[str, Any]:
        """Fixture mock: dùng luôn truy vấn mẫu để chế độ mock chạy end-to-end."""
        return {"queries": self._template_queries(state, audit)}


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from module_1.services.search_client import SearchConfig
    from shared.schemas.brief import PainPoint, ProductItem
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B1.4 — Kiểm tra GapFillingResearcherAgent")
    print("=" * 70)

    def make_state(max_sources: int = 20, max_rounds: int = 3, full: bool = False):
        request = ResearchRequest(
            request_id="rq_b14_selftest",
            inputs=[
                InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
                InputItem(type="text", role="user_experience",
                          content="Ngồi 8 tiếng/ngày, đau lưng dưới từ tháng thứ 2."),
            ],
            budget=BudgetConfig(max_sources=max_sources, max_llm_cost_usd=1.0),
        )
        state = new_research_state(request, max_rounds=max_rounds)
        if full:
            state.add_product(ProductItem(name="Ghế ErgoX", fact_sources=["product_page:1"],
                                          facts={"price": "4.890.000đ", "warranty": "36 tháng"}))
            for i in range(1, 7):
                ev = state.evidence.register("review", f"seed#review-{i}",
                                             content=f"Nhận xét số {i} về ghế.")
                state.add_pain_point(PainPoint(text=f"Vấn đề {i}", evidence=[ev.id], weight=0.6))
            from module_1.core.state import SerpInsight
            state.add_serp_insight(SerpInsight(keyword="x", content_gaps=["gap"],
                                               gap_details=[{"text": "gap", "why": "",
                                                             "evidence_ids": ["review:1"]}]))
        return state

    llm = provider_for(make_state(), config=LLMConfig(mode="mock", provider="openai", verbose=False))
    mock_search = lambda: SearchClient(SearchConfig(provider="mock", verbose=False))

    # ---------- 1. assess() trên state trống ----------
    print("\n[1] assess() liệt kê đúng những gì còn thiếu")
    empty = make_state()
    audit = GapFillingResearcherAgent(llm, search=mock_search(), verbose=False).assess(empty)
    for m in audit.missing:
        print(f"    - {m}")
    assert not audit.sufficient
    assert audit.has_user_experience, "state này CÓ trải nghiệm người dùng"
    assert any("sản phẩm nào" in m for m in audit.missing)
    assert any("insight có nguồn" in m for m in audit.missing)
    assert any("nhận xét người mua" in m for m in audit.missing)
    assert any("phân tích đối thủ" in m for m in audit.missing)
    print(f"    -> OK ({len(audit.missing)} mục thiếu)")

    # ---------- 2. assess() trên state đã đủ ----------
    print("\n[2] assess() trên state đã đủ bằng chứng")
    full = make_state(full=True)
    audit_full = GapFillingResearcherAgent(llm, search=mock_search(), verbose=False).assess(full)
    print(f"    sufficient={audit_full.sufficient} | pain={audit_full.pain_points} "
          f"| review={audit_full.reviews}")
    assert audit_full.sufficient, f"lẽ ra phải đủ, còn thiếu: {audit_full.missing}"
    print("    -> OK")

    # ---------- 3. Đủ rồi thì DỪNG SỚM, không gọi tìm kiếm ----------
    print("\n[3] đủ bằng chứng -> dừng sớm, KHÔNG tốn truy vấn nào")

    class _NoSearch(SearchClient):
        def search(self, query, max_results=None):
            raise AssertionError("không được tìm kiếm khi đã đủ bằng chứng")

    full2 = make_state(full=True)
    full2 = GapFillingResearcherAgent(llm, search=_NoSearch(SearchConfig(provider="mock",
                                                                        verbose=False)),
                                      verbose=False).run(full2)
    gf = full2.metadata["gap_filling"]
    print(f"    stop_reason={gf['stop_reason']} | rounds_used={gf['rounds_used']}")
    assert gf["stop_reason"] == "evidence_sufficient"
    assert gf["rounds_used"] == 0, "dừng sớm thì không tiêu vòng nào"
    assert full2.budget.stop_reason == "evidence_sufficient"
    print("    -> OK (đây là yêu cầu 'dừng sớm' ở mục 4.4 đề cương)")

    # ---------- 4. Vòng lặp đi bù và hội tụ ----------
    print("\n[4] vòng lặp đi bù bằng chứng rồi hội tụ")

    class _StubCollector:
        """Thay Fact Collector: nạp nội dung cho URL rỗng và tạo review."""

        def __init__(self):
            self.calls = 0

        def run(self, state):
            self.calls += 1
            for item in state.evidence.all(["url", "review", "product_page"]):
                if item.content:
                    continue
                item.content = f"Nội dung đọc được từ {item.locator}"
                for i in range(1, 4):
                    state.evidence.register(
                        "review", f"{item.id}#r{i}",
                        content=f"Nhận xét {i} lấy từ {item.meta.get('domain', 'nguồn mới')}",
                        parent=item.id,
                    )
            if not state.products:
                state.add_product(ProductItem(name="Ghế tìm thêm được",
                                              facts={"price": "3.990.000đ", "warranty": "24 tháng"},
                                              fact_sources=["keyword:1"]))
            return state

    class _StubAnalyst:
        """Thay Pain-point Analyst: mỗi review thành 1 pain point có nguồn."""

        def __init__(self):
            self.calls = 0

        def run(self, state):
            self.calls += 1
            for ev in state.evidence.all(["review"]):
                state.add_pain_point(PainPoint(text=f"Pain từ {ev.id}", evidence=[ev.id],
                                               weight=0.7))
            return state

    collector, analyst = _StubCollector(), _StubAnalyst()
    loop = make_state(max_sources=20, max_rounds=3)
    # Thêm sẵn SERP insight để tiêu chí đối thủ không chặn mãi
    from module_1.core.state import SerpInsight
    loop.add_serp_insight(SerpInsight(keyword="x", content_gaps=["g"],
                                      gap_details=[{"text": "g", "why": "", "evidence_ids": []}]))
    agent = GapFillingResearcherAgent(
        llm, search=mock_search(), verbose=True,
        fact_collector=collector, pain_point_analyst=analyst,
    )
    loop = agent.run(loop)
    gf = loop.metadata["gap_filling"]
    print(f"    stop_reason   : {gf['stop_reason']}")
    print(f"    vòng đã dùng  : {gf['rounds_used']}/{gf['max_rounds']}")
    print(f"    truy vấn dùng : {gf['queries_used']}")
    print(f"    pain point    : {len(loop.pain_points)} | review: "
          f"{len(loop.evidence.all(['review']))}")
    print(f"    gọi lại Fact Collector {collector.calls} lần, Analyst {analyst.calls} lần")
    assert gf["stop_reason"] == "evidence_sufficient", f"phải hội tụ, không phải {gf['stop_reason']}"
    assert collector.calls >= 1 and analyst.calls >= 1, "phải gọi lại hai sub-agent kia"
    assert len(loop.pain_points) >= MIN_INSIGHTS
    assert gf["rounds_used"] >= 1
    print("    -> OK (vòng lặp hội tụ, không quay tại chỗ)")

    # ---------- 5. Hết số vòng ----------
    print("\n[5] tiến triển chậm nhưng không đủ -> dừng khi hết số vòng")

    class _DeadCollector:
        def run(self, state):
            return state   # đọc không ra gì

    class _SlowCollector:
        """
        Mỗi vòng chỉ thu được 1 review — có tiến triển nên phanh `no_progress`
        không kích hoạt, nhưng mãi không đạt ngưỡng nên phải dừng vì hết vòng.
        """

        def __init__(self):
            self.calls = 0

        def run(self, state):
            self.calls += 1
            for item in state.evidence.all(["url", "review", "product_page"]):
                if not item.content:
                    item.content = f"Nội dung từ {item.locator}"
            state.evidence.register("review", f"slow#r{self.calls}",
                                    content=f"Nhận xét thu được ở vòng {self.calls}")
            return state

    slow = _SlowCollector()
    stuck = make_state(max_sources=50, max_rounds=2)
    stuck = GapFillingResearcherAgent(
        llm, search=mock_search(), verbose=False, max_rounds=2,
        fact_collector=slow, pain_point_analyst=_DeadCollector(),
    ).run(stuck)
    gf = stuck.metadata["gap_filling"]
    print(f"    stop_reason={gf['stop_reason']} | rounds_used={gf['rounds_used']}")
    print(f"    gọi collector {slow.calls} lần | gaps ghi lại: {len(stuck.gaps)}")
    assert gf["rounds_used"] == 2, f"phải dùng hết 2 vòng, thực tế {gf['rounds_used']}"
    assert gf["stop_reason"] in ("max_rounds_reached", "no_new_source_found",
                                 "no_query_generated"), gf["stop_reason"]
    assert len(stuck.gaps) > 0, "thiếu gì không bù được phải ghi vào gaps"
    print(f"    ví dụ gap: {stuck.gaps[0][:72]}")
    print("    -> OK")

    # ---------- 6. Hết ngân sách nguồn ----------
    print("\n[6] hết ngân sách nguồn -> dừng, ghi stop_reason")
    broke = make_state(max_sources=0, max_rounds=3)
    broke = GapFillingResearcherAgent(llm, search=mock_search(), verbose=False,
                                      fact_collector=_DeadCollector(),
                                      pain_point_analyst=_DeadCollector()).run(broke)
    gf = broke.metadata["gap_filling"]
    print(f"    stop_reason={gf['stop_reason']}")
    assert gf["stop_reason"] == "budget_sources_exhausted"
    print("    -> OK")

    # ---------- 7. Không lặp lại truy vấn cũ ----------
    print("\n[7] không sinh lại truy vấn đã dùng")
    ag = GapFillingResearcherAgent(llm=None, search=mock_search(), verbose=False)
    st = make_state()
    q1 = ag._template_queries(st, ag.assess(st))
    ag.used_queries.extend(q["query"] for q in q1)
    q2 = ag._template_queries(st, ag.assess(st))
    print(f"    vòng 1 sinh {len(q1)} truy vấn, vòng 2 sinh {len(q2)} (sau khi loại trùng)")
    assert q1 and not set(q["query"] for q in q2) & set(q["query"] for q in q1)
    print("    -> OK")

    # ---------- 8. Chạy không có LLM ----------
    print("\n[8] không có LLM -> dùng truy vấn mẫu, vòng lặp vẫn chạy")
    nollm = make_state(max_rounds=1)
    nollm = GapFillingResearcherAgent(llm=None, search=mock_search(), verbose=False,
                                      max_rounds=1, fact_collector=_StubCollector()).run(nollm)
    gf = nollm.metadata["gap_filling"]
    print(f"    truy vấn mẫu đã dùng: {gf['queries_used'][:2]}")
    print(f"    stop_reason={gf['stop_reason']} | nguồn thêm: "
          f"{gf['rounds'][0].get('new_sources')}")
    assert gf["queries_used"], "phải sinh được truy vấn mẫu"
    assert nollm.ledger.calls == 0, "không có LLM thì không được gọi LLM"
    print("    -> OK")

    # ---------- 9. Truy vấn nhắm diễn đàn ----------
    print("\n[9] thiếu review -> truy vấn nhắm vào diễn đàn (gợi ý Reddit của đề cương)")
    ag2 = GapFillingResearcherAgent(llm=None, search=mock_search(), verbose=False)
    st2 = make_state()
    qs = [q["query"] for q in ag2._template_queries(st2, ag2.assess(st2))]
    for q in qs:
        print(f"    - {q}")
    assert any("reddit" in q.lower() for q in qs)
    print("    -> OK")

    # ---------- 11. Analyst lỗi giữa vòng -> không mất pain point cũ ----------
    print("\n[11] Pain-point Analyst lỗi ở vòng sau -> KHÔNG mất pain point đã có")

    class _BrokenAnalyst:
        """Gom cụm lại thất bại — mô phỏng LLM trả sai định dạng hoặc timeout."""

        def run(self, state):
            return state   # không thêm pain point nào

    keep = make_state(max_sources=20, max_rounds=1)
    seed_ev = keep.evidence.register("review", "seed#r1", content="Nhận xét mồi")
    keep.add_pain_point(PainPoint(text="Pain đã có từ vòng trước",
                                   evidence=[seed_ev.id], weight=0.8))
    before = len(keep.pain_points)
    keep = GapFillingResearcherAgent(
        llm, search=mock_search(), verbose=False, max_rounds=1,
        fact_collector=_StubCollector(), pain_point_analyst=_BrokenAnalyst(),
    ).run(keep)
    print(f"    pain point trước: {before} | sau khi Analyst lỗi: {len(keep.pain_points)}")
    print(f"    validation_errors: {[e[:60] for e in keep.validation_errors]}")
    assert len(keep.pain_points) >= before, "không được mất pain point đã có"
    assert any("giữ nguyên kết quả vòng trước" in e for e in keep.validation_errors)
    print("    -> OK (có hoàn lại, và ghi vào validation_errors)")

    # ---------- 14. Đếm CẢ BA loại insight (lỗi đo được khi chạy thật B4.1) ----------
    print("\n[14] 0 pain nhưng 4 mong muốn + 1 phản đối -> ĐỦ, không đốt thêm ngân sách")
    # Đúng tình huống đo được ngày 23/11/2026 với chủ đề "robot hút bụi dưới 10
    # triệu": bài hướng dẫn mua hàng viết theo giọng tích cực nên LLM phân loại
    # là mong muốn, không phải vấn đề. Tiêu chí cũ đếm riêng pain point nên báo
    # "0 pain point, cần ít nhất 5" dù brief đã có 5 insight đều có nguồn.
    three = make_state(max_sources=20, max_rounds=3)
    three.add_product(ProductItem(name="Robot X", fact_sources=["product_page:1"],
                                  facts={"price": "8.990.000đ", "warranty": "24 tháng"}))
    for i in range(1, 4):
        three.evidence.register("review", f"guide#r{i}", content=f"Nhận xét {i}")
    from module_1.core.state import SerpInsight as _SI
    three.add_serp_insight(_SI(keyword="x", content_gaps=["g"],
                               gap_details=[{"text": "g", "why": "",
                                             "evidence_ids": ["review:1"]}]))
    three.metadata["audience_insights"] = {
        "summary": "Người mua ưu tiên lực hút và độ bền",
        "desires": [{"text": f"Mong muốn {i}", "evidence": ["review:1"]}
                    for i in range(1, 5)],
        "objections": [{"text": "Lo ngại bảo hành", "evidence": ["review:2"]}],
    }

    agent14 = GapFillingResearcherAgent(llm, search=mock_search(), verbose=False)
    audit14 = agent14.assess(three)
    pain, desires, objections = agent14.count_insights(three)
    print(f"    đếm được: {pain} vấn đề, {desires} mong muốn, {objections} phản đối "
          f"-> tổng {audit14.total_insights}")
    print(f"    đủ bằng chứng? {audit14.sufficient}")
    print(f"    còn thiếu: {audit14.missing}")
    assert (pain, desires, objections) == (0, 4, 1)
    assert audit14.total_insights == 5
    assert audit14.sufficient, \
        f"5 insight có nguồn là đủ, không được đòi riêng pain point: {audit14.missing}"

    # Và vòng lặp phải dừng sớm, không tiêu vòng nào
    three2 = GapFillingResearcherAgent(
        llm, search=_NoSearch(SearchConfig(provider="mock", verbose=False)),
        verbose=False,
    ).run(three)
    gf14 = three2.metadata["gap_filling"]
    print(f"    stop_reason={gf14['stop_reason']} | vòng đã dùng={gf14['rounds_used']}")
    assert gf14["stop_reason"] == "evidence_sufficient" and gf14["rounds_used"] == 0
    assert gf14["criteria"]["min_insights"] == MIN_INSIGHTS
    print("    -> OK (trước đây đốt hết 3 vòng để tìm 'pain point' mà đã có đủ insight)")

    print("\n[14c] phép đo tiến triển cũng phải đếm cả ba loại insight")
    prog_state = make_state()
    before_sig = GapFillingResearcherAgent._progress_signature(prog_state)
    prog_state.metadata["audience_insights"] = {
        "desires": [{"text": "Mong muốn 1", "evidence": ["x"]},
                    {"text": "Mong muốn 2", "evidence": ["x"]}],
        "objections": [{"text": "Phản đối 1", "evidence": ["x"]}],
    }
    after_sig = GapFillingResearcherAgent._progress_signature(prog_state)
    print(f"    trước: {before_sig} -> sau: {after_sig}")
    assert after_sig != before_sig, \
        ("thêm 2 mong muốn + 1 phản đối LÀ tiến triển; nếu ảnh chụp không đổi thì "
         "phanh no_progress sẽ dừng vòng lặp oan")
    assert after_sig[0] == 3
    print("    -> OK (lỗi đo được khi chạy thật: insight 0->3 mà vẫn dừng vì no_progress)")

    print("\n[14b] chỉ có 2 insight -> vẫn báo thiếu, nêu rõ cả ba loại")
    few = make_state()
    few.metadata["audience_insights"] = {
        "desires": [{"text": "Mong muốn 1", "evidence": ["x"]}],
        "objections": [{"text": "Phản đối 1", "evidence": ["x"]}],
    }
    audit_few = GapFillingResearcherAgent(llm, search=mock_search(),
                                          verbose=False).assess(few)
    msg = next(m for m in audit_few.missing if "insight có nguồn" in m)
    print(f"    {msg}")
    assert "0 vấn đề" in msg and "1 mong muốn" in msg and "1 phản đối" in msg
    print("    -> OK (thông điệp nói đúng đang có gì, không chỉ nói thiếu pain point)")

    # ---------- 12. Bộ lọc liên quan (lỗi đo được khi chạy thật với Tavily) ----------
    print("\n[12] bộ lọc liên quan: loại nguồn lạc đề, giữ nguồn đúng đề tài")

    from module_1.services.search_client import SearchResult

    ag3 = GapFillingResearcherAgent(llm=None, search=mock_search(), verbose=False)
    topic = "điện thoại iPhone 16 pin trâu"
    cases = [
        # (nhận?, nhãn, kết quả)
        (True, "trang VN đúng đề tài", SearchResult(
            title="Đánh giá iPhone 16 sau 6 tháng: pin có trâu thật không?",
            url="https://xtmobile.vn/iphone-16-pin", snippet="Người dùng phản ánh pin tụt nhanh",
            provider="x")),
        (True, "diễn đàn VN", SearchResult(
            title="iPhone 16 dùng thực tế có nóng không",
            url="https://voz.vn/t/iphone-16", snippet="Mình dùng 3 tháng thấy pin ổn",
            provider="x")),
        (True, "Reddit tiếng Anh — đề cương nêu đích danh", SearchResult(
            title="iPhone 16 battery problems after 6 months",
            url="https://reddit.com/r/iphone/abc", snippet="My battery drains fast",
            provider="x")),
        (False, "tin tài chính nước ngoài", SearchResult(
            title="Apple stock rises as iPhone 16 sales beat estimates",
            url="https://www.cnbc.com/apple-stock", snippet="Analysts raised price targets",
            provider="x")),
        (False, "trang crypto lạc đề", SearchResult(
            title="Top altcoins to watch this week",
            url="https://cryptorank.io/news", snippet="Bitcoin dominance falls",
            provider="x")),
        # Lỗi loại oan đo được khi chạy thật: tiêu đề nhà bán lẻ Việt Nam không
        # chứa chữ "điện thoại", chỉ chứa tên máy
        (True, "nhà bán lẻ VN, tiêu đề không có chữ 'điện thoại'", SearchResult(
            title="iPhone 16 128GB chính hãng VN/A, giá tốt",
            url="https://cellphones.com.vn/iphone-16.html",
            snippet="Trả góp 0%, bảo hành 12 tháng, giao nhanh 2 giờ", provider="x")),
        (True, "nhà bán lẻ VN dùng tên miền .com", SearchResult(
            title="iPhone 16 128GB", url="https://www.thegioididong.com/dtdd/iphone-16",
            snippet="Gia tot, tra gop 0%", provider="x")),
        # Đánh đổi đã chọn: trang đánh giá tiếng Anh bị loại khỏi brief tiếng Việt
        (False, "trang đánh giá tiếng Anh (bị loại, có ý)", SearchResult(
            title="iPhone 16 battery life test",
            url="https://gsmarena.com/iphone16-battery",
            snippet="Active use score and charging speed", provider="x")),
    ]
    for expect, label, result in cases:
        ok, why = ag3.is_relevant(result, topic, lang="vi")
        mark = "NHẬN " if ok else "LOẠI "
        print(f"    [{mark}] {label:<42} [{result.domain}] {why[:44]}")
        assert ok == expect, f"{label}: kỳ vọng {expect}, nhận {ok}"

    # Brief tiếng khác thì không áp điều kiện tiếng Việt
    ok_en, _ = ag3.is_relevant(cases[3][2], topic, lang="en")
    print(f"    brief tiếng Anh -> cnbc.com được nhận? {ok_en} (điều kiện tiếng Việt chỉ áp khi lang=vi)")
    assert ok_en is True
    print("    -> OK (đúng 4 domain rác đo được khi chạy thật đều bị loại)")

    # ---------- 13. Phanh chi phí: vòng không tiến triển thì dừng ----------
    print("\n[13] thêm nguồn mà không thu thêm được gì -> dừng ngay, không đốt tiếp")

    class _UselessCollector:
        """Đọc được trang nhưng không ra pain point, review hay fact nào."""

        def __init__(self):
            self.calls = 0

        def run(self, state):
            self.calls += 1
            for item in state.evidence.all(["url", "review", "product_page"]):
                if not item.content:
                    item.content = "Trang đọc được nhưng không có thông tin hữu ích."
            return state

    useless = _UselessCollector()
    waste = make_state(max_sources=30, max_rounds=3)
    waste = GapFillingResearcherAgent(
        llm, search=mock_search(), verbose=False, max_rounds=3,
        fact_collector=useless, pain_point_analyst=_BrokenAnalyst(),
    ).run(waste)
    gf_waste = waste.metadata["gap_filling"]
    print(f"    stop_reason   : {gf_waste['stop_reason']}")
    print(f"    vòng đã dùng  : {gf_waste['rounds_used']}/3")
    print(f"    nguồn đã tiêu : {waste.budget.as_dict()['sources_used']}/30")
    print(f"    tiến triển vòng 1: {gf_waste['rounds'][0].get('progress')}")
    assert gf_waste["stop_reason"] == "no_progress", \
        f"phải dừng vì không tiến triển, không phải {gf_waste['stop_reason']}"
    assert gf_waste["rounds_used"] == 1, "phải dừng ngay sau vòng đầu không tiến triển"
    assert useless.calls == 1, "không được gọi lại collector cho vòng thứ hai"
    print("    -> OK (trước đây chạy hết 3 vòng, tiêu $0,018 để không thu thêm gì)")

    # ---------- 10. Số liệu cho báo cáo ----------
    print("\n[10] metadata cho báo cáo đánh giá")
    gf = loop.metadata["gap_filling"]
    for key in ("criteria", "rounds_used", "stop_reason", "queries_used", "rounds",
                "final_audit", "sources_rejected_as_irrelevant"):
        assert key in gf, f"thiếu khoá {key}"
    print("    tiêu chí:", json.dumps(gf["criteria"], ensure_ascii=False))
    print("    nhật ký vòng:", json.dumps([{k: r[k] for k in ('round', 'action') if k in r}
                                           for r in gf["rounds"]], ensure_ascii=False))
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B1.4 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
