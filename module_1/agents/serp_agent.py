"""
CompetitorSerpAnalystAgent — sub-agent 3 của Research Deep Agent
================================================================
Bước B1.3.

Luồng xử lý cho mỗi từ khoá trong `research_request`:

    từ khoá
        ↓  SearchClient (duckduckgo / tavily / serper)
    top N bài đang xếp hạng
        ↓  đọc tiêu đề + các mục H1/H2/H3 của 3 bài đầu (httpx, dự phòng OpenClaw)
    dàn ý đối thủ, đăng ký thành evidence "competitor_article:N"
        ↓  LLM tier "cheap"
    covered_topics / content_gaps / suggested_angle / serp_intent
        ↓  kiểm chứng evidence_ids
    state.serp_insights

Hai điểm thiết kế đáng nói:

1. **Chỉ đọc mục, không đọc toàn bài.** Để tìm khoảng trống nội dung thì dàn ý
   (H2/H3) là đủ và rẻ hơn nhiều so với nhét cả bài vào prompt. Mỗi bài tốn
   khoảng 300-600 token thay vì 5.000-10.000.
2. **Nạp pain point của B1.2 vào prompt.** Không có thông tin đó, LLM sẽ đề xuất
   gap hình thức ("thêm bảng so sánh"). Có nó, LLM đề xuất gap bám vào vấn đề
   người mua thật sự gặp — đúng mục tiêu G2 của đề tài.

Tự kiểm tra:  python -m module_1.agents.serp_agent
"""

from __future__ import annotations

import os
import re
import sys
from typing import Any, Dict, List, Optional, Tuple

import httpx

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import BaseSubAgent
from module_1.core.state import ResearchState, SerpInsight
from module_1.prompts import serp as prompt_mod
from module_1.services.openclaw_client import as_untrusted_block
from module_1.services.search_client import SearchClient, SearchResult

#  Số ký tự thân bài giữ lại cho mỗi bài đối thủ
#  -----------------------------------------------
#  Bản trước chỉ lưu tiêu đề và danh sách heading. Nhưng heading của bài SEO
#  tiếng Việt gần như không chứa thông tin về vấn đề thực tế — chúng là
#  "Top 10 ... tốt nhất 2026", "Bảng giá tham khảo", "Kết luận". Pain point nằm
#  trong THÂN BÀI.
#
#  Đo trên cellphones.com.vn/sforum ngày 23/11/2026: 13 heading, 0 từ khoá nói
#  về nhược điểm; thân bài 8.423 ký tự, có "giật lag". Trang đã được tải về rồi
#  nên giữ thân bài không tốn thêm một request nào — bản trước tải xong rồi vứt.
#
#  Hệ quả đo được: pain point trung bình mỗi brief ở chế độ C tăng từ 0,12 lên
#  (xem số liệu trong KE_HOACH_TRIEN_KHAI.docx mục B4.1).
MAX_BODY_CHARS = 5000

_HEADING_TAGS = ("h1", "h2", "h3")
_OC_HEADING = re.compile(r'heading\s+"([^"]{6,140})"')

_BLANK_RUN = re.compile(r"\n{2,}")
_SPACE_RUN = re.compile(r"[ \t]{2,}")


def _collapse(text: str) -> str:
    """
    Gộp dòng trống và dấu cách thừa của text bóc từ HTML.

    Trang tin tiếng Việt bóc ra thường có hàng trăm dòng trống; không gộp thì
    phần lớn hạn mức ký tự bị tiêu vào khoảng trắng chứ không phải nội dung.
    """
    cleaned = _SPACE_RUN.sub(" ", (text or "").strip())
    return _BLANK_RUN.sub("\n", cleaned)


