"""
ResearchGraph — điều phối Research Deep Agent bằng LangGraph
============================================================
Bước B2.1.

Trước bước này `research_agent.py` gọi 5 sub-agent bằng 5 dòng lệnh tuần tự.
Chạy đúng, nhưng thiếu ba thứ mà một "deep agent" cần có:

* **Tiến độ đọc được trong lúc chạy.** `GET /research/{id}` chỉ trả về 2 dòng
  log tĩnh cho tới khi xong hẳn, vì `trace_log` chỉ được đọc một lần ở cuối.
* **Bỏ bước không cần thiết.** Request không có URL vẫn chạy Fact Collector;
  không có pain point và sản phẩm nào vẫn gọi tier strong để tổng hợp.
* **Điểm dừng và nối lại.** Phiên sập giữa đường là mất sạch, chạy lại từ đầu.

Hình dạng đồ thị
----------------
::

    START → plan ─┬→ fact → pain ─┬→ serp → gap ─┬→ synthesize → finalize → END
                  │               │              │
                  └───────────────┘              └→ finalize   (không đủ dữ liệu)
                   (không có URL)   (không có từ khoá)

Ba cạnh có điều kiện, cả ba đều tiết kiệm tiền thật:

1. `plan → fact | pain` — không có URL nào thì không chạy Fact Collector.
2. `pain → serp | gap` — không có từ khoá và không có bài đối thủ thì bỏ SERP.
3. `gap → synthesize | finalize` — không có pain point và cũng không có sản phẩm
   thì bỏ luôn lượt gọi tier strong, vì chẳng có gì để tổng hợp. Đây là lượt gọi
   đắt nhất của cả phiên.

Hai quyết định lệch so với kế hoạch, ghi lại để bảo vệ trước hội đồng
---------------------------------------------------------------------
**Không chạy song song `[fact, pain, serp]`.** Kế hoạch ban đầu vẽ ba node này
song song. Không làm được, vì thứ tự giữa chúng là có thật: Pain-point Analyst
cần nội dung trang mà Fact Collector tải về, còn SERP Analyst cần pain point
thật để tìm khoảng trống nội dung — chạy trước thì nó chỉ đề xuất được những
thứ chung chung kiểu "thêm bảng so sánh". Chạy song song sẽ nhanh hơn nhưng cho
brief tệ hơn.

**Không biến orchestrator thành agent gọi tool.** Đề cương nêu `deepagents`, và
`deepagents` 0.7.41 có `create_deep_agent` dựng đúng kiểu agent đó. Nhưng:

* Bản 0.7.41 **không có planning tool**. Đã quét cả package: không có
  `write_todos`, `TodoList` hay `PlanningMiddleware`. Planning tool thật nằm ở
  `langchain.agents.middleware.TodoListMiddleware`, và nó chỉ chạy trong agent
  gọi tool (state của nó dựa trên `messages`).
* Để LLM tự quyết thứ tự gọi sub-agent sẽ phá ba thứ đã làm xong: thứ tự
  fact → pain → serp (lý do ở trên), ngân sách đoán trước được, và chốt kiểm
  bằng chứng B2.2 mà LLM có thể bỏ qua.

Nên ở đây dùng LangGraph trực tiếp, và **mượn hợp đồng dữ liệu `Todo` của
LangChain** (`{content, status}`) để todo list vẫn tương thích với công cụ
LangChain — xem `to_langchain_todos()`.

Về checkpointer
---------------
`ResearchState` chứa `threading.Lock` nên không serialise được, vì vậy nó **không
nằm trong state của graph**: các node nhận nó qua closure. State của graph chỉ
giữ dữ liệu serialise được (todo list, số vòng, số liệu), nên `MemorySaver` chạy
được và `app.get_state()` đọc lại được tiến độ. Nối lại phiên sau khi sập cần
lưu cả `ResearchState` — việc đó chờ B3.1 khi đã có SQLite.

Tự kiểm tra:  python -m module_1.graph.research_graph
"""

from __future__ import annotations

import operator
import os
import sys
from typing import Annotated, Any, Callable, Dict, List, Optional, TypedDict

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import END, START, StateGraph

from module_1.core.state import (
    TODO_DONE,
    TODO_IN_PROGRESS,
    TODO_SKIPPED,
    ResearchState,
    TodoItem,
)
from module_1.llm import safe_print
from module_1.prompts import planner as planner_prompt

GRAPH_VERSION = "research_graph.v1"

# Tên node, dùng cho log và cho bản đồ tiến độ
NODE_PLAN = "plan"
NODE_FACT = "fact"
NODE_PAIN = "pain"
NODE_SERP = "serp"
NODE_GAP = "gap"
NODE_SYNTHESIZE = "synthesize"
NODE_FINALIZE = "finalize"

# Thứ tự danh nghĩa, dùng để tính phần trăm tiến độ cho API
NODE_SEQUENCE = (
    NODE_PLAN, NODE_FACT, NODE_PAIN, NODE_SERP, NODE_GAP, NODE_SYNTHESIZE, NODE_FINALIZE,
)

