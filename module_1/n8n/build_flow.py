# -*- coding: utf-8 -*-
"""
Dựng flow n8n của Module 1 — bước B4.3
=======================================

    python module_1\\n8n\\build_flow.py              # ghi research_flow.json
    python module_1\\n8n\\build_flow.py --check      # KHÔNG ghi; báo lệch
    python module_1\\n8n\\build_flow.py --self-test

Vì sao dựng bằng script thay vì viết tay research_flow.json
------------------------------------------------------------
Một workflow n8n là một file JSON mà mã JavaScript của mỗi Code node nằm
trong MỘT CHUỖI đã thoát ký tự. Viết tay thì không kiểm được cú pháp JS, không
diff được trong Git (cả đoạn code là một dòng), và một dấu ngoặc kép thoát sai
làm hỏng cả file. Ở đây mã của Code node nằm trong `code/*.js`, kiểm được bằng
`node --check`, còn script này ghép chúng vào JSON.

Hệ quả: SỬA CODE TRONG `code/*.js`, KHÔNG SỬA TRONG GIAO DIỆN n8n. Sửa trong
n8n thì lần build sau ghi đè mất. `--check` bắt được trường hợp quên build lại.

Ba nhánh trong một workflow
----------------------------
A. Nhận yêu cầu  — POST /webhook/m1-research-request -> POST /v1/research
B. Nhận sự kiện  — POST /webhook/m1-events (Module 1 gọi, có ký HMAC)
                   -> kiểm chữ ký -> khử trùng lặp -> brief.approved thì
                   lấy brief và đẩy sang Module 2, còn lại thì soạn thông báo
C. Quét bù       — mỗi 15 phút hỏi GET /v1/briefs?review_status=approved, chuyển
                   brief đã duyệt mà webhook bị mất. B3.3 ghi rõ Module 1 không
                   có hàng đợi bền; đây là chỗ bù cho giới hạn đó.
"""

from __future__ import annotations

import argparse
import json
import pathlib
import re
import shutil
import subprocess
import sys
import tempfile
import uuid

HERE = pathlib.Path(__file__).resolve().parent
ROOT = HERE.parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

CODE_DIR = HERE / "code"
OUT = HERE / "research_flow.json"

WORKFLOW_NAME = "Module 1 — Research Insight Service (B4.3)"

# Đường dẫn webhook — HỢP ĐỒNG với Module 1 (WEBHOOK_URL) và với người gọi.
PATH_REQUEST = "m1-research-request"
PATH_EVENTS = "m1-events"

# Tên credential mà người dùng phải tạo sau khi import. Chỉ chứa secret HMAC,
# dùng chung giá trị với WEBHOOK_SECRET của Module 1.
CRYPTO_CREDENTIAL_NAME = "Module 1 webhook secret"

# Cấu hình mặc định. Mọi giá trị ở đây KHÔNG phải bí mật — secret nằm trong
# credential. Có phép thử quét file JSON để khoá lại điều này.
DEFAULT_CONFIG = {
    "module1_base_url": "http://127.0.0.1:8000",
    "module2_url": "http://127.0.0.1:8100/v1/briefs/incoming",
    "ngan_sach_usd_mac_dinh": "0.05",
    "ngan_sach_nguon_mac_dinh": "8",
    "quet_bu_lui_gio": "24",
    "quet_bu_toi_da_moi_lan": "10",
}

# Trường cấu hình mỗi nhánh cần. Mỗi nhánh có node cấu hình riêng vì n8n chỉ
# đọc được $('node') khi node đó ĐÃ CHẠY trong cùng lần thực thi — và mỗi lần
# thực thi chỉ đi một nhánh. Phép thử đòi giá trị chung phải giống nhau giữa
# các node, để ba bản sao không trôi lệch.
CONFIG_FIELDS = {
    "A": ("module1_base_url", "ngan_sach_usd_mac_dinh", "ngan_sach_nguon_mac_dinh"),
    "B": ("module1_base_url", "module2_url"),
    "C": ("module1_base_url", "module2_url", "quet_bu_lui_gio", "quet_bu_toi_da_moi_lan"),
}

SCAN_EVERY_MINUTES = 15

