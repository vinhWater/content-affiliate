# -*- coding: utf-8 -*-
"""
Xuất đặc tả OpenAPI để giao cho nhóm Module 2
==============================================
Bước B3.3 · mục tiêu G3 "API ổn định, có version, có OpenAPI spec".

    python module_1\\scripts\\export_openapi.py            # ghi module_1/docs/openapi.json
    python module_1\\scripts\\export_openapi.py --check     # KHÔNG ghi, chỉ báo lệch
    python module_1\\scripts\\export_openapi.py --self-test

Vì sao cần file tĩnh khi đã có `/openapi.json`
-----------------------------------------------
Endpoint `/openapi.json` chỉ trả lời khi server đang chạy. Nhóm Module 2 cần spec
để sinh client TRƯỚC khi dựng được Module 1 trên máy họ, và cần nó nằm trong Git
để thấy rõ hợp đồng đã đổi gì ở commit nào. Một file JSON trong repo giải quyết
cả hai, và `--check` cho phép bắt lỗi "đổi API mà quên xuất lại spec".

Đọc spec KHÔNG chạy server và KHÔNG mở cơ sở dữ liệu thật: `app.openapi()` chỉ
đọc khai báo kiểu. Biến môi trường được ép sang chế độ mock ngay trong file này
để lệnh này không bao giờ tốn tiền.
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Ép mock TRƯỚC khi import app. Sinh tài liệu không được gọi API thật, không
# được mở cơ sở dữ liệu thật, và không được tốn một xu nào.
os.environ.setdefault("LLM_MODE", "mock")
os.environ.setdefault("SEARCH_PROVIDER", "mock")
os.environ.setdefault("OPENCLAW_MODE", "mock")
os.environ.setdefault("URL_CACHE", "memory")

from module_1.llm import enable_utf8_console, safe_print   # noqa: E402

DEFAULT_OUT = ROOT / "module_1" / "docs" / "openapi.json"

#  Những thứ spec BẮT BUỘC phải có. Danh sách này là hợp đồng với Module 2:
#  thiếu một dòng ở đây nghĩa là nhóm Module 2 không sinh được client mà phải
#  đọc code của mình.
REQUIRED_SCHEMAS = (
    "ContentBrief",          # kết quả chính
    "AudienceInsights",      # desires[] + objections[] của brief.v2
    "PainPoint",
    "ProductItem",
    "OutlineSection",
    "ResearchRequest",       # đầu vào
    "InputItem",
    "BudgetConfig",
    "ReviewAction",          # B3.2
    "ReviewState",
    "BriefSummary",
    "ReviewHistoryEntry",
)

REQUIRED_PATHS = (
    "/v1/research",                  # POST gửi yêu cầu + GET danh sách (B3.4)
    "/v1/research/{research_id}",
    "/v1/research/{research_id}/brief",
    "/v1/research/{research_id}/brief/approve",
    "/v1/research/{research_id}/brief/reject",
    "/v1/briefs",
    "/v1/webhooks/deliveries",
    "/health",
)


def build_spec() -> dict:
    """Lấy spec từ app, cộng thêm phần webhook mà FastAPI không tự biết."""
    from module_1.main import app

    spec = app.openapi()
    spec["info"]["x-module"] = "module_1_research_insight"
    _add_webhook_docs(spec)
    return spec


def _add_webhook_docs(spec: dict) -> None:
    """
    Mô tả webhook trong spec.

    FastAPI sinh được mọi endpoint mà NÓ phục vụ, nhưng webhook đi chiều ngược
    lại: Module 1 gọi sang Module 2. Không mô tả ở đây thì thông tin đó chỉ nằm
    trong docstring của `services/webhook.py`, và nhóm Module 2 không có cách
    nào biết phải chờ gì, trên header nào, ký bằng thuật toán gì.

    Dùng khoá `webhooks` của OpenAPI 3.1 (FastAPI sinh 3.1), và cũng đặt bản mô
    tả gọn ở `x-webhooks` cho công cụ nào chỉ đọc 3.0.
    """
    from module_1.services.webhook import (
        ALL_EVENTS,
        HEADER_ATTEMPT,
        HEADER_EVENT,
        HEADER_EVENT_ID,
        HEADER_SIGNATURE,
        HEADER_TIMESTAMP,
        PAYLOAD_VERSION,
    )

    event_payload = {
        "type": "object",
        "required": ["payload_version", "event", "event_id", "request_id"],
        "properties": {
            "payload_version": {"type": "string", "example": PAYLOAD_VERSION},
            "event": {"type": "string", "enum": list(ALL_EVENTS)},
            "event_id": {
                "type": "string",
                "description": "Giữ NGUYÊN qua mọi lần gửi lại — dùng để khử "
                               "trùng lặp phía nhận.",
                "example": "evt_48d5e376ac7d40da",
            },
            "occurred_at": {"type": "string", "format": "date-time"},
            "request_id": {"type": "string"},
            "status": {"type": "string", "nullable": True,
                       "enum": ["PROCESSING", "COMPLETED", "FAILED", None]},
            "error": {"type": "string",
                      "description": "Chỉ có ở sự kiện research.failed"},
            "brief": {
                "type": "object",
                "description": "Bản TÓM TẮT. Lấy brief đầy đủ ở links.brief, "
                               "hoặc đặt WEBHOOK_INCLUDE_BRIEF=true để nhận "
                               "thêm trường brief_full.",
                "properties": {
                    "brief_id": {"type": "string"},
                    "schema_version": {"type": "string", "example": "brief.v2"},
                    "topic": {"type": "string"},
                    "pain_point_count": {"type": "integer"},
                    "product_count": {"type": "integer"},
                    "g2_coverage_pct": {"type": "number", "nullable": True},
                    "validation_passed": {"type": "boolean", "nullable": True},
                    "cost_usd": {"type": "number", "nullable": True},
                },
            },
            "review": {"type": "object", "description": "Chỉ có ở sự kiện brief.*"},
            "links": {
                "type": "object",
                "properties": {
                    "status": {"type": "string"},
                    "brief": {"type": "string"},
                    "review": {"type": "string"},
                },
            },
        },
    }

    headers = {
        HEADER_EVENT: {"schema": {"type": "string", "enum": list(ALL_EVENTS)},
                       "required": True},
        HEADER_EVENT_ID: {"schema": {"type": "string"}, "required": True,
                          "description": "Khử trùng lặp theo khoá này."},
        HEADER_TIMESTAMP: {"schema": {"type": "string"}, "required": True,
                           "description": "Epoch giây. Từ chối gói tin quá cũ "
                                          "để chống phát lại."},
        HEADER_SIGNATURE: {
            "schema": {"type": "string"}, "required": False,
            "description": "sha256=<hex> của HMAC-SHA256 trên "
                           "`<timestamp>.<raw_body>` với WEBHOOK_SECRET. "
                           "Chỉ có khi server đã đặt secret. So sánh bằng "
                           "hàm chống đo thời gian (hmac.compare_digest).",
        },
        HEADER_ATTEMPT: {"schema": {"type": "string"}, "required": True,
                         "description": "1, 2, 3... Lần thử thứ mấy."},
    }

    description = (
        "Module 1 gửi POST tới `WEBHOOK_URL` khi có sự kiện.\n\n"
        "**Bên nhận phải làm 3 việc:**\n"
        "1. Xác minh chữ ký trên RAW BODY (đừng parse rồi serialise lại — thứ "
        "tự khoá đổi là chữ ký sai).\n"
        "2. Từ chối gói tin có `X-Module1-Timestamp` quá cũ (gợi ý: 300 giây).\n"
        "3. Khử trùng lặp theo `X-Module1-Event-Id` — một sự kiện có thể tới "
        "nhiều lần vì cơ chế gửi lại.\n\n"
        "**Trả về 2xx** nếu đã nhận. Trả 5xx/429 thì Module 1 gửi lại (tối đa 3 "
        "lần, backoff luỹ thừa có jitter). Trả 4xx khác thì Module 1 KHÔNG gửi "
        "lại, vì 4xx nghĩa là gói tin bị từ chối chứ không phải bên nhận đang lỗi.\n\n"
        "Hàm xác minh mẫu: `module_1.services.webhook.verify_signature`."
    )

    spec["webhooks"] = {
        event: {
            "post": {
                "summary": f"Module 1 gửi sự kiện `{event}`",
                "description": description,
                "tags": ["Webhook (Module 1 -> bên nhận)"],
                "parameters": [
                    {"in": "header", "name": name, **meta}
                    for name, meta in headers.items()
                ],
                "requestBody": {
                    "required": True,
                    "content": {"application/json": {"schema": event_payload}},
                },
                "responses": {
                    "2XX": {"description": "Đã nhận. Module 1 không gửi lại."},
                    "429": {"description": "Quá tải — Module 1 sẽ gửi lại, tôn "
                                           "trọng Retry-After nếu có."},
                    "5XX": {"description": "Bên nhận lỗi — Module 1 sẽ gửi lại."},
                },
            }
        }
        for event in ALL_EVENTS
    }

    spec["info"]["x-webhooks"] = {
        "events": list(ALL_EVENTS),
        "payload_version": PAYLOAD_VERSION,
        "signature": {
            "header": HEADER_SIGNATURE,
            "algorithm": "HMAC-SHA256",
            "signed_content": "<X-Module1-Timestamp>.<raw_request_body>",
            "format": "sha256=<hex>",
        },
        "retry": {
            "max_attempts": 3,
            "backoff": "luỹ thừa 2 có jitter, trần 30 giây",
            "retry_on": ["lỗi mạng", "408", "425", "429", "5xx"],
            "no_retry_on": ["4xx khác — bên nhận đã từ chối gói tin"],
        },
        "idempotency_key": HEADER_EVENT_ID,
    }


def validate(spec: dict) -> list:
    """Kiểm spec có đủ những thứ đã hứa với Module 2. Trả về danh sách lỗi."""
    problems = []
    schemas = (spec.get("components") or {}).get("schemas") or {}
    paths = spec.get("paths") or {}

    for name in REQUIRED_SCHEMAS:
        if name not in schemas:
            problems.append(f"thiếu schema '{name}'")
    for path in REQUIRED_PATHS:
        if path not in paths:
            problems.append(f"thiếu đường dẫn '{path}'")

    # Đường dẫn nghiệp vụ phải có phiên bản. `/health` là ngoại lệ có chủ ý:
    # công cụ giám sát trỏ vào một đường dẫn cố định.
    unversioned = [p for p in paths if not p.startswith("/v1") and p != "/health"]
    if unversioned:
        problems.append(
            f"đường dẫn không có tiền tố phiên bản: {unversioned} — mục tiêu G3 "
            f"đòi API có version"
        )

    if not spec.get("webhooks"):
        problems.append("thiếu phần 'webhooks' (B3.3)")
    if not spec["info"].get("description"):
        problems.append("thiếu info.description")

    return problems


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="Xuất OpenAPI spec của Module 1 giao cho Module 2 (B3.3)."
    )
    parser.add_argument("--out", default=str(DEFAULT_OUT),
                        help=f"Nơi ghi file (mặc định {DEFAULT_OUT})")
    parser.add_argument("--check", action="store_true",
                        help="KHÔNG ghi; trả mã lỗi 1 nếu file trong repo đã "
                             "lệch so với code. Dùng trước khi commit.")
    parser.add_argument("--self-test", action="store_true",
                        help="Chạy bộ tự kiểm tra")
    args = parser.parse_args(argv)

    enable_utf8_console()

    if args.self_test:
        return _self_test()

    spec = build_spec()
    problems = validate(spec)

    body = json.dumps(spec, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    out = pathlib.Path(args.out)

    paths = spec.get("paths") or {}
    schemas = (spec.get("components") or {}).get("schemas") or {}
    safe_print("=" * 70)
    safe_print(f"OpenAPI {spec.get('openapi')} · {spec['info']['title']} "
               f"v{spec['info']['version']}")
    safe_print("=" * 70)
    safe_print(f"  {len(paths)} đường dẫn · {len(schemas)} schema · "
               f"{len(spec.get('webhooks') or {})} sự kiện webhook · "
               f"{len(body):,} byte")

    if problems:
        safe_print("\n  LỖI SPEC:")
        for item in problems:
            safe_print(f"    - {item}")
        safe_print("\n  Không ghi file vì spec không đạt.")
        return 1

    if args.check:
        if not out.exists():
            safe_print(f"\n  LỆCH: chưa có {out}. Chạy lại không có --check.")
            return 1
        current = out.read_text(encoding="utf-8")
        if current != body:
            safe_print(f"\n  LỆCH: {out} không khớp code hiện tại.")
            safe_print("  Chạy: python module_1\\scripts\\export_openapi.py")
            return 1
        safe_print(f"\n  Khớp: {out} đúng với code hiện tại.")
        return 0

    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(body, encoding="utf-8")
    safe_print(f"\n  Đã ghi: {out}")
    safe_print("  Giao cho Module 2 cùng bộ brief mẫu ở shared/mock_data/briefs/.")
    safe_print("  Sinh client: npx openapi-typescript module_1/docs/openapi.json "
               "-o src/api/module1.d.ts")
    return 0


# ============================================================
# TỰ KIỂM TRA
# ============================================================

def _self_test() -> int:
    import tempfile

    print("=" * 70)
    print("B3.3 — Kiểm tra export OpenAPI")
    print("=" * 70)

    spec = build_spec()

    # ---------- 1. Spec dựng được và đạt kiểm tra ----------
    print("\n[1] spec dựng được, không thiếu gì đã hứa với Module 2")
    problems = validate(spec)
    print(f"    OpenAPI {spec['openapi']} · {len(spec['paths'])} đường dẫn · "
          f"{len(spec['components']['schemas'])} schema")
    print(f"    lỗi: {problems or '(không có)'}")
    assert not problems, problems
    print("    -> OK")

    # ---------- 2. Mọi đường dẫn nghiệp vụ đều có /v1 ----------
    print("\n[2] mọi đường dẫn nghiệp vụ đều dưới /v1")
    unversioned = [p for p in spec["paths"] if not p.startswith("/v1")]
    print(f"    không có /v1: {unversioned}")
    assert unversioned == ["/health"], (
        f"chỉ /health được phép không có phiên bản, nhận {unversioned}"
    )
    print("    -> OK")

    # ---------- 3. Đường dẫn cũ KHÔNG lọt vào spec ----------
    print("\n[3] đường dẫn cũ vẫn chạy nhưng KHÔNG xuất hiện trong spec")
    from fastapi.testclient import TestClient

    from module_1.main import app

    client = TestClient(app)
    legacy = client.get("/research/khong-co-that")
    versioned = client.get("/v1/research/khong-co-that")
    print(f"    GET /research/...    -> {legacy.status_code} (chạy được)")
    print(f"    GET /v1/research/... -> {versioned.status_code}")
    print(f"    có trong spec: {'/research/{research_id}' in spec['paths']}")
    assert legacy.status_code == 404, "đường dẫn cũ phải còn chạy, không được 404 vì thiếu route"
    assert versioned.status_code == 404
    assert "/research/{research_id}" not in spec["paths"], \
        "đường dẫn cũ bị ẩn khỏi spec để client mới không dùng tiếp"
    print("    -> OK (giữ client đang tích hợp, nhưng không mời dùng tiếp)")

    # ---------- 4. Phần webhook ----------
    print("\n[4] spec mô tả cả webhook — thứ FastAPI không tự biết")
    from module_1.services.webhook import ALL_EVENTS, HEADER_SIGNATURE

    hooks = spec["webhooks"]
    print(f"    {len(hooks)} sự kiện: {', '.join(hooks)}")
    assert set(hooks) == set(ALL_EVENTS)
    for event, node in hooks.items():
        params = {p["name"] for p in node["post"]["parameters"]}
        assert HEADER_SIGNATURE in params, f"{event} thiếu mô tả header chữ ký"
        assert node["post"]["requestBody"]["required"] is True
    sig = spec["info"]["x-webhooks"]["signature"]
    print(f"    chữ ký: {sig['algorithm']} trên {sig['signed_content']}")
    print(f"    thử lại: {spec['info']['x-webhooks']['retry']['max_attempts']} lần, "
          f"{spec['info']['x-webhooks']['retry']['backoff']}")
    assert sig["algorithm"] == "HMAC-SHA256"
    assert "raw_request_body" in sig["signed_content"]
    print("    -> OK")

    # ---------- 5. Ghi file rồi --check phải khớp ----------
    print("\n[5] ghi file rồi --check -> khớp; sửa file -> báo lệch")
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_spec_"))
    target = tmp / "openapi.json"
    assert main(["--out", str(target)]) == 0
    print(f"    đã ghi {target.stat().st_size:,} byte")
    assert main(["--out", str(target), "--check"]) == 0, "vừa ghi xong phải khớp"

    target.write_text(
        target.read_text(encoding="utf-8").replace('"1.2.0"', '"0.0.1"'),
        encoding="utf-8",
    )
    drifted = main(["--out", str(target), "--check"])
    print(f"    sau khi sửa tay -> --check trả mã {drifted}")
    assert drifted == 1, "--check phải bắt được spec đã lệch so với code"
    print("    -> OK (bắt được lỗi 'đổi API mà quên xuất lại spec')")

    # ---------- 6. File JSON đọc lại được và ổn định ----------
    print("\n[6] file ghi ra đọc lại được, và ghi hai lần cho kết quả giống nhau")
    main(["--out", str(target)])
    first = target.read_text(encoding="utf-8")
    main(["--out", str(target)])
    second = target.read_text(encoding="utf-8")
    parsed = json.loads(second)
    print(f"    hai lần ghi giống nhau: {first == second}")
    print(f"    đọc lại được: {parsed['info']['title']}")
    assert first == second, (
        "spec phải ổn định giữa hai lần chạy, nếu không thì Git diff đầy "
        "thay đổi giả mỗi lần xuất lại"
    )
    assert parsed["info"]["x-module"] == "module_1_research_insight"
    print("    -> OK")

    # ---------- 7. validate() thật sự bắt lỗi ----------
    print("\n[7] validate() bắt được spec thiếu, không chỉ luôn trả rỗng")
    broken = json.loads(json.dumps(spec))
    broken["components"]["schemas"].pop("ContentBrief")
    broken["paths"]["/research"] = {"post": {}}
    broken.pop("webhooks")
    found = validate(broken)
    for item in found:
        print(f"    bắt được: {item[:68]}")
    assert any("ContentBrief" in p for p in found)
    assert any("/research" in p and "tiền tố" in p for p in found)
    assert any("webhooks" in p for p in found)
    print("    -> OK")

    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ export OpenAPI ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(main())