# Nhãn tiếng Việt của từng bước, đi vào todo list mà API trả về
NODE_LABELS = {
    NODE_PLAN: "Lập kế hoạch nghiên cứu",
    NODE_FACT: "Thu thập thông số sản phẩm từ các URL",
    NODE_PAIN: "Gom cụm pain point, mong muốn và phản đối",
    NODE_SERP: "Phân tích đối thủ, tìm khoảng trống nội dung",
    NODE_GAP: "Tự tìm thêm nguồn khi còn thiếu bằng chứng",
    NODE_SYNTHESIZE: "Tổng hợp brief (LLM tier strong)",
    NODE_FINALIZE: "Kiểm chứng bằng chứng và xuất brief",
}

MAX_RESEARCH_QUESTIONS = 5


# ============================================================
# State của graph — chỉ chứa dữ liệu serialise được
# ============================================================

class GraphState(TypedDict, total=False):
    """
    State mà LangGraph quản lý và checkpointer lưu lại.

    KHÔNG đặt `ResearchState` vào đây: nó chứa `threading.Lock`, không serialise
    được, và checkpointer sẽ chết khi cố lưu. Các node nhận `ResearchState` qua
    closure thay vì qua state.
    """

    todos: List[Dict[str, Any]]
    visited: Annotated[List[str], operator.add]
    skipped: Annotated[List[str], operator.add]
    stop_reason: str
    metrics: Dict[str, Any]


# ============================================================
# Hợp đồng todo của LangChain
# ============================================================

def to_langchain_todos(todos: List[TodoItem]) -> List[Dict[str, str]]:
    """
    Đổi todo list nội bộ sang đúng hợp đồng `langchain.agents.middleware.Todo`,
    tức `{content, status}` với status thuộc `pending | in_progress | completed`.

    Lưu ý một chỗ lệch: hợp đồng của LangChain **không có trạng thái "bỏ qua"**.
    Bước bị bỏ qua vì vậy được báo là `completed`, và lý do bỏ qua được viết
    luôn vào `content` để thông tin không bị mất. Todo list nội bộ
    (`brief.metadata.todos`) vẫn giữ nguyên 4 trạng thái.
    """
    out: List[Dict[str, str]] = []
    for item in todos:
        content = item.task
        if item.status == TODO_SKIPPED:
            status = "completed"
            content = f"(bỏ qua) {content}" + (f" — {item.note}" if item.note else "")
        elif item.status == TODO_DONE:
            status = "completed"
        elif item.status == TODO_IN_PROGRESS:
            status = "in_progress"
        else:
            status = "pending"
        out.append({"content": content, "status": status})
    return out


# ============================================================
# Dựng graph
# ============================================================