# Id cố định: import lại thì GHI ĐÈ đúng workflow cũ thay vì sinh bản sao mới.
WORKFLOW_ID = "m1ResearchFlow01"

_ACTIVE_CONFIG = dict(DEFAULT_CONFIG)
_ACTIVE_SCAN = SCAN_EVERY_MINUTES

# Phiên bản node — đã kiểm với n8n 2.49.7.
V_WEBHOOK = 2
V_SET = 3.4
V_CODE = 2
V_HTTP = 4.2
V_SWITCH = 3.2
V_RESPOND = 1.1
V_CRYPTO = 2           # v2 đọc secret HMAC từ credential "crypto"; v1 để secret ngay trong node
V_SCHEDULE = 1.2
V_NOOP = 1
V_STICKY = 1

TRIGGER_TYPES = {
    "n8n-nodes-base.webhook",
    "n8n-nodes-base.scheduleTrigger",
}


# ============================================================
# Tiện ích dựng node
# ============================================================

def _uid(name: str) -> str:
    """Id ổn định theo tên: build hai lần cho cùng một file, Git không diff giả."""
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"module1-n8n/{name}"))


def code_of(filename: str) -> str:
    return (CODE_DIR / filename).read_text(encoding="utf-8")


def node(name, type_, version, position, parameters, **extra):
    data = {
        "id": _uid(name),
        "name": name,
        "type": type_,
        "typeVersion": version,
        "position": list(position),
        "parameters": parameters,
    }
    data.update(extra)
    return data


def config_node(branch: str, position) -> dict:
    assignments = [
        {"id": _uid(f"cfg-{branch}-{key}"), "name": key,
         "value": _ACTIVE_CONFIG[key], "type": "string"}
        for key in CONFIG_FIELDS[branch]
    ]
    return node(
        f"Cấu hình {branch}", "n8n-nodes-base.set", V_SET, position,
        {
            "assignments": {"assignments": assignments},
            "includeOtherFields": True,
            "options": {},
        },
        notes="SỬA Ở ĐÂY sau khi import. Không chứa bí mật nào.",
    )


def code_node(name, filename, position, *, per_item=False, **extra):
    params = {"jsCode": code_of(filename)}
    if per_item:
        params["mode"] = "runOnceForEachItem"
    return node(name, "n8n-nodes-base.code", V_CODE, position, params, **extra)


def http_node(name, position, *, method, url, json_body=None, headers=None,
              query=None, timeout_ms=15000):
    """
    HTTP Request luôn trả phản hồi ĐẦY ĐỦ và KHÔNG BAO GIỜ ném lỗi theo mã HTTP.

    Lý do: node Code phía sau mới là chỗ quyết định 409 thì trả gì, 503 thì có
    nên để Module 1 gửi lại không. Để HTTP Request tự ném lỗi thì mọi mã khác
    2xx đều thành "lỗi workflow" giống nhau. `onError=continueRegularOutput`
    làm lỗi MẠNG (từ chối kết nối, hết giờ) cũng đi tiếp dưới dạng $json.error.
    """
    params = {
        "method": method,
        "url": url,
        "options": {
            "timeout": timeout_ms,
            "response": {"response": {
                "fullResponse": True,
                "neverError": True,
                "responseFormat": "json",
            }},
        },
    }
    if query:
        params["sendQuery"] = True
        params["queryParameters"] = {"parameters": [
            {"name": k, "value": v} for k, v in query.items()
        ]}
    if headers:
        params["sendHeaders"] = True
        params["headerParameters"] = {"parameters": [
            {"name": k, "value": v} for k, v in headers.items()
        ]}
    if json_body is not None:
        params["sendBody"] = True
        params["specifyBody"] = "json"
        params["jsonBody"] = json_body
    return node(name, "n8n-nodes-base.httpRequest", V_HTTP, position, params,
                onError="continueRegularOutput", alwaysOutputData=False)


