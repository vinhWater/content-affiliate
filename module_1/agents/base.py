"""
BaseSubAgent — khung chung cho 4 sub-agent của Research Deep Agent
==================================================================
Bước B0.2.

Bốn sub-agent (Product Fact Collector, Pain-point Analyst, Competitor/SERP
Analyst, Gap-filling Researcher) và Insight Synthesizer đều kế thừa lớp này,
nên tất cả tự động có:

1. **Kiểm tra ngân sách trước khi chạy** — hết tiền hoặc hết nguồn thì bỏ qua
   sạch sẽ, ghi vào `gaps`, chứ không chết giữa đường.
2. **Ghi nhật ký vào `state.trace_log`** — chính là tiến độ mà
   `GET /research/{id}` trả về.
3. **Cập nhật todo list** — phần "lập kế hoạch" cho luận văn.
4. **Chịu lỗi** — một sub-agent lỗi không làm sập cả phiên nghiên cứu; lỗi
   được ghi vào `gaps` để brief nói rõ phần nào còn thiếu.
5. **Gọi LLM đúng tier và ghi chi phí** qua `ask_llm()`.

Lớp con chỉ cần cài đặt `_execute(state)`:

    class PainPointAgent(BaseSubAgent):
        name = "pain_point"
        tier = "cheap"
        estimated_cost_usd = 0.01

        def _execute(self, state):
            context = state.evidence.as_llm_context()
            data = self.ask_llm(state, prompt, json_schema=SCHEMA)
            for item in data["pain_points"]:
                state.add_pain_point(PainPoint(...), agent=self.name)

Tự kiểm tra:  python -m module_1.agents.base
"""

from __future__ import annotations

import os
import sys
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, Optional

# Cho phép chạy trực tiếp file này
if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.core.budget import BudgetExhausted
from module_1.core.state import (
    TODO_DONE,
    TODO_IN_PROGRESS,
    TODO_SKIPPED,
    ResearchState,
)
from module_1.llm import LLMProvider, UsageLedger, safe_print


def provider_for(state: ResearchState, **kwargs: Any) -> LLMProvider:
    """
    Tạo `LLMProvider` dùng **chung sổ chi phí với state**.

    Luôn dùng hàm này thay vì `LLMProvider()` trực tiếp, nếu không thì chi phí
    gọi LLM không được tính vào ngân sách của yêu cầu nghiên cứu đó.
    """
    return LLMProvider(ledger=state.ledger, **kwargs)