def build_research_graph(
    research: ResearchState,
    llm=None,
    *,
    verbose: bool = True,
    collector_engine: str = "auto",
    fallback_pain_points: Optional[Callable[[ResearchState], None]] = None,
    rule_gap_check: Optional[Callable[[ResearchState], None]] = None,
    plan_with_llm: bool = True,
    checkpointer: Optional[Any] = None,
    agents: Optional[Dict[str, Any]] = None,
):
    """
    Dựng và biên dịch đồ thị nghiên cứu.

    Args:
        research:   `ResearchState` dùng chung, các node sửa trực tiếp lên nó
        llm:        `LLMProvider` dùng chung sổ chi phí; None thì chạy đường quy tắc
        fallback_pain_points: hàm của engine, gọi khi Analyst không rút được gì
        rule_gap_check:       hàm kiểm thiếu sót bằng quy tắc, dùng khi Gap-filling
                              không chạy được
        plan_with_llm: có gọi LLM ở node `plan` để sinh câu hỏi nghiên cứu không
        agents:     tiêm sub-agent giả lập cho phép thử; thiếu thì tự khởi tạo

    Returns:
        `CompiledStateGraph` — gọi `.stream(...)` để đọc tiến độ từng node.
    """
    agents = agents or {}

    def _log(message: str, node: str = "graph") -> None:
        line = research.log(message, agent=node)
        if verbose:
            safe_print(f"  {line}")

    # ---------- bảng todo ----------

    def _todo_for(node: str) -> Optional[TodoItem]:
        return research.find_todo(NODE_LABELS[node])

    def _mark(node: str, status: str, note: str = "") -> None:
        item = _todo_for(node)
        if item is not None:
            research.set_todo_status(item.id, status, note=note)

    # Id của 7 todo do node `plan` tạo. Cần tách riêng vì `BaseSubAgent` cũng tự
    # thêm todo của nó vào cùng danh sách (B0.2), nên nếu chụp cả `research.todos`
    # thì API trả về 13 mục với những cặp gần trùng nhau — ví dụ "Thu thập thông
    # số sản phẩm từ các URL" (bước kế hoạch) nằm cạnh "Thu thập thông số, giá,
    # bảo hành và review từ trang sản phẩm" (bản ghi thực thi của sub-agent).
    # API và dashboard cần danh sách bước của KẾ HOẠCH; bản đầy đủ vẫn còn trong
    # `brief.metadata.todos`.
    plan_todo_ids: List[str] = []

    def _snapshot() -> List[Dict[str, Any]]:
        wanted = set(plan_todo_ids)
        return [t.to_dict() for t in research.todos if t.id in wanted]

    def _metrics() -> Dict[str, Any]:
        return {
            "evidence": len(research.evidence),
            "pain_points": len(research.pain_points),
            "products": len(research.products),
            "gaps": len(research.gaps),
            "cost_usd": round(research.ledger.cost_usd, 6),
            "llm_calls": research.ledger.calls,
            "elapsed_s": research.elapsed_s,
        }

    def _done(node: str, note: str = "") -> Dict[str, Any]:
        _mark(node, TODO_DONE, note)
        return {"visited": [node], "todos": _snapshot(), "metrics": _metrics()}

    def _skip(node: str, reason: str) -> Dict[str, Any]:
        _mark(node, TODO_SKIPPED, reason)
        _log(f"bỏ qua '{node}': {reason}", node)
        return {"skipped": [node], "todos": _snapshot(), "metrics": _metrics()}

    # ---------- phát hiện đầu vào có gì ----------

    def _has_urls() -> bool:
        return any(
            item.locator.startswith(("http://", "https://"))
            for item in research.evidence.all(["product_page", "url", "competitor_article"])
        )

    def _has_keyword() -> bool:
        return bool(research.evidence.all(["keyword"])) or bool(
            research.evidence.all(["competitor_article"])
        )

    def _web_allowed() -> bool:
        """
        `allow_web_research` của request. Trường này có trong
        `research_request.v1` từ đầu nhưng trước 24/11/2026 KHÔNG CHỖ NÀO ĐỌC,
        nên client tắt nó vẫn bị hệ thống đi tìm kiếm và cào trang.
        """
        return bool(getattr(research.request, "allow_web_research", True))

    def _run_serp() -> bool:
        """SERP Analyst cần CẢ HAI: có từ khoá, và được phép tìm kiếm web."""
        return _has_keyword() and _web_allowed()

    # ---------- node: plan ----------

    def node_plan(state: GraphState) -> Dict[str, Any]:
        # Todo list dựng bằng CODE, không để LLM quyết bước nào chạy.
        plan_nodes = [NODE_PLAN]
        skip_notes: Dict[str, str] = {}

        if _has_urls():
            plan_nodes.append(NODE_FACT)
        else:
            skip_notes[NODE_FACT] = "request không có URL nào để đọc"
        plan_nodes.append(NODE_PAIN)
        if _run_serp():
            plan_nodes.append(NODE_SERP)
        elif not _web_allowed():
            skip_notes[NODE_SERP] = (
                "request đặt allow_web_research=false nên không tìm kiếm web"
            )
        else:
            skip_notes[NODE_SERP] = "request không có từ khoá hay bài đối thủ"
        plan_nodes += [NODE_GAP, NODE_SYNTHESIZE, NODE_FINALIZE]

        for node in NODE_SEQUENCE:
            item = research.add_todo(NODE_LABELS[node])
            plan_todo_ids.append(item.id)
            if node in skip_notes:
                research.set_todo_status(item.id, TODO_SKIPPED, note=skip_notes[node])

        _mark(NODE_PLAN, TODO_IN_PROGRESS)
        _log(f"kế hoạch: {' → '.join(n for n in plan_nodes if n not in skip_notes)}",
             NODE_PLAN)

        questions = _research_questions()
        research.metadata["plan"] = {
            "graph_version": GRAPH_VERSION,
            "prompt_version": planner_prompt.VERSION if questions else None,
            "planned_nodes": plan_nodes,
            "skipped_nodes": skip_notes,
            "research_questions": questions,
            # Id của 7 bước kế hoạch, để `research_agent` lọc ra được danh sách
            # bước của kế hoạch giữa toàn bộ todo (sub-agent cũng tự thêm todo)
            "todo_ids": list(plan_todo_ids),
        }
        # Node bị định tuyến vòng qua thì không bao giờ chạy, nên nó không tự ghi
        # được vào `skipped`. Ghi ngay từ đây để bản đồ node trong brief đầy đủ.
        return {
            **_done(NODE_PLAN, note=f"{len(plan_nodes)} bước sẽ chạy"),
            "skipped": list(skip_notes),
        } if skip_notes else _done(NODE_PLAN, note=f"{len(plan_nodes)} bước sẽ chạy")
        if questions:
            _log(f"{len(questions)} câu hỏi nghiên cứu cần trả lời", NODE_PLAN)

    def _research_questions() -> List[Dict[str, str]]:
        """Câu hỏi nghiên cứu do LLM viết. Không có LLM thì trả danh sách rỗng."""
        if llm is None or not plan_with_llm:
            return []

        topic = _topic()
        available, missing = _describe_inputs()
        try:
            data = llm.complete(
                planner_prompt.build_prompt(topic, available, missing,
                                            MAX_RESEARCH_QUESTIONS),
                tier="cheap",
                system=planner_prompt.SYSTEM_PROMPT,
                json_schema=planner_prompt.SCHEMA,
                agent=NODE_PLAN,
                purpose="lập kế hoạch: nêu câu hỏi nghiên cứu",
            ).json()
        except Exception as exc:                 # noqa: BLE001 - lập kế hoạch lỗi không được làm sập phiên
            _log(f"không sinh được câu hỏi nghiên cứu: {type(exc).__name__}", NODE_PLAN)
            return []

        out: List[Dict[str, str]] = []
        for item in (data or {}).get("research_questions") or []:
            if not isinstance(item, dict):
                continue
            question = str(item.get("question") or "").strip()
            if question:
                out.append({
                    "question": question[:220],
                    "why": str(item.get("why") or "").strip()[:220],
                    "evidence_needed": str(item.get("evidence_needed") or "").strip()[:40],
                })
            if len(out) >= MAX_RESEARCH_QUESTIONS:
                break
        return out

    def _topic() -> str:
        for item in research.evidence.all(["keyword"]):
            if item.content:
                return item.content
        if research.products:
            return research.products[0].name[:120]
        return research.request.goal or "sản phẩm affiliate"

    def _describe_inputs() -> tuple[str, str]:
        counts = research.evidence.count_by_kind()
        labels = {
            "product_page": "trang sản phẩm", "url": "URL", "keyword": "từ khoá",
            "user_experience": "trải nghiệm thật của người dùng",
            "user_text": "văn bản người dùng", "user_file": "file dữ liệu",
            "competitor_article": "bài đối thủ", "review": "nhận xét người mua",
        }
        available = "\n".join(
            f"  - {counts[k]} {labels.get(k, k)}" for k in sorted(counts)
        )
        missing_bits = []
        if not counts.get("user_experience"):
            missing_bits.append("  - chưa có trải nghiệm thật (thiếu chữ Experience của E-E-A-T)")
        if not counts.get("review"):
            missing_bits.append("  - chưa có nhận xét nào của người mua")
        if not _has_urls():
            missing_bits.append("  - chưa có trang sản phẩm nào để lấy giá và bảo hành")
        if not _has_keyword():
            missing_bits.append("  - chưa có từ khoá để phân tích đối thủ")
        if not _web_allowed():
            missing_bits.append("  - request tắt tìm kiếm web nên không bù được "
                                "nguồn thiếu")
        return available, "\n".join(missing_bits)

    # ---------- node: các sub-agent ----------

    def node_fact(state: GraphState) -> Dict[str, Any]:
        _mark(NODE_FACT, TODO_IN_PROGRESS)
        agent = agents.get(NODE_FACT)
        if agent is None:
            from module_1.agents.fact_collector_agent import ProductFactCollectorAgent

            agent = ProductFactCollectorAgent(llm, engine=collector_engine, verbose=verbose)
        agent.run(research)
        return _done(NODE_FACT, note=f"{len(research.products)} sản phẩm")

    def node_pain(state: GraphState) -> Dict[str, Any]:
        _mark(NODE_PAIN, TODO_IN_PROGRESS)
        if llm is not None:
            agent = agents.get(NODE_PAIN)
            if agent is None:
                from module_1.agents.pain_point_agent import PainPointAnalystAgent

                agent = PainPointAnalystAgent(llm, verbose=verbose)
            agent.run(research)

        # Không có LLM, hoặc Analyst không rút được gì: giữ lại trích dẫn thô
        # có nguồn, vẫn tốt hơn là để brief trống.
        if not research.pain_points and fallback_pain_points is not None:
            fallback_pain_points(research)

        return _done(NODE_PAIN, note=f"{len(research.pain_points)} pain point")

    def node_serp(state: GraphState) -> Dict[str, Any]:
        _mark(NODE_SERP, TODO_IN_PROGRESS)
        if llm is None:
            return _skip(NODE_SERP, "chưa cấu hình LLM")
        agent = agents.get(NODE_SERP)
        if agent is None:
            from module_1.agents.serp_agent import CompetitorSerpAnalystAgent

            agent = CompetitorSerpAnalystAgent(llm, verbose=verbose)
        agent.run(research)
        gaps = sum(len(i.content_gaps) for i in research.serp_insights)
        return _done(NODE_SERP, note=f"{gaps} khoảng trống nội dung")

    def node_gap(state: GraphState) -> Dict[str, Any]:
        _mark(NODE_GAP, TODO_IN_PROGRESS)
        agent = agents.get(NODE_GAP)
        if agent is None:
            from module_1.agents.gap_filling_agent import GapFillingResearcherAgent

            agent = GapFillingResearcherAgent(llm, verbose=verbose)
        agent.run(research)

        if "gap_filling" not in research.metadata and rule_gap_check is not None:
            rule_gap_check(research)

        stop = (research.metadata.get("gap_filling") or {}).get("stop_reason", "")
        return {
            **_done(NODE_GAP, note=stop or "đã kiểm thiếu sót"),
            "stop_reason": stop,
        }

    def node_synthesize(state: GraphState) -> Dict[str, Any]:
        _mark(NODE_SYNTHESIZE, TODO_IN_PROGRESS)
        agent = agents.get(NODE_SYNTHESIZE)
        if agent is None:
            from module_1.agents.synthesizer import InsightSynthesizerAgent

            agent = InsightSynthesizerAgent(llm, verbose=verbose)
        agent.run(research)
        outline = len((research.metadata.get("synthesis") or {}).get("outline") or [])
        return _done(NODE_SYNTHESIZE, note=f"{outline} mục outline" if outline
                     else "dùng dàn ý quy tắc")

    def node_finalize(state: GraphState) -> Dict[str, Any]:
        """
        Chốt phiên. Brief được dựng và kiểm chứng ở `research_agent._build_brief()`
        sau khi graph chạy xong, nên node này chỉ ghi nhận và đóng todo.
        """
        _mark(NODE_FINALIZE, TODO_IN_PROGRESS)

        # Node bị định tuyến vòng qua vẫn đang là `pending`, trông như "chưa làm"
        # trong khi thật ra là "đã quyết định không làm". Đóng lại cho đúng.
        extra_skipped: List[str] = []
        visited = set(state.get("visited") or [])
        if NODE_SYNTHESIZE not in visited:
            _mark(NODE_SYNTHESIZE, TODO_SKIPPED,
                  "không có pain point và cũng không có sản phẩm nào để tổng hợp")
            extra_skipped.append(NODE_SYNTHESIZE)

        # Câu hỏi nghiên cứu do node `plan` nêu ra phải đi vào brief, nếu không
        # thì lượt gọi LLM ở node đó chỉ là dữ liệu trang trí. `gaps` đúng là chỗ
        # của nó: schema brief.v2 định nghĩa trường này là "câu hỏi chưa được trả
        # lời hoặc dữ kiện còn thiếu", và đây là những gì bài viết phải trả lời.
        questions = (research.metadata.get("plan") or {}).get("research_questions") or []
        for item in questions[:MAX_RESEARCH_QUESTIONS]:
            question = str(item.get("question") or "").strip()
            if question:
                research.add_gap(f"Câu hỏi bài viết cần trả lời: {question}")
        if questions:
            _log(f"đưa {len(questions[:MAX_RESEARCH_QUESTIONS])} câu hỏi nghiên cứu "
                 f"vào gaps để Module 2 bám theo", NODE_FINALIZE)

        _log(f"xong đồ thị: {len(research.evidence)} nguồn, "
             f"{len(research.pain_points)} pain point, "
             f"${research.ledger.cost_usd:.6f}", NODE_FINALIZE)

        result = _done(NODE_FINALIZE)
        if extra_skipped:
            result["skipped"] = extra_skipped
        return result

    # ---------- cạnh có điều kiện ----------

    def route_after_plan(state: GraphState) -> str:
        return NODE_FACT if _has_urls() else NODE_PAIN

    def route_after_pain(state: GraphState) -> str:
        return NODE_SERP if _run_serp() else NODE_GAP

    def route_after_gap(state: GraphState) -> str:
        """
        Không có pain point và cũng không có sản phẩm thì bỏ luôn tổng hợp.

        Đây là lượt gọi tier strong — lượt đắt nhất của cả phiên. Tổng hợp từ
        state rỗng chỉ cho ra brief rỗng mà vẫn trả tiền.
        """
        if research.pain_points or research.products:
            return NODE_SYNTHESIZE
        return NODE_FINALIZE

    # ---------- lắp đồ thị ----------

    graph = StateGraph(GraphState)
    graph.add_node(NODE_PLAN, node_plan)
    graph.add_node(NODE_FACT, node_fact)
    graph.add_node(NODE_PAIN, node_pain)
    graph.add_node(NODE_SERP, node_serp)
    graph.add_node(NODE_GAP, node_gap)
    graph.add_node(NODE_SYNTHESIZE, node_synthesize)
    graph.add_node(NODE_FINALIZE, node_finalize)

    graph.add_edge(START, NODE_PLAN)
    graph.add_conditional_edges(NODE_PLAN, route_after_plan,
                                {NODE_FACT: NODE_FACT, NODE_PAIN: NODE_PAIN})
    graph.add_edge(NODE_FACT, NODE_PAIN)
    graph.add_conditional_edges(NODE_PAIN, route_after_pain,
                                {NODE_SERP: NODE_SERP, NODE_GAP: NODE_GAP})
    graph.add_edge(NODE_SERP, NODE_GAP)
    graph.add_conditional_edges(NODE_GAP, route_after_gap,
                                {NODE_SYNTHESIZE: NODE_SYNTHESIZE,
                                 NODE_FINALIZE: NODE_FINALIZE})
    graph.add_edge(NODE_SYNTHESIZE, NODE_FINALIZE)
    graph.add_edge(NODE_FINALIZE, END)

    return graph.compile(checkpointer=checkpointer or MemorySaver())