def switch_node(name, position, field, outputs):
    """Switch theo một trường chuỗi; mỗi giá trị một cổng ra, đặt tên theo giá trị."""
    rules = []
    for value in outputs:
        rules.append({
            "conditions": {
                "options": {"caseSensitive": True, "leftValue": "",
                            "typeValidation": "strict", "version": 2},
                "conditions": [{
                    "id": _uid(f"{name}-{value}"),
                    "leftValue": f"={{{{ $json.{field} }}}}",
                    "rightValue": value,
                    "operator": {"type": "string", "operation": "equals"},
                }],
                "combinator": "and",
            },
            "renameOutput": True,
            "outputKey": value,
        })
    return node(name, "n8n-nodes-base.switch", V_SWITCH, position,
                {"rules": {"values": rules}, "options": {}})


def respond_node(name, position):
    """Trả JSON lấy từ $json.reply với mã lấy từ $json.status_code."""
    return node(
        name, "n8n-nodes-base.respondToWebhook", V_RESPOND, position,
        {
            "respondWith": "json",
            "responseBody": "={{ JSON.stringify($json.reply || {ok: $json.status_code < 300, "
                            "reason: $json.reason || null}) }}",
            "options": {"responseCode": "={{ $json.status_code }}"},
        },
    )


# ============================================================
# Dựng workflow
# ============================================================

