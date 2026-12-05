"""
PainPointAnalystAgent — sub-agent 2 của Research Deep Agent
============================================================
Bước B1.2. Thay phần "pain point thô" tạm thời trong `research_agent.py`:
trước đây mỗi nhận xét là một pain point riêng, không gom cụm, không xếp hạng.

Luồng xử lý:

    EvidenceRegistry (review, user_experience, user_text, competitor_article)
        ↓  as_llm_context() — gắn nhãn <<id>> cho từng nguồn
    LLM tier "cheap" gom cụm thành pain / desire / objection
        ↓  kiểm chứng evidence_ids với registry (id bịa bị loại)
        ↓  gộp các insight còn trùng (so khớp ngữ liệu)
        ↓  weight = f(severity, frequency, có trải nghiệm thật hay không)
    state.pain_points (chỉ loại "pain")
    state.metadata["audience_insights"] (desire + objection)

Vì sao desire/objection không nằm trong `pain_points`: schema `brief.v1` đã chốt
với nhóm Module 2 ở tuần 3 và chỉ có trường `pain_points`. Thêm trường mới là
thay đổi không tương thích, phải tăng version và thông báo trước. Nên hai loại
kia đi vào `metadata` — chỗ tự do theo đúng schema. **Cần bàn với nhóm Module 2**
xem có nên nâng lên `brief.v2` với trường `audience_insights` riêng.

Tự kiểm tra:  python -m module_1.agents.pain_point_agent
"""

from __future__ import annotations

import os
import re
import sys
from difflib import SequenceMatcher
from typing import Any, Dict, List, Optional, Tuple

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.agents.base import BaseSubAgent
from module_1.core.state import ResearchState
from module_1.prompts import pain_point as prompt_mod
from shared.schemas.brief import PainPoint

# Các loại nguồn mà Pain-point Analyst đọc. Không đọc `keyword` (không phải nội
# dung) và không đọc `product_page` (thông số sản phẩm, việc của Fact Collector).
INSIGHT_SOURCE_KINDS = ("review", "user_experience", "user_text", "user_file",
                        "competitor_article")

INSIGHT_TYPES = ("pain", "desire", "objection")

# Hai insight giống nhau tới mức này thì coi là một (LLM đôi khi vẫn tách đôi)
SIMILARITY_THRESHOLD = 0.82