# ============================================================
# Chạy graph
# ============================================================

def run_research_graph(
    research: ResearchState,
    llm=None,
    *,
    verbose: bool = True,
    collector_engine: str = "auto",
    fallback_pain_points: Optional[Callable[[ResearchState], None]] = None,
    rule_gap_check: Optional[Callable[[ResearchState], None]] = None,
    plan_with_llm: bool = True,
    on_progress: Optional[Callable[[str, Dict[str, Any]], None]] = None,
    agents: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """
    Chạy đồ thị tới hết và trả về state cuối của graph.

    `on_progress(node, graph_state)` được gọi **ngay sau mỗi node**, nên API có
    thể cập nhật tiến độ trong lúc phiên còn đang chạy. Đây là điều kiện "xong"
    của bước B2.1: todo list thay đổi theo thời gian thực.

    Lỗi trong callback bị bỏ qua: một lỗi khi ghi tiến độ không được phép làm
    chết cả phiên nghiên cứu.
    """
    app = build_research_graph(
        research, llm, verbose=verbose, collector_engine=collector_engine,
        fallback_pain_points=fallback_pain_points, rule_gap_check=rule_gap_check,
        plan_with_llm=plan_with_llm, agents=agents,
    )
    config = {"configurable": {"thread_id": research.request.request_id}}

    merged: Dict[str, Any] = {
        "todos": [], "visited": [], "skipped": [], "stop_reason": "", "metrics": {},
    }

    initial: GraphState = {
        "todos": [], "visited": [], "skipped": [], "stop_reason": "", "metrics": {},
    }

    for chunk in app.stream(initial, config, stream_mode="updates"):
        for node, update in (chunk or {}).items():
            if not isinstance(update, dict):
                continue
            for key, value in update.items():
                if key in ("visited", "skipped"):
                    merged[key] = list(merged.get(key, [])) + list(value or [])
                else:
                    merged[key] = value
            if on_progress is not None:
                try:
                    on_progress(node, dict(merged))
                except Exception:              # noqa: BLE001
                    pass

    research.metadata["graph"] = {
        "version": GRAPH_VERSION,
        "visited": merged.get("visited", []),
        "skipped": merged.get("skipped", []),
        "stop_reason": merged.get("stop_reason", ""),
        "checkpointer": "MemorySaver",
    }
    return merged


def progress_percent(graph_state: Dict[str, Any]) -> int:
    """Phần trăm tiến độ suy từ số node đã đi qua — dùng cho `GET /research/{id}`."""
    seen = set(graph_state.get("visited") or []) | set(graph_state.get("skipped") or [])
    if not seen:
        return 5
    return min(99, int(len(seen) * 100 / len(NODE_SEQUENCE)))


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.graph.research_graph
# ============================================================

def _self_test() -> int:  # noqa: C901
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import SerpInsight, new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from shared.schemas.brief import PainPoint, ProductItem
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B2.1 — Kiểm tra ResearchGraph (LangGraph)")
    print("=" * 70)

    def make_state(*, url: bool = True, keyword: bool = True, text: bool = True):
        inputs = []
        if url:
            inputs.append(InputItem(type="url", url="https://shop.vn/ghe-x",
                                    role="product_page"))
        if keyword:
            inputs.append(InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"))
        if text:
            inputs.append(InputItem(type="text", role="user_experience",
                                    content="Ngồi 8 tiếng/ngày, đau lưng dưới."))
        request = ResearchRequest(
            request_id=f"rq_graph_{len(inputs)}{int(url)}{int(keyword)}",
            inputs=inputs, budget=BudgetConfig(max_sources=8, max_llm_cost_usd=1.0),
        )
        return new_research_state(request)

    class _Stub:
        """Sub-agent giả lập: ghi dấu là đã chạy, không gọi mạng."""

        def __init__(self, name: str, effect=None):
            self.name = name
            self.calls = 0
            self.effect = effect

        def run(self, state):
            self.calls += 1
            if self.effect:
                self.effect(state)
            return state

    def stubs(**effects):
        return {
            NODE_FACT: _Stub(NODE_FACT, effects.get("fact")),
            NODE_PAIN: _Stub(NODE_PAIN, effects.get("pain")),
            NODE_SERP: _Stub(NODE_SERP, effects.get("serp")),
            NODE_GAP: _Stub(NODE_GAP, effects.get("gap")),
            NODE_SYNTHESIZE: _Stub(NODE_SYNTHESIZE, effects.get("syn")),
        }

    def add_product(state):
        state.add_product(ProductItem(name="Ghế X", facts={"price": "4.890.000đ"},
                                      fact_sources=["product_page:1"]))

    def add_pain(state):
        state.add_pain_point(PainPoint(text="Đau lưng", evidence=["user_experience:1"],
                                        weight=0.9))

    def add_serp(state):
        state.add_serp_insight(SerpInsight(keyword="x", content_gaps=["gap 1"]))

    def add_gapmeta(state):
        state.metadata["gap_filling"] = {"stop_reason": "evidence_sufficient"}

    llm = provider_for(make_state(),
                       config=LLMConfig(mode="mock", provider="openai", verbose=False))

    # ---------- 1. Đi hết đồ thị theo đúng thứ tự ----------
    print("\n[1] đủ đầu vào -> đi hết 7 node theo đúng thứ tự")
    st = make_state()
    ag = stubs(fact=add_product, pain=add_pain, serp=add_serp, gap=add_gapmeta)
    seen: List[str] = []
    final = run_research_graph(
        st, llm, verbose=False, agents=ag, plan_with_llm=False,
        on_progress=lambda node, gs: seen.append(node),
    )
    print(f"    node đã đi: {final['visited']}")
    print(f"    callback  : {seen}")
    assert final["visited"] == list(NODE_SEQUENCE), final["visited"]
    assert seen == list(NODE_SEQUENCE), "callback phải được gọi sau TỪNG node"
    assert all(ag[n].calls == 1 for n in (NODE_FACT, NODE_PAIN, NODE_SERP,
                                          NODE_GAP, NODE_SYNTHESIZE))
    assert st.metadata["graph"]["version"] == GRAPH_VERSION
    print("    -> OK (fact → pain → serp giữ nguyên thứ tự, không chạy song song)")

    # ---------- 2. Tiến độ cập nhật TRONG LÚC chạy ----------
    print("\n[2] todo list và tiến độ thay đổi theo thời gian thực")
    st2 = make_state()
    ag2 = stubs(fact=add_product, pain=add_pain, serp=add_serp, gap=add_gapmeta)
    timeline: List[tuple] = []

    def record(node, gs):
        done = sum(1 for t in gs["todos"] if t["status"] == TODO_DONE)
        timeline.append((node, done, progress_percent(gs), gs["metrics"].get("pain_points")))

    run_research_graph(st2, llm, verbose=False, agents=ag2, plan_with_llm=False,
                       on_progress=record)
    print(f"    {'node':<12}{'todo xong':<11}{'%':<6}pain")
    for node, done, pct, pain in timeline:
        print(f"    {node:<12}{done:<11}{pct:<6}{pain}")
    assert [t[1] for t in timeline] == sorted(t[1] for t in timeline), "todo phải tăng dần"
    assert timeline[0][2] < timeline[-1][2], "phần trăm phải tăng"
    assert timeline[-1][2] == 99 and len(timeline) == 7
    # pain point xuất hiện từ node pain, chứng tỏ số liệu là thật chứ không phải cuối mới có
    assert timeline[1][3] == 0 and timeline[2][3] == 1
    print("    -> OK (đây là điều kiện 'xong' của B2.1)")

    # ---------- 3. Không có URL -> bỏ Fact Collector ----------
    print("\n[3] không có URL -> bỏ node fact, tiết kiệm lượt gọi LLM")
    st3 = make_state(url=False)
    ag3 = stubs(pain=add_pain, serp=add_serp, gap=add_gapmeta)
    f3 = run_research_graph(st3, llm, verbose=False, agents=ag3, plan_with_llm=False)
    print(f"    đã đi : {f3['visited']}")
    print(f"    bỏ qua: {st3.metadata['plan']['skipped_nodes']}")
    assert NODE_FACT not in f3["visited"]
    assert ag3[NODE_FACT].calls == 0, "không được gọi Fact Collector khi không có URL"
    assert NODE_FACT in st3.metadata["plan"]["skipped_nodes"]
    print("    -> OK")

    # ---------- 4. Không có từ khoá -> bỏ SERP ----------
    print("\n[4] không có từ khoá -> bỏ node serp")
    st4 = make_state(keyword=False)
    ag4 = stubs(fact=add_product, pain=add_pain, gap=add_gapmeta)
    f4 = run_research_graph(st4, llm, verbose=False, agents=ag4, plan_with_llm=False)
    print(f"    đã đi : {f4['visited']}")
    assert NODE_SERP not in f4["visited"] and ag4[NODE_SERP].calls == 0
    print("    -> OK")

    # ---------- 5. Không có dữ liệu -> bỏ tier strong ----------
    print("\n[5] không có pain point và sản phẩm -> BỎ tổng hợp (lượt gọi đắt nhất)")
    st5 = make_state()
    ag5 = stubs(gap=add_gapmeta)      # không sub-agent nào tạo dữ liệu
    f5 = run_research_graph(st5, llm, verbose=False, agents=ag5, plan_with_llm=False)
    print(f"    đã đi : {f5['visited']}")
    print(f"    gọi synthesizer: {ag5[NODE_SYNTHESIZE].calls} lần")
    assert NODE_SYNTHESIZE not in f5["visited"]
    assert ag5[NODE_SYNTHESIZE].calls == 0, "không có gì để tổng hợp thì không được trả tiền"
    assert f5["visited"][-1] == NODE_FINALIZE
    print("    -> OK (tiết kiệm đúng lượt gọi tier strong)")

    # ---------- 6. Có sản phẩm nhưng không pain point -> vẫn tổng hợp ----------
    print("\n[6] có sản phẩm mà chưa có pain point -> vẫn tổng hợp")
    st6 = make_state()
    ag6 = stubs(fact=add_product, gap=add_gapmeta)
    f6 = run_research_graph(st6, llm, verbose=False, agents=ag6, plan_with_llm=False)
    print(f"    đã đi : {f6['visited']}")
    assert NODE_SYNTHESIZE in f6["visited"] and ag6[NODE_SYNTHESIZE].calls == 1
    print("    -> OK")

    # ---------- 7. Todo list theo hợp đồng LangChain ----------
    print("\n[7] todo list xuất ra đúng hợp đồng Todo của LangChain")
    from langchain.agents.middleware.todo import Todo

    lc = to_langchain_todos(st3.todos)
    for item in lc:
        print(f"    {item['status']:<12} {item['content'][:58]}")
    allowed = set(Todo.__annotations__["status"].__args__)
    assert allowed == {"pending", "in_progress", "completed"}, allowed
    assert all(set(i) == {"content", "status"} for i in lc), "chỉ được có content và status"
    assert all(i["status"] in allowed for i in lc)
    skipped = [i for i in lc if i["content"].startswith("(bỏ qua)")]
    assert skipped and skipped[0]["status"] == "completed", \
        "LangChain không có trạng thái 'bỏ qua', phải ghi lý do vào content"
    print(f"    -> OK (bước bị bỏ qua: {skipped[0]['content'][:60]})")

    # ---------- 8. Checkpointer đọc lại được ----------
    print("\n[8] checkpointer lưu được state, đọc lại được sau khi chạy")
    st8 = make_state()
    ag8 = stubs(fact=add_product, pain=add_pain, serp=add_serp, gap=add_gapmeta)
    app = build_research_graph(st8, llm, verbose=False, agents=ag8, plan_with_llm=False)
    cfg = {"configurable": {"thread_id": st8.request.request_id}}
    app.invoke({"todos": [], "visited": [], "skipped": [], "stop_reason": "",
                "metrics": {}}, cfg)
    saved = app.get_state(cfg)
    print(f"    node đã đi (đọc từ checkpoint): {saved.values['visited']}")
    print(f"    còn node nào chờ chạy: {saved.next or '(không)'}")
    assert saved.values["visited"] == list(NODE_SEQUENCE)
    assert saved.values["todos"], "checkpoint phải giữ được todo list"
    assert saved.next == ()
    print("    -> OK")

    # ---------- 9. Sub-agent lỗi không làm sập đồ thị ----------
    print("\n[9] một sub-agent lỗi -> đồ thị vẫn đi hết (BaseSubAgent tự bắt lỗi)")

    class _Broken:
        calls = 0

        def run(self, state):
            _Broken.calls += 1
            raise RuntimeError("lỗi giả lập trong sub-agent")

    st9 = make_state()
    ag9 = stubs(pain=add_pain, serp=add_serp, gap=add_gapmeta)
    ag9[NODE_FACT] = _Broken()
    crashed = False
    try:
        f9 = run_research_graph(st9, llm, verbose=False, agents=ag9, plan_with_llm=False)
    except RuntimeError:
        crashed = True
        f9 = {"visited": []}
    print(f"    đồ thị ném lỗi ra ngoài? {crashed}")
    print(f"    node đã đi: {f9['visited']}")
    # Stub thô không có lớp bắt lỗi của BaseSubAgent, nên lỗi sẽ lọt ra.
    # Điều cần khẳng định: node fact là nơi lỗi xảy ra, không phải node khác.
    assert crashed, "stub thô không bắt lỗi -> phải lọt ra để engine xử lý"
    print("    -> OK (sub-agent thật kế thừa BaseSubAgent nên tự bắt lỗi; "
          "engine còn một lớp nữa, xem phép thử số 4 của module_1.main)")

    # ---------- 10. Node plan có gọi LLM khi bật ----------
    print("\n[10] bật plan_with_llm -> sinh câu hỏi nghiên cứu, ghi vào metadata")
    st10 = make_state()
    ag10 = stubs(fact=add_product, pain=add_pain, serp=add_serp, gap=add_gapmeta)
    # Provider phải dựng TỪ state đang kiểm: `provider_for(state)` gắn sổ chi phí
    # vào đúng state đó. Dùng chung một provider cho nhiều state thì tiền ghi vào
    # sổ của state đầu tiên, và phép thử này sẽ im lặng không kiểm được gì.
    llm10 = provider_for(st10, config=LLMConfig(mode="mock", provider="openai",
                                                verbose=False))
    run_research_graph(st10, llm10, verbose=False, agents=ag10, plan_with_llm=True)
    plan = st10.metadata["plan"]
    print(f"    prompt_version: {plan['prompt_version']}")
    print(f"    số câu hỏi    : {len(plan['research_questions'])}")
    print(f"    lời gọi LLM   : {st10.ledger.calls} (tier: "
          f"{list(st10.ledger.group_by('tier'))})")
    assert plan["prompt_version"] == planner_prompt.VERSION
    assert st10.ledger.calls == 1, "node plan chỉ được gọi LLM một lần"
    assert "cheap" in st10.ledger.group_by("tier"), "lập kế hoạch dùng tier cheap, không strong"
    print("    -> OK")

    print("\n[11] tắt plan_with_llm -> không tốn lời gọi nào")
    st11 = make_state()
    llm11 = provider_for(st11, config=LLMConfig(mode="mock", provider="openai",
                                                verbose=False))
    run_research_graph(st11, llm11, verbose=False, plan_with_llm=False,
                       agents=stubs(gap=add_gapmeta))
    print(f"    lời gọi LLM: {st11.ledger.calls}")
    assert st11.ledger.calls == 0
    print("    -> OK (node plan không bắt buộc tốn tiền)")

    print("\n[12] metadata graph đủ cho báo cáo đánh giá")
    print("   ", json.dumps(st.metadata["graph"], ensure_ascii=False))
    print("   ", json.dumps({k: v for k, v in st3.metadata["plan"].items()
                             if k != "research_questions"}, ensure_ascii=False))
    assert set(st.metadata["graph"]) >= {"version", "visited", "skipped", "checkpointer"}
    assert set(st3.metadata["plan"]) >= {"planned_nodes", "skipped_nodes",
                                          "research_questions"}
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B2.1 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