def build(config: dict | None = None, scan_minutes: int | None = None) -> dict:
    """
    Args:
        config:       ghi đè DEFAULT_CONFIG — chỉ dùng cho phép thử end-to-end,
                      để trỏ flow sang cổng tạm mà không phải sửa file thật.
        scan_minutes: ghi đè chu kỳ quét bù (phép thử dùng 1 phút).
    """
    global _ACTIVE_CONFIG, _ACTIVE_SCAN
    _ACTIVE_CONFIG = dict(DEFAULT_CONFIG, **(config or {}))
    _ACTIVE_SCAN = scan_minutes or SCAN_EVERY_MINUTES
    nodes = []
    connections: dict = {}

    def link(src, dst, output=0, dst_input=0):
        outs = connections.setdefault(src, {}).setdefault("main", [])
        while len(outs) <= output:
            outs.append([])
        outs[output].append({"node": dst, "type": "main", "index": dst_input})

    # ---------------- Nhánh A: nhận yêu cầu ----------------
    y = 0
    nodes += [
        node("Nhận yêu cầu nghiên cứu", "n8n-nodes-base.webhook", V_WEBHOOK, (0, y),
             {"httpMethod": "POST", "path": PATH_REQUEST,
              "responseMode": "responseNode", "options": {}},
             webhookId=_uid("webhook-request")),
        config_node("A", (220, y)),
        code_node("Dựng research_request", "dung_research_request.js", (440, y)),
        switch_node("Yêu cầu hợp lệ?", (660, y), "route", ["ok", "invalid"]),
        http_node("Gửi POST /v1/research", (880, y - 80), method="POST",
                  url="={{ $json.module1_base_url }}/v1/research",
                  json_body="={{ JSON.stringify($json.request) }}"),
        code_node("Đọc phản hồi Module 1", "doc_phan_hoi_tao.js", (1100, y - 80)),
        respond_node("Trả lời người gọi", (1320, y - 80)),
        respond_node("Trả lời: yêu cầu sai", (880, y + 80)),
    ]
    link("Nhận yêu cầu nghiên cứu", "Cấu hình A")
    link("Cấu hình A", "Dựng research_request")
    link("Dựng research_request", "Yêu cầu hợp lệ?")
    link("Yêu cầu hợp lệ?", "Gửi POST /v1/research", output=0)
    link("Yêu cầu hợp lệ?", "Trả lời: yêu cầu sai", output=1)
    link("Gửi POST /v1/research", "Đọc phản hồi Module 1")
    link("Đọc phản hồi Module 1", "Trả lời người gọi")

    # ---------------- Nhánh B: nhận sự kiện từ Module 1 ----------------
    y = 420
    nodes += [
        node("Sự kiện từ Module 1", "n8n-nodes-base.webhook", V_WEBHOOK, (0, y),
             {"httpMethod": "POST", "path": PATH_EVENTS,
              "responseMode": "responseNode",
              # BẮT BUỘC: chữ ký tính trên đúng những byte Module 1 gửi
              "options": {"rawBody": True}},
             webhookId=_uid("webhook-events")),
        config_node("B", (220, y)),
        code_node("Ghép chuỗi cần ký", "ghep_chuoi_ky.js", (440, y)),
        node("Tính HMAC-SHA256", "n8n-nodes-base.crypto", V_CRYPTO, (660, y),
             {"action": "hmac", "type": "SHA256",
              "value": "={{ $json.message }}",
              "dataPropertyName": "expected_hex",
              "encoding": "hex"},
             credentials={"crypto": {"id": _uid("cred-crypto"),
                                     "name": CRYPTO_CREDENTIAL_NAME}}),
        code_node("Kiểm chữ ký và khử trùng lặp", "kiem_chu_ky.js", (880, y)),
        switch_node("Đi nhánh nào?", (1100, y), "route",
                    ["forward", "notify", "duplicate", "reject", "error"]),
        code_node("Soạn thông báo", "soan_thong_bao.js", (1320, y + 40)),
        node("Gửi thông báo (thay bằng Slack/Email)", "n8n-nodes-base.noOp", V_NOOP,
             (1540, y + 40), {},
             notes="Thay node này bằng Slack / Telegram / Email. Nội dung ở $json.notification"),
        respond_node("Trả lời: đã nhận", (1760, y + 40)),
        respond_node("Trả lời: trùng lặp", (1320, y + 180)),
        respond_node("Trả lời: từ chối", (1320, y + 300)),
        respond_node("Trả lời: lỗi cấu hình", (1320, y + 420)),
    ]
    link("Sự kiện từ Module 1", "Cấu hình B")
    link("Cấu hình B", "Ghép chuỗi cần ký")
    link("Ghép chuỗi cần ký", "Tính HMAC-SHA256")
    link("Tính HMAC-SHA256", "Kiểm chữ ký và khử trùng lặp")
    link("Kiểm chữ ký và khử trùng lặp", "Đi nhánh nào?")
    link("Đi nhánh nào?", "Chuẩn bị chuyển tiếp", output=0)
    link("Đi nhánh nào?", "Soạn thông báo", output=1)
    link("Đi nhánh nào?", "Trả lời: trùng lặp", output=2)
    link("Đi nhánh nào?", "Trả lời: từ chối", output=3)
    link("Đi nhánh nào?", "Trả lời: lỗi cấu hình", output=4)
    link("Soạn thông báo", "Gửi thông báo (thay bằng Slack/Email)")
    link("Gửi thông báo (thay bằng Slack/Email)", "Trả lời: đã nhận")

    # ---------------- Đoạn dùng chung B + C: chuyển brief sang Module 2 -----
    y2 = 220
    nodes += [
        code_node("Chuẩn bị chuyển tiếp", "chuan_bi_chuyen_tiep.js", (1320, y2)),
        http_node("Lấy brief đầy đủ", (1540, y2), method="GET",
                  url="={{ $json.module1_base_url }}/v1/research/{{ $json.request_id }}/brief"),
        code_node("Đóng gói cho Module 2", "dong_goi_module2.js", (1760, y2),
                  per_item=True),
        http_node("Gửi brief sang Module 2", (1980, y2), method="POST",
                  url="={{ $json.module2_url }}",
                  json_body="={{ JSON.stringify($json.module2_body) }}",
                  # Khoá khử trùng lặp cho Module 2: cùng một brief có thể tới
                  # hai lần (webhook gửi lại, hoặc webhook và quét bù cùng lúc)
                  headers={"X-Idempotency-Key": "={{ $json.brief_id }}"},
                  timeout_ms=20000),
        code_node("Ghi đã chuyển", "ghi_da_chuyen.js", (2200, y2), per_item=True),
        switch_node("Ai đang chờ trả lời?", (2420, y2), "source",
                    ["webhook", "quet_bu"]),
        respond_node("Trả lời: đã chuyển", (2640, y2 - 60)),
        node("Kết thúc quét bù", "n8n-nodes-base.noOp", V_NOOP, (2640, y2 + 80), {}),
    ]
    link("Chuẩn bị chuyển tiếp", "Lấy brief đầy đủ")
    link("Lấy brief đầy đủ", "Đóng gói cho Module 2")
    link("Đóng gói cho Module 2", "Gửi brief sang Module 2")
    link("Gửi brief sang Module 2", "Ghi đã chuyển")
    link("Ghi đã chuyển", "Ai đang chờ trả lời?")
    link("Ai đang chờ trả lời?", "Trả lời: đã chuyển", output=0)
    link("Ai đang chờ trả lời?", "Kết thúc quét bù", output=1)

    # ---------------- Nhánh C: quét bù ----------------
    y = -300
    nodes += [
        node("Quét bù định kỳ", "n8n-nodes-base.scheduleTrigger", V_SCHEDULE, (0, y),
             {"rule": {"interval": [{"field": "minutes",
                                     "minutesInterval": _ACTIVE_SCAN}]}},
             notes=f"Mặc định mỗi {SCAN_EVERY_MINUTES} phút"),
        config_node("C", (220, y)),
        http_node("Lấy brief đã duyệt", (440, y), method="GET",
                  url="={{ $json.module1_base_url }}/v1/briefs",
                  query={"review_status": "approved", "limit": "200"}),
        code_node("Tách danh sách brief", "tach_danh_sach.js", (660, y)),
        code_node("Lọc brief chưa chuyển", "loc_brief_chua_chuyen.js", (880, y)),
    ]
    link("Quét bù định kỳ", "Cấu hình C")
    link("Cấu hình C", "Lấy brief đã duyệt")
    link("Lấy brief đã duyệt", "Tách danh sách brief")
    link("Tách danh sách brief", "Lọc brief chưa chuyển")
    link("Lọc brief chưa chuyển", "Chuẩn bị chuyển tiếp")

    nodes.append(node(
        "Ghi chú", "n8n-nodes-base.stickyNote", V_STICKY, (-40, -620),
        {"content": STICKY, "height": 260, "width": 760},
    ))

    return {
        "id": WORKFLOW_ID,
        "name": WORKFLOW_NAME,
        "nodes": nodes,
        "connections": connections,
        "settings": {
            "executionOrder": "v1",
            # Lưu lại cả lượt thành công để xem được sự kiện nào đã qua
            "saveDataSuccessExecution": "all",
            "saveManualExecutions": True,
            "timezone": "Asia/Ho_Chi_Minh",
        },
        "pinData": {},
        "active": False,
        "meta": {"templateCredsSetupCompleted": False},
        "tags": [],
    }


