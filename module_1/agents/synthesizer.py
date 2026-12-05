"""
InsightSynthesizerAgent — role thứ 5 của Research Deep Agent
=============================================================
Bước B1.5. Đây là bước tổng hợp cuối, và là **lượt gọi LLM duy nhất dùng tier
strong** — đúng yêu cầu phân tầng mô hình ở mục 4.4 đề cương.

Trước bước này, `topic`, `angle` và `outline` của brief được dựng bằng **ghép
chuỗi**: topic là `f"Hướng dẫn chọn mua: {từ khoá}"`, outline là ba mục cố định.
Nghĩa là phần "đầu não" của brief chưa hề do AI làm, dù 4 sub-agent trước đã thu
được dữ liệu thật.

Luồng:

    state (pain points, products, audience_insights, serp gaps, experience, gaps)
        ↓  gắn nhãn <<id>> cho từng mẩu dữ liệu
    LLM tier STRONG
        ↓  topic, audience, angle, outline, eeat_requirements
        ↓  kiểm chứng evidence_ids trong outline
    state.metadata["synthesis"]  ->  research_agent dựng ContentBrief

Hai lớp chặn bịa dữ liệu:

1. Prompt cấm thêm sản phẩm, giá, pain point mới — những thứ đó chỉ đến từ các
   sub-agent có nguồn.
2. Mọi `evidence_ids` trong outline được đối chiếu với `EvidenceRegistry`; id
   không tồn tại bị gỡ, mục nào hết nguồn thì bị loại khỏi outline và ghi vào
   `validation_errors`.

Tự kiểm tra:  python -m module_1.agents.synthesizer
"""

from __future__ import annotations

import os
import sys
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import BaseSubAgent
from module_1.core.state import ResearchState
from module_1.core.validator import EvidenceValidator, makes_numeric_claim
from module_1.prompts import synthesizer as prompt_mod

# Số mẩu dữ liệu tối đa đưa vào prompt mỗi loại — chặn token cho tier strong
MAX_PAIN = 10
MAX_PRODUCTS = 6
MAX_GAPS = 6
MAX_EXPERIENCE = 4


