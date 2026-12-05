"""
Sinh bộ brief mẫu bàn giao cho Module 2
========================================
Bước B4.1. Đây là mốc bàn giao mà nhóm Module 2 chờ từ tuần 4: họ không thể
viết Writer Agent khi chưa có brief thật để đọc.

    # Chạy thử ở chế độ mock — KHÔNG tốn tiền, nhanh, dùng để kiểm đường dây
    python module_1\\scripts\\generate_sample_briefs.py

    # Xem kế hoạch và chi phí ước tính rồi mới quyết
    python module_1\\scripts\\generate_sample_briefs.py --dry-run

    # Chạy thật, có trần chi phí
    python module_1\\scripts\\generate_sample_briefs.py --live --max-total-cost 0.8

    # Chạy thử vài chủ đề trước khi chạy cả bộ
    python module_1\\scripts\\generate_sample_briefs.py --live --limit 3

    # Chạy lại chỉ những chủ đề còn thiếu hoặc thất bại
    python module_1\\scripts\\generate_sample_briefs.py --live --only-missing

Bốn thứ bảo vệ ví tiền, vì đây là lệnh tốn nhiều tiền nhất của cả dự án
-----------------------------------------------------------------------
1. **Mặc định là mock.** Phải tự tay thêm `--live` mới gọi API thật. Chạy nhầm
   một lệnh không được phép tốn $0,6.
2. **Trần chi phí toàn bộ** (`--max-total-cost`). Vượt trần là dừng ngay, những
   brief đã sinh vẫn được giữ.
3. **Trần chi phí mỗi brief** (`--max-cost-per-brief`) truyền xuống
   `BudgetGuard`, nên một chủ đề hỏng không ăn hết ngân sách của cả bộ.
4. **Chạy lại được** (`--only-missing`). Mạng đứt ở brief thứ 15 thì không phải
   trả tiền lại cho 14 brief đầu.

Đầu ra
------
* `shared/mock_data/briefs/br_NN_slug.json` — từng brief, đúng `brief.v2`
* `shared/mock_data/briefs/INDEX.md` — bảng tra cho người đọc
* `shared/mock_data/briefs/summary.json` — số liệu tổng hợp, B4.2 đọc file này

Tự kiểm tra:  python -m module_1.scripts.generate_sample_briefs --self-test
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys
import time
from typing import Any, Dict, List, Optional

_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../.."))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from module_1.llm import enable_utf8_console, safe_print  # noqa: E402
from module_1.scripts.sample_topics import (  # noqa: E402
    SAMPLE_TOPICS,
    topics_by_category,
    topics_by_mode,
)

OUT_DIR = "shared/mock_data/briefs"

# Chi phí trung bình mỗi brief, đo thật ngày 22/11/2026 trên Gemini + Tavily.
# Dùng để ước tính TRƯỚC khi chạy, không phải để tính tiền thật.
COST_PER_BRIEF_ESTIMATE = 0.018
SECONDS_PER_BRIEF_ESTIMATE = 80

# Ngân sách mặc định cho MỖI brief. Thấp hơn mức dùng khi chạy một brief lẻ,
# vì ở đây có 22 brief và một chủ đề không được phép ăn hết ngân sách chung.
DEFAULT_MAX_SOURCES = 8
DEFAULT_MAX_COST_PER_BRIEF = 0.05


# ============================================================
# Sinh một brief
# ============================================================

def generate_one(topic: Dict[str, Any], args: argparse.Namespace) -> Dict[str, Any]:
    """
    Sinh một brief cho một chủ đề. Không bao giờ ném lỗi ra ngoài: một chủ đề
    hỏng được ghi `status="failed"` và cả bộ vẫn chạy tiếp.
    """
    from module_1.agents.research_agent import ResearchAgentEngine
    from module_1.services.normalizer import InputNormalizer

    request_id = f"rq_sample_{topic['id']:02d}"
    started = time.perf_counter()
    record: Dict[str, Any] = {
        "id": topic["id"],
        "slug": topic["slug"],
        "mode": topic["mode"],
        "category": topic["category"],
        "request_id": request_id,
    }

    try:
        llm = _normalizer_llm(args)
        request, report = InputNormalizer.normalize_with_report(
            topic["inputs"],
            max_sources=args.max_sources,
            max_cost_usd=args.max_cost_per_brief,
            llm=llm,
            request_id=request_id,
            verbose=False,
        )
        if llm is not None and report.llm_calls:
            request.notes["normalizer"]["llm"] = llm.cost_report()

        # Chốt chặn: chuẩn hoá ra 0 đầu vào thì đừng chạy tiếp. Phát hiện khi
        # viết phép thử — một chủ đề có đầu vào rác vẫn cho ra brief status=ok,
        # vì các cạnh điều kiện của đồ thị bỏ qua hết các bước thu thập rồi
        # synthesizer vẫn dựng được một brief rỗng. Brief sinh từ 0 nguồn là vô
        # dụng và không được phép đi vào bộ bàn giao cho Module 2.
        if not request.inputs:
            record.update({
                "status": "failed",
                "error": ("chuẩn hoá ra 0 đầu vào dùng được — kiểm lại định nghĩa chủ "
                          f"đề. Cảnh báo: {report.warnings[:3]}"),
                "elapsed_s": round(time.perf_counter() - started, 1),
            })
            return record

        engine = ResearchAgentEngine(request, verbose=args.verbose)
        brief = engine.run()
        data = brief.model_dump()

    except BaseException as exc:                 # noqa: BLE001
        record.update({
            "status": "failed",
            "error": f"{type(exc).__name__}: {exc}"[:300],
            "elapsed_s": round(time.perf_counter() - started, 1),
        })
        return record

    metadata: Dict[str, Any] = data.get("metadata") or {}
    validation = metadata.get("validation") or {}
    usage = metadata.get("usage") or {}

    record.update({
        "status": "ok",
        # Ghi chế độ LLM của TỪNG brief, không chỉ của cả lần chạy. Thư mục có
        # thể lẫn brief mock và brief live (chạy mock cả bộ rồi chạy lại live
        # vài chủ đề), và Module 2 phải phân biệt được: brief mock dùng để tích
        # hợp, brief live mới dùng để đánh giá chất lượng.
        "llm_mode": ((metadata.get("llm") or {}).get("llm_mode")
                     or ("live" if args.live else "mock")),
        "brief_id": data.get("brief_id"),
        "topic": data.get("topic", ""),
        "schema_version": data.get("schema_version"),
        "mode_label": (metadata.get("normalizer") or {}).get("mode_label", ""),
        "pain_points": len(data.get("pain_points") or []),
        "desires": len(((data.get("audience_insights") or {}).get("desires")) or []),
        "objections": len(((data.get("audience_insights") or {}).get("objections")) or []),
        "products": len(data.get("products") or []),
        "products_with_price": sum(
            1 for p in (data.get("products") or []) if (p.get("facts") or {}).get("price")
        ),
        "outline_sections": len(data.get("outline") or []),
        "gaps": len(data.get("gaps") or []),
        "evidence": metadata.get("evidence_count", 0),
        "g2_before": validation.get("coverage_before_pct"),
        "g2_after": validation.get("coverage_after_pct"),
        "validation_passed": validation.get("passed"),
        "cost_usd": round(float(usage.get("cost_usd") or 0.0), 6),
        "llm_calls": usage.get("llm_calls", 0),
        "orchestrator": metadata.get("orchestrator"),
        "nodes_visited": (metadata.get("graph") or {}).get("visited", []),
        "elapsed_s": round(time.perf_counter() - started, 1),
        "brief": data,
    })
    return record


def _normalizer_llm(args: argparse.Namespace):
    """Provider cho chế độ B. Lỗi khởi tạo không được làm hỏng cả bộ."""
    try:
        from module_1.llm import LLMProvider

        return LLMProvider()
    except Exception:                            # noqa: BLE001
        return None


# ============================================================
# Xuất file
# ============================================================

def _insights(record: Dict[str, Any]) -> int:
    """
    Tổng insight của một brief: vấn đề + mong muốn + phản đối.

    Báo cáo riêng số pain point là báo cáo sai lệch — đo được ngày 23/11/2026:
    một brief có 0 pain point nhưng 4 mong muốn và 1 phản đối, tất cả đều có
    nguồn tra được, mà bảng tra lại ghi "0".
    """
    return (record.get("pain_points", 0) + record.get("desires", 0)
            + record.get("objections", 0))


def brief_path(out_dir: pathlib.Path, topic: Dict[str, Any]) -> pathlib.Path:
    return out_dir / f"br_{topic['id']:02d}_{topic['slug']}.json"


def write_brief(out_dir: pathlib.Path, record: Dict[str, Any]) -> None:
    path = out_dir / f"br_{record['id']:02d}_{record['slug']}.json"
    path.write_text(
        json.dumps(record["brief"], ensure_ascii=False, indent=2), encoding="utf-8"
    )


def write_index(out_dir: pathlib.Path, records: List[Dict[str, Any]],
                args: argparse.Namespace) -> None:
    """Bảng tra cho người đọc — nhóm Module 2 mở file này trước."""
    ok = [r for r in records if r["status"] == "ok"]
    failed = [r for r in records if r["status"] != "ok"]
    total_cost = sum(r.get("cost_usd", 0) or 0 for r in ok)
    total_time = sum(r.get("elapsed_s", 0) or 0 for r in records)
    live_count = sum(1 for r in ok if r.get("llm_mode") == "live")
    mock_count = len(ok) - live_count

    lines = [
        "# Bộ brief mẫu Module 1 giao cho Module 2",
        "",
        f"Cập nhật {time.strftime('%d/%m/%Y %H:%M')} · schema **brief.v2**",
        "",
        f"- Tổng: **{len(records)}** chủ đề, {len(ok)} thành công, {len(failed)} thất bại",
        f"- Chế độ LLM: **{live_count} brief live** (dữ liệu thật), "
        f"**{mock_count} brief mock** (giả lập)",
        f"- Chi phí: **${total_cost:.6f}** · thời gian {total_time/60:.1f} phút",
        f"- Phủ chế độ đầu vào: {topics_by_mode()}",
        f"- Phủ nhóm sản phẩm: {len(topics_by_category())} nhóm",
        "",
    ]

    if mock_count:
        lines += [
            f"> **CẢNH BÁO: {mock_count} brief trong bộ này sinh ở chế độ `mock`** "
            f"(cột `LLM` ghi `mock`).",
            "> Nội dung văn bản của chúng là dữ liệu giả lập có gắn nhãn `[MOCK]`. Dùng",
            "> được để **tích hợp** — đúng schema, đúng kiểu dữ liệu, phủ đủ 5 chế độ đầu",
            "> vào — nhưng KHÔNG dùng được để **đánh giá chất lượng insight**.",
            ">",
            "> Sinh bộ thật: `python module_1\\scripts\\generate_sample_briefs.py --live`",
            "",
        ]

    lines += [
        "## Cách Module 2 dùng bộ này",
        "",
        "1. Mỗi file `br_NN_slug.json` là một `ContentBrief` đúng schema `brief.v2`,",
        "   đọc được bằng `shared/schemas/brief.py`.",
        "2. **Phải xử lý được brief không có `products`.** Brief sinh từ chế độ C (chỉ",
        "   từ khoá) thường không có sản phẩm nào có giá, vì không có URL để cào. Writer",
        "   Agent vỡ ở đây là lỗi hay gặp nhất.",
        "3. `gaps[]` là những gì Module 1 **không xác minh được** — đừng viết như thể đã",
        "   xác minh. Mục có tiền tố \"Câu hỏi bài viết cần trả lời\" là việc bài viết",
        "   phải làm.",
        "4. Mọi `pain_points[].evidence` và `products[].fact_sources` đều là id tra được",
        "   trong `metadata.evidence_by_kind`; `metadata.validation` nói tỉ lệ G2 đo được.",
        "",
        "## Bảng tra",
        "",
        "Cột **Insight** là `vấn đề / mong muốn / phản đối`. Đọc cả ba, đừng chỉ đọc",
        "số pain point: bài hướng dẫn mua hàng tiếng Việt viết theo giọng tích cực nên",
        "insight rút ra thường là *mong muốn* chứ không phải *vấn đề*, và cả hai đều",
        "dùng được để viết bài.",
        "",
        "| # | File | Chủ đề | Chế độ | LLM | Nhóm | Insight (v/m/p) | SP (có giá) | "
        "Outline | Gaps | G2 sau | Chi phí | Giây |",
        "|---|------|--------|--------|-----|------|-----------------|-------------|"
        "---------|------|--------|---------|------|",
    ]

    for r in sorted(records, key=lambda x: x["id"]):
        file_name = f"br_{r['id']:02d}_{r['slug']}.json"
        if r["status"] != "ok":
            lines.append(
                f"| {r['id']} | — | {r['slug']} | {r['mode']} | | {r['category']} | "
                f"THẤT BẠI: {str(r.get('error'))[:60]} | | | | | | "
                f"{r.get('elapsed_s')} |"
            )
            continue
        insight = (f"**{r['pain_points'] + r.get('desires', 0) + r.get('objections', 0)}** "
                   f"({r['pain_points']}/{r.get('desires', 0)}/{r.get('objections', 0)})")
        lines.append(
            f"| {r['id']} | [`{file_name}`]({file_name}) | "
            f"{str(r.get('topic') or r['slug'])[:44]} | {r['mode']} | "
            f"{r.get('llm_mode', '?')} | {r['category']} | {insight} | "
            f"{r['products']} ({r['products_with_price']}) | {r['outline_sections']} | "
            f"{r['gaps']} | {r.get('g2_after')}% | ${r.get('cost_usd') or 0:.6f} | "
            f"{r.get('elapsed_s')} |"
        )

    lines += ["", "## Phủ theo chế độ đầu vào", ""]
    for mode in ("A", "B", "C", "D", "E"):
        in_mode = [r for r in ok if r["mode"] == mode]
        if not in_mode:
            lines.append(f"- **{mode}**: (không có brief nào thành công)")
            continue
        avg_insight = sum(_insights(r) for r in in_mode) / len(in_mode)
        avg_pain = sum(r["pain_points"] for r in in_mode) / len(in_mode)
        avg_price = sum(r["products_with_price"] for r in in_mode) / len(in_mode)
        avg_cost = sum(r["cost_usd"] for r in in_mode) / len(in_mode)
        lines.append(
            f"- **{mode}**: {len(in_mode)} brief · trung bình {avg_insight:.1f} insight "
            f"(trong đó {avg_pain:.1f} là vấn đề), {avg_price:.1f} sản phẩm có giá, "
            f"${avg_cost:.6f} mỗi brief"
        )

    if failed:
        lines += ["", "## Chủ đề thất bại", ""]
        for r in failed:
            lines.append(f"- `{r['slug']}` ({r['mode']}): {r.get('error')}")

    lines += [
        "",
        "## Sinh lại bộ này",
        "",
        "```",
        "python module_1\\scripts\\generate_sample_briefs.py --live --max-total-cost 0.8",
        "```",
        "",
        "Chạy lại chỉ những chủ đề còn thiếu hoặc thất bại: thêm `--only-missing`.",
        "",
    ]

    (out_dir / "INDEX.md").write_text("\n".join(lines), encoding="utf-8")


def write_summary(out_dir: pathlib.Path, records: List[Dict[str, Any]],
                  args: argparse.Namespace) -> Dict[str, Any]:
    """Số liệu tổng hợp ở dạng máy đọc được — B4.2 dùng file này."""
    ok = [r for r in records if r["status"] == "ok"]

    by_mode: Dict[str, Any] = {}
    for mode in ("A", "B", "C", "D", "E"):
        in_mode = [r for r in ok if r["mode"] == mode]
        if not in_mode:
            by_mode[mode] = {"briefs": 0}
            continue
        by_mode[mode] = {
            "briefs": len(in_mode),
            "avg_insights": round(sum(_insights(r) for r in in_mode) / len(in_mode), 2),
            "avg_pain_points": round(
                sum(r["pain_points"] for r in in_mode) / len(in_mode), 2),
            "avg_desires": round(
                sum(r.get("desires", 0) for r in in_mode) / len(in_mode), 2),
            "avg_objections": round(
                sum(r.get("objections", 0) for r in in_mode) / len(in_mode), 2),
            "avg_products_with_price": round(
                sum(r["products_with_price"] for r in in_mode) / len(in_mode), 2),
            "avg_outline_sections": round(
                sum(r["outline_sections"] for r in in_mode) / len(in_mode), 2),
            "avg_gaps": round(sum(r["gaps"] for r in in_mode) / len(in_mode), 2),
            "avg_cost_usd": round(sum(r["cost_usd"] for r in in_mode) / len(in_mode), 6),
            "avg_elapsed_s": round(
                sum(r["elapsed_s"] for r in in_mode) / len(in_mode), 1),
        }

    summary = {
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "llm_mode": "live" if args.live else "mock",
        "schema_version": "brief.v2",
        "topics_total": len(records),
        "ok": len(ok),
        "failed": len(records) - len(ok),
        "total_cost_usd": round(sum(r["cost_usd"] for r in ok), 6),
        "total_elapsed_s": round(sum(r.get("elapsed_s", 0) or 0 for r in records), 1),
        "live_briefs": sum(1 for r in ok if r.get("llm_mode") == "live"),
        "mock_briefs": sum(1 for r in ok if r.get("llm_mode") != "live"),
        "g2_after_all_100": all(r.get("g2_after") == 100.0 for r in ok) if ok else None,
        "validation_passed_all": all(r.get("validation_passed") for r in ok) if ok else None,
        "by_mode": by_mode,
        "by_category": topics_by_category(),
        "briefs": [
            {k: v for k, v in r.items() if k != "brief"} for r in sorted(
                records, key=lambda x: x["id"])
        ],
    }
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return summary


# ============================================================
# Chạy cả bộ
# ============================================================

def run_batch(args: argparse.Namespace) -> int:
    out_dir = pathlib.Path(_ROOT) / args.out
    out_dir.mkdir(parents=True, exist_ok=True)

    topics = SAMPLE_TOPICS
    if args.ids:
        wanted_ids = set(args.ids)
        topics = [t for t in topics if t["id"] in wanted_ids]
        missing_ids = wanted_ids - {t["id"] for t in topics}
        if missing_ids:
            safe_print(f"Không có chủ đề với id: {sorted(missing_ids)}")
    if args.modes:
        wanted = {m.upper() for m in args.modes}
        topics = [t for t in topics if t["mode"] in wanted]
    if args.only_missing:
        topics = [t for t in topics if not brief_path(out_dir, t).exists()]
    if args.limit:
        topics = topics[: args.limit]

    _banner(args, topics, out_dir)
    if args.dry_run:
        return 0

    if not topics:
        # Không còn gì để sinh thì VẪN ghi lại INDEX và summary từ những brief
        # đã có trên đĩa. Bản đầu trả về luôn ở đây, nên sau một lần chạy lẻ
        # bằng --ids thì INDEX.md đứng mãi ở trạng thái của lần chạy lẻ đó.
        safe_print("Không còn chủ đề nào cần sinh — dựng lại INDEX từ brief đã có.")
        records = _merge_existing(out_dir, [])
        if not records:
            safe_print("Thư mục chưa có brief nào.")
            return 0
        write_index(out_dir, records, args)
        summary = write_summary(out_dir, records, args)
        _report(summary, out_dir, "")
        return 0

    records: List[Dict[str, Any]] = []
    spent = 0.0
    stopped = ""

    for index, topic in enumerate(topics, start=1):
        safe_print(f"\n[{index}/{len(topics)}] #{topic['id']:02d} {topic['slug']} "
                   f"(chế độ {topic['mode']}, {topic['category']})")

        record = generate_one(topic, args)
        records.append(record)

        if record["status"] == "ok":
            spent += record["cost_usd"]
            safe_print(
                f"    OK   {record['pain_points']} pain · "
                f"{record['products']} sản phẩm ({record['products_with_price']} có giá) · "
                f"{record['outline_sections']} mục outline · G2 {record['g2_after']}% · "
                f"${record['cost_usd']:.6f} · {record['elapsed_s']}s"
            )
            write_brief(out_dir, record)
        else:
            safe_print(f"    THẤT BẠI: {record.get('error')}")

        if args.max_total_cost and spent >= args.max_total_cost:
            stopped = (f"đã tiêu ${spent:.6f}, đạt trần --max-total-cost "
                       f"${args.max_total_cost}")
            safe_print(f"\nDỪNG: {stopped}")
            break

    # LUÔN gộp với lần chạy trước. Bản đầu chỉ gộp khi có --only-missing, nên
    # một lần chạy 3 chủ đề (--ids 1 9 17) ghi đè INDEX.md của 22 brief đã sinh
    # — file brief vẫn còn trên đĩa nhưng bảng tra chỉ còn 3 dòng, và nhóm
    # Module 2 mở INDEX.md ra sẽ tưởng chỉ có 3 brief.
    records = _merge_existing(out_dir, records)

    write_index(out_dir, records, args)
    summary = write_summary(out_dir, records, args)

    _report(summary, out_dir, stopped)
    return 0 if summary["failed"] == 0 else 1


def _merge_existing(out_dir: pathlib.Path,
                    records: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """
    Gộp những brief đã có trên đĩa vào danh sách của lần chạy này.

    **Quét thẳng thư mục**, không đọc `summary.json`. Bản đầu đọc summary cũ và
    hậu quả là: chạy mock cả 22 chủ đề, rồi chạy lại 3 chủ đề bằng `--ids`, thì
    summary bị ghi đè còn 3 mục — và lần chạy sau nữa chỉ gộp được 3 mục đó, 19
    brief kia biến mất khỏi INDEX dù file vẫn nằm trên đĩa. File brief là nguồn
    đáng tin, summary chỉ là bản dẫn xuất.
    """
    by_id = {t["id"]: t for t in SAMPLE_TOPICS}
    new_ids = {r["id"] for r in records}
    merged = list(records)

    for path in sorted(out_dir.glob("br_*.json")):
        try:
            topic_id = int(path.name.split("_", 2)[1])
        except (IndexError, ValueError):
            continue
        if topic_id in new_ids:
            continue

        topic = by_id.get(topic_id)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            continue

        metadata = data.get("metadata") or {}
        validation = metadata.get("validation") or {}
        usage = metadata.get("usage") or {}
        products = data.get("products") or []

        merged.append({
            "id": topic_id,
            "slug": path.stem.split("_", 2)[2] if "_" in path.stem else path.stem,
            "mode": (topic or {}).get("mode", "?"),
            "category": (topic or {}).get("category", "?"),
            "request_id": data.get("research_id"),
            "status": "ok",
            "llm_mode": (metadata.get("llm") or {}).get("llm_mode", "mock"),
            "brief_id": data.get("brief_id"),
            "topic": data.get("topic", ""),
            "schema_version": data.get("schema_version"),
            "mode_label": (metadata.get("normalizer") or {}).get("mode_label", ""),
            "pain_points": len(data.get("pain_points") or []),
            "desires": len(((data.get("audience_insights") or {}).get("desires")) or []),
            "objections": len(
                ((data.get("audience_insights") or {}).get("objections")) or []),
            "products": len(products),
            "products_with_price": sum(
                1 for p in products if (p.get("facts") or {}).get("price")),
            "outline_sections": len(data.get("outline") or []),
            "gaps": len(data.get("gaps") or []),
            "evidence": metadata.get("evidence_count", 0),
            "g2_before": validation.get("coverage_before_pct"),
            "g2_after": validation.get("coverage_after_pct"),
            "validation_passed": validation.get("passed"),
            "cost_usd": round(float(usage.get("cost_usd") or 0.0), 6),
            "llm_calls": usage.get("llm_calls", 0),
            "orchestrator": metadata.get("orchestrator"),
            "elapsed_s": metadata.get("elapsed_s", 0),
            "brief": None,
        })

    return merged


def _banner(args: argparse.Namespace, topics: List[Dict[str, Any]],
            out_dir: pathlib.Path) -> None:
    mode = "LIVE — GỌI API THẬT, TỐN TIỀN" if args.live else "mock — không tốn tiền"
    est_cost = len(topics) * COST_PER_BRIEF_ESTIMATE
    est_time = len(topics) * SECONDS_PER_BRIEF_ESTIMATE / 60

    safe_print("=" * 72)
    safe_print("B4.1 — Sinh bộ brief mẫu cho Module 2")
    safe_print("=" * 72)
    safe_print(f"  Chế độ        : {mode}")
    safe_print(f"  Số chủ đề     : {len(topics)}/{len(SAMPLE_TOPICS)}")
    safe_print(f"  Phủ chế độ    : {topics_by_mode()}")
    safe_print(f"  Thư mục ra    : {out_dir}")
    safe_print(f"  Ngân sách     : {args.max_sources} nguồn, "
               f"${args.max_cost_per_brief} mỗi brief"
               + (f", trần tổng ${args.max_total_cost}" if args.max_total_cost else ""))
    if args.live:
        safe_print(f"  Ước tính      : ~${est_cost:.2f} và ~{est_time:.0f} phút "
                   f"(theo số đo thật ${COST_PER_BRIEF_ESTIMATE}/brief ngày 22/11/2026)")
    else:
        safe_print("  LƯU Ý         : brief mock dùng để TÍCH HỢP, không dùng để đánh "
                   "giá chất lượng. Thêm --live để sinh bộ thật.")


def _report(summary: Dict[str, Any], out_dir: pathlib.Path, stopped: str) -> None:
    safe_print("\n" + "=" * 72)
    safe_print(f"  {summary['ok']}/{summary['topics_total']} brief sinh thành công")
    safe_print(f"  Chi phí  : ${summary['total_cost_usd']:.6f}")
    safe_print(f"  Thời gian: {summary['total_elapsed_s']/60:.1f} phút")
    safe_print(f"  G2 = 100% ở mọi brief: {summary['g2_after_all_100']}")
    safe_print("  Theo chế độ đầu vào:")
    for mode, stats in summary["by_mode"].items():
        if not stats.get("briefs"):
            continue
        safe_print(f"    {mode}: {stats['briefs']} brief · "
                   f"{stats['avg_pain_points']} pain · "
                   f"{stats['avg_products_with_price']} SP có giá · "
                   f"${stats['avg_cost_usd']:.6f}")
    if stopped:
        safe_print(f"  DỪNG SỚM : {stopped}")
    safe_print(f"\n  Đã ghi: {out_dir}/INDEX.md, summary.json và "
               f"{summary['ok']} file br_*.json")
    safe_print("=" * 72)


# ============================================================
# Tự kiểm tra
# ============================================================

def _self_test() -> int:
    import shutil
    import tempfile

    # Tự ép chế độ mock thay vì tin vào biến môi trường của shell. Lần đầu chạy
    # phép thử này mà quên đặt LLM_MODE=mock thì nó gọi API thật và thử kết nối
    # OpenClaw — vừa tốn tiền vừa cho kết quả khác hẳn ý định của phép thử.
    os.environ["LLM_MODE"] = "mock"
    os.environ["SEARCH_PROVIDER"] = "mock"
    os.environ["OPENCLAW_MODE"] = "mock"
    os.environ["RESPECT_ROBOTS"] = "false"
    os.environ["FETCH_DELAY_S"] = "0"
    os.environ["URL_CACHE"] = "memory"

    enable_utf8_console()
    print("=" * 70)
    print("B4.1 — Kiểm tra generate_sample_briefs")
    print("=" * 70)

    # ---------- 1. Bộ chủ đề phủ đủ 5 chế độ và nhiều nhóm ----------
    print("\n[1] bộ chủ đề phủ đủ 5 chế độ đầu vào và ≥ 20 chủ đề")
    modes = topics_by_mode()
    cats = topics_by_category()
    print(f"    {len(SAMPLE_TOPICS)} chủ đề | chế độ: {modes}")
    print(f"    {len(cats)} nhóm sản phẩm: {', '.join(sorted(cats))}")
    assert len(SAMPLE_TOPICS) >= 20, "README mục 4.7 đòi ≥ 20 brief mẫu"
    assert set(modes) == {"A", "B", "C", "D", "E"}, f"thiếu chế độ: {set(modes)}"
    assert all(n >= 2 for n in modes.values()), "mỗi chế độ cần ≥ 2 chủ đề để so sánh"
    assert len(cats) >= 8, "phải đa dạng nhóm sản phẩm"
    ids = [t["id"] for t in SAMPLE_TOPICS]
    slugs = [t["slug"] for t in SAMPLE_TOPICS]
    assert len(set(ids)) == len(ids) and len(set(slugs)) == len(slugs), "id/slug trùng"
    print("    -> OK")

    # ---------- 2. File mẫu chế độ D có thật ----------
    print("\n[2] file mẫu của chế độ D phải tồn tại")
    from module_1.scripts.sample_topics import CSV_SAMPLE, JSON_SAMPLE

    for rel in (CSV_SAMPLE, JSON_SAMPLE):
        path = pathlib.Path(_ROOT) / rel
        print(f"    {rel}: {path.exists()}")
        assert path.exists(), f"thiếu file mẫu {rel}"
    print("    -> OK")

    # ---------- 3. Chạy batch nhỏ ở chế độ mock ----------
    print("\n[3] chạy 4 chủ đề (mỗi chế độ khác nhau) ở chế độ mock")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_b41_"))
    args = argparse.Namespace(
        live=False, dry_run=False, limit=None, only_missing=False,
        modes=["A", "B", "C", "D"], out=str(tmp.relative_to(tmp.anchor)),
        max_sources=4, max_cost_per_brief=0.05, max_total_cost=None, verbose=False,
    )
    # Ghi thẳng vào thư mục tạm
    args.out = str(tmp)
    # Lấy ĐÚNG một chủ đề cho mỗi chế độ. Bản đầu lấy 4 chủ đề đầu danh sách và
    # cả 4 đều là chế độ C, nên phép thử tưởng là phủ 4 chế độ mà thật ra chỉ
    # kiểm một chế độ.
    one_per_mode = []
    for mode in ("A", "B", "C", "D"):
        picked = next((t for t in SAMPLE_TOPICS if t["mode"] == mode), None)
        if picked:
            one_per_mode.append(picked)
    assert len(one_per_mode) == 4

    records = []
    for topic in one_per_mode:
        record = generate_one(topic, args)
        records.append(record)
        status = record["status"]
        print(f"    #{record['id']:02d} {record['slug'][:30]:<30} {record['mode']} "
              f"-> {status}"
              + (f" | {record['pain_points']} pain, {record['products']} SP, "
                 f"G2 {record['g2_after']}%" if status == "ok" else
                 f" | {record.get('error', '')[:50]}"))
        if status == "ok":
            write_brief(tmp, record)

    ok = [r for r in records if r["status"] == "ok"]
    assert len(ok) == len(records), [r.get("error") for r in records if r["status"] != "ok"]
    assert all(r["schema_version"] == "brief.v2" for r in ok)
    assert all(r["validation_passed"] for r in ok), "mọi brief phải đạt kiểm chứng"
    assert all(r["g2_after"] == 100.0 for r in ok)
    assert {r["mode"] for r in ok} == {"A", "B", "C", "D"}, "phải phủ đúng 4 chế độ"
    # Chế độ A có URL nên phải ra sản phẩm; chế độ C chỉ có từ khoá nên thường không
    mode_a = next(r for r in ok if r["mode"] == "A")
    assert mode_a["products"] >= 1, "chế độ A có URL thì phải cào ra sản phẩm"
    print("    -> OK")

    # ---------- 4. File xuất ra đọc lại được bằng schema ----------
    print("\n[4] file xuất ra parse lại được bằng shared/schemas/brief.py")
    from shared.schemas.brief import ContentBrief

    files = sorted(tmp.glob("br_*.json"))
    print(f"    {len(files)} file: {[f.name for f in files]}")
    for path in files:
        brief = ContentBrief.model_validate(json.loads(path.read_text(encoding="utf-8")))
        assert brief.schema_version == "brief.v2"
        assert brief.brief_id and brief.topic
    assert len(files) == len(ok)
    print("    -> OK (Module 2 đọc được ngay, không phải tự suy ra cấu trúc)")

    # ---------- 5. INDEX.md và summary.json ----------
    print("\n[5] INDEX.md và summary.json")
    write_index(tmp, records, args)
    summary = write_summary(tmp, records, args)
    index_text = (tmp / "INDEX.md").read_text(encoding="utf-8")
    print(f"    INDEX.md: {len(index_text.splitlines())} dòng")
    print(f"    summary : ok={summary['ok']} chi phí=${summary['total_cost_usd']}")
    print(f"    by_mode : { {k: v.get('briefs') for k, v in summary['by_mode'].items()} }")
    assert "Bảng tra" in index_text and "brief.v2" in index_text
    assert "CẢNH BÁO" in index_text.upper(), "bộ mock phải có cảnh báo rõ ràng"
    assert summary["llm_mode"] == "mock" and summary["ok"] == len(ok)
    assert summary["mock_briefs"] == len(ok) and summary["live_briefs"] == 0
    assert all(r.get("llm_mode") == "mock" for r in ok), \
        "phép thử phải chạy ở chế độ mock, không được gọi API thật"
    assert set(summary["by_mode"]) == {"A", "B", "C", "D", "E"}
    assert summary["briefs"] and "brief" not in summary["briefs"][0], \
        "summary không được nhúng cả nội dung brief, sẽ phình ra vô ích"
    print("    -> OK")

    # ---------- 6. --only-missing bỏ qua brief đã có ----------
    print("\n[6] --only-missing bỏ qua chủ đề đã sinh")
    existing = [t for t in SAMPLE_TOPICS if brief_path(tmp, t).exists()]
    missing = [t for t in SAMPLE_TOPICS if not brief_path(tmp, t).exists()]
    print(f"    đã có {len(existing)} | còn thiếu {len(missing)}")
    assert len(existing) == len(ok) and len(missing) == len(SAMPLE_TOPICS) - len(ok)
    print("    -> OK (mạng đứt giữa bộ thì không phải trả tiền lại từ đầu)")

    # ---------- 7. Chủ đề lỗi không làm sập cả bộ ----------
    print("\n[7a] chuẩn hoá ra 0 đầu vào -> 'failed', KHÔNG xuất brief rỗng")
    empty_topic = {"id": 98, "slug": "dau-vao-rac", "mode": "C", "category": "test",
                   "inputs": [{"type": "khong_ton_tai", "value": "x"},
                              {"type": "url", "url": "ftp://sai-giao-thuc"}]}
    empty_record = generate_one(empty_topic, args)
    print(f"    status={empty_record['status']}")
    print(f"    error ={empty_record.get('error', '')[:96]}")
    assert empty_record["status"] == "failed", \
        "brief sinh từ 0 nguồn là vô dụng, không được vào bộ bàn giao"
    assert "0 đầu vào" in empty_record["error"]
    print("    -> OK")

    print("\n[7b] engine ném lỗi -> 'failed', cả bộ vẫn chạy tiếp")
    import module_1.agents.research_agent as agent_mod

    class _BoomEngine:
        def __init__(self, request, **kwargs):
            pass

        def run(self):
            raise RuntimeError("lỗi giả lập trong engine")

    original_engine = agent_mod.ResearchAgentEngine
    try:
        agent_mod.ResearchAgentEngine = _BoomEngine
        bad_record = generate_one(SAMPLE_TOPICS[0], args)
    finally:
        agent_mod.ResearchAgentEngine = original_engine
    print(f"    status={bad_record['status']} | error={bad_record.get('error', '')[:60]}")
    assert bad_record["status"] == "failed" and "RuntimeError" in bad_record["error"]
    assert "brief" not in bad_record, "chủ đề lỗi không được có brief"
    print("    -> OK")

    # ---------- 8. Mặc định KHÔNG phải live ----------
    print("\n[8] mặc định là mock, phải tự tay thêm --live mới tốn tiền")
    parser = _build_parser()
    default_args = parser.parse_args([])
    live_args = parser.parse_args(["--live"])
    print(f"    không tham số: live={default_args.live} | "
          f"với --live: live={live_args.live}")
    assert default_args.live is False and live_args.live is True
    assert default_args.max_total_cost is None
    print("    -> OK (chạy nhầm một lệnh không được phép tốn $0,6)")

    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ B4.1 ĐẠT")
    print("=" * 70)
    return 0


# ============================================================

def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Sinh bộ brief mẫu bàn giao cho Module 2 (B4.1)."
    )
    parser.add_argument("--live", action="store_true",
                        help="GỌI API THẬT (tốn tiền). Không có cờ này là chạy mock.")
    parser.add_argument("--dry-run", action="store_true",
                        help="Chỉ in kế hoạch và chi phí ước tính, không chạy")
    parser.add_argument("--only-missing", action="store_true",
                        help="Bỏ qua chủ đề đã có file brief")
    parser.add_argument("--limit", type=int, default=None,
                        help="Chỉ sinh N chủ đề đầu")
    parser.add_argument("--modes", nargs="+", default=None,
                        help="Chỉ sinh các chế độ này, ví dụ: --modes A E")
    parser.add_argument("--ids", nargs="+", type=int, default=None,
                        help="Chỉ sinh các chủ đề có id này, ví dụ: --ids 1 9 17. "
                             "Dùng để chạy thử vài chủ đề đại diện trước khi chạy "
                             "cả bộ, hoặc để sinh lại đúng chủ đề đã thất bại.")
    parser.add_argument("--out", default=OUT_DIR, help="Thư mục xuất brief")
    parser.add_argument("--max-sources", type=int, default=DEFAULT_MAX_SOURCES,
                        help="Ngân sách nguồn mỗi brief")
    parser.add_argument("--max-cost-per-brief", type=float,
                        default=DEFAULT_MAX_COST_PER_BRIEF,
                        help="Trần chi phí LLM mỗi brief")
    parser.add_argument("--max-total-cost", type=float, default=None,
                        help="Trần chi phí cả bộ; vượt là dừng, brief đã sinh vẫn giữ")
    parser.add_argument("--verbose", action="store_true",
                        help="In log chi tiết của từng sub-agent")
    parser.add_argument("--self-test", action="store_true", help="Chạy bộ tự kiểm tra")
    return parser


def main() -> int:
    enable_utf8_console()
    args = _build_parser().parse_args()

    if args.self_test:
        return _self_test()

    # Chế độ mock phải được đặt TRƯỚC khi import engine, vì LLMConfig đọc biến
    # môi trường lúc khởi tạo. Biến môi trường của shell ghi đè .env (đúng thiết
    # kế), nên đặt ở đây là chắc chắn.
    if not args.live:
        os.environ["LLM_MODE"] = "mock"
        os.environ.setdefault("SEARCH_PROVIDER", "mock")
        os.environ.setdefault("OPENCLAW_MODE", "mock")
        os.environ.setdefault("RESPECT_ROBOTS", "false")
        os.environ.setdefault("FETCH_DELAY_S", "0")
    else:
        from dotenv import load_dotenv

        load_dotenv(pathlib.Path(_ROOT) / "module_1" / ".env", override=False)
        if (os.getenv("LLM_MODE") or "").lower() == "mock":
            safe_print("LLM_MODE=mock đang được đặt ở shell nên --live không có tác "
                       "dụng. Chạy: Remove-Item Env:LLM_MODE")
            return 2

    return run_batch(args)


if __name__ == "__main__":
    sys.exit(main())