STICKY = (
    "## Module 1 — Research Insight Service (B4.3)\n"
    "**Sau khi import, làm 3 việc** (chi tiết: module_1/n8n/README.md):\n"
    f"1. Tạo credential **Crypto** tên `{CRYPTO_CREDENTIAL_NAME}`, dán cùng giá trị "
    "với `WEBHOOK_SECRET` của Module 1, gắn vào node *Tính HMAC-SHA256*.\n"
    "2. Sửa 3 node **Cấu hình A/B/C** (địa chỉ Module 1, Module 2).\n"
    f"3. Ở Module 1 đặt `WEBHOOK_URL=<n8n>/webhook/{PATH_EVENTS}`, rồi kích hoạt flow.\n\n"
    "Sửa code trong `module_1/n8n/code/*.js` rồi chạy `build_flow.py` — sửa trong "
    "giao diện thì lần build sau sẽ ghi đè."
)


# ============================================================
# Kiểm tra cấu trúc — chạy được KHÔNG cần cài n8n
# ============================================================

def validate(flow: dict) -> list:
    """Trả về danh sách lỗi cấu trúc."""
    problems = []
    nodes = flow.get("nodes") or []
    names = [n["name"] for n in nodes]
    by_name = {n["name"]: n for n in nodes}
    conns = flow.get("connections") or {}

    # 1. Tên node duy nhất — n8n nối node theo TÊN, trùng tên là nối sai
    dupes = sorted({x for x in names if names.count(x) > 1})
    if dupes:
        problems.append(f"tên node trùng: {dupes}")

    # 2. Mọi kết nối trỏ vào node có thật
    for src, kinds in conns.items():
        if src not in by_name:
            problems.append(f"kết nối từ node không tồn tại: {src}")
        for outs in kinds.get("main", []):
            for target in outs:
                if target["node"] not in by_name:
                    problems.append(f"{src} nối tới node không tồn tại: {target['node']}")

    # 3. Mọi node (trừ ghi chú) đều tới được từ một trigger
    reach = set()
    stack = [n["name"] for n in nodes if n["type"] in TRIGGER_TYPES]
    while stack:
        cur = stack.pop()
        if cur in reach:
            continue
        reach.add(cur)
        for outs in conns.get(cur, {}).get("main", []):
            stack.extend(t["node"] for t in outs)
    orphans = [n["name"] for n in nodes
               if n["name"] not in reach and n["type"] != "n8n-nodes-base.stickyNote"]
    if orphans:
        problems.append(f"node không tới được từ trigger nào: {orphans}")

    # 4. Switch: số cổng ra được nối phải đúng bằng số luật
    for n in nodes:
        if n["type"] != "n8n-nodes-base.switch":
            continue
        rules = n["parameters"]["rules"]["values"]
        outs = conns.get(n["name"], {}).get("main", [])
        if len(outs) != len(rules):
            problems.append(f"Switch '{n['name']}' có {len(rules)} luật nhưng nối "
                            f"{len(outs)} cổng")
        for idx, o in enumerate(outs):
            if not o:
                problems.append(f"Switch '{n['name']}' cổng {idx} "
                                f"({rules[idx]['outputKey']}) không nối đi đâu")

    # 5. Mọi đường đi từ webhook dùng responseNode đều kết thúc ở Respond.
    #    Thiếu một đường là Module 1 chờ tới hết WEBHOOK_TIMEOUT_S rồi GỬI LẠI
    #    một sự kiện đã xử lý xong — tức là tự sinh trùng lặp.
    for trig in (n for n in nodes if n["type"] == "n8n-nodes-base.webhook"):
        if trig["parameters"].get("responseMode") != "responseNode":
            continue
        for path in _paths_from(trig["name"], conns):
            last = by_name.get(path[-1])
            if last is None:
                continue        # nối tới node không tồn tại — đã báo ở mục 2
            if last["type"] == "n8n-nodes-base.respondToWebhook":
                continue
            # Đường kết thúc ở NoOp "quét bù" hợp lệ chỉ khi nó đi qua Switch
            # theo source — đường đó không bao giờ chạy trong lượt webhook
            if last["name"] == "Kết thúc quét bù":
                continue
            problems.append(f"đường đi từ '{trig['name']}' kết thúc ở '{last['name']}' "
                            f"mà không trả lời: {' → '.join(path)}")

    # 6. Nhánh sự kiện BẮT BUỘC bật Raw Body
    ev = by_name.get("Sự kiện từ Module 1")
    if not ev or not ev["parameters"].get("options", {}).get("rawBody"):
        problems.append("webhook 'Sự kiện từ Module 1' phải bật rawBody — "
                        "không có thì không xác minh được chữ ký")

    # 7. Code node tham chiếu $('Tên') thì tên đó phải có thật
    for n in nodes:
        code = n["parameters"].get("jsCode") or ""
        for ref in re.findall(r"\$\('([^']+)'\)", code):
            if ref not in by_name:
                problems.append(f"Code '{n['name']}' tham chiếu node không tồn tại: {ref}")

    # 8. Ba node cấu hình không được trôi lệch nhau
    seen = {}
    for n in nodes:
        if not n["name"].startswith("Cấu hình "):
            continue
        for a in n["parameters"]["assignments"]["assignments"]:
            seen.setdefault(a["name"], set()).add(a["value"])
    for key, values in seen.items():
        if len(values) > 1:
            problems.append(f"cấu hình '{key}' khác nhau giữa các node: {sorted(values)}")

    # 9. Không có bí mật trong file
    blob = json.dumps(flow, ensure_ascii=False)
    for pattern, what in (
        (r"AQ\.[A-Za-z0-9_-]{20,}", "API key Gemini"),
        (r"tvly-[A-Za-z0-9]{10,}", "API key Tavily"),
        (r"sk-[A-Za-z0-9]{20,}", "API key OpenAI"),
        (r'"secret"\s*:\s*"[^"]+"', "secret viết thẳng trong node"),
    ):
        if re.search(pattern, blob):
            problems.append(f"file chứa {what}")

    return problems


