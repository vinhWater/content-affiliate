"""
ResearchAgentEngine — bộ điều phối của Research Deep Agent
==========================================================
Trước đây file này tự làm mọi việc bằng if/else và lấy dữ liệu từ
`services/crawler.py` — một hàm trả về sản phẩm gán cứng bất kể URL. Nghĩa là
mọi brief sinh ra đều là văn bản viết sẵn trong code, không phải kết quả nghiên cứu.

Từ bước B1.1 trở đi, file này chỉ còn **điều phối**: dựng `ResearchState`, gọi
lần lượt các sub-agent, rồi gom kết quả thành `brief.v2`. Mỗi sub-agent tự lo
phần việc của nó, tự ghi chi phí và tự kiểm tra ngân sách (xem `agents/base.py`).

Trạng thái hiện tại của đường dây:

    Input Normalizer        -> services/normalizer.py          ĐÃ THẬT (đủ 5 chế độ, B2.3)
    [1] Fact Collector      -> agents/fact_collector_agent.py  ĐÃ THẬT (OpenClaw + LLM)
    [2] Pain-point Analyst  -> agents/pain_point_agent.py       ĐÃ THẬT (gom cụm bằng LLM)
    [3] SERP Analyst        -> agents/serp_agent.py             ĐÃ THẬT (search + đọc dàn ý)
    [4] Gap-filling         -> agents/gap_filling_agent.py      ĐÃ THẬT (vòng lặp tự bù nguồn)
    [5] Insight Synthesizer -> agents/synthesizer.py            ĐÃ THẬT (LLM tier strong)
    Chốt kiểm cuối          -> core/validator.py                B2.2 — mọi brief đều phải đi qua

Những phần "tạm thời" đều được ghi rõ trong `brief.metadata.pending_steps` để
người đọc brief biết chỗ nào chưa phải sản phẩm hoàn chỉnh.
"""

from __future__ import annotations

import os
import sys
import uuid
from typing import Any, Callable, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import provider_for
from module_1.agents.fact_collector_agent import ProductFactCollectorAgent
from module_1.agents.gap_filling_agent import GapFillingResearcherAgent
from module_1.agents.pain_point_agent import PainPointAnalystAgent
from module_1.agents.serp_agent import CompetitorSerpAnalystAgent
from module_1.agents.synthesizer import InsightSynthesizerAgent
from module_1.core.state import TODO_DONE, ResearchState, new_research_state
from module_1.core.validator import EvidenceValidator, ValidationReport
from module_1.llm import LLMError, LLMProvider, safe_print
from shared.schemas.brief import (
    Audience,
    AudienceInsight,
    AudienceInsights,
    ContentBrief,
    OutlineSection,
    PainPoint,
    ProductItem,
)
from shared.schemas.research_request import ResearchRequest

# Các bước trong kế hoạch CHƯA làm mà người đọc brief cần biết — ghi vào
# brief.metadata.pending_steps để minh bạch.
#
# QUY TẮC BẢO TRÌ: làm xong bước nào thì XOÁ khỏi đây.
#
# Danh sách này đã báo sai HAI LẦN:
#   * 22/11/2026: vẫn ghi B2.3 và B3.1 là chưa làm sau khi cả hai đã xong.
#   * 24/11/2026: sửa lần một bằng cách thêm COMPLETED_STEPS gõ tay và phép
#     thử "hai danh sách không giao nhau". Rồi làm xong B3.3 và B3.4 mà quên
#     thêm vào COMPLETED_STEPS — nên phép thử vẫn xanh trong khi brief vẫn
#     khai "chưa có webhook". Một cái khoá dựa vào việc người ta nhớ cập nhật
#     hai danh sách thì không phải cái khoá.
#
# Cách khoá hiện tại không cần ai nhớ gì: mỗi bước gắn với FILE nó sinh ra
# (STEP_ARTIFACTS). File đã có trên đĩa mà bước vẫn nằm trong PENDING_STEPS
# thì phép thử đỏ.
#
# Chỉ liệt kê bước ẢNH HƯỞNG TỚI NGƯỜI DÙNG BRIEF, không liệt kê mọi việc
# còn lại của kế hoạch.
# Rỗng từ 27/11/2026: B4.2 đã đo độ chính xác insight trên nhãn người gán
# (UIT-ViSFD), xem module_1/eval/REPORT.md. Giữ B4.2 ở đây sau khi
# results.json đã có số live thì phép thử số 1 báo đỏ.
PENDING_STEPS: Dict[str, str] = {}


def _eval_measured_live(repo_root: str) -> bool:
    """
    B4.2 chỉ tính là xong khi đã có số độ chính xác THẬT: results.json có ít
    nhất một chủ đề đã gán nhãn và lần chạy dùng LLM live.

    Không dùng "file run_eval.py tồn tại" như các bước khác: file đó có từ
    27/11/2026 nhưng chưa có nhãn, và brief khai "đã đo độ chính xác" lúc ấy
    là khai sai theo chiều ngược lại.
    """
    import json as _json

    path = os.path.join(repo_root, "module_1", "eval", "results.json")
    try:
        with open(path, encoding="utf-8") as fh:
            data = _json.load(fh)
    except (OSError, ValueError):
        return False
    return bool(data.get("labels")) and "live" in str(data.get("llm_mode_eval", ""))


# Dấu hiệu "bước đã xong" — đường dẫn file (tính từ gốc repo) hoặc một hàm
# nhận gốc repo và trả True/False. Có dấu hiệu nghĩa là bước đã xong, nên
# không được nằm trong PENDING_STEPS.
STEP_ARTIFACTS = {
    "B2.3": "module_1/services/file_parser.py",
    "B3.1": "module_1/storage/db.py",
    "B3.2": "module_1/api/routes_brief.py",
    "B3.3": "module_1/services/webhook.py",
    "B3.4": "module_1/dashboard/index.html",
    "B4.2": _eval_measured_live,
    "B4.3": "module_1/n8n/research_flow.json",
}


def step_done(step: str, repo_root: str) -> bool:
    marker = STEP_ARTIFACTS.get(step)
    if marker is None:
        return False
    if callable(marker):
        return bool(marker(repo_root))
    return os.path.exists(os.path.join(repo_root, marker))

