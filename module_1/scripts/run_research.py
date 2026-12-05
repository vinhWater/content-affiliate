"""
Chạy luồng nghiên cứu Module 1 từ dòng lệnh
===========================================
Gọi đúng code thật của hệ thống: InputNormalizer -> ResearchAgentEngine -> brief.v2
(không có lớp giả lập nào trong file này).

Cách dùng:
    # Dùng bộ đầu vào ví dụ ghi sẵn trong file này
    python module_1\\scripts\\run_research.py

    # Đọc đầu vào từ file JSON — nhận cả research_request.v1 đầy đủ
    # lẫn danh sách inputs thô (sẽ được InputNormalizer chuẩn hoá)
    python module_1\\scripts\\run_research.py --input duong_dan.json

    # Ghi brief ra file
    python module_1\\scripts\\run_research.py --out brief.json

    # Giới hạn ngân sách cho lần chạy này
    python module_1\\scripts\\run_research.py --max-sources 10 --max-cost 0.2
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from typing import Any, Dict, List

# Cho phép chạy trực tiếp file này từ bất kỳ thư mục nào
_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from module_1.agents.research_agent import ResearchAgentEngine
from module_1.llm import enable_utf8_console
from module_1.services.normalizer import InputNormalizer
from shared.schemas.research_request import ResearchRequest

# Bộ đầu vào ví dụ: dùng khi chạy không truyền --input.
# Gồm 3 chế độ đầu vào (URL + văn bản trải nghiệm + từ khoá) để kiểm tra luồng kết hợp.
EXAMPLE_INPUTS: List[Dict[str, Any]] = [
    {
        # URL thật, đã kiểm tra đọc được bằng OpenClaw (B1.1b).
        # Lưu ý: trang sản phẩm của Tiki/Shopee/Lazada hiện bị chặn bot,
        # xem bảng site trong module_1/services/openclaw_client.py
        "type": "url",
        "url": "https://www.thegioididong.com/dtdd/iphone-16",
        "role": "product_page",
    },
    {
        "type": "text",
        "content": "Điện thoại cũ của tôi dùng 2 năm là pin tụt rất nhanh, "
                   "sáng đầy pin mà chiều đã phải sạc lại.",
        "role": "user_experience",
    },
    {
        "type": "keyword",
        "value": "điện thoại pin trâu dưới 25 triệu",
    },
]


def _banner(text: str) -> None:
    print("=" * 70)
    print(f"  {text}")
    print("=" * 70)


def _normalizer_llm():
    """
    Provider cho chế độ đầu vào B (rút chủ đề từ văn bản dài).

    Dùng sổ chi phí RIÊNG, vì việc chuẩn hoá xảy ra TRƯỚC khi `ResearchState`
    và sổ chi phí của phiên tồn tại. Chi phí phần này được ghi vào
    `request.notes["normalizer"]["llm"]` rồi đi vào `brief.metadata.normalizer`,
    nên nó vẫn được đếm — chỉ là đếm riêng, không lẫn vào sổ của 5 sub-agent.

    Lỗi khi khởi tạo (thiếu API key) không được làm hỏng việc chuẩn hoá: bốn
    chế độ còn lại không cần LLM, và chế độ B vẫn chạy ở mức chuyển nguyên văn.
    """
    try:
        from module_1.llm import LLMProvider

        return LLMProvider()
    except Exception as exc:                     # noqa: BLE001
        print(f"[ĐẦU VÀO] Không khởi tạo được LLM để rút thông tin văn bản: "
              f"{type(exc).__name__}. Chế độ B sẽ chỉ chuyển nguyên văn.")
        return None


def _normalize(raw_inputs: List[Dict[str, Any]], args: argparse.Namespace) -> ResearchRequest:
    """Chuẩn hoá đầu vào thô, có bật phần rút thông tin của chế độ B."""
    llm = _normalizer_llm()
    request, report = InputNormalizer.normalize_with_report(
        raw_inputs,
        max_sources=args.max_sources,
        max_cost_usd=args.max_cost,
        lang=args.lang,
        llm=llm,
        verbose=not args.quiet,
    )
    if llm is not None and report.llm_calls:
        request.notes["normalizer"]["llm"] = llm.cost_report()
    return request


def load_request(args: argparse.Namespace) -> ResearchRequest:
    """Dựng `research_request.v1` từ tham số dòng lệnh."""
    if not args.input:
        print(f"[ĐẦU VÀO] Dùng bộ đầu vào ví dụ ({len(EXAMPLE_INPUTS)} mục)")
        return _normalize(EXAMPLE_INPUTS, args)

    path = os.path.abspath(args.input)
    if not os.path.exists(path):
        raise SystemExit(f"Không tìm thấy file đầu vào: {path}")

    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)

    # File đã là research_request.v1 hoàn chỉnh
    if isinstance(data, dict) and "inputs" in data and "request_id" in data:
        print(f"[ĐẦU VÀO] Đọc research_request.v1 từ {path}")
        given = ResearchRequest.model_validate(data)
        if (given.notes or {}).get("normalizer"):
            return given
        # Chưa chuẩn hoá: vẫn phải đọc file, khử trùng lặp... Bản trước trả
        # thẳng request nên mục {"type": "file"} trong file JSON không được đọc.
        normalized = _normalize([i.model_dump(exclude_none=True) for i in given.inputs], args)
        normalized.request_id = given.request_id
        normalized.goal = given.goal
        normalized.allow_web_research = given.allow_web_research
        return normalized

    # File chỉ chứa danh sách inputs thô -> cho InputNormalizer chuẩn hoá
    raw_inputs = data.get("inputs") if isinstance(data, dict) else data
    if not isinstance(raw_inputs, list):
        raise SystemExit(
            "File đầu vào phải là research_request.v1, hoặc một danh sách inputs, "
            "hoặc object có khoá 'inputs'."
        )
    print(f"[ĐẦU VÀO] Chuẩn hoá {len(raw_inputs)} mục từ {path}")
    return _normalize(raw_inputs, args)


def main() -> int:
    enable_utf8_console()

    parser = argparse.ArgumentParser(
        description="Chạy luồng nghiên cứu của Module 1 và xuất content brief (brief.v2)."
    )
    parser.add_argument("--input", help="File JSON chứa research_request.v1 hoặc danh sách inputs")
    parser.add_argument("--out", help="Ghi brief ra file JSON")
    parser.add_argument("--max-sources", type=int, default=15, help="Ngân sách: số nguồn tối đa")
    parser.add_argument("--max-cost", type=float, default=0.5, help="Ngân sách: chi phí LLM tối đa (USD)")
    parser.add_argument("--lang", default="vi", help="Ngôn ngữ đầu ra của brief")
    parser.add_argument("--quiet", action="store_true", help="Chỉ in brief, bỏ phần log tiến trình")
    args = parser.parse_args()

    _banner("MODULE 1 — RESEARCH INSIGHT SERVICE")

    request = load_request(args)
    print(f"  request_id : {request.request_id}")
    print(f"  mục tiêu   : {request.goal}")
    print(f"  ngân sách  : tối đa {request.budget.max_sources} nguồn, "
          f"${request.budget.max_llm_cost_usd} chi phí LLM")
    print()

    started = time.perf_counter()
    engine = ResearchAgentEngine(request)
    brief = engine.run()
    elapsed = time.perf_counter() - started

    if not args.quiet:
        print("[TIẾN TRÌNH AGENT]")
        for i, line in enumerate(engine.trace_log, 1):
            print(f"  {i:>2}. {line}")
        print()

    brief_dict = brief.model_dump()

    print("=" * 70)
    print("  KẾT QUẢ: content brief (brief.v2) — đầu vào cho Module 2")
    print("=" * 70)
    print(json.dumps(brief_dict, ensure_ascii=False, indent=2))

    # Cảnh báo chất lượng: mọi pain point và fact đều phải có nguồn (mục tiêu G2)
    no_evidence = [p.text for p in brief.pain_points if not p.evidence]
    no_source = [p.name for p in brief.products if not p.fact_sources]

    print()
    print("-" * 70)
    print(f"  brief_id        : {brief.brief_id}")
    print(f"  pain points     : {len(brief.pain_points)}")
    print(f"  sản phẩm        : {len(brief.products)}")
    print(f"  mục còn thiếu   : {len(brief.gaps)}")
    print(f"  thời gian chạy  : {elapsed:.2f}s")
    if no_evidence:
        print(f"  CẢNH BÁO: {len(no_evidence)} pain point chưa có evidence -> {no_evidence[:3]}")
    if no_source:
        print(f"  CẢNH BÁO: {len(no_source)} sản phẩm chưa có fact_sources -> {no_source[:3]}")
    if not no_evidence and not no_source:
        print("  Mọi pain point và fact đều có nguồn truy vết.")
    print("-" * 70)

    if args.out:
        out_path = os.path.abspath(args.out)
        os.makedirs(os.path.dirname(out_path) or ".", exist_ok=True)
        with open(out_path, "w", encoding="utf-8") as f:
            json.dump(brief_dict, f, ensure_ascii=False, indent=2)
        print(f"Đã ghi brief ra: {out_path}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