def _paths_from(start: str, conns: dict, limit: int = 200) -> list:
    """Mọi đường đi đơn từ `start` tới node lá."""
    out = []

    def walk(cur, path):
        if len(out) >= limit:
            return
        nexts = [t["node"] for outs in conns.get(cur, {}).get("main", []) for t in outs]
        nexts = [x for x in nexts if x not in path]
        if not nexts:
            out.append(path)
            return
        for nx in nexts:
            walk(nx, path + [nx])

    walk(start, [start])
    return out


def check_js(flow: dict) -> tuple:
    """`node --check` trên mã của mọi Code node, bọc trong hàm async như n8n làm."""
    nodejs = shutil.which("node")
    if not nodejs:
        return "skip", "không có node trên PATH"
    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_n8n_"))
    try:
        count = 0
        for n in flow["nodes"]:
            code = n["parameters"].get("jsCode")
            if not code:
                continue
            count += 1
            f = tmp / f"n{count}.js"
            # n8n chạy mã Code node bên trong một hàm async, nên `return` và
            # `await` ở cấp cao nhất là hợp lệ. Bọc y như vậy để kiểm cho đúng.
            f.write_text(f"(async function () {{\n{code}\n}});\n", encoding="utf-8")
            proc = subprocess.run([nodejs, "--check", str(f)], capture_output=True,
                                  text=True, encoding="utf-8", errors="replace")
            if proc.returncode != 0:
                detail = " | ".join((proc.stderr or "").strip().splitlines()[:4])
                return "fail", f"Code node '{n['name']}': {detail}"
        return "ok", f"{count} Code node, cú pháp hợp lệ"
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def render(flow: dict) -> str:
    return json.dumps(flow, ensure_ascii=False, indent=2) + "\n"