# Giữ lại cho tương thích với phép thử cũ; nguồn sự thật là STEP_ARTIFACTS.
COMPLETED_STEPS = (
    "B0.1", "B0.2", "B1.1", "B1.1b", "B1.2", "B1.3", "B1.4", "B1.5",
    "B2.1", "B2.2", "B2.3", "B3.1", "B3.2", "B3.3", "B3.4", "B4.1", "B4.3",
)


def _env_flag(name: str, default: bool) -> bool:
    """Đọc cờ bật/tắt từ biến môi trường."""
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


class ResearchAgentEngine:
    """
    Điều phối một yêu cầu nghiên cứu từ `research_request.v1` tới `brief.v1`.

    Giữ nguyên hai thứ mà `main.py` đang dùng: `run()` và `trace_log`.
    """

    def __init__(
        self,
        request: ResearchRequest,
        llm: Optional[LLMProvider] = None,
        collector_engine: str = "auto",
        verbose: bool = True,
        use_graph: Optional[bool] = None,
        plan_with_llm: Optional[bool] = None,
        on_progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    ):
        """
        Args:
            use_graph:     điều phối bằng LangGraph (B2.1). None thì đọc biến môi
                           trường `USE_GRAPH`, mặc định bật.
            plan_with_llm: node `plan` có gọi LLM để nêu câu hỏi nghiên cứu không.
                           None thì đọc `PLAN_WITH_LLM`, mặc định bật.
            on_progress:   `f(node, graph_state)` gọi sau mỗi node, để API cập
                           nhật tiến độ trong lúc phiên còn đang chạy.
        """
        self.request = request
        self.verbose = verbose
        self.state: ResearchState = new_research_state(request)
        self.collector_engine = collector_engine
        self.use_graph = _env_flag("USE_GRAPH", True) if use_graph is None else use_graph
        self.plan_with_llm = (
            _env_flag("PLAN_WITH_LLM", True) if plan_with_llm is None else plan_with_llm
        )
        self.on_progress = on_progress

        # Provider dùng chung sổ chi phí với state. Nếu .env đặt live mà thiếu
        # key thì không làm sập cả phiên: chạy tiếp bằng regex, ghi rõ vào gaps.
        if llm is not None:
            self.llm = llm
        else:
            try:
                self.llm = provider_for(self.state)
            except LLMError as exc:
                self.llm = None
                self.state.log(f"Không khởi tạo được LLM, chạy bằng quy tắc: {exc}")
                self.state.add_gap(
                    "Chưa cấu hình LLM nên thông tin chỉ được trích bằng regex, "
                    "độ chính xác thấp hơn"
                )

    # `main.py` đọc thuộc tính này để trả tiến độ qua API
    @property
    def trace_log(self) -> List[str]:
        return self.state.trace_log

    # ------------------------------------------------------------

    def run(self) -> ContentBrief:
        """
        Chạy một yêu cầu nghiên cứu từ đầu tới `ContentBrief`.

        Hai đường điều phối, cùng cho ra brief như nhau:

        * **LangGraph** (mặc định, B2.1) — đồ thị có cạnh điều kiện nên bỏ được
          bước không cần, có checkpointer, và báo tiến độ từng node ra ngoài
          trong lúc chạy.
        * **Tuần tự** (`use_graph=False`) — gọi 5 sub-agent bằng 5 dòng lệnh.
          Giữ lại để so sánh và để chạy được khi LangGraph có vấn đề.
        """
        if self.use_graph:
            self._pipeline_graph()
        else:
            self._pipeline_sequential()
        return self._build_brief()

    # ------------------------------------------------------------
    # Đường điều phối bằng LangGraph (B2.1)
    # ------------------------------------------------------------

    def _pipeline_graph(self) -> None:
        from module_1.graph.research_graph import run_research_graph

        run_research_graph(
            self.state,
            self.llm,
            verbose=self.verbose,
            collector_engine=self.collector_engine,
            fallback_pain_points=lambda _state: self._fallback_pain_points(),
            rule_gap_check=lambda _state: self._check_gaps(),
            plan_with_llm=self.plan_with_llm,
            on_progress=self.on_progress,
        )

    # ------------------------------------------------------------
    # Đường điều phối tuần tự (trước B2.1) — giữ làm dự phòng
    # ------------------------------------------------------------

    def _pipeline_sequential(self) -> None:
        state = self.state

        # ---- Bước 1: kế hoạch ----
        plan_todo = state.add_todo("Lập kế hoạch nghiên cứu")
        state.set_todo_status(plan_todo.id, TODO_DONE)
        self._log(f"Kế hoạch: đọc nguồn -> trích thông tin sản phẩm -> gom pain point -> dựng brief")

        # ---- Bước 2: Sub-agent 1 — Product Fact Collector (đã thật) ----
        ProductFactCollectorAgent(
            self.llm, engine=self.collector_engine, verbose=self.verbose
        ).run(state)

        # ---- Bước 3: Sub-agent 2 — Pain-point Analyst (đã thật) ----
        if self.llm is not None:
            PainPointAnalystAgent(self.llm, verbose=self.verbose).run(state)

        # Không có LLM, hoặc Analyst không rút được gì: vẫn giữ lại trải nghiệm
        # người dùng làm pain point thô. Đây là trích dẫn thật có nguồn, chỉ là
        # chưa gom cụm — tốt hơn là để brief trống.
        if not state.pain_points:
            self._fallback_pain_points()

        # ---- Bước 4: Sub-agent 3 — Competitor / SERP Analyst (đã thật) ----
        # Chạy SAU Pain-point Analyst để prompt SERP có pain point thật mà đối
        # chiếu; nếu chạy trước thì gap đề xuất ra sẽ chung chung.
        #
        # `allow_web_research=false` thì bỏ hẳn bước này: SERP Analyst việc đầu
        # tiên là gọi search API. Đường tuần tự phải tôn trọng cùng một hợp đồng
        # với đường LangGraph, nếu không thì USE_GRAPH=false lại lách được cờ.
        if self.llm is not None and self.request.allow_web_research:
            CompetitorSerpAnalystAgent(self.llm, verbose=self.verbose).run(state)
        elif not self.request.allow_web_research:
            self._log("Bỏ SERP Analyst: request đặt allow_web_research=false")

        # ---- Bước 5: Sub-agent 4 — Gap-filling Researcher (đã thật) ----
        # Chạy CUỐI vì nó gọi lại Fact Collector và Pain-point Analyst trong vòng
        # lặp bù bằng chứng. Nó cũng tự ghi những mục không bù được vào gaps.
        GapFillingResearcherAgent(self.llm, verbose=self.verbose).run(state)

        # Phần kiểm tra bằng quy tắc chỉ còn chạy khi Gap-filling không chạy được
        if "gap_filling" not in state.metadata:
            self._check_gaps()

        # ---- Bước 6: Role 5 — Insight Synthesizer (đã thật, tier strong) ----
        InsightSynthesizerAgent(self.llm, verbose=self.verbose).run(state)

    # ------------------------------------------------------------
    # Pain point tạm thời — KHÔNG phải Pain-point Analyst thật
    # ------------------------------------------------------------

    def _fallback_pain_points(self) -> None:
        """
        Phương án dự phòng khi **không có LLM** hoặc Pain-point Analyst không rút
        được insight nào: giữ lại nguyên văn trải nghiệm người dùng và nhận xét
        người mua làm pain point thô, mỗi cái gắn đúng evidence id.

        Đây là trích dẫn thật, có nguồn, nhưng **chưa gom cụm và chưa xếp hạng** —
        nên brief ghi rõ điều đó trong `metadata.pain_points_source`.
        """
        state = self.state
        todo = state.add_todo("Dự phòng: lấy pain point thô từ trải nghiệm và review")

        for item in state.evidence.all(["user_experience"]):
            if not item.content:
                continue
            state.add_pain_point(
                PainPoint(text=item.content.strip()[:300], evidence=[item.id], weight=0.95),
                agent="interim_pain",
            )

        for item in state.evidence.all(["review"]):
            if not item.content:
                continue
            state.add_pain_point(
                PainPoint(text=item.content.strip()[:300], evidence=[item.id], weight=0.8),
                agent="interim_pain",
            )

        state.set_todo_status(todo.id, TODO_DONE, note=f"{len(state.pain_points)} pain point thô")
        self._log(f"Dự phòng: {len(state.pain_points)} pain point thô (chưa gom cụm)")
        if state.pain_points:
            state.add_gap(
                "Pain point lấy nguyên văn từ nguồn, chưa gom cụm và chưa xếp hạng "
                "theo tần suất/mức độ (Pain-point Analyst không chạy được)"
            )

    # ------------------------------------------------------------

    def _check_gaps(self) -> None:
        """Kiểm tra độ đủ bằng chứng bằng quy tắc. Phần tự tìm thêm nguồn là B1.4."""
        state = self.state
        todo = state.add_todo("Kiểm tra độ đủ bằng chứng")

        if not state.products:
            state.add_gap("Chưa có sản phẩm nào có thông tin xác minh được — "
                          "cần URL trang sản phẩm cụ thể")
        if len(state.pain_points) < 5:
            state.add_gap(f"Chỉ có {len(state.pain_points)} pain point có nguồn, "
                          f"nên có ít nhất 5 để viết bài thuyết phục")
        if not state.evidence.all(["user_experience"]):
            state.add_gap("Chưa có trải nghiệm thực tế của người dùng — "
                          "thiếu chữ 'Experience' của E-E-A-T")
        if not state.serp_insights:
            state.add_gap("Chưa phân tích đối thủ nên chưa biết khoảng trống nội dung (bước B1.3)")

        state.set_todo_status(todo.id, TODO_DONE, note=f"{len(state.gaps)} mục còn thiếu")
        self._log(f"Kiểm tra thiếu sót: {len(state.gaps)} mục")

    # ------------------------------------------------------------
    # Dựng brief — dàn ý còn bằng quy tắc, chờ B1.5 thay bằng LLM
    # ------------------------------------------------------------

    def _build_brief(self) -> ContentBrief:
        state = self.state
        todo = state.add_todo("Tổng hợp content brief (brief.v1)")

        # Desire + objection do Pain-point Analyst rút ra (B1.2) -> brief.v2
        insights = self._build_audience_insights()

        # Ưu tiên kết quả của Insight Synthesizer (B1.5, LLM tier strong).
        # Nó chỉ vắng mặt khi: không có LLM, hết ngân sách, hoặc dàn ý sinh ra
        # không đủ mục có nguồn — khi đó rơi về dàn ý dựng bằng quy tắc bên dưới.
        synthesis = state.metadata.get("synthesis")
        if synthesis:
            return self._brief_from_synthesis(synthesis, insights, todo)

        return self._brief_from_rules(insights, todo)

    def _brief_from_synthesis(
        self, synthesis: Dict[str, Any], insights: AudienceInsights, todo
    ) -> ContentBrief:
        """Dựng brief từ kết quả LLM tier strong."""
        state = self.state
        outline = [
            OutlineSection(
                h2=section["h2"],
                h3=section.get("h3") or [],
                points=section.get("points") or [],
                evidence=section.get("evidence") or [],
            )
            for section in synthesis["outline"]
        ]
        brief = self._assemble(
            topic=synthesis["topic"] or self._deduce_topic(),
            persona=(synthesis["audience"]["persona"]
                     or "Người tiêu dùng đang so sánh sản phẩm, ưu tiên thông tin có nguồn"),
            intent=synthesis["audience"]["intent"] or self._deduce_intent(),
            angle=synthesis["angle"] or self._deduce_angle(),
            outline=outline,
            insights=insights,
            eeat=synthesis.get("eeat_requirements") or None,
            outline_source=f"Insight Synthesizer, LLM tier strong ({synthesis['prompt_version']})",
            todo=todo,
        )
        self._log(f"Brief {brief.brief_id} (tổng hợp bằng LLM strong): "
                  f"{len(brief.outline)} mục outline, {len(brief.pain_points)} pain point, "
                  f"{len(brief.products)} sản phẩm, chi phí ${state.ledger.cost_usd:.6f}")
        return brief

    def _brief_from_rules(self, insights: AudienceInsights, todo) -> ContentBrief:
        """
        Dàn ý dự phòng dựng bằng quy tắc, dùng khi Synthesizer không chạy được.

        Giữ lại vì hệ thống phải ra được brief cả khi không có LLM hoặc hết
        ngân sách — nguyên tắc số 2 trong kế hoạch triển khai.
        """
        state = self.state
        outline: List[OutlineSection] = []

        top_pains = state.pain_points[:3]
        if top_pains:
            outline.append(OutlineSection(
                h2="Vấn đề người dùng đang gặp",
                points=[p.text[:160] for p in top_pains],
                evidence=[e for p in top_pains for e in p.evidence],
            ))

        if state.products:
            outline.append(OutlineSection(
                h2="Thông tin xác minh được của từng sản phẩm",
                points=[
                    f"{p.name}: " + ", ".join(f"{k} {v}" for k, v in list(p.facts.items())[:4])
                    for p in state.products
                ],
                evidence=[s for p in state.products for s in p.fact_sources],
            ))

        # Khoảng trống nội dung đối thủ bỏ sót (B1.3) — đây là lý do bài của mình
        # đáng tồn tại khi SERP đã có hàng chục bài khác
        for insight in state.serp_insights:
            if not insight.gap_details:
                continue
            outline.append(OutlineSection(
                h2=f"Điều các bài khác về \"{insight.keyword}\" chưa nói",
                points=[g["text"][:160] for g in insight.gap_details[:4]],
                h3=[g["why"][:120] for g in insight.gap_details[:4] if g.get("why")],
                evidence=sorted({e for g in insight.gap_details[:4]
                                 for e in g.get("evidence_ids", [])}),
            ))

        if insights.objections:
            outline.append(OutlineSection(
                h2="Giải toả những lo ngại thường gặp",
                points=[o.text[:160] for o in insights.objections[:3]],
                evidence=[e for o in insights.objections[:3] for e in o.evidence],
            ))

        outline.append(OutlineSection(
            h2="Lưu ý trước khi mua",
            points=(
                [f"Chưa xác minh được: {g}" for g in state.gaps[:3]]
                or ["Đối chiếu giá và chính sách bảo hành trước khi quyết định"]
            ),
        ))

        brief = self._assemble(
            topic=self._deduce_topic(),
            persona="Người tiêu dùng đang so sánh sản phẩm, ưu tiên thông tin có nguồn",
            intent=self._deduce_intent(),
            angle=self._deduce_angle(),
            outline=outline,
            insights=insights,
            eeat=None,
            outline_source="dựng bằng quy tắc (Synthesizer không chạy được)",
            todo=todo,
        )
        self._log(
            f"Brief {brief.brief_id} (dàn ý quy tắc): {len(brief.pain_points)} pain point, "
            f"{len(brief.products)} sản phẩm, {len(brief.gaps)} mục thiếu, "
            f"chi phí ${state.ledger.cost_usd:.6f}"
        )
        return brief

    def _assemble(
        self,
        *,
        topic: str,
        persona: str,
        intent: str,
        angle: str,
        outline: List[OutlineSection],
        insights: AudienceInsights,
        eeat: Optional[List[str]],
        outline_source: str,
        todo: Any,
    ) -> ContentBrief:
        """
        Gom mọi thứ thành `ContentBrief` — chỗ duy nhất tạo brief.

        Thứ tự quan trọng: dựng brief → **kiểm chứng và dọn** (B2.2) → đánh dấu
        todo xong → mới tính metadata. Tính metadata trước thì các con số (số
        pain point, số gap, tỉ lệ có nguồn, tiến độ todo) sẽ là số liệu của bản
        chưa dọn, không khớp với brief mà Module 2 nhận được.
        """
        kwargs: Dict[str, Any] = {}
        if eeat:
            kwargs["eeat_requirements"] = eeat

        brief = ContentBrief(
            brief_id=f"br_{uuid.uuid4().hex[:8]}",
            research_id=self.request.request_id,
            topic=topic,
            audience=Audience(persona=persona, intent=intent),
            pain_points=self.state.pain_points,
            audience_insights=insights,
            products=self.state.products,
            angle=angle,
            outline=outline,
            gaps=self.state.gaps,
            lang=self.request.lang,
            **kwargs,
        )

        report = self._validate(brief)
        self.state.set_todo_status(todo.id, TODO_DONE, note=brief.brief_id)
        brief.gaps = list(self.state.gaps)
        brief.metadata = self._metadata(outline_source, report)
        return brief

    # ------------------------------------------------------------
    # B2.2 — chốt kiểm cuối
    # ------------------------------------------------------------

    def _validate(self, brief: ContentBrief) -> ValidationReport:
        """
        Kiểm chứng brief lần cuối trước khi xuất, và **đồng bộ state theo kết quả**.

        Đây là cửa duy nhất mà mọi brief phải đi qua, kể cả brief dựng bằng quy
        tắc khi không có LLM. Claim nào không còn nguồn tra được thì bị gỡ khỏi
        brief và ghi vào `gaps`, nên brief giao cho Module 2 luôn thoả cam kết
        G2: mọi phát biểu đều truy được về một source id.

        State được đồng bộ lại theo brief để `state.metrics()` không báo số
        pain point / sản phẩm nhiều hơn số thật có trong brief.
        """
        state = self.state
        todo = state.add_todo("Kiểm chứng bằng chứng toàn brief (B2.2)")

        before = (len(brief.pain_points), len(brief.products), len(brief.outline))
        validator = EvidenceValidator(state.evidence, on_gap=state.add_gap)
        report = validator.validate_brief(brief)

        # Đồng bộ: validator đã dọn brief, state phải khớp để số liệu không lệch
        state.pain_points = list(brief.pain_points)
        state.products = list(brief.products)
        for issue in report.issues:
            state.validation_errors.append(f"validator: {issue}")

        after = (len(brief.pain_points), len(brief.products), len(brief.outline))
        if before != after or report.issues:
            self._log(
                f"Kiểm chứng: {report.sourced_claims}/{report.total_claims} claim có nguồn "
                f"({report.coverage_before_pct}%), gỡ {report.ids_invalid} id bịa, "
                f"loại {report.removed_claims} claim · pain {before[0]}->{after[0]}, "
                f"sản phẩm {before[1]}->{after[1]}, outline {before[2]}->{after[2]}"
            )
        else:
            self._log(
                f"Kiểm chứng: toàn bộ {report.total_claims} claim đều có nguồn tra được, "
                f"không phải gỡ gì"
            )

        state.set_todo_status(
            todo.id, TODO_DONE,
            note=f"G2 sau khi dọn: {report.coverage_after_pct}% ({report.total_claims} claim)",
        )
        return report

    def _metadata(self, outline_source: str, report: ValidationReport) -> Dict[str, Any]:
        """Số liệu đi kèm brief — tính SAU khi đã kiểm chứng và dọn."""
        state = self.state
        metadata: Dict[str, Any] = state.metrics()
        metadata.update({
            "pending_steps": PENDING_STEPS,
            "pain_points_source": (
                "Pain-point Analyst (gom cụm bằng LLM, xếp hạng theo severity + frequency)"
                if "audience_insights" in state.metadata else
                "dự phòng: trích nguyên văn từ nguồn, chưa gom cụm"
            ),
            "outline_source": outline_source,
            "validation": report.to_dict(),
            "orchestrator": "langgraph" if self.use_graph else "sequential",
            # Chế độ đầu vào đã dùng và số liệu chuẩn hoá (B2.3). README mục 4.7
            # đòi báo cáo đánh giá "so sánh chất lượng giữa các chế độ đầu vào",
            # nên brief phải mang theo thông tin nó được sinh từ chế độ nào.
            "normalizer": (self.request.notes or {}).get("normalizer", {}),
            # Todo list ở hai dạng: dạng nội bộ có 4 trạng thái và có ghi chú,
            # dạng LangChain chỉ có {content, status} để công cụ ngoài đọc được.
            "todos": [t.to_dict() for t in state.todos],
            "todos_langchain": self._langchain_todos(),
            "status": "COMPLETED",
        })
        if self.llm is not None:
            metadata["llm"] = self.llm.cost_report()
        return metadata

    # ------------------------------------------------------------

    def _langchain_todos(self) -> List[Dict[str, str]]:
        """
        Todo list theo hợp đồng `langchain.agents.middleware.Todo`.

        Chỉ lấy **các bước của kế hoạch**, không lấy toàn bộ `state.todos`.
        `BaseSubAgent` cũng tự thêm todo của nó vào cùng danh sách (B0.2), nên
        lấy hết sẽ cho ra 13 mục với những cặp gần trùng nhau. Danh sách đầy đủ
        vẫn còn ở `metadata["todos"]` để tra khi cần.
        """
        try:
            from module_1.graph.research_graph import to_langchain_todos
        except Exception:                      # noqa: BLE001 - không có LangGraph thì bỏ qua
            return []

        wanted = set((self.state.metadata.get("plan") or {}).get("todo_ids") or [])
        todos = [t for t in self.state.todos if t.id in wanted] if wanted else self.state.todos
        return to_langchain_todos(todos)

    def _build_audience_insights(self) -> AudienceInsights:
        """
        Chuyển kết quả của Pain-point Analyst sang trường `audience_insights`
        của brief.v2.

        Analyst ghi kết quả vào `state.metadata["audience_insights"]` (dict thô);
        hàm này dựng thành đối tượng có schema để Module 2 đọc theo hợp đồng,
        không phải tự mò trong metadata.
        """
        raw = self.state.metadata.get("audience_insights") or {}

        def to_items(items: Any) -> List[AudienceInsight]:
            out: List[AudienceInsight] = []
            for item in items or []:
                if not isinstance(item, dict) or not item.get("text"):
                    continue
                out.append(AudienceInsight(
                    text=str(item["text"]),
                    evidence=[str(e) for e in item.get("evidence") or []],
                    weight=float(item.get("weight") or 0.5),
                    severity=int(item.get("severity") or 3),
                    frequency=int(item.get("frequency") or 1),
                ))
            return out

        return AudienceInsights(
            summary=str(raw.get("summary") or ""),
            desires=to_items(raw.get("desires")),
            objections=to_items(raw.get("objections")),
        )

    def _deduce_intent(self) -> str:
        """
        Search intent lấy từ SERP Analyst, không gán cứng.

        Đề cương mục 4.1 yêu cầu Module 1 "phân tích sâu pain points, mong muốn,
        phản đối (objections) **và search intent** của người dùng". Trước đây
        trường này là hằng số "commercial investigation" nên yêu cầu đó không
        thật sự được đáp ứng, dù SERP Analyst đã rút ra intent thật.
        """
        for insight in self.state.serp_insights:
            if insight.serp_intent:
                return insight.serp_intent[:120]
        return "commercial investigation"

    def _deduce_angle(self) -> str:
        """
        Góc viết: ưu tiên đề xuất của SERP Analyst, vì nó dựa trên việc đối thủ
        đang viết gì. Không có thì dùng mặc định của schema.
        """
        for insight in self.state.serp_insights:
            if insight.suggested_angle:
                return insight.suggested_angle[:300]
        return "comparison + buying guide"

    def _deduce_topic(self) -> str:
        """Chủ đề lấy từ từ khoá hoặc tên sản phẩm đọc được. B1.5 sẽ để LLM viết."""
        for item in self.request.inputs:
            if item.type == "keyword" and item.value:
                return f"Hướng dẫn chọn mua: {item.value}"
        if self.state.products:
            return f"Đánh giá {self.state.products[0].name[:80]}"
        return "Báo cáo nghiên cứu sản phẩm affiliate"

    def _log(self, message: str) -> None:
        line = self.state.log(message, agent="orchestrator")
        if self.verbose:
            safe_print(f"  {line}")