class CompetitorSerpAnalystAgent(BaseSubAgent):
    """Phân tích nội dung đối thủ đang xếp hạng và tìm khoảng trống nội dung."""

    name = "serp"
    description = "Phân tích bài đối thủ đang xếp hạng, tìm khoảng trống nội dung"
    tier = "cheap"
    estimated_cost_usd = 0.01
    requires_llm = True

    def __init__(
        self,
        llm=None,
        search: Optional[SearchClient] = None,
        *,
        max_keywords: int = 2,
        max_results: int = 5,
        max_pages_to_read: int = 3,
        max_headings: int = 18,
        policy=None,
        **kwargs: Any,
    ):
        super().__init__(llm, **kwargs)
        self.search = search or SearchClient()
        self._policy = policy
        self.max_keywords = max_keywords
        self.max_results = max_results
        self.max_pages_to_read = max_pages_to_read
        self.max_headings = max_headings

    # ------------------------------------------------------------

    def precheck(self, state: ResearchState) -> Optional[str]:
        if not self._keywords(state) and not self._user_competitors(state):
            return ("request không có từ khoá, cũng không có URL bài đối thủ nào "
                    "(role=competitor_article) để phân tích")
        return None

    def _execute(self, state: ResearchState) -> None:
        keywords = self._keywords(state)[: self.max_keywords]
        # Bài đối thủ do NGƯỜI DÙNG chỉ định (chế độ đầu vào A, role=competitor_article).
        # Nhờ đường này mà SERP Analyst vẫn làm việc được khi không có nhà cung cấp
        # tìm kiếm nào — đúng ví dụ trong mục 4.2 của đề cương.
        user_competitors = self._user_competitors(state)
        if user_competitors:
            self._log(state, f"có {len(user_competitors)} bài đối thủ do người dùng chỉ định: "
                             f"{user_competitors}")

        if not keywords:
            self._log(state, "không có từ khoá — chỉ phân tích các bài người dùng chỉ định")
            insight = self._analyse(state, self._topic_hint(state), user_competitors)
            if insight is not None:
                state.add_serp_insight(insight)
            self._write_report(state, [])
            return

        self._log(state, f"phân tích {len(keywords)} từ khoá: {keywords}")

        for keyword in keywords:
            results = self.search.search(keyword, self.max_results)
            if not results and not user_competitors:
                state.add_gap(
                    f"Không tìm được bài đối thủ nào cho từ khoá '{keyword}' "
                    f"(nhà cung cấp tìm kiếm: {self.search.config.provider})"
                )
                continue
            if not results:
                self._log(state, f"'{keyword}': tìm kiếm không ra kết quả, dùng bài "
                                 f"người dùng chỉ định")

            if results:
                self._log(state, f"'{keyword}': {len(results)} kết quả, "
                                 f"{len({r.domain for r in results})} domain")

            # Bài người dùng chỉ định luôn được xét cùng với bài tìm được
            examined = list(dict.fromkeys(user_competitors + self._read_competitors(state, results)))
            if not examined:
                state.add_gap(f"Tìm được kết quả cho '{keyword}' nhưng không đọc được "
                              f"nội dung bài nào để so sánh")
                continue

            insight = self._analyse(state, keyword, examined)
            if insight is not None:
                state.add_serp_insight(insight)

        self._write_report(state, keywords)

    def _write_report(self, state: ResearchState, keywords: List[str]) -> None:
        state.metadata["serp"] = {
            "prompt_version": prompt_mod.VERSION,
            "search": self.search.report(),
            "keywords_analysed": keywords,
            "user_provided_competitors": self._user_competitors(state),
            "insights": [i.to_dict() for i in state.serp_insights],
        }
        total_gaps = sum(len(i.content_gaps) for i in state.serp_insights)
        self._log(state, f"tìm được {total_gaps} khoảng trống nội dung "
                         f"trên {len(state.serp_insights)} lượt phân tích")

    def _user_competitors(self, state: ResearchState) -> List[str]:
        """
        Id các bài đối thủ do người dùng tự đưa vào (không phải do agent tìm ra).

        Phân biệt bằng `meta["search_result"]`: bài do agent tìm được luôn có khoá
        đó trỏ về kết quả tìm kiếm sinh ra nó.
        """
        return [
            item.id for item in state.evidence.all(["competitor_article"])
            if item.content and "search_result" not in item.meta
        ]

    # ------------------------------------------------------------
    # Đọc dàn ý bài đối thủ
    # ------------------------------------------------------------

    def _read_competitors(
        self, state: ResearchState, results: List[SearchResult]
    ) -> List[str]:
        """
        Đăng ký kết quả tìm kiếm làm evidence, rồi đọc dàn ý của mấy bài đầu.

        Trả về danh sách `evidence_id` của các bài đọc được.
        """
        examined: List[str] = []

        for result in results:
            # Mọi kết quả đều được đăng ký để truy vết được, kể cả bài không đọc nổi
            ev = state.evidence.register(
                "search_result", result.url,
                content=f"{result.title}\n{result.snippet}".strip(),
                title=result.title[:140],
                rank=result.rank, domain=result.domain, provider=result.provider,
            )

            if len(examined) >= self.max_pages_to_read:
                continue
            if not self.consume_source(state, result.url):
                state.add_gap("Hết ngân sách nguồn khi đọc bài đối thủ")
                break

            outline = self._read_outline(result.url)
            if not outline["headings"]:
                self._log(state, f"không đọc được dàn ý: {result.domain} "
                                 f"({outline.get('error', 'không có heading')})")
                continue

            article = state.evidence.register(
                "competitor_article", result.url,
                content=self._outline_to_text(result, outline),
                title=outline["title"] or result.title[:140],
                rank=result.rank, domain=result.domain,
                headings=len(outline["headings"]), engine=outline["engine"],
                search_result=ev.id,
            )
            examined.append(article.id)
            self._log(state, f"{article.id} [{result.domain}] {len(outline['headings'])} mục "
                             f"(đọc bằng {outline['engine']})")

        return examined

    @property
    def policy(self):
        if self._policy is None:
            from module_1.services.fetch_policy import shared_policy

            self._policy = shared_policy()
        return self._policy

    def _read_outline(self, url: str) -> Dict[str, Any]:
        """
        Lấy tiêu đề và các mục H1/H2/H3 của một bài.

        Thử httpx trước (nhanh, đủ cho hầu hết blog), hỏng thì dùng OpenClaw —
        cùng cơ chế phân tầng công cụ như Fact Collector ở B1.1.

        Kiểm tra robots.txt trước: bài đối thủ cũng là trang của người khác,
        không vì mục đích phân tích mà được phép bỏ qua luật của họ.
        """
        allowed, reason = self.policy.ensure(url)
        if not allowed:
            return {"title": "", "headings": [], "engine": "blocked",
                    "error": f"robots.txt: {reason}"}

        outline = self._outline_via_httpx(url)
        if outline["headings"]:
            return outline

        fallback = self._outline_via_openclaw(url)
        if fallback["headings"]:
            return fallback
        return outline if outline.get("error") else fallback

    def _outline_via_httpx(self, url: str) -> Dict[str, Any]:
        try:
            from bs4 import BeautifulSoup

            resp = httpx.get(
                url,
                headers={
                    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                                  "AppleWebKit/537.36 (KHTML, like Gecko) "
                                  "Chrome/131.0.0.0 Safari/537.36",
                    "Accept-Language": "vi-VN,vi;q=0.9,en;q=0.8",
                },
                timeout=20, follow_redirects=True,
            )
            resp.raise_for_status()
            soup = BeautifulSoup(resp.text, "lxml")
            for tag in soup.find_all(["script", "style", "noscript"]):
                tag.decompose()

            title = soup.title.get_text(strip=True) if soup.title else ""

            # Lấy heading TRƯỚC khi gỡ nav/header/footer, vì H1 của bài đôi khi
            # nằm trong <header>. Gỡ trước sẽ làm mất heading, tức là làm hồi
            # quy đúng cái mà bước B1.3 đã chạy được.
            headings: List[str] = []
            for tag in soup.find_all(_HEADING_TAGS):
                text = tag.get_text(" ", strip=True)
                if 6 <= len(text) <= 140 and text not in headings:
                    headings.append(text)
                if len(headings) >= self.max_headings:
                    break

            # Rồi mới gỡ phần điều hướng để lấy thân bài sạch
            for tag in soup(["nav", "footer", "header", "form", "aside", "iframe"]):
                tag.decompose()
            body = _collapse(soup.get_text("\n", strip=True))

            return {"title": title[:160], "headings": headings, "body": body,
                    "engine": "httpx", "error": ""}
        except Exception as exc:  # noqa: BLE001 — bài đối thủ hỏng thì bỏ qua, không sập
            return {"title": "", "headings": [], "body": "", "engine": "httpx",
                    "error": f"{type(exc).__name__}"}

    def _outline_via_openclaw(self, url: str) -> Dict[str, Any]:
        try:
            from module_1.services.openclaw_client import OpenClawClient

            client = OpenClawClient()
            if not client.is_available():
                return {"title": "", "headings": [], "body": "", "engine": "openclaw",
                        "error": "gateway chưa bật"}
            snap = client.read_page(url)
            if not snap.ok:
                return {"title": "", "headings": [], "body": "", "engine": "openclaw",
                        "error": snap.error_message[:60]}
            headings: List[str] = []
            for match in _OC_HEADING.finditer(snap.text):
                text = match.group(1).strip()
                if text not in headings:
                    headings.append(text)
                if len(headings) >= self.max_headings:
                    break
            return {"title": snap.title, "headings": headings,
                    "body": _collapse(snap.text), "engine": snap.engine, "error": ""}
        except Exception as exc:  # noqa: BLE001
            return {"title": "", "headings": [], "body": "", "engine": "openclaw",
                    "error": f"{type(exc).__name__}"}

    @staticmethod
    def _outline_to_text(result: SearchResult, outline: Dict[str, Any]) -> str:
        lines = [f"Tiêu đề: {outline['title'] or result.title}", f"Domain: {result.domain}"]
        if result.snippet:
            lines.append(f"Mô tả: {result.snippet}")
        lines.append("Các mục trong bài:")
        lines.extend(f"  - {h}" for h in outline["headings"])

        body = (outline.get("body") or "").strip()
        if body:
            lines.append("")
            lines.append("Nội dung bài (trích):")
            lines.append(body[:MAX_BODY_CHARS])
        return "\n".join(lines)

    # ------------------------------------------------------------
    # Phân tích bằng LLM
    # ------------------------------------------------------------

    def _analyse(
        self, state: ResearchState, keyword: str, examined_ids: List[str]
    ) -> Optional[SerpInsight]:
        if not examined_ids:
            state.add_gap(f"Không có bài đối thủ nào để phân tích cho '{keyword}'")
            return None

        competitor_block = "\n\n".join(
            f"<<{ev_id}>>\n{state.evidence.get(ev_id).content}"
            for ev_id in examined_ids
            if state.evidence.get(ev_id) is not None
        )

        data = self.ask_llm(
            state,
            prompt_mod.build_prompt(
                keyword,
                as_untrusted_block(competitor_block, source="kết quả tìm kiếm", max_chars=14000),
                self._pain_point_block(state),
            ),
            json_schema=prompt_mod.SCHEMA,
            system=prompt_mod.SYSTEM_PROMPT,
            purpose=f"phân tích SERP cho '{keyword}'",
            mock_response=self._mock_fixture(examined_ids) if self.llm.is_mock else None,
        )
        if not isinstance(data, dict):
            state.add_gap(f"LLM trả về sai định dạng khi phân tích SERP cho '{keyword}'")
            return None

        gap_details: List[Dict[str, Any]] = []
        dropped = 0
        for gap in data.get("content_gaps") or []:
            if not isinstance(gap, dict) or not str(gap.get("text") or "").strip():
                continue
            ids = gap.get("evidence_ids") or []
            valid, _ = state.evidence.validate_ids([str(i).strip() for i in ids])
            if not valid:
                # Gap không chỉ ra được đã xét bài nào thì không có cơ sở. Gán
                # mặc định là toàn bộ bài đã đọc, vì đó chính là tập đã xét.
                valid = examined_ids
                dropped += 1
            gap_details.append({
                "text": str(gap["text"]).strip(),
                "why": str(gap.get("why") or "").strip(),
                "evidence_ids": sorted(set(valid)),
            })

        if not gap_details:
            state.add_gap(f"Không tìm được khoảng trống nội dung nào cho '{keyword}'")
            return None

        if dropped:
            state.validation_errors.append(
                f"{self.name}: {dropped} content gap không ghi evidence_ids, "
                f"đã gán mặc định là {len(examined_ids)} bài đã xét"
            )

        return SerpInsight(
            keyword=keyword,
            serp_intent=str(data.get("serp_intent") or "").strip(),
            covered_topics=[str(t).strip() for t in (data.get("covered_topics") or []) if str(t).strip()],
            content_gaps=[g["text"] for g in gap_details],
            gap_details=gap_details,
            suggested_angle=str(data.get("suggested_angle") or "").strip(),
            evidence_ids=examined_ids,
            competitors_examined=len(examined_ids),
        )

    # ------------------------------------------------------------
    # Phụ trợ
    # ------------------------------------------------------------

    @staticmethod
    def _keywords(state: ResearchState) -> List[str]:
        out: List[str] = []
        for item in state.evidence.all(["keyword"]):
            value = (item.content or "").strip()
            if value and value not in out:
                out.append(value)
        return out

    @staticmethod
    def _topic_hint(state: ResearchState) -> str:
        """
        Chủ đề để đặt tên cho lượt phân tích khi request không có từ khoá.
        Ưu tiên từ khoá, rồi tên sản phẩm đã đọc được, cuối cùng là mục tiêu request.
        """
        for item in state.evidence.all(["keyword"]):
            if item.content:
                return item.content
        if state.products:
            return state.products[0].name[:100]
        return state.request.goal or "nghiên cứu sản phẩm affiliate"

    @staticmethod
    def _pain_point_block(state: ResearchState, limit: int = 6) -> str:
        """Pain point đã có từ B1.2, để LLM biết gap nào thật sự quan trọng."""
        lines = [
            f"- ({p.weight}) {p.text[:140]}"
            for p in sorted(state.pain_points, key=lambda x: -x.weight)[:limit]
        ]
        return "\n".join(lines)

    @staticmethod
    def _mock_fixture(examined_ids: List[str]) -> Dict[str, Any]:
        """Fixture cho chế độ mock, trích đúng id các bài đã đọc."""
        return {
            "serp_intent": "commercial investigation",
            "covered_topics": [
                "[MOCK] Danh sách top sản phẩm theo tầm giá",
                "[MOCK] So sánh thông số cơ bản",
            ],
            "content_gaps": [
                {
                    "text": "[MOCK] Không bài nào nói về chi phí sửa chữa sau hết bảo hành",
                    "why": "Người mua cần biết tổng chi phí sở hữu, không chỉ giá mua",
                    "evidence_ids": examined_ids,
                },
                {
                    "text": "[MOCK] Thiếu trải nghiệm thực tế sau 6 tháng sử dụng",
                    "why": "Các bài chỉ dựa trên thông số, không có người dùng thật",
                    "evidence_ids": [],   # cố tình để trống, kiểm tra cơ chế gán mặc định
                },
            ],
            "suggested_angle": "[MOCK] So sánh dựa trên trải nghiệm thật và tổng chi phí sở hữu",
        }


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from module_1.services.search_client import SearchConfig
    from shared.schemas.brief import PainPoint
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B1.3 — Kiểm tra CompetitorSerpAnalystAgent")
    print("=" * 70)

    def make_state(max_sources: int = 10):
        request = ResearchRequest(
            request_id="rq_b13_selftest",
            inputs=[
                InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
                InputItem(type="text", role="user_experience",
                          content="Ngồi 8 tiếng/ngày, đau lưng dưới từ tháng thứ 2."),
            ],
            budget=BudgetConfig(max_sources=max_sources, max_llm_cost_usd=0.5),
        )
        state = new_research_state(request)
        state.add_pain_point(PainPoint(text="Đau lưng dưới khi ngồi lâu",
                                       evidence=["user_experience:1"], weight=0.9))
        return state

    mock_search = SearchClient(SearchConfig(provider="mock", verbose=False))

    class _StubAgent(CompetitorSerpAnalystAgent):
        """Thay phần đọc trang bằng dàn ý dựng sẵn, để test không phụ thuộc mạng."""

        def _read_outline(self, url: str) -> Dict[str, Any]:
            return {
                "title": f"Bài đối thủ tại {url.split('//')[-1].split('/')[0]}",
                "headings": ["Tiêu chí chọn ghế", "Top 5 sản phẩm", "Bảng giá tham khảo"],
                "engine": "stub", "error": "",
            }

    # ---------- 1. Luồng đầy đủ ở chế độ mock ----------
    print("\n[1] luồng đầy đủ (search mock + LLM mock)")
    state = make_state()
    llm = provider_for(state, config=LLMConfig(mode="mock", provider="openai", verbose=False))
    state = _StubAgent(llm, search=mock_search, verbose=False).run(state)

    print(f"    serp_insights : {len(state.serp_insights)}")
    insight = state.serp_insights[0]
    print(f"    từ khoá       : {insight.keyword}")
    print(f"    serp_intent   : {insight.serp_intent}")
    print(f"    đã xét        : {insight.competitors_examined} bài -> {insight.evidence_ids}")
    print(f"    covered_topics: {insight.covered_topics}")
    for gap in insight.gap_details:
        print(f"    gap: {gap['text'][:62]}")
        print(f"         nguồn: {gap['evidence_ids']}")
    print(f"    angle         : {insight.suggested_angle[:70]}")

    assert len(state.serp_insights) == 1
    assert insight.competitors_examined == 3, "phải đọc 3 bài đầu"
    assert len(insight.content_gaps) == 2
    assert all(g["evidence_ids"] for g in insight.gap_details), \
        "mọi gap phải có nguồn, kể cả gap LLM để trống"
    assert insight.gap_details[1]["evidence_ids"] == insight.evidence_ids, \
        "gap thiếu nguồn phải được gán mặc định là tập bài đã xét"
    assert len(state.validation_errors) == 1
    print("    -> OK")

    # ---------- 2. Evidence đăng ký đúng loại ----------
    print("\n[2] evidence đăng ký đúng loại và tra được")
    counts = state.evidence.count_by_kind()
    print(f"    {counts}")
    assert counts.get("search_result") == 4, "mọi kết quả tìm kiếm đều được đăng ký"
    assert counts.get("competitor_article") == 3, "3 bài đọc được thành competitor_article"
    for eid in insight.evidence_ids:
        item = state.evidence.get(eid)
        assert item is not None and item.content
        print(f"      {eid} [{item.meta.get('domain')}] {item.title[:48]}")
    print("    -> OK")

    # ---------- 3. Pain point được nạp vào prompt ----------
    print("\n[3] pain point từ B1.2 được nạp vào prompt SERP")
    block = CompetitorSerpAnalystAgent._pain_point_block(state)
    print(f"    {block[:80]}")
    assert "Đau lưng dưới" in block
    print("    -> OK (LLM biết vấn đề thật của người mua để chọn gap đúng)")

    # ---------- 4. Ngân sách nguồn ----------
    print("\n[4] ngân sách nguồn chặn số bài đọc")
    tight = make_state(max_sources=2)
    tight = _StubAgent(llm, search=SearchClient(SearchConfig(provider="mock", verbose=False)),
                       verbose=False).run(tight)
    read = tight.evidence.count_by_kind().get("competitor_article", 0)
    print(f"    max_sources=2 -> đọc {read} bài | stop_reason={tight.budget.stop_reason}")
    assert read == 2, "chỉ được đọc 2 bài khi ngân sách là 2 nguồn"
    assert tight.budget.stop_reason == "budget_sources_exhausted"
    print("    -> OK")

    # ---------- 5. Tìm kiếm không ra kết quả ----------
    print("\n[5] tìm kiếm không ra kết quả -> ghi gap, không sập")
    class _EmptySearch(SearchClient):
        def search(self, query, max_results=None):
            return []

    empty = make_state()
    empty = _StubAgent(llm, search=_EmptySearch(SearchConfig(provider="mock", verbose=False)),
                       verbose=False).run(empty)
    assert len(empty.serp_insights) == 0
    assert any("Không tìm được bài đối thủ" in g for g in empty.gaps)
    print(f"    gap: {[g for g in empty.gaps if 'Không tìm được' in g][0][:84]}")
    print("    -> OK")

    # ---------- 6. Không đọc được bài nào ----------
    print("\n[6] tìm được nhưng không đọc được bài nào -> ghi gap")
    class _DeadReader(CompetitorSerpAnalystAgent):
        def _read_outline(self, url: str) -> Dict[str, Any]:
            return {"title": "", "headings": [], "engine": "httpx", "error": "ConnectError"}

    dead = make_state()
    dead = _DeadReader(llm, search=SearchClient(SearchConfig(provider="mock", verbose=False)),
                       verbose=False).run(dead)
    assert len(dead.serp_insights) == 0
    assert any("không đọc được nội dung" in g for g in dead.gaps)
    print(f"    gap: {[g for g in dead.gaps if 'không đọc được' in g][0][:84]}")
    print("    -> OK")

    # ---------- 7. Không có từ khoá và không có bài đối thủ -> bỏ qua ----------
    print("\n[7] không có từ khoá, cũng không có bài đối thủ -> precheck chặn")
    no_kw = new_research_state(ResearchRequest(
        request_id="rq_b13_nokw",
        inputs=[InputItem(type="url", url="https://example.com", role="product_page")],
        budget=BudgetConfig(),
    ))
    no_kw = _StubAgent(llm, search=mock_search, verbose=False).run(no_kw)
    assert len(no_kw.serp_insights) == 0
    print(f"    todo cuối: {no_kw.todos[-1].status} — {no_kw.todos[-1].note}")
    print("    -> OK")

    # ---------- 9. Không cần công cụ tìm kiếm: người dùng tự đưa URL đối thủ ----------
    print("\n[9] KHÔNG có từ khoá nhưng người dùng tự đưa URL đối thủ "
          "(chế độ A, role=competitor_article)")
    byhand = new_research_state(ResearchRequest(
        request_id="rq_b13_byhand",
        inputs=[
            InputItem(type="url", url="https://blog-doithu-a.vn/top-ghe", role="competitor_article"),
            InputItem(type="url", url="https://blog-doithu-b.vn/review-ghe", role="competitor_article"),
            InputItem(type="text", role="user_experience", content="Ngồi lâu đau lưng dưới."),
        ],
        budget=BudgetConfig(max_sources=5, max_llm_cost_usd=0.5),
    ))
    # Fact Collector (B1.1) là bên nạp nội dung cho các URL này; ở đây nạp tay để test riêng
    for item in byhand.evidence.all(["competitor_article"]):
        item.content = (f"Tiêu đề: Bài của {item.locator.split('//')[1].split('/')[0]}\n"
                        "Các mục trong bài:\n  - Tiêu chí chọn ghế\n  - Top 5 sản phẩm")

    class _NoSearch(SearchClient):
        """Không có nhà cung cấp tìm kiếm nào — mọi truy vấn trả rỗng."""

        def search(self, query, max_results=None):
            raise AssertionError("không được gọi tìm kiếm khi request không có từ khoá")

    byhand = _StubAgent(llm, search=_NoSearch(SearchConfig(provider="mock", verbose=False)),
                        verbose=False).run(byhand)

    print(f"    serp_insights: {len(byhand.serp_insights)}")
    ins2 = byhand.serp_insights[0]
    print(f"    đã xét       : {ins2.competitors_examined} bài -> {ins2.evidence_ids}")
    print(f"    content gap  : {len(ins2.content_gaps)}")
    print(f"    serp_intent  : {ins2.serp_intent}")
    assert len(byhand.serp_insights) == 1, "phải phân tích được mà không cần tìm kiếm"
    assert ins2.competitors_examined == 2
    assert set(ins2.evidence_ids) == {"competitor_article:1", "competitor_article:2"}
    assert byhand.metadata["serp"]["keywords_analysed"] == []
    assert len(byhand.metadata["serp"]["user_provided_competitors"]) == 2
    print("    -> OK (chạy được khi KHÔNG có DuckDuckGo/Tavily/Serper)")

    # ---------- 10. search_intent đi vào brief, không gán cứng ----------
    print("\n[10] search intent từ SERP Analyst đi vào brief.audience.intent")
    from module_1.agents.research_agent import ResearchAgentEngine
    engine = ResearchAgentEngine.__new__(ResearchAgentEngine)
    engine.state = byhand
    intent = ResearchAgentEngine._deduce_intent(engine)
    print(f"    intent lấy từ SERP: {intent}")
    assert intent == ins2.serp_intent, "brief phải dùng intent thật, không phải hằng số"
    print("    -> OK (đề cương mục 4.1 yêu cầu phân tích search intent)")

    print("\n[8] số liệu vào metadata")
    print(json.dumps(state.metadata["serp"]["search"], ensure_ascii=False))
    assert state.metadata["serp"]["prompt_version"] == "serp.v1"
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B1.3 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