def main(argv=None) -> int:
    from module_1.llm import enable_utf8_console, safe_print

    parser = argparse.ArgumentParser(description="Dựng flow n8n của Module 1 (B4.3)")
    parser.add_argument("--check", action="store_true",
                        help="KHÔNG ghi; trả mã 1 nếu research_flow.json lệch với code/*.js")
    parser.add_argument("--out", default=str(OUT))
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    enable_utf8_console()

    if args.self_test:
        return _self_test()

    flow = build()
    problems = validate(flow)
    js_status, js_msg = check_js(flow)
    body = render(flow)

    safe_print("=" * 68)
    safe_print(f"B4.3 — {WORKFLOW_NAME}")
    safe_print("=" * 68)
    safe_print(f"  {len(flow['nodes'])} node · {len(body):,} byte")
    safe_print(f"  JavaScript: [{js_status}] {js_msg}")
    if problems:
        safe_print("\n  LỖI CẤU TRÚC:")
        for p in problems:
            safe_print(f"    - {p}")
    if problems or js_status == "fail":
        safe_print("\n  Không ghi file vì flow không đạt.")
        return 1

    out = pathlib.Path(args.out)
    if args.check:
        if not out.exists() or out.read_text(encoding="utf-8") != body:
            safe_print(f"\n  LỆCH: {out} không khớp code/*.js. Chạy lại không có --check.")
            return 1
        safe_print(f"\n  Khớp: {out}")
        return 0

    out.write_text(body, encoding="utf-8")
    safe_print(f"\n  Đã ghi: {out}")
    safe_print("  Import: n8n → Workflows → Import from File, hoặc")
    safe_print(f"          n8n import:workflow --input={out.name}")
    return 0


# ============================================================
# TỰ KIỂM TRA — không cần cài n8n
# ============================================================