class PainPointAnalystAgent(BaseSubAgent):
    """Gom cụm pain point / desire / objection từ các nguồn đã thu được."""

    name = "pain_point"
    description = "Gom cụm pain point, mong muốn và phản đối từ review và trải nghiệm người dùng"
    tier = "cheap"
    estimated_cost_usd = 0.01
    requires_llm = True   # Không có LLM thì không gom cụm được, bỏ qua hẳn

    def __init__(
        self,
        llm=None,
        *,
        max_insights: int = 12,
        max_context_chars: int = 20000,
        # Số ký tự tối đa lấy từ MỖI nguồn. Nâng từ 1200 lên 3000 ở B4.1: từ
        # bước đó, bài đối thủ mang theo cả thân bài (xem MAX_BODY_CHARS trong
        # serp_agent.py), nhưng trần 1200 ký tự cắt mất gần hết phần thân — nên
        # công sức lưu thân bài không đến được tay Pain-point Analyst.
        # `max_context_chars` vẫn là trần thật của tổng ngữ cảnh.
        max_chars_per_source: int = 3000,
        **kwargs: Any,
    ):
        super().__init__(llm, **kwargs)
        self.max_insights = max_insights
        self.max_context_chars = max_context_chars
        self.max_chars_per_source = max_chars_per_source

    # ------------------------------------------------------------

    def precheck(self, state: ResearchState) -> Optional[str]:
        sources = [i for i in state.evidence.all(INSIGHT_SOURCE_KINDS) if i.content]
        if not sources:
            return "chưa có nguồn nào có nội dung để phân tích (chưa cào được review?)"
        return None

    def _execute(self, state: ResearchState) -> None:
        context = state.evidence.as_llm_context(
            kinds=INSIGHT_SOURCE_KINDS,
            max_chars_per_item=self.max_chars_per_source,
            max_total_chars=self.max_context_chars,
        )
        source_count = len([i for i in state.evidence.all(INSIGHT_SOURCE_KINDS) if i.content])
        self._log(state, f"phân tích {source_count} nguồn, {len(context)} ký tự ngữ cảnh")

        data = self.ask_llm(
            state,
            prompt_mod.build_prompt(context, self._topic_hint(state), self.max_insights),
            json_schema=prompt_mod.SCHEMA,
            system=prompt_mod.SYSTEM_PROMPT,
            purpose="gom cụm pain point / desire / objection",
            mock_response=self._mock_fixture(state) if self.llm.is_mock else None,
        )

        raw_insights = (data or {}).get("insights") or []
        if not isinstance(raw_insights, list) or not raw_insights:
            state.add_gap("Pain-point Analyst không rút được insight nào từ các nguồn hiện có")
            return

        kept, rejected = self._validate(state, raw_insights)
        clustered = self._cluster(kept)

        pains, desires, objections = [], [], []
        for item in clustered:
            bucket = {"pain": pains, "desire": desires, "objection": objections}[item["type"]]
            bucket.append(item)

        # Xếp hạng theo weight giảm dần — đây là thứ tự để Synthesizer dựng outline
        for bucket in (pains, desires, objections):
            bucket.sort(key=lambda x: -x["weight"])

        added = 0
        for item in pains:
            ok = state.add_pain_point(
                PainPoint(text=item["text"], evidence=item["evidence_ids"], weight=item["weight"]),
                agent=self.name,
            )
            added += int(ok)

        state.metadata["audience_insights"] = {
            "prompt_version": prompt_mod.VERSION,
            "summary": (data or {}).get("summary", ""),
            "desires": [self._public(i) for i in desires],
            "objections": [self._public(i) for i in objections],
            "counts": {"pain": len(pains), "desire": len(desires), "objection": len(objections)},
            "rejected_no_evidence": rejected,
            "note": "desire/objection để ở metadata vì brief.v1 chỉ có trường pain_points — "
                    "cần bàn với nhóm Module 2 nếu muốn nâng brief.v2",
        }

        self._log(
            state,
            f"gom được {len(pains)} pain / {len(desires)} desire / {len(objections)} objection"
            f" (đưa vào brief {added} pain point)"
        )
        if rejected:
            self._log(state, f"loại {len(rejected)} insight không chỉ được nguồn: {rejected[:3]}")
            state.add_gap(
                f"Loại {len(rejected)} insight do LLM không chỉ ra được nguồn hợp lệ"
            )
        if not desires:
            state.add_gap("Chưa rút được mong muốn (desire) của người dùng từ dữ liệu hiện có")
        if not objections:
            state.add_gap("Chưa rút được lý do chần chừ (objection) — bài viết sẽ khó xử lý phản đối")

    # ------------------------------------------------------------
    # Kiểm chứng nguồn
    # ------------------------------------------------------------

    def _validate(
        self, state: ResearchState, raw: List[Any]
    ) -> Tuple[List[Dict[str, Any]], List[str]]:
        """
        Giữ lại insight có `evidence_ids` tồn tại thật trong registry.

        Trả về `(danh_sách_hợp_lệ, mô_tả_các_insight_bị_loại)`. Insight bị loại
        là trường hợp LLM tự đặt id hoặc trích dẫn nguyên văn câu review làm id.
        """
        kept: List[Dict[str, Any]] = []
        rejected: List[str] = []

        for raw_item in raw:
            if not isinstance(raw_item, dict):
                continue
            text = str(raw_item.get("text") or "").strip()
            if not text:
                continue

            itype = str(raw_item.get("type") or "pain").strip().lower()
            if itype not in INSIGHT_TYPES:
                itype = "pain"

            ids = raw_item.get("evidence_ids") or []
            if isinstance(ids, str):
                ids = [ids]
            valid, invalid = state.evidence.validate_ids([str(i).strip() for i in ids])

            if not valid:
                rejected.append(f"{itype}: {text[:60]}")
                state.validation_errors.append(
                    f"{self.name}: insight không có nguồn hợp lệ "
                    f"(\"{text[:60]}\", id sai: {invalid})"
                )
                continue
            if invalid:
                state.validation_errors.append(
                    f"{self.name}: gỡ id không tồn tại khỏi \"{text[:40]}\": {invalid}"
                )

            severity = self._to_int(raw_item.get("severity"), default=3, low=1, high=5)
            kept.append({
                "type": itype,
                "text": text,
                "evidence_ids": sorted(set(valid)),
                "severity": severity,
                "frequency": len(set(valid)),
                "weight": 0.0,   # tính sau khi gom cụm
            })

        return kept, rejected

    # ------------------------------------------------------------
    # Gom cụm & tính trọng số
    # ------------------------------------------------------------

    def _cluster(self, items: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """
        Gộp các insight còn trùng nhau sau khi LLM đã gom một lượt.

        LLM thường gom tốt nhưng vẫn sót, nhất là khi hai câu diễn đạt khác nhau
        cùng một ý ("tay vịn cứng" / "tay vịn không điều chỉnh được"). So khớp
        bằng `SequenceMatcher` trên text đã chuẩn hoá — đủ cho tiếng Việt và
        không cần thêm thư viện embedding.
        """
        clusters: List[Dict[str, Any]] = []

        for item in items:
            target = None
            for existing in clusters:
                if existing["type"] != item["type"]:
                    continue
                if self._similar(existing["text"], item["text"]):
                    target = existing
                    break

            if target is None:
                clusters.append(dict(item))
                continue

            # Gộp: giữ câu dài hơn (thường đủ nghĩa hơn), hợp nhất nguồn, lấy severity cao hơn
            if len(item["text"]) > len(target["text"]):
                target["text"] = item["text"]
            target["evidence_ids"] = sorted(set(target["evidence_ids"]) | set(item["evidence_ids"]))
            target["severity"] = max(target["severity"], item["severity"])
            target["frequency"] = len(target["evidence_ids"])

        for cluster in clusters:
            cluster["weight"] = self._weight(cluster)
        return clusters

    @staticmethod
    def _normalize(text: str) -> str:
        return re.sub(r"[^\w\s]", " ", (text or "").lower()).strip()

    @classmethod
    def _similar(cls, a: str, b: str) -> bool:
        return SequenceMatcher(None, cls._normalize(a), cls._normalize(b)).ratio() >= SIMILARITY_THRESHOLD

    @staticmethod
    def _weight(item: Dict[str, Any]) -> float:
        """
        weight = f(mức độ, tần suất, có trải nghiệm thật hay không), trong [0, 1].

        - severity chiếm 55%: vấn đề nghiêm trọng quan trọng hơn vấn đề được nhắc nhiều.
        - frequency chiếm 45%, bão hoà ở 4 nguồn — nhắc 10 lần không quan trọng
          gấp 2,5 lần nhắc 4 lần.
        - cộng 0.05 nếu có nguồn `user_experience`: đây là nguồn duy nhất cho chữ
          "Experience" của E-E-A-T nên được ưu tiên.
        """
        severity_part = 0.55 * (item["severity"] / 5)
        frequency_part = 0.45 * (min(item["frequency"], 4) / 4)
        bonus = 0.05 if any(i.startswith("user_experience:") for i in item["evidence_ids"]) else 0.0
        return round(min(1.0, severity_part + frequency_part + bonus), 2)

    # ------------------------------------------------------------
    # Phụ trợ
    # ------------------------------------------------------------

    @staticmethod
    def _to_int(value: Any, default: int, low: int, high: int) -> int:
        try:
            return max(low, min(high, int(float(value))))
        except (TypeError, ValueError):
            return default

    @staticmethod
    def _public(item: Dict[str, Any]) -> Dict[str, Any]:
        return {
            "text": item["text"],
            "evidence": item["evidence_ids"],
            "severity": item["severity"],
            "frequency": item["frequency"],
            "weight": item["weight"],
        }

    @staticmethod
    def _topic_hint(state: ResearchState) -> str:
        for item in state.evidence.all(["keyword"]):
            if item.content:
                return item.content
        return state.request.goal or ""

    def _mock_fixture(self, state: ResearchState) -> Dict[str, Any]:
        """
        Dữ liệu giả lập cho chế độ mock, **trích dẫn id nguồn có thật** trong
        registry. Nếu để mock engine tự sinh id thì mọi insight sẽ bị loại và
        chế độ mock trở nên vô dụng cho việc chạy thử end-to-end.
        """
        ids = [i.id for i in state.evidence.all(INSIGHT_SOURCE_KINDS) if i.content]
        if not ids:
            return {"insights": [], "summary": "[MOCK] không có nguồn"}

        exp_ids = [i for i in ids if i.startswith("user_experience:")]
        return {
            "summary": "[MOCK] Người mua quan tâm độ bền và chính sách bảo hành",
            "insights": [
                {
                    "type": "pain",
                    "text": "[MOCK] Sản phẩm xuống chất lượng sau vài tháng sử dụng",
                    "evidence_ids": ids[:3],
                    "severity": 4,
                },
                {
                    "type": "pain",
                    "text": "[MOCK] Thông tin bảo hành không rõ ràng khi mua online",
                    "evidence_ids": (exp_ids or ids)[:1],
                    "severity": 3,
                },
                {
                    "type": "desire",
                    "text": "[MOCK] Muốn sản phẩm dùng được cả ngày mà không phải bảo trì",
                    "evidence_ids": ids[:1],
                    "severity": 2,
                },
                {
                    "type": "objection",
                    "text": "[MOCK] Lo ngại hàng không giống mô tả khi mua online",
                    "evidence_ids": ids[-1:],
                    "severity": 3,
                },
                {
                    # Cố tình bịa id để kiểm tra lớp chặn vẫn hoạt động ở chế độ mock
                    "type": "pain",
                    "text": "[MOCK] Insight bịa nguồn, phải bị loại",
                    "evidence_ids": ["review:9999"],
                    "severity": 5,
                },
            ],
        }


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import json

    from module_1.agents.base import provider_for
    from module_1.core.state import new_research_state
    from module_1.llm import LLMConfig, enable_utf8_console
    from shared.schemas.research_request import BudgetConfig, InputItem, ResearchRequest

    enable_utf8_console()
    print("=" * 70)
    print("B1.2 — Kiểm tra PainPointAnalystAgent")
    print("=" * 70)

    def make_state():
        request = ResearchRequest(
            request_id="rq_b12_selftest",
            inputs=[
                InputItem(type="text", content="Mình ngồi 8 tiếng/ngày, đau lưng dưới từ tháng thứ 2.",
                          role="user_experience"),
                InputItem(type="keyword", value="ghế công thái học dưới 5 triệu"),
            ],
            budget=BudgetConfig(max_sources=10, max_llm_cost_usd=0.5),
        )
        state = new_research_state(request)
        # Giả lập review do Fact Collector đã thu được
        for idx, text in enumerate([
            "Ngồi 3 tiếng là mỏi vai, đệm lưng không ôm sát.",
            "Tay vịn hơi cứng, không điều chỉnh được độ cao.",
            "Tay vịn không chỉnh được chiều cao nên mỏi khuỷu tay.",
            "Giao hàng nhanh nhưng thiếu ốc, phải chờ shop gửi thêm.",
        ], start=1):
            state.evidence.register("review", f"product_page:1#review-{idx}", content=text,
                                    title=f"Nhận xét #{idx}", parent="product_page:1")
        return state

    # ---------- 1. Chạy với LLM mock có fixture bám nguồn thật ----------
    print("\n[1] chạy ở chế độ mock (fixture trích id nguồn thật)")
    state = make_state()
    llm = provider_for(state, config=LLMConfig(mode="mock", provider="openai", verbose=False))
    state = PainPointAnalystAgent(llm, verbose=False).run(state)

    print(f"    pain point vào brief : {len(state.pain_points)}")
    for p in state.pain_points:
        print(f"      w={p.weight} {p.evidence} {p.text[:58]}")
    insights = state.metadata.get("audience_insights", {})
    print(f"    desire               : {len(insights.get('desires', []))}")
    print(f"    objection            : {len(insights.get('objections', []))}")
    print(f"    bị loại vì thiếu nguồn: {insights.get('rejected_no_evidence')}")

    assert len(state.pain_points) == 2, "2 pain hợp lệ, 1 pain bịa nguồn phải bị loại"
    assert insights["counts"] == {"pain": 2, "desire": 1, "objection": 1}
    assert len(insights["rejected_no_evidence"]) == 1
    assert all(p.evidence for p in state.pain_points), "mọi pain point phải có evidence"
    assert state.pain_points[0].weight >= state.pain_points[1].weight, "phải xếp theo weight giảm dần"
    assert insights["prompt_version"] == "pain_point.v1"
    print("    -> OK")

    # ---------- 2. Mọi evidence id đều tồn tại thật ----------
    print("\n[2] mọi evidence id trong brief phải tra được trong registry")
    for p in state.pain_points:
        for eid in p.evidence:
            item = state.evidence.get(eid)
            assert item is not None, f"id {eid} không tồn tại"
            print(f"      {eid} -> {item.kind}: {(item.content or item.title)[:50]}")
    print("    -> OK")

    # ---------- 3. Gom cụm hai câu cùng ý ----------
    print("\n[3] gom cụm insight trùng ý")
    agent = PainPointAnalystAgent(llm, verbose=False)
    raw = [
        {"type": "pain", "text": "Tay vịn không điều chỉnh được độ cao",
         "evidence_ids": ["review:2"], "severity": 3, "frequency": 1, "weight": 0},
        {"type": "pain", "text": "Tay vịn không điều chỉnh được chiều cao",
         "evidence_ids": ["review:3"], "severity": 4, "frequency": 1, "weight": 0},
        {"type": "pain", "text": "Thiếu ốc khi giao hàng",
         "evidence_ids": ["review:4"], "severity": 2, "frequency": 1, "weight": 0},
    ]
    clustered = agent._cluster(raw)
    print(f"    3 insight vào -> {len(clustered)} cụm ra")
    for c in clustered:
        print(f"      w={c['weight']} freq={c['frequency']} sev={c['severity']} "
              f"{c['evidence_ids']} {c['text'][:46]}")
    assert len(clustered) == 2, "hai câu cùng ý về tay vịn phải gộp thành một"
    merged = [c for c in clustered if "tay vịn" in c["text"].lower()][0]
    assert merged["evidence_ids"] == ["review:2", "review:3"], "phải hợp nhất nguồn"
    assert merged["severity"] == 4, "phải lấy severity cao hơn"
    assert merged["frequency"] == 2
    print("    -> OK")

    # ---------- 4. Công thức trọng số ----------
    print("\n[4] công thức weight")
    cases = [
        ({"severity": 5, "frequency": 4, "evidence_ids": ["review:1"]}, 1.0),
        ({"severity": 1, "frequency": 1, "evidence_ids": ["review:1"]}, 0.22),
        ({"severity": 3, "frequency": 2, "evidence_ids": ["user_experience:1"]}, 0.61),
    ]
    for item, expect in cases:
        got = PainPointAnalystAgent._weight(item)
        print(f"      sev={item['severity']} freq={item['frequency']} "
              f"{'(+user_experience)' if 'user_experience:1' in item['evidence_ids'] else ''} -> {got}")
        assert abs(got - expect) < 0.02, f"mong đợi ~{expect}, nhận {got}"
    print("    -> OK (severity 55%, frequency 45% bão hoà ở 4 nguồn, +0.05 nếu có trải nghiệm thật)")

    # ---------- 5. Không có nguồn -> bỏ qua gọn gàng ----------
    print("\n[5] không có nguồn nội dung -> precheck chặn")
    empty_req = ResearchRequest(
        request_id="rq_b12_empty",
        inputs=[InputItem(type="keyword", value="ghế công thái học")],
        budget=BudgetConfig(),
    )
    empty = new_research_state(empty_req)
    empty = PainPointAnalystAgent(llm, verbose=False).run(empty)
    assert len(empty.pain_points) == 0
    assert empty.todos[-1].status == "skipped"
    print(f"    todo cuối: {empty.todos[-1].status} — {empty.todos[-1].note}")
    print("    -> OK")

    # ---------- 6. Không có LLM -> bỏ qua, không bịa ----------
    print("\n[6] không có LLM -> bỏ qua chứ không gom bằng tay")
    no_llm = make_state()
    no_llm = PainPointAnalystAgent(llm=None, verbose=False).run(no_llm)
    assert len(no_llm.pain_points) == 0
    print(f"    todo cuối: {no_llm.todos[-1].status} — {no_llm.todos[-1].note}")
    print("    -> OK")

    print("\n[7] số liệu vào metadata")
    print(json.dumps(state.metadata["audience_insights"], ensure_ascii=False, indent=2)[:700])
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B1.2 ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