class BaseSubAgent(ABC):
    """
    Khung chung cho một sub-agent.

    Thuộc tính lớp con nên khai lại:
        name                 tên ngắn, đi vào log và bảng bóc tách chi phí
        description          mô tả một dòng, dùng cho todo list
        tier                 "cheap" | "strong" — tier LLM mặc định
        estimated_cost_usd   ước lượng chi phí một lượt chạy, để check ngân sách trước
        requires_llm         False nếu sub-agent không cần LLM (ví dụ chỉ cào trang)
    """

    name: str = "base"
    description: str = ""
    tier: str = "cheap"
    estimated_cost_usd: float = 0.01
    requires_llm: bool = True

    def __init__(
        self,
        llm: Optional[LLMProvider] = None,
        *,
        verbose: bool = True,
        fail_fast: bool = False,
    ):
        """
        Args:
            llm:       provider dùng chung sổ chi phí với state (xem `provider_for`)
            verbose:   in log ra terminal ngoài việc ghi vào `state.trace_log`
            fail_fast: True thì lỗi trong `_execute` được ném ra ngoài thay vì
                       ghi vào `gaps` — bật khi debug
        """
        self.llm = llm
        self.verbose = verbose
        self.fail_fast = fail_fast

    # ------------------------------------------------------------
    # Lớp con cài đặt phần này
    # ------------------------------------------------------------

    @abstractmethod
    def _execute(self, state: ResearchState) -> None:
        """Phần việc thật của sub-agent. Ghi kết quả trực tiếp vào `state`."""

    def precheck(self, state: ResearchState) -> Optional[str]:
        """
        Kiểm tra điều kiện riêng trước khi chạy.
        Trả về chuỗi lý do để bỏ qua, hoặc None nếu chạy được.

        Ví dụ: SERP Analyst bỏ qua khi request không có từ khoá nào.
        """
        return None

    # ------------------------------------------------------------
    # Vòng chạy chuẩn — lớp con không cần sửa
    # ------------------------------------------------------------

    def run(self, state: ResearchState) -> ResearchState:
        """
        Chạy sub-agent theo khuôn chuẩn: todo → kiểm tra → thực thi → đo đạc.
        Luôn trả về `state` để xâu chuỗi được: `state = Agent().run(state)`.
        """
        todo = state.add_todo(self.description or f"Chạy sub-agent {self.name}")

        # --- 1. Điều kiện riêng của sub-agent ---
        skip_reason = self.precheck(state)
        if skip_reason:
            return self._skip(state, todo.id, skip_reason)

        # --- 2. Cần LLM nhưng không có provider ---
        if self.requires_llm and self.llm is None:
            return self._skip(state, todo.id, "chưa cấu hình LLMProvider")

        # --- 3. Ngân sách ---
        if self.requires_llm and not state.budget.can_spend(self.estimated_cost_usd):
            state.add_gap(
                f"Bỏ qua {self.name} vì hết ngân sách LLM "
                f"(${state.budget.cost_used_usd:.6f}/${state.budget.max_llm_cost_usd})"
            )
            return self._skip(state, todo.id, "hết ngân sách LLM")

        # --- 4. Cảnh báo nếu provider không dùng chung sổ chi phí ---
        if self.llm is not None and not self._shares_ledger(state.ledger):
            self._log(state, "CẢNH BÁO: LLMProvider không dùng chung sổ chi phí với state — "
                             "chi phí sẽ không được tính vào ngân sách. Dùng provider_for(state).")

        # --- 5. Thực thi ---
        state.set_todo_status(todo.id, TODO_IN_PROGRESS)
        self._log(state, "bắt đầu")
        cost_before = state.ledger.cost_usd
        calls_before = state.ledger.calls
        started = time.perf_counter()

        try:
            self._execute(state)
        except BudgetExhausted as exc:
            state.add_gap(f"{self.name} dừng giữa đường vì hết ngân sách: {exc}")
            self._log(state, f"dừng vì hết ngân sách ({exc.reason})")
            state.set_todo_status(todo.id, TODO_SKIPPED, note=exc.reason)
            return state
        except Exception as exc:  # noqa: BLE001 — một sub-agent lỗi không được làm sập cả phiên
            if self.fail_fast:
                raise
            message = f"{type(exc).__name__}: {exc}"
            state.add_gap(f"{self.name} gặp lỗi, phần dữ liệu này còn thiếu ({message})")
            state.validation_errors.append(f"{self.name} lỗi: {message}")
            self._log(state, f"LỖI {message}")
            state.set_todo_status(todo.id, TODO_SKIPPED, note=message)
            return state

        elapsed = time.perf_counter() - started
        cost_delta = round(state.ledger.cost_usd - cost_before, 8)
        calls_delta = state.ledger.calls - calls_before
        self._log(state, f"xong trong {elapsed:.2f}s · {calls_delta} lời gọi LLM · ${cost_delta:.6f}")
        state.set_todo_status(todo.id, TODO_DONE, note=f"{elapsed:.2f}s, ${cost_delta:.6f}")
        return state

    # ------------------------------------------------------------
    # Tiện ích cho lớp con
    # ------------------------------------------------------------

    def ask_llm(
        self,
        state: ResearchState,
        prompt: str,
        *,
        json_schema: Optional[Dict[str, Any]] = None,
        system: Optional[str] = None,
        tier: Optional[str] = None,
        purpose: str = "",
        estimated_cost_usd: Optional[float] = None,
        **kwargs: Any,
    ) -> Any:
        """
        Gọi LLM với tier của sub-agent, tự gắn `agent=self.name` để sổ chi phí
        bóc tách được tiền tiêu theo từng sub-agent.

        Có kiểm tra ngân sách trước mỗi lời gọi — ném `BudgetExhausted` nếu cạn,
        `run()` sẽ bắt và dừng sạch sẽ.

        Trả về dict/list đã parse nếu có `json_schema`, ngược lại trả về chuỗi.
        """
        if self.llm is None:
            raise RuntimeError(f"{self.name}: chưa có LLMProvider")

        state.budget.require_spend(
            self.estimated_cost_usd if estimated_cost_usd is None else estimated_cost_usd
        )

        response = self.llm.complete(
            prompt,
            tier or self.tier,
            system=system,
            json_schema=json_schema,
            agent=self.name,
            purpose=purpose,
            **kwargs,
        )
        return response.json() if json_schema is not None else response.text

    def consume_source(self, state: ResearchState, locator: str = "") -> bool:
        """Xin một suất nguồn từ ngân sách; False nghĩa là phải dừng cào thêm."""
        allowed = state.budget.try_consume_source(locator)
        if not allowed:
            self._log(state, f"hết ngân sách nguồn ({state.budget.max_sources}), bỏ qua: {locator}")
        return allowed

    # ------------------------------------------------------------
    # Nội bộ
    # ------------------------------------------------------------

    def _log(self, state: ResearchState, message: str) -> None:
        line = state.log(message, agent=self.name)
        if self.verbose:
            safe_print(f"  {line}")

    def _skip(self, state: ResearchState, todo_id: str, reason: str) -> ResearchState:
        self._log(state, f"bỏ qua — {reason}")
        state.set_todo_status(todo_id, TODO_SKIPPED, note=reason)
        return state

    def _shares_ledger(self, ledger: UsageLedger) -> bool:
        return getattr(self.llm, "ledger", None) is ledger

    def __repr__(self) -> str:
        return f"{type(self).__name__}(name={self.name}, tier={self.tier})"


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.agents.base
# ============================================================