def _self_test() -> int:
    print("=" * 68)
    print("B4.3 — kiểm tra bộ dựng flow n8n")
    print("=" * 68)

    flow = build()

    print("\n[1] flow dựng được và đạt mọi kiểm tra cấu trúc")
    problems = validate(flow)
    types = {}
    for n in flow["nodes"]:
        types[n["type"].split(".")[-1]] = types.get(n["type"].split(".")[-1], 0) + 1
    print(f"    {len(flow['nodes'])} node: {types}")
    print(f"    lỗi: {problems or '(không có)'}")
    assert not problems, problems
    print("    -> OK")

    print("\n[2] cú pháp JavaScript của mọi Code node")
    status, msg = check_js(flow)
    print(f"    [{status}] {msg}")
    assert status in ("ok", "skip"), msg
    print("    -> OK")

    print("\n[3] build hai lần cho cùng một file (không diff giả trong Git)")
    assert render(build()) == render(build())
    print("    -> OK")

    print("\n[4] validate() BẮT ĐƯỢC lỗi — không phải luôn trả rỗng")
    cases = {}

    broken = build()
    broken["connections"]["Cấu hình A"]["main"][0][0]["node"] = "Không có node này"
    cases["nối tới node không tồn tại"] = broken

    broken = build()
    del broken["connections"]["Đi nhánh nào?"]["main"][3]
    cases["Switch thiếu cổng"] = broken

    broken = build()
    for n in broken["nodes"]:
        if n["name"] == "Sự kiện từ Module 1":
            n["parameters"]["options"] = {}
    cases["tắt rawBody"] = broken

    broken = build()
    broken["connections"]["Soạn thông báo"]["main"] = [[]]
    cases["đường đi không trả lời"] = broken

    broken = build()
    for n in broken["nodes"]:
        if n["name"] == "Cấu hình C":
            n["parameters"]["assignments"]["assignments"][0]["value"] = "http://khac:9000"
    cases["cấu hình trôi lệch"] = broken

    broken = build()
    for n in broken["nodes"]:
        if n["name"] == "Tính HMAC-SHA256":
            n["parameters"]["secret"] = "bi-mat-viet-thang"
    cases["secret viết thẳng"] = broken

    broken = build()
    for n in broken["nodes"]:
        if n["name"] == "Soạn thông báo":
            n["parameters"]["jsCode"] += "\nconst x = $('Node Đã Xoá').first();"
    cases["tham chiếu node đã xoá"] = broken

    broken = build()
    broken["nodes"].append(dict(broken["nodes"][1]))
    cases["tên node trùng"] = broken

    # Mỗi lỗi phải bị bắt bởi ĐÚNG quy tắc dành cho nó, không phải bắt "ké"
    # qua một quy tắc khác. Ví dụ: cắt cổng ra của "Soạn thông báo" làm node
    # phía sau mồ côi, nên quy tắc "node mồ côi" cũng kêu — nhưng thứ cần
    # chứng minh là quy tắc "đường đi không trả lời" biết kêu.
    expect = {
        "nối tới node không tồn tại": "node không tồn tại",
        "Switch thiếu cổng": "luật nhưng nối",
        "tắt rawBody": "rawBody",
        "đường đi không trả lời": "mà không trả lời",
        "cấu hình trôi lệch": "khác nhau giữa các node",
        "secret viết thẳng": "secret viết thẳng",
        "tham chiếu node đã xoá": "tham chiếu node không tồn tại",
        "tên node trùng": "tên node trùng",
    }
    for label, f in cases.items():
        found = validate(f)
        hit = [p for p in found if expect[label] in p]
        print(f"    {label:<26} -> {hit[0][:60] if hit else 'KHÔNG BẮT ĐƯỢC'}")
        assert hit, f"validate() không bắt được '{label}' bằng đúng quy tắc; nhận {found}"
    print("    -> OK")

    print("\n[5] kiểm JS BẮT ĐƯỢC lỗi cú pháp")
    if shutil.which("node"):
        broken = build()
        broken["nodes"][2]["parameters"]["jsCode"] += "\nconst = ;"
        status, msg = check_js(broken)
        print(f"    [{status}] {msg[:70]}")
        assert status == "fail"
    else:
        print("    bỏ qua: không có node")
    print("    -> OK")

    print("\n[6] đường dẫn webhook khớp với tài liệu B3.3 và README")
    paths = {n["parameters"]["path"] for n in flow["nodes"]
             if n["type"] == "n8n-nodes-base.webhook"}
    readme = (HERE / "README.md").read_text(encoding="utf-8") if (HERE / "README.md").exists() else ""
    print(f"    webhook: {sorted(paths)}")
    assert paths == {PATH_REQUEST, PATH_EVENTS}
    if readme:
        for p in paths:
            assert f"/webhook/{p}" in readme, f"README không nhắc /webhook/{p}"
        assert CRYPTO_CREDENTIAL_NAME in readme, "README không nói tên credential"
    print("    -> OK")

    print("\n" + "=" * 68)
    print("TẤT CẢ PHÉP THỬ build_flow ĐẠT")
    print("=" * 68)
    return 0


if __name__ == "__main__":
    sys.exit(main())