class InsightSynthesizerAgent(BaseSubAgent):
    """Tổng hợp kết quả các sub-agent thành phần đầu não của content brief."""

    name = "synthesizer"
    description = "Tổng hợp thành topic, audience, angle, outline (LLM tier strong)"
    tier = "strong"
    estimated_cost_usd = 0.03     # tier strong đắt hơn, ước lượng cao hơn để BudgetGuard chặn kịp
    requires_llm = True           # không có LLM thì orchestrator dùng dàn ý quy tắc

    def __init__(self, llm=None, *, min_sections: int = 3, **kwargs: Any):
        super().__init__(llm, **kwargs)
        self.min_sections = min_sections

    # ------------------------------------------------------------

    def precheck(self, state: ResearchState) -> Optional[str]:
        if not state.pain_points and not state.products:
            return ("chưa có pain point hay sản phẩm nào có nguồn — "
                    "không đủ dữ liệu để tổng hợp brief")
        return None

    def _execute(self, state: ResearchState) -> None:
        data = self.ask_llm(
            state,
            prompt_mod.build_prompt(
                self._topic_hint(state),
                self._pain_block(state),
                self._product_block(state),
                self._insight_block(state),
                self._gap_block(state),
                self._experience_block(state),
                self._missing_block(state),
            ),
            json_schema=prompt_mod.SCHEMA,
            system=prompt_mod.SYSTEM_PROMPT,
            purpose="tổng hợp content brief (tier strong)",
            mock_response=self._mock_fixture(state) if self.llm.is_mock else None,
        )

        if not isinstance(data, dict):
            state.add_gap("Insight Synthesizer trả về sai định dạng, brief dùng dàn ý quy tắc")
            return

        outline, dropped = self._validate_outline(state, data.get("outline"))

        if len(outline) < self.min_sections:
            self._log(state, f"chỉ còn {len(outline)} mục outline có nguồn "
                             f"(cần {self.min_sections}), dùng dàn ý quy tắc")
            state.add_gap(
                f"Dàn ý do LLM sinh chỉ có {len(outline)} mục có nguồn hợp lệ, "
                f"không đủ {self.min_sections} — brief dùng dàn ý dựng bằng quy tắc"
            )
            return

        state.metadata["synthesis"] = {
            "prompt_version": prompt_mod.VERSION,
            "model_tier": self.tier,
            "topic": str(data.get("topic") or "").strip(),
            "audience": {
                "persona": str((data.get("audience") or {}).get("persona") or "").strip(),
                "intent": str((data.get("audience") or {}).get("intent") or "").strip(),
            },
            "angle": str(data.get("angle") or "").strip(),
            "outline": outline,
            "eeat_requirements": [
                str(x).strip() for x in (data.get("eeat_requirements") or []) if str(x).strip()
            ],
            "sections_dropped": dropped,
        }

        self._log(state, f"tổng hợp xong: {len(outline)} mục outline, "
                         f"{len(state.metadata['synthesis']['eeat_requirements'])} yêu cầu E-E-A-T"
                         + (f", loại {len(dropped)} mục thiếu nguồn" if dropped else ""))

    # ------------------------------------------------------------
    # Kiểm chứng outline
    # ------------------------------------------------------------

    def _validate_outline(
        self, state: ResearchState, raw: Any
    ) -> tuple[List[Dict[str, Any]], List[str]]:
        """
        Giữ lại các mục outline có `evidence_ids` tồn tại thật.

        Quy tắc nằm trong `EvidenceValidator.check_outline_items` (B2.2), không
        cài đặt lại ở đây: cùng một quy tắc phải cho cùng kết quả dù được gọi ở
        bước tổng hợp hay ở chốt kiểm cuối trước khi xuất brief.
        """
        sections, dropped, errors = EvidenceValidator(state.evidence).check_outline_items(
            raw if isinstance(raw, list) else []
        )
        for message in errors:
            state.validation_errors.append(f"{self.name}: {message}")
        return sections, dropped

    # ------------------------------------------------------------
    # Dựng các khối dữ liệu cho prompt
    # ------------------------------------------------------------

    @staticmethod
    def _topic_hint(state: ResearchState) -> str:
        for item in state.evidence.all(["keyword"]):
            if item.content:
                return item.content
        if state.products:
            return state.products[0].name[:120]
        return state.request.goal or "nghiên cứu sản phẩm affiliate"

    @staticmethod
    def _pain_block(state: ResearchState) -> str:
        lines = []
        for p in sorted(state.pain_points, key=lambda x: -x.weight)[:MAX_PAIN]:
            ids = ", ".join(p.evidence)
            lines.append(f"  - [{ids}] (độ quan trọng {p.weight}) {p.text[:200]}")
        return "\n".join(lines)

    @staticmethod
    def _product_block(state: ResearchState) -> str:
        lines = []
        for product in state.products[:MAX_PRODUCTS]:
            ids = ", ".join(product.fact_sources)
            facts = "; ".join(f"{k}: {v}" for k, v in list(product.facts.items())[:12])
            lines.append(f"  - [{ids}] {product.name[:90]}\n      {facts[:400]}")
            if product.affiliate_url:
                lines.append(f"      URL: {product.affiliate_url[:120]}")
        return "\n".join(lines)

    @staticmethod
    def _insight_block(state: ResearchState) -> str:
        raw = state.metadata.get("audience_insights") or {}
        lines = []
        if raw.get("summary"):
            lines.append(f"  Chân dung tóm tắt: {raw['summary'][:240]}")
        for label, key in (("Mong muốn", "desires"), ("Lo ngại", "objections")):
            for item in (raw.get(key) or [])[:5]:
                ids = ", ".join(item.get("evidence") or [])
                lines.append(f"  - {label} [{ids}]: {str(item.get('text'))[:180]}")
        return "\n".join(lines)

    @staticmethod
    def _gap_block(state: ResearchState) -> str:
        lines = []
        for insight in state.serp_insights:
            if insight.covered_topics:
                lines.append(f"  Đối thủ ĐÃ viết về: "
                             f"{'; '.join(insight.covered_topics[:6])[:300]}")
            for gap in insight.gap_details[:MAX_GAPS]:
                ids = ", ".join(gap.get("evidence_ids") or [])
                lines.append(f"  - CHƯA AI VIẾT [{ids}]: {gap.get('text', '')[:180]}")
                if gap.get("why"):
                    lines.append(f"      vì sao người mua cần: {gap['why'][:160]}")
        return "\n".join(lines)

    @staticmethod
    def _experience_block(state: ResearchState) -> str:
        lines = []
        for item in state.evidence.all(["user_experience"])[:MAX_EXPERIENCE]:
            if item.content:
                lines.append(f"  - [{item.id}] {item.content[:300]}")
        return "\n".join(lines)

    @staticmethod
    def _missing_block(state: ResearchState) -> str:
        return "\n".join(f"  - {g[:180]}" for g in state.gaps[:8])

    # ------------------------------------------------------------

    def _mock_fixture(self, state: ResearchState) -> Dict[str, Any]:
        """
        Fixture mock trích đúng id nguồn có thật, để chế độ mock chạy end-to-end.
        Cố tình để một mục có id bịa, kiểm tra lớp chặn vẫn hoạt động.
        """
        pain_ids = [e for p in state.pain_points for e in p.evidence][:2]
        product_ids = [s for p in state.products for s in p.fact_sources][:2]
        exp_ids = [i.id for i in state.evidence.all(["user_experience"])][:1]
        any_id = (pain_ids or product_ids or exp_ids or ["user_experience:1"])[:1]

        return {
            "topic": "[MOCK] Hướng dẫn chọn mua dựa trên dữ liệu đã thu thập",
            "audience": {"persona": "[MOCK] Người mua đang so sánh lựa chọn",
                         "intent": "commercial investigation"},
            "angle": "[MOCK] So sánh dựa trên trải nghiệm thật và thông số có nguồn",
            "outline": [
                {"h2": "[MOCK] Vấn đề người dùng đang gặp",
                 "h3": ["Biểu hiện thường thấy"],
                 "points": ["Nêu các vấn đề đã gom cụm được"],
                 "evidence_ids": pain_ids or any_id},
                {"h2": "[MOCK] Thông tin xác minh được của sản phẩm",
                 "h3": [],
                 "points": ["Liệt kê thông số có nguồn"],
                 "evidence_ids": product_ids or any_id},
                {"h2": "[MOCK] Mục bịa nguồn, phải bị loại",
                 "h3": [],
                 "points": ["Mục này trích id không tồn tại"],
                 "evidence_ids": ["review:99999"]},
                {"h2": "[MOCK] Lưu ý trước khi mua",
                 "h3": [],
                 "points": ["Đối chiếu chính sách bảo hành trước khi quyết định"],
                 "evidence_ids": []},
            ],
            "eeat_requirements": [
                "Dẫn nguồn cho mọi thông số sản phẩm",
                "Nêu rõ trải nghiệm thực tế đến từ người dùng, không phải từ AI",
                "Công bố minh bạch liên kết affiliate",
            ],
        }


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import SerpInsight, new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from shared.schemas.brief import PainPoint, ProductItem
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B1.5 — Kiểm tra InsightSynthesizerAgent")
    print("=" * 70)

    def make_state(with_data: bool = True):
        request = ResearchRequest(
            request_id="rq_b15_selftest",
            inputs=[
                InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
                InputItem(type="text", role="user_experience",
                          content="Ngồi 8 tiếng/ngày, đau lưng dưới từ tháng thứ 2."),
            ],
            budget=BudgetConfig(max_sources=10, max_llm_cost_usd=1.0),
        )
        state = new_research_state(request)
        if not with_data:
            return state

        ev1 = state.evidence.register("review", "p1#r1", content="Tay vịn cứng, mỏi khuỷu tay.")
        ev2 = state.evidence.register("review", "p1#r2", content="Đệm lưng xẹp sau 3 tháng.")
        state.evidence.register("product_page", "https://shop.vn/ghe-x",
                                content="Ghế X, giá 4.890.000đ, bảo hành 36 tháng")
        state.add_pain_point(PainPoint(text="Đau lưng dưới khi ngồi trên 4 tiếng",
                                       evidence=["user_experience:1", ev1.id], weight=0.9))
        state.add_pain_point(PainPoint(text="Đệm lưng xuống cấp nhanh",
                                       evidence=[ev2.id], weight=0.6))
        state.add_product(ProductItem(name="Ghế công thái học X",
                                      affiliate_url="https://shop.vn/ghe-x",
                                      facts={"price": "4.890.000đ", "warranty": "36 tháng"},
                                      fact_sources=["product_page:1"]))
        state.metadata["audience_insights"] = {
            "summary": "Người đi làm cần ghế bền, bảo hành rõ ràng",
            "desires": [{"text": "Muốn ghế dùng cả ngày không mỏi",
                         "evidence": [ev1.id], "weight": 0.5}],
            "objections": [{"text": "Lo ngại đệm xẹp nhanh", "evidence": [ev2.id], "weight": 0.7}],
        }
        comp = state.evidence.register("competitor_article", "https://doithu.vn/top-ghe",
                                       content="Top 5 ghế, bảng giá")
        state.add_serp_insight(SerpInsight(
            keyword="ghế công thái học dưới 5 triệu",
            serp_intent="commercial investigation",
            covered_topics=["Top sản phẩm", "Bảng giá"],
            content_gaps=["Không ai nói về độ bền đệm sau 1 năm"],
            gap_details=[{"text": "Không ai nói về độ bền đệm sau 1 năm",
                          "why": "Người mua gặp đệm xẹp sớm",
                          "evidence_ids": [comp.id]}],
            evidence_ids=[comp.id], competitors_examined=1,
        ))
        return state

    # ---------- 1. Tổng hợp ở chế độ mock ----------
    print("\n[1] tổng hợp bằng LLM (mock, fixture bám nguồn thật)")
    state = make_state()
    llm = provider_for(state, config=LLMConfig(mode="mock", provider="openai", verbose=False))
    state = InsightSynthesizerAgent(llm, verbose=False).run(state)

    syn = state.metadata.get("synthesis")
    assert syn is not None, "phải ghi kết quả vào metadata['synthesis']"
    print(f"    topic  : {syn['topic'][:70]}")
    print(f"    intent : {syn['audience']['intent']}")
    print(f"    angle  : {syn['angle'][:70]}")
    print(f"    outline: {len(syn['outline'])} mục")
    for s in syn["outline"]:
        print(f"      H2: {s['h2'][:52]:<52} nguồn={s['evidence']}")
    print(f"    loại bỏ: {syn['sections_dropped']}")
    assert len(syn["outline"]) == 3, "mục bịa nguồn phải bị loại, còn 3 mục"
    assert syn["sections_dropped"] == ["[MOCK] Mục bịa nguồn, phải bị loại"]
    print("    -> OK")

    # ---------- 2. Dùng tier strong ----------
    print("\n[2] phải gọi LLM ở tier strong, không phải cheap")
    by_tier = state.ledger.group_by("tier")
    print(f"    {by_tier}")
    assert "strong" in by_tier and by_tier["strong"]["calls"] == 1
    assert "cheap" not in by_tier, "Synthesizer không được dùng tier cheap"
    assert state.ledger.records[-1].model == llm.config.model_strong
    print(f"    -> OK (model: {state.ledger.records[-1].model})")

    # ---------- 3. Mọi evidence trong outline đều tra được ----------
    print("\n[3] mọi evidence id trong outline phải tồn tại thật")
    for s in syn["outline"]:
        for eid in s["evidence"]:
            item = state.evidence.get(eid)
            assert item is not None, f"id {eid} không tồn tại"
            print(f"      {s['h2'][:30]:<30} {eid:<22} -> {item.kind}")
    print("    -> OK")

    # ---------- 4. Mục cuối được miễn nguồn nếu không nêu con số ----------
    print("\n[4] mục kết luận được miễn nguồn nếu không nêu claim có số")
    last = syn["outline"][-1]
    print(f"    mục cuối: \"{last['h2'][:46]}\" | nguồn: {last['evidence']}")
    assert last["evidence"] == [], "mục cuối không có nguồn nhưng vẫn được giữ"
    assert not makes_numeric_claim(last["points"])
    assert makes_numeric_claim(["Giá chỉ 4.890.000đ"]), "mục có con số thì PHẢI cần nguồn"
    print("    -> OK")

    # ---------- 5. Quá ít mục có nguồn -> không dùng kết quả ----------
    print("\n[5] nếu outline còn quá ít mục có nguồn -> bỏ, dùng dàn ý quy tắc")

    class _BadSynth(InsightSynthesizerAgent):
        def _mock_fixture(self, state):
            return {
                "topic": "x", "audience": {"persona": "x", "intent": "x"}, "angle": "x",
                "outline": [
                    {"h2": "Mục bịa 1", "points": ["a"], "evidence_ids": ["review:9999"]},
                    {"h2": "Mục bịa 2", "points": ["b"], "evidence_ids": ["url:8888"]},
                ],
                "eeat_requirements": [],
            }

    bad = make_state()
    bad = _BadSynth(provider_for(bad, config=LLMConfig(mode="mock", provider="openai",
                                                        verbose=False)), verbose=False).run(bad)
    print(f"    có metadata['synthesis']? {'synthesis' in bad.metadata}")
    print(f"    gap ghi lại: {[g[:72] for g in bad.gaps if 'dàn ý' in g]}")
    assert "synthesis" not in bad.metadata, "không đủ mục thì không được dùng kết quả"
    assert any("dàn ý" in g for g in bad.gaps)
    assert len(bad.validation_errors) >= 2
    print("    -> OK (thà dùng dàn ý quy tắc hơn là brief có mục không nguồn)")

    # ---------- 6. Không đủ dữ liệu -> precheck chặn ----------
    print("\n[6] chưa có pain point và sản phẩm -> precheck chặn")
    empty = make_state(with_data=False)
    empty = InsightSynthesizerAgent(llm, verbose=False).run(empty)
    print(f"    todo cuối: {empty.todos[-1].status} — {empty.todos[-1].note}")
    assert "synthesis" not in empty.metadata
    assert empty.todos[-1].status == "skipped"
    print("    -> OK")

    # ---------- 7. Không có LLM -> bỏ qua ----------
    print("\n[7] không có LLM -> bỏ qua, orchestrator dùng dàn ý quy tắc")
    nollm = make_state()
    nollm = InsightSynthesizerAgent(llm=None, verbose=False).run(nollm)
    assert "synthesis" not in nollm.metadata
    assert nollm.ledger.calls == 0
    print(f"    todo cuối: {nollm.todos[-1].status} — {nollm.todos[-1].note}")
    print("    -> OK")

    # ---------- 8. Khối dữ liệu đưa vào prompt có gắn nhãn id ----------
    print("\n[8] các khối dữ liệu trong prompt đều gắn nhãn id nguồn")
    ag = InsightSynthesizerAgent(llm, verbose=False)
    st = make_state()
    blocks = {
        "pain": ag._pain_block(st),
        "product": ag._product_block(st),
        "insight": ag._insight_block(st),
        "gap": ag._gap_block(st),
        "experience": ag._experience_block(st),
    }
    for name, body in blocks.items():
        first = body.splitlines()[0] if body else "(rỗng)"
        print(f"    {name:<11}: {first[:72]}")
        if body:
            assert "[" in body and "]" in body, f"khối {name} phải gắn nhãn id"
    assert "user_experience:1" in blocks["experience"]
    assert "product_page:1" in blocks["product"]
    assert "competitor_article:1" in blocks["gap"]
    print("    -> OK")

    # ---------- 9. Ngân sách chặn tier strong ----------
    print("\n[9] hết ngân sách -> không gọi tier strong")
    from module_1.llm import LLMUsage
    tight = make_state()
    tight.request.budget.max_llm_cost_usd = 0.01
    tight.budget.max_llm_cost_usd = 0.01
    tight.ledger.record(LLMUsage(model="x", tier="cheap", cost_usd=0.009, mode="live"))
    tight = InsightSynthesizerAgent(llm, verbose=False).run(tight)
    print(f"    stop_reason={tight.budget.stop_reason} | có synthesis? "
          f"{'synthesis' in tight.metadata}")
    assert "synthesis" not in tight.metadata
    assert tight.budget.stop_reason == "budget_cost_exhausted"
    print("    -> OK (tier strong ước lượng $0.03 > ngân sách còn lại $0.001)")

    print("\n[10] metadata đầy đủ cho brief")
    print(json.dumps({k: v for k, v in syn.items() if k != "outline"},
                     ensure_ascii=False, indent=2)[:600])
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B1.5 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