# ==================================================================
# Tự kiểm tra — chạy: python -m module_1.agents.research_agent
# ==================================================================
# File này là bộ điều phối, tức là chỗ mọi thứ gặp nhau, nhưng trước
# 24/11/2026 nó là file dài nhất KHÔNG có phép thử nào. Và chính nó
# chứa lỗi PENDING_STEPS lỗi thời đi vào cả 22 brief đã bàn giao.
#
# Mọi phép thử dưới đây chạy ở chế độ mock: không gọi mạng, không tốn tiền.


def _self_test() -> int:
    import json

    os.environ["LLM_MODE"] = "mock"
    os.environ["OPENCLAW_MODE"] = "mock"
    os.environ["SEARCH_PROVIDER"] = "mock"
    # Không để biến môi trường của shell đổi kết quả phép thử — đây đúng là
    # lỗi số 3 tìm ra ở B4.1 (bộ tự kiểm tra chạy live vì tin vào shell).
    os.environ["USE_GRAPH"] = "true"
    os.environ["PLAN_WITH_LLM"] = "true"

    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    def make_request(rid: str = "rq_selftest", **kw) -> ResearchRequest:
        return ResearchRequest(
            request_id=rid,
            inputs=kw.pop("inputs", [
                InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
                InputItem(
                    type="text",
                    content=(
                        "Mình dùng ghế này 6 tháng, ngồi lâu bị mỏi lưng dưới và "
                        "phần đệm xẹp nhanh hơn mong đợi. Bù lại tựa đầu điều "
                        "chỉnh được nên cổ đỡ hơn hẳn ghế cũ."
                    ),
                    role="user_experience",
                ),
            ]),
            budget=kw.pop("budget", BudgetConfig(max_sources=6, max_llm_cost_usd=0.05)),
            **kw,
        )

    print("=" * 70)
    print("TỰ KIỂM TRA ResearchAgentEngine (bộ điều phối)")
    print("=" * 70)

    # ---------- 1. PENDING_STEPS không được báo sai ----------
    print("\n[1] PENDING_STEPS không chứa bước đã hoàn thành")
    overlap = sorted(set(PENDING_STEPS) & set(COMPLETED_STEPS))
    print(f"    chưa làm : {sorted(PENDING_STEPS)}")
    print(f"    đã xong  : {len(COMPLETED_STEPS)} bước")
    print(f"    giao nhau: {overlap or '(không có)'}")
    assert not overlap, (
        f"PENDING_STEPS vẫn ghi {overlap} là chưa làm, nhưng các bước đó đã xong. "
        "Mọi brief bàn giao sẽ mang thông tin lỗi thời."
    )
    for step, why in PENDING_STEPS.items():
        assert len(why) > 20, f"{step}: lời giải thích quá ngắn, người đọc brief không hiểu"

    # Khoá không cần ai nhớ cập nhật: kiểm theo file THẬT trên đĩa
    repo_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    present = {s: step_done(s, repo_root) for s in STEP_ARTIFACTS}
    stale = sorted(s for s in PENDING_STEPS if present.get(s))
    print(f"    file sản phẩm có trên đĩa: "
          f"{sorted(s for s, ok in present.items() if ok)}")
    print(f"    khai chưa làm mà file đã có: {stale or '(không có)'}")
    assert not stale, (
        f"PENDING_STEPS khai {stale} là chưa làm, nhưng file sản phẩm của bước đó "
        f"đã có trên đĩa. Mọi brief sinh ra sẽ mang thông tin lỗi thời."
    )
    untracked = sorted(s for s in PENDING_STEPS if s not in STEP_ARTIFACTS)
    assert not untracked, (
        f"{untracked} nằm trong PENDING_STEPS nhưng không có trong STEP_ARTIFACTS, "
        f"nên phép thử này không bao giờ bắt được khi nó lỗi thời"
    )
    # B4.2 chỉ xong khi có số đo THẬT, không phải khi có file code
    import tempfile as _tf
    probe = _tf.mkdtemp(prefix="m1_b42_")
    os.makedirs(os.path.join(probe, "module_1", "eval"))
    rfile = os.path.join(probe, "module_1", "eval", "results.json")
    cases_b42 = [
        ({"labels": [], "llm_mode_eval": "—"}, False),
        ({"labels": [{"topic_id": "x"}], "llm_mode_eval": "mock"}, False),
        ({"labels": [{"topic_id": "x"}], "llm_mode_eval": "live"}, True),
    ]
    for payload, want in cases_b42:
        with open(rfile, "w", encoding="utf-8") as fh:
            json.dump(payload, fh)
        assert step_done("B4.2", probe) is want, (payload, want)
    import shutil as _sh
    _sh.rmtree(probe, ignore_errors=True)
    print("    B4.2: không nhãn -> chưa · nhãn+mock -> chưa · nhãn+live -> xong")

    # Phép kiểm ngược: khoá phải biết kêu
    fake_pending = dict(PENDING_STEPS, **{"B3.3": "giả: chưa có webhook"})
    assert any(present.get(s) for s in fake_pending), \
        "khoá không bắt được B3.3 lỗi thời — phép thử này rỗng"
    print("    -> OK (lỗi 24/11: khai B3.3 'chưa có webhook' sau khi B3.3 đã xong)")

    # ---------- 2. _env_flag ----------
    print("\n[2] _env_flag đọc biến môi trường")
    cases = [
        ("1", True), ("true", True), ("TRUE", True), ("yes", True), ("on", True),
        ("0", False), ("false", False), ("no", False), ("", None), ("  ", None),
    ]
    for raw, want in cases:
        os.environ["_FLAG_TEST"] = raw
        got = _env_flag("_FLAG_TEST", True)
        expect = True if want is None else want   # rỗng -> dùng mặc định
        assert got is expect, f"_env_flag({raw!r}) = {got}, mong {expect}"
    os.environ.pop("_FLAG_TEST", None)
    assert _env_flag("_KHONG_TON_TAI_", False) is False
    assert _env_flag("_KHONG_TON_TAI_", True) is True
    print("    -> OK (10 giá trị + biến không tồn tại dùng mặc định)")

    # ---------- 3. Chạy hết đường LangGraph ở chế độ mock ----------
    print("\n[3] chạy hết đồ thị -> brief.v2 hợp lệ")
    eng = ResearchAgentEngine(make_request("rq_graph"), verbose=False, use_graph=True)
    brief = eng.run()
    md = brief.metadata
    print(f"    schema      : {brief.schema_version}")
    print(f"    topic       : {brief.topic[:58]}")
    print(f"    pain/outline: {len(brief.pain_points)} / {len(brief.outline)}")
    print(f"    chi phí     : ${md['usage']['cost_usd']:.6f} (mock nên phải bằng 0)")
    assert brief.schema_version == "brief.v2", brief.schema_version
    assert brief.topic and brief.angle
    assert md["usage"]["cost_usd"] == 0.0, "chế độ mock không được tốn tiền"
    assert md["orchestrator"] == "langgraph"
    assert md["graph"]["version"]
    print("    -> OK")

    # ---------- 4. G2: mọi claim trong brief đều có nguồn ----------
    print("\n[4] G2 — không claim nào thiếu nguồn sau khi chốt kiểm")
    val = md["validation"]
    print(f"    claim {val['sourced_claims']}/{val['total_claims']} có nguồn · "
          f"gỡ {val['removed_claims']} · phủ {val['coverage_after_pct']}%")
    assert val["passed"] is True
    assert val["coverage_after_pct"] == 100.0
    for p in brief.pain_points:
        assert p.evidence, f"pain point không nguồn lọt qua: {p.text[:50]}"
    # Nguồn của fact nằm ở `fact_sources` CỦA SẢN PHẨM, không nằm trong từng
    # phần tử `facts` — `facts` là dict phẳng {"price": "9.400.000"}.
    #
    # Bản đầu của phép thử này viết `fact.sources` cho từng phần tử của `facts`,
    # tức là gọi thuộc tính trên một chuỗi. Nó không nổ chỉ vì request của phép
    # thử (từ khoá + văn bản, không có URL) luôn cho 0 sản phẩm, nên vòng lặp
    # chưa bao giờ chạy. Một phép thử rỗng còn tệ hơn không có phép thử: nó báo
    # xanh mà không kiểm gì. Nay có `make_product_state()` bơm sẵn sản phẩm để
    # vòng lặp chắc chắn chạy.
    for prod in brief.products:
        if prod.facts:
            assert prod.fact_sources, (
                f"sản phẩm '{prod.name}' có {len(prod.facts)} fact nhưng "
                f"fact_sources rỗng"
            )
    # Một MIỄN TRỪ có chủ ý, không phải lỗ hổng: mục KẾT (mục cuối) được phép
    # không có nguồn NẾU nó không nêu con số nào — xem
    # EvidenceValidator.allow_unsourced_closing_section. Mục "Lưu ý trước khi
    # mua" là lời khuyên tổng hợp, đòi nguồn cho nó là đòi nguồn cho một ý
    # không có dữ kiện. Phép thử dưới đây khoá đúng phạm vi miễn trừ đó, để
    # miễn trừ không lan sang các mục khác.
    from module_1.core.validator import makes_numeric_claim
    for idx, sec in enumerate(brief.outline):
        if sec.evidence:
            continue
        assert idx == len(brief.outline) - 1, (
            f"chỉ mục CUỐI được miễn nguồn, mục {idx} thì không: {sec.h2[:50]}"
        )
        assert not makes_numeric_claim(sec.points), (
            f"mục cuối nêu con số thì phải có nguồn: {sec.h2[:50]}"
        )
    unsourced = [s for s in brief.outline if not s.evidence]
    print(f"    outline {len(brief.outline)} mục · miễn nguồn {len(unsourced)} "
          f"(chỉ mục kết, không nêu số): "
          f"{[s.h2[:34] for s in unsourced] or '(không có)'}")
    assert val["exempted_claims"] == len(unsourced), (
        "số claim được miễn phải khớp số mục thật sự không nguồn, "
        "nếu không thì báo cáo 100% đang che một mục thiếu nguồn"
    )
    print("    -> OK")

    # ---------- 4b. Có sản phẩm thật -> vòng lặp kiểm fact mới chạy ----------
    print("\n[4b] brief CÓ sản phẩm -> kiểm fact_sources không rỗng")
    # Request ở trên chỉ có từ khoá nên luôn ra 0 sản phẩm. Phải có một request
    # kèm URL mới kiểm được nhánh sản phẩm — nếu không thì phép kiểm ở [4] là
    # một vòng lặp rỗng.
    prod_brief = ResearchAgentEngine(
        make_request("rq_prod", inputs=[
            InputItem(type="url", url="https://shop.example.vn/ghe-x",
                      role="product_page"),
            InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
        ]),
        verbose=False,
    ).run()
    with_facts = [p for p in prod_brief.products if p.facts]
    print(f"    {len(prod_brief.products)} sản phẩm, {len(with_facts)} có fact")
    for p in with_facts:
        print(f"    {p.name[:38]:<40} facts={list(p.facts)} "
              f"nguồn={p.fact_sources}")
    assert prod_brief.products, (
        "request có URL mà vẫn 0 sản phẩm thì nhánh này vẫn chưa được kiểm"
    )
    assert with_facts, "sản phẩm đọc được phải có ít nhất một fact"
    for p in with_facts:
        assert p.fact_sources, f"sản phẩm '{p.name}' có fact nhưng không có nguồn"
        for key, value in p.facts.items():
            assert isinstance(value, (str, int, float)), (
                f"facts phải là dict phẳng; '{key}' là {type(value).__name__}"
            )
    assert prod_brief.metadata["validation"]["passed"] is True
    print("    -> OK")

    # ---------- 5. Đường tuần tự cho brief tương đương ----------
    print("\n[5] use_graph=False cho brief tương đương")
    seq = ResearchAgentEngine(make_request("rq_seq"), verbose=False, use_graph=False).run()
    print(f"    tuần tự : {len(seq.pain_points)} pain · {len(seq.outline)} mục outline")
    print(f"    đồ thị  : {len(brief.pain_points)} pain · {len(brief.outline)} mục outline")
    assert seq.schema_version == brief.schema_version
    assert seq.metadata["orchestrator"] == "sequential"
    assert seq.metadata["validation"]["passed"] is True
    assert "graph" not in seq.metadata, "đường tuần tự không được khai là có đồ thị"
    print("    -> OK (hai đường điều phối, cùng hợp đồng dữ liệu)")

    # ---------- 6. todo list theo hợp đồng của LangChain ----------
    print("\n[6] todos_langchain đúng hợp đồng {content, status}")
    todos = md["todos_langchain"]
    print(f"    {len(todos)} mục · trạng thái: "
          f"{sorted({t['status'] for t in todos})}")
    assert todos, "brief phải mang theo todo list"
    for t in todos:
        assert set(t) == {"content", "status"}, f"khoá lạ trong todo: {sorted(t)}"
        assert t["status"] in ("pending", "in_progress", "completed"), t["status"]
        assert t["content"].strip()
    # LangChain không có "skipped": bước bỏ qua phải báo là completed kèm lý do
    assert len(todos) == len(md["plan"]["todo_ids"]), (
        "todo trả ra phải đúng số bước của kế hoạch, không lẫn todo nội bộ của "
        "BaseSubAgent (lỗi đã sửa ở B2.1)"
    )
    print("    -> OK")

    # ---------- 7. Tiến độ báo ra ngoài trong lúc chạy ----------
    print("\n[7] on_progress được gọi theo từng node")
    seen: List[str] = []
    ResearchAgentEngine(
        make_request("rq_prog"), verbose=False, use_graph=True,
        on_progress=lambda node, st: seen.append(node),
    ).run()
    print(f"    node báo về: {' -> '.join(seen)}")
    assert seen, "không có node nào báo tiến độ thì API treo ở 10% như lỗi cũ"
    assert "finalize" in seen, f"thiếu node cuối: {seen}"
    assert seen == sorted(set(seen), key=seen.index), "một node báo tiến độ hai lần"
    print("    -> OK")

    # ---------- 8. Không có LLM thì chạy tiếp, không sập ----------
    print("\n[8] llm=None -> vẫn ra brief, ghi rõ hạn chế vào gaps")
    nollm = ResearchAgentEngine(
        make_request("rq_nollm"), llm=None, verbose=False, use_graph=True
    )
    # provider_for() vẫn dựng được provider mock, nên ép bỏ hẳn LLM
    nollm.llm = None
    nb = nollm.run()
    print(f"    pain={len(nb.pain_points)} · outline={len(nb.outline)} · "
          f"gaps={len(nb.gaps)} · lời gọi LLM={nb.metadata['usage']['llm_calls']}")
    assert nb.schema_version == "brief.v2"
    assert nb.metadata["usage"]["llm_calls"] == 0, "không có LLM mà vẫn gọi LLM"
    assert nb.outline, "mất LLM thì phải quay về bộ sinh outline theo luật"
    assert nb.metadata["validation"]["passed"] is True
    print("    -> OK (hỏng LLM là suy giảm chất lượng, không phải sập dịch vụ)")

    # ---------- 9. Đầu vào rỗng + KHÔNG cho tìm web -> không được bịa ----------
    print("\n[9] 0 đầu vào và tắt tìm web -> brief nêu rõ, không bịa")
    # Phải tắt tìm web mới đo được điều muốn đo. Để mặc định (cho tìm web) thì
    # Gap-filling tự tìm ra nguồn mới và brief có pain point THẬT CÓ NGUỒN —
    # đúng hành vi mong muốn, nhưng không phải tình huống "0 nguồn".
    empty = ResearchAgentEngine(
        ResearchRequest(request_id="rq_empty", inputs=[], allow_web_research=False),
        verbose=False,
    ).run()
    em = empty.metadata
    print(f"    nguồn={em['evidence_count']} · pain={len(empty.pain_points)} · "
          f"products={len(empty.products)} · gaps={len(empty.gaps)}")
    print(f"    lý do dừng: {em['budget']['stop_reason']}")
    assert em["evidence_count"] == 0, "tắt tìm web mà vẫn có nguồn nghĩa là cờ bị bỏ qua"
    assert not empty.pain_points, "0 nguồn mà vẫn có pain point nghĩa là đang bịa"
    assert not empty.products
    assert empty.gaps, "0 nguồn thì phải nói ra trong gaps"
    print("    -> OK (lỗi 'brief rỗng vẫn status=ok' tìm ra ở B4.1)")

    # ---------- 9b. allow_web_research=false được tôn trọng ----------
    print("\n[9b] allow_web_research=false -> không tìm kiếm, không cào web")
    from module_1.agents.gap_filling_agent import STOP_WEB_DISABLED
    from module_1.services.search_client import SearchClient

    searched: List[str] = []
    real_search = SearchClient.search

    def _spy(self, query, max_results=None):      # noqa: ANN001
        searched.append(query)
        return real_search(self, query, max_results=max_results)

    SearchClient.search = _spy
    try:
        for use_graph in (True, False):
            searched.clear()
            off = ResearchAgentEngine(
                make_request(f"rq_nw_{use_graph}", allow_web_research=False),
                verbose=False, use_graph=use_graph,
            ).run()
            label = "đồ thị  " if use_graph else "tuần tự "
            print(f"    {label}: {len(searched)} lượt tìm kiếm · "
                  f"serp insight={len(off.metadata.get('serp', {}).get('insights', []))} · "
                  f"dừng vì {off.metadata['gap_filling']['stop_reason']}")
            assert not searched, (
                f"allow_web_research=false mà vẫn tìm kiếm {len(searched)} lượt "
                f"(use_graph={use_graph}): {searched[:3]}"
            )
            assert off.metadata["gap_filling"]["stop_reason"] == STOP_WEB_DISABLED
            # Vẫn phải ra brief hợp lệ, chỉ mỏng hơn
            assert off.schema_version == "brief.v2"
            assert off.metadata["validation"]["passed"] is True
            assert any("allow_web_research" in g for g in off.gaps), (
                "phải nói rõ trong gaps rằng brief mỏng vì client tắt tìm web"
            )
        # Và cờ bật (mặc định) thì vẫn tìm — nếu không thì phép thử trên vô nghĩa
        searched.clear()
        ResearchAgentEngine(make_request("rq_nw_on"), verbose=False).run()
        print(f"    mặc định: {len(searched)} lượt tìm kiếm (phải > 0)")
        assert searched, "cờ bật mà không tìm kiếm thì phép thử trên không chứng minh gì"
    finally:
        SearchClient.search = real_search
    print("    -> OK (trường allow_web_research trước 24/11/2026 không ai đọc)")

    # ---------- 10. Suy ra topic / intent / angle ----------
    print("\n[10] _deduce_* có đường dự phòng, không để trống")
    bare = ResearchAgentEngine(
        ResearchRequest(request_id="rq_bare", inputs=[]), verbose=False
    )
    print(f"    topic : {bare._deduce_topic()}")
    print(f"    intent: {bare._deduce_intent()}")
    print(f"    angle : {bare._deduce_angle()}")
    assert bare._deduce_topic()
    assert bare._deduce_intent() == "commercial investigation"
    assert bare._deduce_angle() == "comparison + buying guide"
    kw = ResearchAgentEngine(make_request("rq_kw"), verbose=False)
    assert "ghế công thái học" in kw._deduce_topic()
    print("    -> OK")

    # ---------- 11. metadata đủ khoá cho Module 2 và cho B4.2 ----------
    print("\n[11] metadata mang đủ khoá đã hứa với Module 2")
    required = (
        "request_id", "elapsed_s", "evidence_count", "usage", "budget",
        "validation", "todos_langchain", "plan", "normalizer", "pending_steps",
        "orchestrator", "llm",
    )
    missing = [k for k in required if k not in md]
    print(f"    {len(required) - len(missing)}/{len(required)} khoá có mặt")
    assert not missing, f"thiếu khoá metadata: {missing}"
    assert md["budget"]["stop_reason"], "phải luôn ghi lý do dừng"
    assert md["llm"]["llm_mode"] == "mock"
    # Số liệu B4.2 cần đọc được bằng một câu truy vấn
    assert isinstance(md["usage"]["total_tokens"], int)
    assert isinstance(md["elapsed_s"], float)
    print("    -> OK")

    # ---------- 12. brief tuần tự hoá được ra JSON ----------
    print("\n[12] brief dump được ra JSON (điều kiện để lưu và để gửi webhook)")
    raw = json.dumps(brief.model_dump(), ensure_ascii=False)
    print(f"    {len(raw):,} ký tự")
    assert json.loads(raw)["schema_version"] == "brief.v2"
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ ResearchAgentEngine ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