def _self_test() -> int:
    import json

    from module_1.core.state import new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from shared.schemas.brief import PainPoint, ProductItem
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B0.2 — Kiểm tra ResearchState, EvidenceRegistry, BudgetGuard, BaseSubAgent")
    print("=" * 70)

    request = ResearchRequest(
        request_id="rq_selftest_b02",
        goal="affiliate buying guide",
        inputs=[
            InputItem(type="url", url="https://shopee.vn/ghe-x?utm_source=fb", role="product_page"),
            InputItem(type="url", url="https://shopee.vn/ghe-x/", role="product_page"),  # trùng sau chuẩn hoá
            InputItem(type="text", content="Ngồi 8 tiếng mỗi ngày, đau lưng dưới từ tháng thứ 2.",
                      role="user_experience"),
            InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
        ],
        budget=BudgetConfig(max_sources=3, max_llm_cost_usd=0.05),
        lang="vi",
    )

    # ---------- 1. State & registry ----------
    print("\n[1] new_research_state: đăng ký nguồn từ request")
    state = new_research_state(request)
    print(f"    số nguồn đã đăng ký: {len(state.evidence)} | {state.evidence.count_by_kind()}")
    for item in state.evidence.all():
        print(f"      {item}")
    assert len(state.evidence) == 3, "2 URL trùng nhau phải gộp thành 1 nguồn"
    assert state.evidence.exists("product_page:1")
    assert state.evidence.exists("user_experience:1")
    print("    -> OK (khử trùng lặp URL hoạt động: 4 input -> 3 nguồn)")

    # ---------- 2. Chuẩn hoá URL ----------
    print("\n[2] chuẩn hoá URL")
    from module_1.core.state import normalize_url
    cases = [
        ("https://Shopee.VN/ghe-x/?utm_source=fb&id=9#reviews", "https://shopee.vn/ghe-x?id=9"),
        ("https://tiki.vn/abc/", "https://tiki.vn/abc"),
    ]
    for raw, expect in cases:
        got = normalize_url(raw)
        print(f"    {raw}\n      -> {got}")
        assert got == expect, f"mong đợi {expect}"
    print("    -> OK")

    # ---------- 3. Chặn pain point không có nguồn ----------
    print("\n[3] pain point phải có evidence hợp lệ")
    ok_pain = state.add_pain_point(
        PainPoint(text="Đau lưng dưới sau 4 tiếng ngồi", evidence=["user_experience:1"], weight=0.9))
    bad_pain = state.add_pain_point(PainPoint(text="Bịa: ghế này tốt nhất 2026", evidence=[]))
    fake_id = state.add_pain_point(
        PainPoint(text="Bịa nguồn không tồn tại", evidence=["url:999"]))
    mixed = state.add_pain_point(
        PainPoint(text="Có cả nguồn thật và nguồn bịa", evidence=["user_experience:1", "url:999"]))
    print(f"    có nguồn thật     -> {ok_pain} (kỳ vọng True)")
    print(f"    không có nguồn    -> {bad_pain} (kỳ vọng False)")
    print(f"    nguồn bịa url:999 -> {fake_id} (kỳ vọng False)")
    print(f"    trộn thật + bịa   -> {mixed} (kỳ vọng True, id bịa bị gỡ)")
    assert (ok_pain, bad_pain, fake_id, mixed) == (True, False, False, True)
    assert len(state.pain_points) == 2
    assert state.pain_points[1].evidence == ["user_experience:1"], "id bịa phải bị gỡ"
    assert len(state.validation_errors) == 3
    print(f"    -> OK ({len(state.pain_points)} pain point được nhận, {len(state.gaps)} gap được ghi)")

    # ---------- 4. Sản phẩm phải có fact_sources ----------
    print("\n[4] sản phẩm phải có fact_sources")
    good = state.add_product(ProductItem(name="Ghế X", facts={"price": "4.990.000đ"},
                                         fact_sources=["product_page:1"]))
    bad = state.add_product(ProductItem(name="Ghế không nguồn", facts={"price": "1đ"}))
    assert (good, bad) == (True, False)
    print(f"    có nguồn -> {good} | không nguồn -> {bad}  -> OK")

    # ---------- 5. Ngân sách nguồn ----------
    print("\n[5] BudgetGuard: ngân sách nguồn (max_sources=3)")
    b = state.budget
    r1 = b.try_consume_source("https://a.vn/1")
    r2 = b.try_consume_source("https://a.vn/1")   # trùng -> không trừ thêm
    r3 = b.try_consume_source("https://a.vn/2")
    r4 = b.try_consume_source("https://a.vn/3")
    r5 = b.try_consume_source("https://a.vn/4")   # vượt ngân sách
    print(f"    lần 1-5: {[r1, r2, r3, r4, r5]} (kỳ vọng True,True,True,True,False)")
    print(f"    đã dùng {b.sources_used}/{b.max_sources} | stop_reason={b.stop_reason}")
    assert [r1, r2, r3, r4, r5] == [True, True, True, True, False]
    assert b.sources_used == 3
    assert b.stop_reason == "budget_sources_exhausted"
    print("    -> OK")

    # ---------- 6. Ngân sách vòng lặp ----------
    print("\n[6] BudgetGuard: vòng lặp (max_rounds=3)")
    rounds = [b.try_consume_round() for _ in range(4)]
    print(f"    {rounds} (kỳ vọng True,True,True,False)")
    assert rounds == [True, True, True, False]
    print("    -> OK")

    # ---------- 7. Sub-agent chạy qua khung chuẩn ----------
    print("\n[7] BaseSubAgent: sub-agent thật chạy qua khung")

    class DemoPainAgent(BaseSubAgent):
        name = "selftest_pain"
        description = "Sub-agent thử nghiệm: rút pain point từ evidence"
        tier = "cheap"
        estimated_cost_usd = 0.001

        def _execute(self, state: ResearchState) -> None:
            context = state.evidence.as_llm_context()
            assert "<<user_experience:1>>" in context, "context phải gắn nhãn id"
            data = self.ask_llm(
                state,
                f"Rút pain point từ các nguồn sau:\n{context}",
                json_schema={
                    "type": "object",
                    "properties": {
                        "pain_points": {
                            "type": "array", "minItems": 1,
                            "items": {"type": "object", "properties": {
                                "text": {"type": "string"},
                                "evidence_ids": {"type": "array", "items": {"type": "string"}},
                                "severity": {"type": "number"},
                            }},
                        }
                    },
                },
                purpose="self test",
                mock_response={"pain_points": [
                    {"text": "Đau lưng khi ngồi lâu", "evidence_ids": ["user_experience:1"], "severity": 0.9},
                    {"text": "Pain bịa không nguồn", "evidence_ids": ["url:12345"], "severity": 0.5},
                ]},
            )
            for p in data["pain_points"]:
                state.add_pain_point(
                    PainPoint(text=p["text"], evidence=p["evidence_ids"], weight=p["severity"]),
                    agent=self.name,
                )

    # state mới để đếm cho gọn
    state2 = new_research_state(request)
    llm = provider_for(state2, config=LLMConfig(mode="mock", provider="openai", verbose=False))
    agent = DemoPainAgent(llm)
    state2 = agent.run(state2)

    print(f"    pain point nhận được : {len(state2.pain_points)} (kỳ vọng 1 — cái bịa nguồn bị loại)")
    print(f"    lời gọi LLM ghi nhận : {state2.ledger.calls}")
    print(f"    todo                 : {state2.todo_progress()}")
    assert len(state2.pain_points) == 1
    assert state2.ledger.calls == 1, "chi phí phải vào sổ của state"
    assert state2.todo_progress()[TODO_DONE] == 1
    assert state2.ledger.group_by("agent").get("selftest_pain"), "sổ phải bóc tách theo tên sub-agent"
    print("    -> OK")

    # ---------- 8. Sub-agent lỗi không làm sập phiên ----------
    print("\n[8] sub-agent lỗi phải bị cô lập")

    class BrokenAgent(BaseSubAgent):
        name = "selftest_broken"
        description = "Sub-agent cố tình lỗi"
        requires_llm = False

        def _execute(self, state: ResearchState) -> None:
            raise ValueError("lỗi cố ý để kiểm tra")

    gaps_before = len(state2.gaps)
    state2 = BrokenAgent().run(state2)
    print(f"    phiên vẫn sống, gaps tăng {gaps_before} -> {len(state2.gaps)}")
    print(f"    todo: {state2.todo_progress()}")
    assert len(state2.gaps) > gaps_before
    assert state2.todo_progress()[TODO_SKIPPED] >= 1
    print("    -> OK")

    # ---------- 9. Bỏ qua khi hết ngân sách ----------
    print("\n[9] hết ngân sách thì bỏ qua gọn gàng")

    class ExpensiveAgent(BaseSubAgent):
        name = "selftest_expensive"
        description = "Sub-agent đắt tiền"
        estimated_cost_usd = 999.0

        def _execute(self, state: ResearchState) -> None:
            raise AssertionError("không được chạy tới đây")

    # Nhồi một bản ghi chi phí live để ngân sách thật sự cạn
    from module_1.llm import LLMUsage
    state2.ledger.record(LLMUsage(model="gpt-6.2-sol", tier="strong", prompt_tokens=10,
                                  completion_tokens=10, cost_usd=0.049, mode="live",
                                  agent="selftest"))
    state2 = ExpensiveAgent(llm).run(state2)
    print(f"    stop_reason = {state2.budget.stop_reason}")
    assert state2.budget.stop_reason == "budget_cost_exhausted"
    print("    -> OK (không chạy _execute, đã ghi gap)")

    # ---------- 10. Số liệu cho brief.metadata ----------
    print("\n[10] state.metrics() — số liệu nhúng vào brief.v1.metadata")
    metrics = state2.metrics()
    for key in ("request_id", "evidence_count", "pain_points", "gaps", "todo_progress",
                "budget", "usage", "validation_errors"):
        assert key in metrics, f"thiếu khoá {key}"
    print(json.dumps(metrics, ensure_ascii=False, indent=2)[:900])
    print("    -> OK")

    print("\n" + state2.summary())
    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B0.2 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
