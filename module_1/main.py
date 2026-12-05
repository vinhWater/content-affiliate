"""
Research Insight Service — API của Module 1
============================================

    uvicorn module_1.main:app --reload
    python -m module_1.main          # chạy bộ tự kiểm tra của riêng API

Ba lỗi đã sửa ở bản này, đều phát hiện khi soát lại độ ổn định:

1. **Task sập thì treo mãi.** Bản trước không bắt lỗi quanh `engine.run()`, nên
   nếu engine ném ngoại lệ thì bản ghi đứng vĩnh viễn ở `PROCESSING`/`10` và
   Module 2 sẽ poll vô hạn mà không bao giờ biết là đã thất bại. Giờ có trạng
   thái `FAILED` kèm thông điệp lỗi, và `GET .../brief` trả 409 với lý do rõ.

2. **Ai cũng ghi đè được task của người khác.** `request_id` do client tự đặt,
   nên gửi trùng id là đè mất bản ghi đang chạy. Giờ trả 409 Conflict.

3. **Không có xác thực nào.** Nếu đặt biến môi trường `API_KEY` thì mọi endpoint
   (trừ `/health`) đòi header `X-API-Key`. Không đặt thì mở — giữ nguyên để chạy
   trên máy mình và để nhóm Module 2 tích hợp không bị chặn.

Lưu trữ: từ bước B3.1, trạng thái task và brief nằm trong SQLite
(`module_1/storage/`), nên restart tiến trình không còn mất dữ liệu. Đổi chỗ lưu
bằng biến môi trường `RESEARCH_DB`.

Còn thiếu, đã biết: SQLite không chịu được nhiều tiến trình ghi đồng thời, nên
chạy uvicorn nhiều worker thì phải đổi sang PostgreSQL — lớp `repository.py`
tách riêng để việc đổi đó không lan vào file này.
"""

from __future__ import annotations

import os
import pathlib
import sys
import threading
import traceback
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    FastAPI,
    Header,
    HTTPException,
    Query,
    Body,
)
from fastapi.responses import FileResponse, RedirectResponse

sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from module_1.agents.research_agent import ResearchAgentEngine
from module_1.api import routes_brief
from module_1.services.webhook import (
    ALL_EVENTS,
    EVENT_BRIEF_APPROVED,
    EVENT_BRIEF_REJECTED,
    EVENT_RESEARCH_COMPLETED,
    EVENT_RESEARCH_FAILED,
    WebhookConfig,
    WebhookDeliverer,
)
from module_1.storage.repository import (
    REVIEW_APPROVED,
    REVIEW_REJECTED,
    TaskAlreadyExists,
    TaskRepository,
    UsageRepository,
    WebhookRepository,
)
from shared.schemas.brief import ContentBrief
from shared.schemas.research_request import ResearchRequest

# Trạng thái của một yêu cầu nghiên cứu
STATUS_PROCESSING = "PROCESSING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_FAILED)
ALL_STATUSES = (STATUS_PROCESSING, STATUS_COMPLETED, STATUS_FAILED)

# Phiên bản API hiện hành. Mọi endpoint nghiệp vụ nằm dưới tiền tố này (B3.3,
# mục tiêu G3 "API ổn định, có version"). Đường dẫn cũ không có tiền tố vẫn
# chạy — xem phần gắn router ở cuối file.
API_PREFIX = "/v1"

app = FastAPI(
    title="Module 1: Research Insight Service API",
    version="1.2.0",
    description=(
        "Dịch vụ AI Researcher: trích xuất thông tin sản phẩm có nguồn, gom cụm pain point "
        "và sinh Content Brief cho Module 2.\n\n"
        "**Định dạng đầu ra: `brief.v2`** (tương thích ngược với `brief.v1`).\n"
        "Thêm so với v1: `audience_insights` gồm `desires[]` và `objections[]`, "
        "và `outline[].h3`. Mọi trường của v1 giữ nguyên.\n\n"
        "**Phiên bản đường dẫn: `/v1`.** Mọi endpoint nghiệp vụ nằm dưới `/v1` "
        "(ví dụ `POST /v1/research`). Đường dẫn cũ không có tiền tố — `POST "
        "/research` — VẪN CHẠY để không phá client đang tích hợp, nhưng không "
        "còn xuất hiện trong spec này và sẽ bỏ ở v2. Client mới hãy dùng `/v1`.\n\n"
        "Trạng thái task: `PROCESSING` → `COMPLETED` hoặc `FAILED`. "
        "Task thất bại luôn kết thúc ở `FAILED` kèm `error`, không bao giờ treo ở "
        "`PROCESSING`.\n\n"
        "**Webhook (B3.3).** Thay vì poll, đăng ký `WEBHOOK_URL` để nhận "
        f"{len(ALL_EVENTS)} sự kiện: `" + "`, `".join(ALL_EVENTS) + "`. "
        "Gói tin được ký HMAC-SHA256 trên `timestamp.body`, chữ ký ở header "
        "`X-Module1-Signature`, dấu thời gian ở `X-Module1-Timestamp`. Xác minh "
        "bằng `module_1.services.webhook.verify_signature`. Gửi lại tối đa 3 lần "
        "với backoff luỹ thừa; mỗi lần thử giữ nguyên `X-Module1-Event-Id` để "
        "bên nhận khử trùng lặp.\n\n"
        "Xác thực: nếu server đặt biến môi trường `API_KEY` thì mọi endpoint trừ "
        "`/health` đòi header `X-API-Key`."
    ),
)

# Lưu trữ bền bằng SQLite (B3.1). Trước bước này mọi thứ nằm trong một dict
# toàn cục nên restart tiến trình là mất sạch brief đã trả tiền để sinh ra.
# `tasks()` dựng lười để import module này không mở file cơ sở dữ liệu —
# cần cho phép thử và cho việc sinh tài liệu OpenAPI.
_tasks: Optional[TaskRepository] = None
_tasks_lock = threading.Lock()


def tasks() -> TaskRepository:
    """Repository dùng chung của tiến trình."""
    global _tasks
    with _tasks_lock:
        if _tasks is None:
            _tasks = TaskRepository()
        return _tasks


def reset_tasks(repo: Optional[TaskRepository] = None) -> None:
    """Đổi repository — dùng trong phép thử để trỏ vào cơ sở dữ liệu tạm."""
    global _tasks
    with _tasks_lock:
        _tasks = repo


# ============================================================
# Webhook (B3.3)
# ============================================================
# Dựng lười giống `tasks()`: đọc cấu hình lúc gọi lần đầu, không lúc import, để
# phép thử đổi được biến môi trường và để `import module_1.main` (khi sinh
# OpenAPI) không chạm vào mạng.

_webhook: Optional[WebhookDeliverer] = None
_webhook_lock = threading.Lock()


def webhook() -> WebhookDeliverer:
    """Bộ gửi webhook dùng chung của tiến trình."""
    global _webhook
    with _webhook_lock:
        if _webhook is None:
            config = WebhookConfig.from_env()
            _webhook = WebhookDeliverer(
                config,
                base_url=(os.getenv("PUBLIC_BASE_URL") or "").rstrip("/"),
                # Mọi lượt gửi đều vào nhật ký, kể cả lượt bị bỏ qua: webhook
                # thất bại là chuyện im lặng, không có bảng này thì không ai
                # biết Module 2 đã không nhận được gì.
                on_delivered=lambda result, payload: WebhookRepository(
                    tasks().db
                ).log(result),
            )
        return _webhook


def reset_webhook(deliverer: Optional[WebhookDeliverer] = None) -> None:
    """Đổi bộ gửi — dùng trong phép thử để không ra mạng."""
    global _webhook
    with _webhook_lock:
        _webhook = deliverer


def _emit(event: str, request_id: str, **kwargs: Any) -> None:
    """
    Gửi một sự kiện. Không bao giờ để lỗi webhook làm hỏng nghiệp vụ.

    `WebhookDeliverer.deliver` đã tự bắt mọi lỗi mạng, nhưng vẫn bọc thêm một
    lớp ở đây: một lỗi cấu hình (ví dụ `WEBHOOK_URL` sai định dạng) không được
    phép biến một brief đã chạy xong thành task thất bại.
    """
    try:
        webhook().deliver(event, request_id, **kwargs)
    except Exception as exc:                     # noqa: BLE001
        print(f"  [Webhook] lỗi khi gửi '{event}' cho {request_id}: {exc}")


def on_review_changed(request_id: str, state: Dict[str, Any]) -> None:
    """
    `routes_brief` gọi ở tiến trình nền sau khi người duyệt đổi trạng thái.

    Chỉ `brief.approved` là sự kiện Module 2 chờ để bắt đầu viết — quy tắc của
    B3.2 là brief chưa duyệt không bao giờ chảy sang bước viết, nên gửi
    `research.completed` sang Writer Agent sẽ phá đúng quy tắc đó.
    """
    status = state.get("review_status")
    event = {REVIEW_APPROVED: EVENT_BRIEF_APPROVED,
             REVIEW_REJECTED: EVENT_BRIEF_REJECTED}.get(status)
    if event is None:
        return
    task = tasks().get(request_id) or {}
    _emit(event, request_id, brief=task.get("brief"), task=task, review=state)


# ============================================================
# Xác thực
# ============================================================

def require_api_key(x_api_key: Optional[str] = Header(default=None)) -> None:
    """
    Chặn request không có `X-API-Key` khi server đã đặt `API_KEY`.

    Đọc biến môi trường ở mỗi lần gọi, không đọc một lần lúc khởi động, để phép
    thử bật/tắt được xác thực mà không phải nạp lại module.
    """
    expected = os.getenv("API_KEY")
    if not expected:
        return
    if x_api_key != expected:
        raise HTTPException(status_code=401, detail="Thiếu hoặc sai header X-API-Key")


# ============================================================
# Chạy nghiên cứu
# ============================================================

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def execute_research_task(request: ResearchRequest) -> None:
    """
    Chạy một yêu cầu nghiên cứu ở nền.

    Mọi ngoại lệ đều được bắt và chuyển thành trạng thái `FAILED`. Để lọt một
    ngoại lệ ra ngoài đây nghĩa là task treo vĩnh viễn ở `PROCESSING`, vì
    BackgroundTasks của Starlette chỉ ghi log rồi bỏ qua.
    """
    engine: Optional[ResearchAgentEngine] = None

    def on_progress(node: str, graph_state: Dict[str, Any]) -> None:
        """
        Ghi tiến độ vào store sau MỖI node của đồ thị (B2.1).

        Trước bước này, store chỉ được ghi một lần lúc nhận yêu cầu và một lần
        khi xong, nên `GET /research/{id}` trả về đúng 2 dòng log tĩnh suốt cả
        phiên — không ai biết nó đang làm gì.
        """
        from module_1.graph.research_graph import progress_percent

        # `update_progress` chỉ ghi khi task còn PROCESSING, nên một callback
        # đến muộn không thể ghi đè kết quả cuối (xem repository.py).
        tasks().update_progress(
            request.request_id,
            progress=progress_percent(graph_state),
            node=node,
            todos=graph_state.get("todos") or [],
            metrics=graph_state.get("metrics") or {},
            logs=list(engine.trace_log) if engine is not None else None,
        )

    try:
        engine = ResearchAgentEngine(request, on_progress=on_progress)
        brief = engine.run()
    except BaseException as exc:          # noqa: BLE001 - phải bắt tất cả, kể cả lỗi lạ
        logs = list(engine.trace_log) if engine is not None else []
        logs.append(f"THẤT BẠI: {type(exc).__name__}: {exc}")
        tasks().fail(
            request.request_id,
            error=f"{type(exc).__name__}: {exc}",
            traceback_text=traceback.format_exc(),
            logs=logs,
        )
        # Sự kiện thất bại cũng phải gửi (B3.3). Không có nó thì bên nhận vẫn
        # phải poll để biết mình đừng chờ nữa — tức là webhook chỉ giải quyết
        # được nửa vấn đề.
        _emit(EVENT_RESEARCH_FAILED, request.request_id,
              task=tasks().get(request.request_id) or {})
        return

    tasks().complete(request.request_id, brief.model_dump(), list(engine.trace_log))

    # Nhật ký từng lượt gọi LLM, để B4.2 truy vấn chi phí bằng SQL thay vì phải
    # mở từng brief và tự cộng.
    try:
        # Dùng CÙNG cơ sở dữ liệu với repository của task. `UsageRepository()`
        # không tham số sẽ lấy kết nối dùng chung của tiến trình, nên khi phép
        # thử trỏ task sang cơ sở dữ liệu tạm thì nhật ký chi phí lại ghi vào
        # file thật — và phép thử im lặng thấy 0 dòng.
        UsageRepository(tasks().db).log_ledger(request.request_id, engine.state.ledger)
    except Exception:                            # noqa: BLE001 - ghi log không được làm hỏng kết quả
        pass

    # Gửi SAU khi đã ghi xong brief vào cơ sở dữ liệu. Nếu gửi trước, bên nhận
    # có thể gọi ngay `GET /v1/research/{id}/brief` và nhận 400 "vẫn đang chạy"
    # — một cuộc đua mà bên nhận không có cách nào thắng.
    _emit(EVENT_RESEARCH_COMPLETED, request.request_id,
          brief=brief.model_dump(), task=tasks().get(request.request_id) or {})


# ============================================================
# Endpoint
# ============================================================

# ============================================================
# Chuẩn hoá đầu vào cho API (đủ 5 chế độ A–E)
# ============================================================
# LỖI TÌM RA 27/11/2026: API đưa thẳng request vào engine mà KHÔNG qua
# InputNormalizer. Chỉ run_research.py (dòng lệnh) mới chuẩn hoá. Hệ quả đo
# được: gửi {"type": "file", "value": "...csv"} qua POST /v1/research thì file
# không hề được đọc (0 nguồn user_file), chế độ B không rút chủ đề, URL trùng
# không được khử — tức là mục tiêu G1 "5 chế độ đầu vào" chỉ đúng ở dòng lệnh,
# còn đường mà Module 2 và n8n thật sự dùng thì chỉ có 3 chế độ.

REPO_ROOT = pathlib.Path(__file__).resolve().parents[1]

# Thư mục mà API được phép đọc file theo ĐƯỜNG DẪN. Ngoài các thư mục này thì
# chỉ nhận NỘI DUNG file gửi kèm (trường "content"). Không giới hạn thì bất kỳ
# ai gọi được API đều đọc được mọi file trên máy chủ — kể cả module_1/.env có
# API key — vì nội dung file đi thẳng vào brief và vào prompt LLM.
DEFAULT_FILE_ROOTS = ("shared/mock_data", "module_1/data/uploads")


def _file_roots() -> list:
    raw = os.getenv("API_FILE_ROOTS")
    roots = [r.strip() for r in raw.split(";")] if raw else list(DEFAULT_FILE_ROOTS)
    return [(REPO_ROOT / r).resolve() for r in roots if r]


def _check_file_path(source: str) -> None:
    """Từ chối đường dẫn nằm ngoài API_FILE_ROOTS. Nội dung dán trực tiếp thì cho qua."""
    from module_1.services.file_parser import _LOOKS_LIKE_PATH

    if "\n" in source or len(source) > 400 or not _LOOKS_LIKE_PATH.search(source):
        return  # là nội dung file, không phải đường dẫn
    target = (REPO_ROOT / source).resolve()
    if not any(target == root or root in target.parents for root in _file_roots()):
        raise HTTPException(
            status_code=422,
            detail=(f"Không được đọc file ngoài thư mục cho phép "
                    f"({', '.join(DEFAULT_FILE_ROOTS)}; đổi bằng API_FILE_ROOTS). "
                    f"Gửi NỘI DUNG file trong trường 'content' thay cho đường dẫn."),
        )


def prepare_request(request: ResearchRequest) -> ResearchRequest:
    """
    Chạy InputNormalizer trên request gửi qua API.

    Bỏ qua nếu request đã được chuẩn hoá (có notes["normalizer"], ví dụ do
    run_research.py dựng): chuẩn hoá lần hai sẽ đọc khối tóm tắt của file như
    thể nó là một file CSV mới.
    """
    if (request.notes or {}).get("normalizer"):
        return request

    if not request.inputs:
        raise HTTPException(
            status_code=422,
            detail=("'inputs' đang rỗng — cần ít nhất một mục, ví dụ "
                    '[{"type": "keyword", "value": "robot hút bụi dưới 10 triệu"}]. '
                    "Trên trang /docs: chọn một ví dụ có sẵn ở ô 'Examples' phía trên "
                    "Request body."),
        )

    raw = []
    for item in request.inputs:
        if item.type == "file":
            _check_file_path(str(item.content or item.value or item.url or ""))
        raw.append(item.model_dump(exclude_none=True))

    llm = None
    if any(i.type == "text" for i in request.inputs):
        try:                          # chỉ chế độ B cần LLM; lỗi thì chuyển nguyên văn
            from module_1.llm import LLMProvider
            llm = LLMProvider()
        except Exception:             # noqa: BLE001
            llm = None

    from module_1.services.normalizer import InputNormalizer

    normalized, report = InputNormalizer.normalize_with_report(
        raw, goal=request.goal, max_sources=request.budget.max_sources,
        max_cost_usd=request.budget.max_llm_cost_usd, lang=request.lang,
        llm=llm, request_id=request.request_id, verbose=False,
    )
    if not normalized.inputs:
        raise HTTPException(
            status_code=422,
            detail="Không còn đầu vào nào dùng được sau khi chuẩn hoá: "
                   + ("; ".join(report.warnings) or "kiểm tra lại type/url/content"),
        )
    # Normalizer dựng request mới với mặc định — giữ lại những gì client đã khai
    normalized.allow_web_research = request.allow_web_research
    normalized.notes = {**(request.notes or {}), **normalized.notes}
    if llm is not None and report.llm_calls:
        normalized.notes["normalizer"]["llm"] = llm.cost_report()
    return normalized


# Mọi endpoint nghiệp vụ khai đường dẫn TƯƠNG ĐỐI trên router này. Router được
# gắn hai lần ở cuối file: một lần dưới `/v1` (bản chính thức, có trong
# OpenAPI) và một lần không tiền tố (bản cũ, giữ cho client đang tích hợp).
api = APIRouter(tags=["Nghiên cứu"])


@api.post(
    "/research",
    summary="Gửi yêu cầu nghiên cứu (bất đồng bộ)",
    dependencies=[Depends(require_api_key)],
)
async def create_research(
    background_tasks: BackgroundTasks,
    # Ví dụ CHẠY ĐƯỢC cho trang /docs. Không có thì Swagger tự sinh ví dụ từ
    # schema với "inputs": [] và "request_id": "string" — người dùng bấm
    # Execute là nhận ngay 422. Đây chính là lần thử đầu tiên của người dùng
    # thật (27/11/2026).
    request: ResearchRequest = Body(..., openapi_examples={
        "C_tu_khoa": {
            "summary": "C. Từ khoá (nhanh nhất)",
            "value": {"request_id": "demo_c_1",
                      "inputs": [{"type": "keyword", "value": "robot hút bụi dưới 10 triệu"}],
                      "budget": {"max_sources": 8, "max_llm_cost_usd": 0.05}},
        },
        "A_url": {
            "summary": "A. URL trang sản phẩm",
            "value": {"request_id": "demo_a_1",
                      "inputs": [{"type": "url", "role": "product_page",
                                  "url": "https://www.thegioididong.com/dtdd/iphone-16"}],
                      "budget": {"max_sources": 8, "max_llm_cost_usd": 0.05}},
        },
        "B_van_ban": {
            "summary": "B. Văn bản trải nghiệm người dùng",
            "value": {"request_id": "demo_b_1",
                      "inputs": [{"type": "text", "role": "user_experience",
                                  "content": "Mình làm văn phòng, ngồi 8 tiếng mỗi ngày. Mua ghế "
                                             "3 triệu được 3 tháng thì đệm xẹp hẳn, ngồi lâu mỏi "
                                             "lưng dưới. Tay vịn lỏng. Muốn đổi sang loại có đỡ "
                                             "thắt lưng chỉnh được, ngân sách dưới 5 triệu."}],
                      "budget": {"max_sources": 8, "max_llm_cost_usd": 0.05}},
        },
        "D_file": {
            "summary": "D. File CSV mẫu",
            "value": {"request_id": "demo_d_1",
                      "inputs": [{"type": "file",
                                  "value": "shared/mock_data/input_file_sample.csv"}],
                      "budget": {"max_sources": 8, "max_llm_cost_usd": 0.05}},
        },
        "E_ket_hop": {
            "summary": "E. Kết hợp URL + trải nghiệm + từ khoá",
            "value": {"request_id": "demo_e_1",
                      "inputs": [
                          {"type": "url", "role": "product_page",
                           "url": "https://www.thegioididong.com/dtdd/iphone-16"},
                          {"type": "text", "role": "user_experience",
                           "content": "Điện thoại cũ dùng 2 năm pin tụt rất nhanh, sáng đầy "
                                      "mà chiều phải sạc."},
                          {"type": "keyword", "value": "điện thoại pin trâu dưới 25 triệu"}],
                      "budget": {"max_sources": 10, "max_llm_cost_usd": 0.05}},
        },
    }),
):
    """
    Nhận yêu cầu rồi chạy ở nền. Trả về ngay `request_id` để poll trạng thái.

    `request_id` trùng với một task đang chạy sẽ bị từ chối (409) thay vì đè mất
    bản ghi cũ.

    Nhận đủ 5 chế độ đầu vào: `url`, `text`, `keyword`, `file` (gửi NỘI DUNG
    CSV/JSON trong `content`, hoặc đường dẫn nằm trong `API_FILE_ROOTS`), và
    kết hợp. Request được chuẩn hoá (đọc file, khử trùng lặp URL, xếp trọng
    số nguồn) trước khi chạy.
    """
    if tasks().exists(request.request_id):
        raise HTTPException(
            status_code=409,
            detail=(f"request_id '{request.request_id}' đã tồn tại. Dùng id khác, "
                    f"hoặc xoá bằng DELETE /v1/research/{request.request_id}."),
        )
    # Chạy trong threadpool: chế độ B gọi LLM (1–3 giây) và đọc file — làm
    # thẳng trong hàm async là chặn event loop, mọi request khác (kể cả
    # dashboard đang poll) phải chờ theo.
    from starlette.concurrency import run_in_threadpool
    request = await run_in_threadpool(prepare_request, request)
    try:
        tasks().create(
            request.request_id,
            request=request.model_dump(),
            logs=["Đã nhận yêu cầu nghiên cứu", "Đang phân bổ sub-agents..."],
        )
    except TaskAlreadyExists:
        existing = tasks().get(request.request_id) or {}
        raise HTTPException(
            status_code=409,
            detail=(
                f"request_id '{request.request_id}' đã tồn tại "
                f"(trạng thái: {existing.get('status')}). Dùng id khác, hoặc xoá bằng "
                f"DELETE /research/{request.request_id}."
            ),
        )

    background_tasks.add_task(execute_research_task, request)
    return {
        "message": "Research task started",
        "request_id": request.request_id,
        "status": STATUS_PROCESSING,
        "check_status_url": f"{API_PREFIX}/research/{request.request_id}",
        "brief_url": f"{API_PREFIX}/research/{request.request_id}/brief",
    }


@api.get(
    "/research",
    summary="Danh sách yêu cầu nghiên cứu (cho dashboard B3.4)",
    dependencies=[Depends(require_api_key)],
)
async def list_research(
    status: Optional[str] = Query(
        None, description=f"Lọc theo trạng thái: {', '.join(ALL_STATUSES)}"
    ),
    limit: int = Query(50, ge=1, le=500),
):
    """
    Một dòng cho mỗi yêu cầu, đã gộp sẵn thông tin brief (chủ đề, chi phí, G2,
    trạng thái duyệt) bằng một câu LEFT JOIN.

    Vì sao gộp sẵn thay vì để dashboard tự gọi: dashboard hiển thị 50 dòng, mỗi
    dòng cần chủ đề và chi phí. Không gộp thì nó phải gọi thêm 50 lượt
    `GET /v1/research/{id}/brief` và mỗi lượt tải về cả brief 20–60 KB chỉ để
    lấy một con số.

    `TaskRepository.list_tasks()` đã có từ B3.1 nhưng tới B3.4 vẫn KHÔNG có
    endpoint nào gọi nó — code chết. Giờ nó được dùng thật.
    """
    if status and status not in ALL_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"status không hợp lệ. Chọn: {', '.join(ALL_STATUSES)}",
        )
    rows = tasks().list_tasks(status=status, limit=limit)
    return {
        "total": sum(tasks().count_by_status().values()),
        "by_status": tasks().count_by_status(),
        "by_review_status": tasks().count_by_review_status(),
        "tasks": rows,
    }


@api.get(
    "/research/{research_id}",
    summary="Kiểm tra trạng thái & tiến độ",
    dependencies=[Depends(require_api_key)],
)
async def get_research_status(research_id: str):
    task = _get_task(research_id)
    return {
        "research_id": research_id,
        "status": task["status"],
        "progress": task["progress"],
        # Todo list cập nhật theo thời gian thực trong lúc đồ thị đang chạy (B2.1)
        "current_node": task.get("current_node"),
        "todos": task.get("todos") or [],
        "metrics": task.get("metrics") or {},
        "logs": task["logs"],
        "error": task.get("error"),
        "started_at": task.get("started_at"),
        "finished_at": task.get("finished_at"),
    }


@api.get(
    "/research/{research_id}/brief",
    summary="Lấy kết quả Content Brief (brief.v2)",
    # Khai response_model để OpenAPI công bố luôn cấu trúc brief. Thiếu dòng này
    # thì /openapi.json không có schema ContentBrief, và nhóm Module 2 không có
    # cách nào biết brief gồm những trường gì ngoài việc đọc code — trái với
    # mục tiêu G3 "API ổn định, có version, có OpenAPI spec".
    response_model=ContentBrief,
    dependencies=[Depends(require_api_key)],
)
async def get_research_brief(research_id: str):
    task = _get_task(research_id)

    if task["status"] == STATUS_FAILED:
        raise HTTPException(
            status_code=409,
            detail=f"Yêu cầu nghiên cứu đã thất bại: {task.get('error') or 'không rõ lý do'}",
        )
    if task["status"] != STATUS_COMPLETED:
        raise HTTPException(status_code=400, detail="Research task is still in progress")
    return task["brief"]


@api.delete(
    "/research/{research_id}",
    summary="Xoá một bản ghi nghiên cứu",
    dependencies=[Depends(require_api_key)],
)
async def delete_research(research_id: str):
    """
    Xoá bản ghi để dùng lại `request_id`. Task đang chạy thì không cho xoá, vì
    tiến trình nền vẫn sẽ ghi kết quả vào đúng id đó.
    """
    task = _get_task(research_id)
    if task["status"] == STATUS_PROCESSING:
        raise HTTPException(status_code=409,
                            detail="Task đang chạy, chờ xong rồi mới xoá được")
    tasks().delete(research_id)
    return {"deleted": research_id}


# ============================================================
# B3.3 — xem nhật ký gửi webhook
# ============================================================

@api.get(
    "/webhooks/deliveries",
    summary="Nhật ký gửi webhook — sự kiện nào chưa tới đích",
    dependencies=[Depends(require_api_key)],
)
async def list_webhook_deliveries(
    request_id: Optional[str] = Query(None, description="Lọc theo một yêu cầu"),
    event: Optional[str] = Query(None, description=f"Một trong: {', '.join(ALL_EVENTS)}"),
    only_failed: bool = Query(False, description="Chỉ lượt gửi THẤT BẠI (không "
                                                 "tính lượt bị bỏ qua vì webhook tắt)"),
    limit: int = Query(50, ge=1, le=500),
):
    """
    Vì sao endpoint này cần tồn tại: webhook thất bại là chuyện im lặng. Bên
    nhận đổi URL hay hết hạn token thì Module 1 vẫn chạy bình thường và không ai
    biết Module 2 đã không nhận được gì.
    """
    if event and event not in ALL_EVENTS:
        raise HTTPException(
            status_code=422,
            detail=f"event không hợp lệ. Chọn: {', '.join(ALL_EVENTS)}",
        )
    repo = WebhookRepository(tasks().db)
    return {
        "config": webhook().config.describe(),
        "stats": repo.stats(),
        "deliveries": repo.list_deliveries(request_id=request_id, event=event,
                                           only_failed=only_failed, limit=limit),
    }


@api.post(
    "/webhooks/test",
    summary="Gửi một sự kiện thử tới WEBHOOK_URL đang cấu hình",
    dependencies=[Depends(require_api_key)],
)
async def test_webhook(
    event: str = Query(EVENT_RESEARCH_COMPLETED,
                       description=f"Một trong: {', '.join(ALL_EVENTS)}"),
):
    """
    Kiểm tra cấu hình webhook mà không phải chạy cả một phiên nghiên cứu
    (70–86 giây và tốn tiền LLM).

    Gửi ĐỒNG BỘ vì người gọi đang chủ động chờ kết quả kiểm tra — trả về chi
    tiết từng lần thử để biết chính xác bên nhận trả về gì.
    """
    if event not in ALL_EVENTS:
        raise HTTPException(
            status_code=422,
            detail=f"event không hợp lệ. Chọn: {', '.join(ALL_EVENTS)}",
        )
    result = webhook().deliver(
        event, "rq_webhook_test",
        task={"status": STATUS_COMPLETED},
        brief={"brief_id": "br_test", "schema_version": "brief.v2",
               "topic": "Gói tin thử từ Module 1", "pain_points": [],
               "products": [], "outline": [], "gaps": [],
               "metadata": {"validation": {"passed": True,
                                           "coverage_after_pct": 100.0}}},
    )
    return result.to_dict()


# ============================================================
# B3.4 — Dashboard duyệt brief
# ============================================================
# Dashboard được CHÍNH API này phục vụ, không mở bằng file:// trên đĩa.
#
# Lý do: mở bằng file:// thì trang nằm ở origin "null", nên mọi lệnh fetch sang
# http://localhost:8000 là request chéo origin và bị trình duyệt chặn. Cách sửa
# thường thấy là bật CORS cho phép mọi origin — nhưng như vậy là mở API cho bất
# kỳ trang web nào người dùng đang mở cùng lúc, chỉ để tiện cho một file HTML
# của mình. Phục vụ từ cùng origin thì không cần CORS, và không phải nới lỏng
# bất cứ thứ gì.

DASHBOARD_FILE = pathlib.Path(__file__).resolve().parent / "dashboard" / "index.html"


@app.get("/dashboard", include_in_schema=False)
async def dashboard_page():
    """Trang dashboard. KHÔNG đòi API key — xác thực làm ở từng lệnh gọi API."""
    if not DASHBOARD_FILE.exists():
        raise HTTPException(
            status_code=404,
            detail=f"Chưa có file dashboard tại {DASHBOARD_FILE}",
        )
    # no-store: dashboard là file tĩnh nhưng đang còn sửa; cache lại thì sửa
    # xong tải lại trang vẫn thấy bản cũ và tưởng code không chạy.
    return FileResponse(DASHBOARD_FILE, media_type="text/html; charset=utf-8",
                        headers={"Cache-Control": "no-store"})


@app.get("/", include_in_schema=False)
async def root():
    """Mở thẳng gốc thì chuyển sang dashboard, không trả 404 khó hiểu."""
    return RedirectResponse(url="/dashboard")


@app.get("/health", summary="Health check")
async def health_check():
    """Không đòi API key — để công cụ giám sát gọi được."""
    repo = tasks()
    return {
        "status": "ok",
        "service": "module_1_research_insight",
        "api_version": app.version,
        "api_prefix": API_PREFIX,
        "brief_schema": ContentBrief.model_fields["schema_version"].default,
        "auth_required": bool(os.getenv("API_KEY")),
        "tasks": repo.count_by_status(),
        "briefs_by_review_status": repo.count_by_review_status(),
        # describe() KHÔNG bao giờ trả secret hay URL đầy đủ — chỉ host
        "webhook": webhook().config.describe(),
        "webhook_deliveries": WebhookRepository(repo.db).stats(),
        "storage": repo.db.stats(),
    }


def _get_task(research_id: str) -> Dict[str, Any]:
    task = tasks().get(research_id)
    if not task:
        raise HTTPException(status_code=404, detail="Research ID not found")
    return task


# ============================================================
# Gắn router — B3.3: phiên bản đường dẫn /v1
# ============================================================
# Mỗi router được gắn HAI lần:
#
#   1. Dưới `/v1` — bản chính thức, có trong `/openapi.json`. Mục tiêu G3 đòi
#      "API ổn định, có version": không có tiền tố thì lần đổi hợp đồng sau sẽ
#      phá client đang chạy, mà không có cách nào chạy song song hai phiên bản.
#   2. Không tiền tố, `include_in_schema=False` — bản CŨ. Trước B3.3 mọi đường
#      dẫn đều không có tiền tố và nhóm Module 2 đã nhận tài liệu đó, nên xoá
#      ngay là phá tích hợp của người khác để làm đẹp đường dẫn của mình. Ẩn
#      khỏi spec để client mới không dùng tiếp, và sẽ bỏ ở v2.
#
# `/health` KHÔNG có tiền tố: công cụ giám sát trỏ vào một đường dẫn cố định,
# và nó không phải hợp đồng dữ liệu nên không cần đánh phiên bản.

routes_brief.configure(get_repo=tasks, auth_dependency=require_api_key,
                       on_review=on_review_changed)

app.include_router(api, prefix=API_PREFIX)
app.include_router(routes_brief.router, prefix=API_PREFIX)

app.include_router(api, include_in_schema=False)
app.include_router(routes_brief.router, include_in_schema=False)


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.main
# ============================================================

def _self_test() -> int:
    import io
    import contextlib
    import json
    import pathlib
    import shutil
    import tempfile
    import time

    from fastapi.testclient import TestClient

    from module_1.llm import enable_utf8_console
    from module_1.storage.db import Database

    enable_utf8_console()

    # Cơ sở dữ liệu tạm cho phép thử — không chạm vào file dữ liệu thật
    tmpdir = pathlib.Path(tempfile.mkdtemp(prefix="m1_api_"))
    db_file = tmpdir / "api.sqlite3"
    test_db = Database(str(db_file), verbose=False)
    reset_tasks(TaskRepository(test_db))
    # Fact Collector cũng dùng cache SQLite; cho nó chạy trong RAM để phép thử
    # không mở thêm file cơ sở dữ liệu nào
    os.environ.setdefault("URL_CACHE", "memory")

    def clear_store() -> None:
        # Dọn CẢ nhật ký webhook: không dọn thì phép thử nhóm 20 đếm lẫn các
        # lượt "bỏ qua" do những nhóm trước sinh ra (lúc đó webhook còn tắt),
        # và con số nó khẳng định không còn là con số nó đo.
        db = tasks().db
        with db.write() as conn:
            conn.execute("DELETE FROM usage_log")
            conn.execute("DELETE FROM webhook_log")
            conn.execute("DELETE FROM review_log")
            conn.execute("DELETE FROM briefs")
            conn.execute("DELETE FROM research_tasks")

    def seed(request_id: str) -> None:
        """Tạo một task đang chạy, thay cho việc gán tay vào dict trước đây."""
        tasks().create(request_id)
    print("=" * 70)
    print("Kiểm tra API (module_1/main.py)")
    print("=" * 70)

    def body(request_id: str, **extra: Any) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "request_id": request_id,
            "inputs": [{"type": "keyword", "value": "ghế công thái học dưới 5 triệu"}],
            "budget": {"max_sources": 3, "max_llm_cost_usd": 0.1},
        }
        data.update(extra)
        return data

    def quiet_client() -> TestClient:
        return TestClient(app)

    def wait_terminal(client: TestClient, rid: str, timeout_s: float = 60) -> Dict[str, Any]:
        deadline = time.time() + timeout_s
        state: Dict[str, Any] = {}
        while time.time() < deadline:
            state = client.get(f"/research/{rid}").json()
            if state.get("status") in TERMINAL_STATUSES:
                return state
            time.sleep(0.2)
        return state

    # ---------- 1. /health ----------
    print("\n[1] /health trả thông tin dịch vụ, không đòi key")
    client = quiet_client()
    health = client.get("/health")
    print(f"    {health.status_code} {health.json()}")
    assert health.status_code == 200
    assert health.json()["brief_schema"] == "brief.v2"
    print("    -> OK")

    # ---------- 2. OpenAPI công bố schema brief ----------
    print("\n[2] /openapi.json công bố schema ContentBrief cho Module 2")
    schemas = sorted(client.get("/openapi.json").json()["components"]["schemas"])
    print(f"    {len(schemas)} schema: {', '.join(schemas[:6])}...")
    assert "ContentBrief" in schemas and "AudienceInsights" in schemas
    print("    -> OK")

    # ---------- 3. Luồng đủ: POST -> poll -> brief ----------
    print("\n[3] luồng đầy đủ POST -> poll -> lấy brief")
    clear_store()
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        post = client.post("/research", json=body("rq_api_ok"))
        status = wait_terminal(client, "rq_api_ok")
        brief = client.get("/research/rq_api_ok/brief")
    print(f"    POST   -> {post.status_code} {post.json()['status']}")
    print(f"    status -> {status['status']} (progress {status['progress']})")
    print(f"    brief  -> {brief.status_code} schema={brief.json()['schema_version']}")
    assert post.status_code == 200
    assert status["status"] == STATUS_COMPLETED, status.get("error")
    assert brief.status_code == 200
    assert brief.json()["schema_version"] == "brief.v2"
    assert "validation" in brief.json()["metadata"], "brief phải có báo cáo kiểm chứng B2.2"
    assert status["finished_at"] and status["started_at"]
    print("    -> OK")

    # ---------- 4. LỖI ĐÃ SỬA: engine sập -> FAILED, không treo ----------
    print("\n[4] engine sập -> trạng thái FAILED (trước đây treo mãi ở PROCESSING)")

    class _Boom(Exception):
        pass

    def _broken(request: ResearchRequest) -> None:
        raise _Boom("lỗi giả lập bên trong engine")

    clear_store()
    seed("rq_crash")
    # Gọi trực tiếp hàm nền: TestClient chạy background task đồng bộ và ném lỗi
    # ra ngoài, nên không mô phỏng đúng hành vi của uvicorn thật.
    #
    # Phải vá vào globals() của chính module đang chạy, KHÔNG phải vào
    # `module_1.main`. Khi chạy `python -m module_1.main`, Python nạp file này
    # hai lần: một lần thành `__main__` và một lần thành `module_1.main`, thành
    # hai đối tượng module riêng biệt. Vá sai cái thì `execute_research_task`
    # vẫn dùng engine thật và phép thử này im lặng không kiểm gì cả.
    class _BoomEngine:
        trace_log = ["đã chạy được 1 bước"]

        def __init__(self, request, **kwargs):
            pass

        def run(self):
            raise _Boom("lỗi giả lập bên trong engine")

    original = globals()["ResearchAgentEngine"]
    try:
        globals()["ResearchAgentEngine"] = _BoomEngine
        execute_research_task(ResearchRequest(**body("rq_crash")))
    finally:
        globals()["ResearchAgentEngine"] = original

    crashed = client.get("/research/rq_crash").json()
    print(f"    status  -> {crashed['status']} (progress {crashed['progress']})")
    print(f"    error   -> {crashed['error']}")
    assert crashed["status"] == STATUS_FAILED, "task sập PHẢI thành FAILED"
    assert "_Boom" in crashed["error"] and "lỗi giả lập" in crashed["error"]
    assert crashed["finished_at"], "task thất bại cũng phải có thời điểm kết thúc"

    bad_brief = client.get("/research/rq_crash/brief")
    print(f"    GET brief -> {bad_brief.status_code}: {bad_brief.json()['detail'][:70]}")
    assert bad_brief.status_code == 409, "lấy brief của task thất bại phải trả 409, không phải 400"
    print("    -> OK (Module 2 biết được là thất bại, không poll vô hạn)")

    # ---------- 5. LỖI ĐÃ SỬA: không cho ghi đè request_id ----------
    print("\n[5] request_id trùng -> 409, không đè mất bản ghi đang có")
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        first = client.post("/research", json=body("rq_dup"))
        wait_terminal(client, "rq_dup")
        second = client.post("/research", json=body("rq_dup"))
    print(f"    POST lần 1 -> {first.status_code}")
    print(f"    POST lần 2 -> {second.status_code}: {second.json()['detail'][:76]}")
    assert first.status_code == 200 and second.status_code == 409
    assert tasks().get("rq_dup")["status"] == STATUS_COMPLETED, "bản ghi cũ phải còn nguyên"
    print("    -> OK")

    # ---------- 6. DELETE để dùng lại id ----------
    print("\n[6] DELETE rồi POST lại cùng id -> được")
    deleted = client.delete("/research/rq_dup")
    with contextlib.redirect_stdout(io.StringIO()):
        again = client.post("/research", json=body("rq_dup"))
        wait_terminal(client, "rq_dup")
    print(f"    DELETE -> {deleted.status_code} {deleted.json()}")
    print(f"    POST lại -> {again.status_code}")
    assert deleted.status_code == 200 and again.status_code == 200
    print("    -> OK")

    # ---------- 7. Không xoá được task đang chạy ----------
    print("\n[7] không cho xoá task đang chạy")
    seed("rq_running")
    busy = client.delete("/research/rq_running")
    print(f"    DELETE -> {busy.status_code}: {busy.json()['detail'][:60]}")
    assert busy.status_code == 409
    print("    -> OK")

    # ---------- 8. 404 cho id không tồn tại ----------
    print("\n[8] id không tồn tại -> 404 ở cả hai endpoint")
    a = client.get("/research/khong-co-that")
    b = client.get("/research/khong-co-that/brief")
    print(f"    status -> {a.status_code} | brief -> {b.status_code}")
    assert a.status_code == 404 and b.status_code == 404
    print("    -> OK")

    # ---------- 9. LỖI ĐÃ SỬA: xác thực bằng API_KEY ----------
    print("\n[9] đặt API_KEY -> mọi endpoint trừ /health đòi X-API-Key")
    saved = os.environ.get("API_KEY")
    os.environ["API_KEY"] = "khoa-thu-nghiem"
    try:
        no_key = client.get("/research/rq_running")
        wrong = client.get("/research/rq_running", headers={"X-API-Key": "sai"})
        right = client.get("/research/rq_running", headers={"X-API-Key": "khoa-thu-nghiem"})
        still_open = client.get("/health")
        print(f"    không key -> {no_key.status_code} | key sai -> {wrong.status_code} "
              f"| key đúng -> {right.status_code} | /health -> {still_open.status_code}")
        assert no_key.status_code == 401 and wrong.status_code == 401
        assert right.status_code == 200
        assert still_open.status_code == 200, "/health phải mở cho công cụ giám sát"
        assert still_open.json()["auth_required"] is True
    finally:
        if saved is None:
            os.environ.pop("API_KEY", None)
        else:
            os.environ["API_KEY"] = saved
    print("    -> OK")

    # ---------- 10. Không đặt API_KEY -> mở ----------
    print("\n[10] không đặt API_KEY -> không chặn (giữ nguyên cách dùng cũ)")
    opened = client.get("/research/rq_running")
    print(f"    GET không key -> {opened.status_code} | "
          f"auth_required={client.get('/health').json()['auth_required']}")
    assert opened.status_code == 200
    print("    -> OK")

    # ---------- 12. B2.1: store được cập nhật SAU MỖI NODE, không chỉ lúc xong ----------
    print("\n[12] B2.1: store cập nhật sau mỗi node, không phải chỉ lúc xong")
    # TestClient chạy background task đồng bộ nên không poll được giữa lúc chạy.
    # Thay vào đó kiểm đúng cơ chế: callback mà execute_research_task tạo ra có
    # thật sự ghi vào RESEARCH_STORE trong khi task còn PROCESSING hay không.
    clear_store()
    seed("rq_live")
    observed: List[Dict[str, Any]] = []

    class _ProbeEngine:
        """Engine giả: gọi callback vài lần rồi xem store có đổi theo không."""

        trace_log = ["bước 1", "bước 2"]

        def __init__(self, request, **kwargs):
            self._cb = kwargs.get("on_progress")
            self._request = request

        def run(self):
            for idx, node in enumerate(("plan", "fact", "pain"), start=1):
                todos = [{"id": f"t{i}", "task": f"bước {i}",
                          "status": "done" if i <= idx else "pending", "note": ""}
                         for i in range(1, 8)]
                self._cb(node, {
                    "todos": todos,
                    "visited": ["plan", "fact", "pain"][:idx],
                    "skipped": [],
                    "metrics": {"pain_points": idx - 1, "cost_usd": 0.001 * idx},
                })
                # Đọc store NGAY, trong khi task vẫn đang PROCESSING
                snap = tasks().get("rq_live")
                observed.append({
                    "node": snap["current_node"],
                    "progress": snap["progress"],
                    "done": sum(1 for t in snap["todos"] if t["status"] == "done"),
                    "status": snap["status"],
                    "logs": len(snap["logs"]),
                })
            return ContentBrief(
                brief_id="br_probe", research_id=self._request.request_id,
                topic="probe", audience={"persona": "x"},
                metadata={"todos": [], "orchestrator": "langgraph"},
            )

    original_engine = globals()["ResearchAgentEngine"]
    try:
        globals()["ResearchAgentEngine"] = _ProbeEngine
        execute_research_task(ResearchRequest(**body("rq_live")))
    finally:
        globals()["ResearchAgentEngine"] = original_engine

    print(f"    {'node':<8}{'progress':<10}{'todo xong':<11}{'log':<6}trạng thái")
    for o in observed:
        print(f"    {str(o['node']):<8}{o['progress']:<10}{o['done']:<11}"
              f"{o['logs']:<6}{o['status']}")
    assert len(observed) == 3, "callback phải ghi store sau từng node"
    assert [o["progress"] for o in observed] == [14, 28, 42], \
        f"phần trăm phải tăng theo node, nhận {[o['progress'] for o in observed]}"
    assert [o["done"] for o in observed] == [1, 2, 3], "todo xong phải tăng dần"
    assert all(o["status"] == STATUS_PROCESSING for o in observed), \
        "những ảnh chụp này phải lấy TRONG LÚC task còn đang chạy"
    assert all(o["logs"] == 2 for o in observed), "log cũng phải cập nhật theo"
    after = client.get("/research/rq_live").json()
    print(f"    sau khi xong: {after['status']} | progress {after['progress']}")
    assert after["status"] == STATUS_COMPLETED and after["progress"] == 100
    print("    -> OK (trước B2.1, store chỉ được ghi 1 lần lúc nhận và 1 lần lúc xong)")

    # ---------- 13. B2.1: chạy thật qua graph -> API trả đủ 7 todo ----------
    print("\n[13] B2.1: chạy thật qua LangGraph -> API trả todo list và bản đồ node")
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        client.post("/research", json=body("rq_graph"))
        wait_terminal(client, "rq_graph")
    status13 = client.get("/research/rq_graph").json()
    brief13 = client.get("/research/rq_graph/brief").json()
    meta = brief13["metadata"]
    print(f"    todo API trả về : {len(status13['todos'])} mục")
    print(f"    orchestrator    : {meta['orchestrator']}")
    print(f"    node đã đi      : {meta['graph']['visited']}")
    print(f"    node bỏ qua     : {meta['graph']['skipped']}")
    print(f"    todo LangChain  : {len(meta['todos_langchain'])} mục, "
          f"trạng thái {sorted({t['status'] for t in meta['todos_langchain']})}")
    assert meta["orchestrator"] == "langgraph"
    assert len(status13["todos"]) == 7, f"phải có 7 todo, nhận {len(status13['todos'])}"
    assert meta["graph"]["visited"], "phải ghi lại các node đã đi"
    assert meta["todos_langchain"], "phải xuất todo theo hợp đồng LangChain"
    assert all(set(t) == {"content", "status"} for t in meta["todos_langchain"])
    # Request này chỉ có từ khoá, không có URL -> node fact phải bị bỏ qua
    assert "fact" in meta["graph"]["skipped"], \
        "request không có URL thì phải bỏ node fact"
    print("    -> OK (cạnh điều kiện hoạt động: bỏ node fact vì không có URL)")

    # ---------- 11. Đầu vào sai schema -> 422 ----------
    print("\n[11] body sai schema -> 422, không phải 500")
    bad = client.post("/research", json={"inputs": "không phải danh sách"})
    print(f"    POST -> {bad.status_code}")
    assert bad.status_code == 422
    print("    -> OK")

    # ---------- 17. B3.2: luồng duyệt brief ----------
    print("\n[17] B3.2: duyệt brief — chỉ brief đã duyệt mới giao cho Module 2")
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        client.post("/research", json=body("rq_rv"))
        wait_terminal(client, "rq_rv")

    state0 = client.get("/research/rq_rv/brief/review").json()
    print(f"    mới sinh ra      -> {state0['review_status']}")
    assert state0["review_status"] == "pending_review"

    # Module 2 chưa thấy brief nào vì chưa ai duyệt
    none_yet = client.get("/v1/briefs", params={"review_status": "approved"}).json()
    print(f"    Module 2 thấy    -> {len(none_yet)} brief (chưa ai duyệt)")
    assert none_yet == []

    rejected = client.post("/research/rq_rv/brief/reject",
                           json={"comment": "Thiếu giá của 1 sản phẩm",
                                 "reviewer": "duy"}).json()
    print(f"    sau khi từ chối  -> {rejected['review_status']} "
          f"by {rejected['reviewed_by']}: {rejected['review_comment']}")
    assert rejected["review_status"] == "rejected"
    assert rejected["from_status"] == "pending_review"

    approved = client.post("/research/rq_rv/brief/approve",
                           json={"comment": "Đã kiểm lại, dùng được",
                                 "reviewer": "bao"}).json()
    print(f"    sau khi duyệt    -> {approved['review_status']} "
          f"by {approved['reviewed_by']}")
    assert approved["review_status"] == "approved"

    visible = client.get("/v1/briefs", params={"review_status": "approved"}).json()
    print(f"    Module 2 thấy    -> {len(visible)} brief: "
          f"{visible[0]['brief_id']} (G2 {visible[0]['g2_coverage']}%)")
    assert len(visible) == 1 and visible[0]["request_id"] == "rq_rv"

    history = client.get("/research/rq_rv/brief/history").json()
    print(f"    lịch sử {len(history)} bước:")
    for h in history:
        print(f"      {h['from_status']} -> {h['to_status']} by {h['reviewer']}: "
              f"{h['comment']}")
    assert len(history) == 2
    print("    -> OK")

    print("\n[17b] từ chối KHÔNG kèm lý do -> 422")
    no_reason = client.post("/research/rq_rv/brief/reject", json={"reviewer": "x"})
    print(f"    {no_reason.status_code}: {no_reason.json()['detail'][:72]}")
    assert no_reason.status_code == 422
    assert client.get("/research/rq_rv/brief/review").json()["review_status"] == "approved", \
        "từ chối không hợp lệ thì không được đổi trạng thái"
    print("    -> OK (từ chối không nói vì sao thì không ai sửa được gì)")

    print("\n[17c] brief không đạt kiểm chứng -> KHÔNG duyệt được")
    bad_brief = dict(client.get("/research/rq_rv/brief").json())
    bad_brief["metadata"] = {**bad_brief["metadata"],
                             "validation": {"passed": False,
                                            "unsourced_remaining": 2,
                                            "coverage_after_pct": 83.3}}
    tasks().complete("rq_rv", bad_brief, [])
    blocked = client.post("/research/rq_rv/brief/approve",
                          json={"comment": "cứ duyệt đi", "reviewer": "bao"})
    print(f"    {blocked.status_code}: {blocked.json()['detail'][:96]}")
    assert blocked.status_code == 409
    assert "G2" in blocked.json()["detail"]
    print("    -> OK (duyệt qua là phá cam kết G2 với Module 2)")

    print("\n[17d] duyệt brief chưa tồn tại / task chưa xong -> lỗi đúng nguyên nhân")
    seed("rq_running_rv")
    busy = client.post("/research/rq_running_rv/brief/approve", json={"comment": "x"})
    missing = client.post("/research/khong-co-that/brief/approve", json={"comment": "x"})
    print(f"    task đang chạy -> {busy.status_code}: {busy.json()['detail'][:62]}")
    print(f"    id không có     -> {missing.status_code}")
    assert busy.status_code == 409 and missing.status_code == 404
    print("    -> OK")

    print("\n[17e] /v1/briefs/stats và review_status không hợp lệ")
    stats = client.get("/v1/briefs/stats").json()
    bad_filter = client.get("/v1/briefs", params={"review_status": "bay_bien"})
    print(f"    stats: {stats}")
    print(f"    lọc sai -> {bad_filter.status_code}")
    assert stats["total"] >= 1 and bad_filter.status_code == 422
    print("    -> OK")

    print("\n[17f] endpoint duyệt cũng phải qua xác thực khi bật API_KEY")
    saved_key = os.environ.get("API_KEY")
    os.environ["API_KEY"] = "khoa-duyet"
    try:
        no_key = client.post("/research/rq_rv/brief/approve", json={"comment": "x"})
        with_key = client.get("/v1/briefs",
                              headers={"X-API-Key": "khoa-duyet"})
        print(f"    approve không key -> {no_key.status_code} | "
              f"GET /v1/briefs có key -> {with_key.status_code}")
        assert no_key.status_code == 401 and with_key.status_code == 200
    finally:
        if saved_key is None:
            os.environ.pop("API_KEY", None)
        else:
            os.environ["API_KEY"] = saved_key
    print("    -> OK")

    # ---------- 14. B3.1: dữ liệu sống qua restart ----------
    print("\n[14] B3.1: brief vẫn còn sau khi 'restart' tiến trình")
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        client.post("/research", json=body("rq_persist"))
        wait_terminal(client, "rq_persist")
    before = client.get("/research/rq_persist/brief").json()

    # Mô phỏng restart: đóng kết nối, mở lại từ cùng file, dựng repository mới
    test_db.close()
    reopened = Database(str(db_file), verbose=False)
    reset_tasks(TaskRepository(reopened))
    after_restart = client.get("/research/rq_persist").json()
    brief_after = client.get("/research/rq_persist/brief").json()
    print(f"    trước restart: brief_id={before['brief_id']}")
    print(f"    sau  restart : status={after_restart['status']} "
          f"brief_id={brief_after['brief_id']} todo={len(after_restart['todos'])}")
    assert brief_after["brief_id"] == before["brief_id"]
    assert after_restart["status"] == STATUS_COMPLETED
    assert brief_after["metadata"]["validation"]["passed"] is True
    print("    -> OK (trước B3.1, restart là mất sạch brief đã trả tiền để sinh ra)")

    # ---------- 15. B3.1: /health báo số liệu lưu trữ ----------
    print("\n[15] /health báo số liệu lưu trữ")
    health15 = client.get("/health").json()
    print(f"    tasks  : {health15['tasks']}")
    print(f"    storage: { {k: v for k, v in health15['storage'].items() if k != 'path'} }")
    assert health15["storage"]["schema_version"] >= 1
    assert health15["storage"]["briefs"] >= 1
    assert health15["tasks"].get(STATUS_COMPLETED, 0) >= 1
    print("    -> OK")

    # ---------- 16. B3.1: nhật ký chi phí ghi được ----------
    print("\n[16] usage_log ghi lại từng lượt gọi LLM của phiên")
    usage = UsageRepository(reopened).total()
    by_agent = UsageRepository(reopened).cost_by_agent()
    print(f"    tổng: {usage['calls']} lượt gọi")
    for row in by_agent[:4]:
        print(f"      {str(row['agent']):<16} {row['calls']} lượt")
    assert usage["calls"] > 0, "phải ghi được nhật ký chi phí"
    print("    -> OK (B4.2 truy vấn chi phí bằng SQL thay vì mở từng brief)")

    # ---------- 18. B3.3: tiền tố /v1 và tương thích ngược ----------
    print("\n[18] B3.3: /v1 là đường dẫn chính thức, đường dẫn cũ vẫn chạy")
    reset_tasks(TaskRepository(reopened))
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        posted = client.post("/v1/research", json=body("rq_v1"))
        wait_terminal(client, "rq_v1")

    pairs = [
        ("GET status", f"/v1/research/rq_v1", "/research/rq_v1"),
        ("GET brief", "/v1/research/rq_v1/brief", "/research/rq_v1/brief"),
        ("GET review", "/v1/research/rq_v1/brief/review",
         "/research/rq_v1/brief/review"),
        ("GET briefs", "/v1/briefs", "/briefs"),
    ]
    print(f"    POST /v1/research -> {posted.status_code}, "
          f"check_status_url={posted.json()['check_status_url']}")
    print(f"    {'':<12}{'/v1 (chính thức)':<20}{'cũ (ẩn khỏi spec)'}")
    for label, new_path, old_path in pairs:
        a = client.get(new_path)
        b = client.get(old_path)
        print(f"    {label:<12}{a.status_code:<20}{b.status_code}")
        assert a.status_code == 200, f"{new_path} -> {a.status_code}"
        assert b.status_code == 200, (
            f"{old_path} -> {b.status_code}: đổi sang /v1 KHÔNG được phá client "
            f"đang tích hợp"
        )
        assert a.json() == b.json(), f"{new_path} và {old_path} phải trả cùng dữ liệu"
    assert posted.json()["check_status_url"].startswith("/v1/"), \
        "đường dẫn tự giới thiệu phải trỏ sang bản chính thức"
    print("    -> OK")

    print("\n[18b] OpenAPI chỉ công bố /v1 (ngoài /health)")
    spec = client.get("/openapi.json").json()
    unversioned = [p for p in spec["paths"] if not p.startswith("/v1")]
    print(f"    {len(spec['paths'])} đường dẫn · không có /v1: {unversioned}")
    assert unversioned == ["/health"], (
        f"chỉ /health được phép không có phiên bản, nhận {unversioned}"
    )
    assert "/v1/research" in spec["paths"]
    print("    -> OK (client mới không bị mời dùng đường dẫn sẽ bỏ)")

    # ---------- 19. B3.3: webhook research.completed ----------
    print("\n[19] B3.3: xong nghiên cứu -> gửi research.completed")
    from module_1.services.webhook import (
        EVENT_BRIEF_APPROVED,
        EVENT_BRIEF_REJECTED,
        EVENT_RESEARCH_COMPLETED,
        EVENT_RESEARCH_FAILED,
        WebhookConfig,
        WebhookDeliverer,
    )

    def mock_hook() -> WebhookDeliverer:
        """Bộ gửi chế độ mock: không ra mạng, vẫn ghi nhật ký vào SQLite."""
        return WebhookDeliverer(
            WebhookConfig(url="https://module2.test/hook", secret="s3cr3t",
                          mode="mock", verbose=False),
            base_url="http://localhost:8000",
            on_delivered=lambda result, payload: WebhookRepository(
                tasks().db).log(result),
        )

    clear_store()
    hook = mock_hook()
    reset_webhook(hook)
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            client.post("/v1/research", json=body("rq_hook"))
            wait_terminal(client, "rq_hook")
        events = [p["event"] for p in hook.sent]
        print(f"    sự kiện đã gửi: {events}")
        assert events == [EVENT_RESEARCH_COMPLETED], events
        sent = hook.sent[0]
        print(f"    request_id={sent['request_id']} · status={sent['status']}")
        print(f"    brief: {sent['brief']['brief_id']} · "
              f"G2 {sent['brief']['g2_coverage_pct']}% · "
              f"{sent['brief']['pain_point_count']} pain point")
        print(f"    links.brief={sent['links']['brief']}")
        assert sent["request_id"] == "rq_hook"
        assert sent["status"] == STATUS_COMPLETED, (
            "gửi TRƯỚC khi ghi xong brief thì bên nhận gọi lại sẽ nhận 400 — "
            "một cuộc đua bên nhận không thể thắng"
        )
        assert sent["brief"]["g2_coverage_pct"] == 100.0
        assert sent["links"]["brief"].endswith("/v1/research/rq_hook/brief")
        # Bên nhận gọi đúng đường dẫn trong payload thì phải lấy được brief
        fetched = client.get(sent["links"]["brief"].replace(
            "http://localhost:8000", ""))
        print(f"    gọi đúng links.brief -> {fetched.status_code}")
        assert fetched.status_code == 200, "links trong payload phải dùng được thật"
        print("    -> OK")

        # ---------- 20. Nhật ký gửi webhook ----------
        print("\n[20] B3.3: nhật ký gửi webhook đọc được qua API")
        log = client.get("/v1/webhooks/deliveries").json()
        print(f"    cấu hình: mode={log['config']['mode']} "
              f"signed={log['config']['signed']} host={log['config']['url_host']}")
        print(f"    thống kê: {log['stats']['delivered']}/{log['stats']['total']} "
              f"giao được, tỉ lệ {log['stats']['success_rate_pct']}%")
        print(f"    bản ghi: {[(d['event'], d['ok']) for d in log['deliveries']]}")
        assert log["stats"]["total"] == 1, (
            f"chỉ một sự kiện được gửi ở nhóm này, nhật ký có "
            f"{log['stats']['total']} — phép thử đang đếm lẫn nhóm khác"
        )
        assert log["stats"]["delivered"] == 1
        assert log["stats"]["success_rate_pct"] == 100.0
        assert log["deliveries"][0]["event"] == EVENT_RESEARCH_COMPLETED
        assert log["deliveries"][0]["ok"] is True
        assert log["deliveries"][0]["attempt_count"] == 1
        blob = json.dumps(log)
        assert "s3cr3t" not in blob, "NHẬT KÝ LỘ SECRET"
        assert "/hook" not in log["config"]["url_host"], "chỉ lộ host, không lộ đường dẫn"
        print("    -> OK (webhook thất bại là chuyện im lặng — phải xem được)")

        print("\n[20b] /health cũng báo trạng thái webhook mà KHÔNG lộ secret")
        h = client.get("/health").json()
        print(f"    webhook: {h['webhook']}")
        print(f"    deliveries: {h['webhook_deliveries']['delivered']} giao được")
        assert "s3cr3t" not in json.dumps(h), "/health LỘ SECRET"
        assert h["webhook"]["signed"] is True
        assert h["api_prefix"] == API_PREFIX
        print("    -> OK")

        # ---------- 21. brief.approved, không phải research.completed ----------
        print("\n[21] B3.3: duyệt brief -> brief.approved (sự kiện Module 2 chờ)")
        hook.sent.clear()
        approved = client.post("/v1/research/rq_hook/brief/approve",
                               json={"comment": "dùng được", "reviewer": "bao"})
        events = [p["event"] for p in hook.sent]
        print(f"    POST approve -> {approved.status_code} · sự kiện: {events}")
        assert approved.status_code == 200
        assert events == [EVENT_BRIEF_APPROVED], (
            f"duyệt phải sinh brief.approved, nhận {events}"
        )
        sent = hook.sent[0]
        print(f"    review trong payload: {sent['review']}")
        assert sent["review"]["review_status"] == "approved"
        assert sent["review"]["reviewed_by"] == "bao"
        assert sent["brief"]["brief_id"], "sự kiện duyệt phải mang theo tóm tắt brief"
        print("    -> OK (brief chưa duyệt không bao giờ chảy sang bước viết)")

        print("\n[21b] từ chối -> brief.rejected; từ chối KHÔNG hợp lệ -> không gửi gì")
        hook.sent.clear()
        client.post("/v1/research/rq_hook/brief/reject",
                    json={"comment": "giá sai", "reviewer": "duy"})
        after_reject = [p["event"] for p in hook.sent]
        hook.sent.clear()
        bad = client.post("/v1/research/rq_hook/brief/reject", json={"reviewer": "x"})
        after_bad = [p["event"] for p in hook.sent]
        print(f"    từ chối hợp lệ   -> {after_reject}")
        print(f"    thiếu lý do ({bad.status_code}) -> {after_bad or '(không gửi gì)'}")
        assert after_reject == [EVENT_BRIEF_REJECTED]
        assert bad.status_code == 422 and after_bad == [], \
            "request bị từ chối ở tầng xác thực đầu vào thì KHÔNG được sinh sự kiện"
        print("    -> OK")

        # ---------- 22. research.failed ----------
        print("\n[22] B3.3: task thất bại -> gửi research.failed kèm lý do")
        clear_store()
        hook.sent.clear()
        seed("rq_hook_fail")

        class _BoomEngine2:
            trace_log = ["đã chạy 1 bước"]

            def __init__(self, request, **kwargs):
                pass

            def run(self):
                raise RuntimeError("engine sập giả lập")

        original2 = globals()["ResearchAgentEngine"]
        try:
            globals()["ResearchAgentEngine"] = _BoomEngine2
            execute_research_task(ResearchRequest(**body("rq_hook_fail")))
        finally:
            globals()["ResearchAgentEngine"] = original2

        events = [p["event"] for p in hook.sent]
        print(f"    sự kiện: {events}")
        print(f"    error trong payload: {hook.sent[0]['error']}")
        assert events == [EVENT_RESEARCH_FAILED], events
        assert "engine sập giả lập" in hook.sent[0]["error"]
        assert "brief" not in hook.sent[0], "task thất bại thì không có brief để gửi"
        print("    -> OK (không có sự kiện này, bên nhận vẫn phải poll để biết dừng)")

        # ---------- 23. Webhook sập KHÔNG được làm task thất bại ----------
        print("\n[23] B3.3: webhook sập -> brief vẫn COMPLETED (nghiệp vụ không phụ thuộc)")

        class _DeadHook:
            config = WebhookConfig(mode="off", verbose=False)

            def deliver(self, *args, **kwargs):
                raise RuntimeError("bên nhận webhook sập hoàn toàn")

        clear_store()
        reset_webhook(_DeadHook())
        with contextlib.redirect_stdout(io.StringIO()):
            client.post("/v1/research", json=body("rq_hook_dead"))
            state = wait_terminal(client, "rq_hook_dead")
        got_brief = client.get("/v1/research/rq_hook_dead/brief")
        print(f"    task -> {state['status']} · GET brief -> {got_brief.status_code}")
        assert state["status"] == STATUS_COMPLETED, (
            "webhook lỗi KHÔNG được biến một brief đã chạy xong (và đã tốn tiền) "
            "thành task thất bại"
        )
        assert got_brief.status_code == 200
        print("    -> OK")

        # ---------- 24. Endpoint thử webhook ----------
        print("\n[24] B3.3: POST /v1/webhooks/test để kiểm cấu hình, không tốn tiền LLM")
        reset_webhook(mock_hook())
        test_ok = client.post("/v1/webhooks/test").json()
        test_bad = client.post("/v1/webhooks/test", params={"event": "khong.co.that"})
        print(f"    thử mặc định -> ok={test_ok['ok']} · event={test_ok['event']} "
              f"· {test_ok['payload_bytes']} byte")
        print(f"    event sai     -> {test_bad.status_code}")
        assert test_ok["ok"] is True and test_ok["event"] == EVENT_RESEARCH_COMPLETED
        assert test_bad.status_code == 422
        bad_filter = client.get("/v1/webhooks/deliveries",
                                params={"event": "khong.co.that"})
        assert bad_filter.status_code == 422
        print("    -> OK (một phiên thật mất 70–86 giây và tốn tiền)")

        print("\n[24b] endpoint webhook cũng phải qua xác thực khi bật API_KEY")
        saved_wh = os.environ.get("API_KEY")
        os.environ["API_KEY"] = "khoa-webhook"
        try:
            no_key = client.get("/v1/webhooks/deliveries")
            no_key_test = client.post("/v1/webhooks/test")
            with_key = client.get("/v1/webhooks/deliveries",
                                  headers={"X-API-Key": "khoa-webhook"})
            print(f"    deliveries không key -> {no_key.status_code} · "
                  f"test không key -> {no_key_test.status_code} · "
                  f"có key -> {with_key.status_code}")
            assert no_key.status_code == 401 and no_key_test.status_code == 401
            assert with_key.status_code == 200
        finally:
            if saved_wh is None:
                os.environ.pop("API_KEY", None)
            else:
                os.environ["API_KEY"] = saved_wh
        print("    -> OK (nhật ký webhook chứa thông tin vận hành, không để mở)")
    finally:
        reset_webhook(None)

    # ---------- 25. B3.4: endpoint danh sách cho dashboard ----------
    print("\n[25] B3.4: GET /v1/research trả danh sách đã gộp thông tin brief")
    clear_store()
    with contextlib.redirect_stdout(io.StringIO()):
        client.post("/v1/research", json=body("rq_list_1"))
        wait_terminal(client, "rq_list_1")
        client.post("/v1/research", json=body("rq_list_2"))
        wait_terminal(client, "rq_list_2")
    seed("rq_list_running")

    listed = client.get("/v1/research").json()
    print(f"    {len(listed['tasks'])} dòng · theo trạng thái {listed['by_status']}")
    row = next(t for t in listed["tasks"] if t["request_id"] == "rq_list_1")
    print(f"    một dòng: topic={str(row['topic'])[:34]!r} "
          f"cost={row['cost_usd']} G2={row['g2_coverage']} "
          f"review={row['review_status']}")
    assert len(listed["tasks"]) == 3
    # Gộp sẵn bằng LEFT JOIN: dashboard hiện 50 dòng mà không phải gọi thêm
    # 50 lượt GET brief, mỗi lượt tải 20–60 KB chỉ để lấy một con số.
    for field in ("topic", "cost_usd", "g2_coverage", "review_status", "progress"):
        assert field in row, f"thiếu trường '{field}' — dashboard sẽ phải gọi thêm API"
    assert row["topic"], "brief đã xong thì phải có chủ đề"
    assert row["review_status"] == "pending_review"

    running = client.get("/v1/research", params={"status": STATUS_PROCESSING}).json()
    bad_status = client.get("/v1/research", params={"status": "KHONG_CO"})
    print(f"    lọc PROCESSING -> {len(running['tasks'])} dòng · "
          f"status sai -> {bad_status.status_code}")
    assert len(running["tasks"]) == 1
    assert running["tasks"][0]["request_id"] == "rq_list_running"
    # Task chưa xong thì chưa có brief, nên các trường của brief phải là None
    assert running["tasks"][0]["topic"] is None
    assert bad_status.status_code == 422
    print("    -> OK (list_tasks() có từ B3.1 nhưng tới giờ là code chết)")

    # ---------- 26. B3.4: dashboard được API phục vụ ----------
    print("\n[26] B3.4: GET /dashboard trả trang HTML, / chuyển hướng sang đó")
    page = client.get("/dashboard")
    root = client.get("/", follow_redirects=False)
    print(f"    /dashboard -> {page.status_code} "
          f"{page.headers.get('content-type')} {len(page.content):,} byte")
    print(f"    /          -> {root.status_code} -> "
          f"{root.headers.get('location')}")
    assert page.status_code == 200, (
        f"{page.status_code}: thiếu file {DASHBOARD_FILE}"
    )
    assert "text/html" in page.headers.get("content-type", "")
    assert root.status_code in (307, 308) and root.headers["location"] == "/dashboard"
    # Phục vụ từ cùng origin nên KHÔNG cần CORS. Mở bằng file:// thì phải bật
    # CORS cho mọi origin, tức là mở API cho bất kỳ trang nào đang mở cùng lúc.
    assert not any("cors" in type(mw.cls).__name__.lower() or
                   "CORS" in str(mw.cls) for mw in app.user_middleware), \
        "không cần CORS khi dashboard cùng origin — đừng nới lỏng vô ích"
    assert "/dashboard" not in client.get("/openapi.json").json()["paths"], \
        "trang HTML không phải hợp đồng dữ liệu, không nên nằm trong spec"
    print("    -> OK")

    # ---------- 27. B3.4: dashboard chỉ gọi endpoint CÓ THẬT ----------
    print("\n[27] B3.4: mọi đường dẫn dashboard gọi đều tồn tại trong API")
    import re

    html = DASHBOARD_FILE.read_text(encoding="utf-8")

    # Dashboard dựng đường dẫn bằng cách NỐI CHUỖI:
    #     api("/v1/research/" + encodeURIComponent(id) + "/brief/review")
    #
    # Bản đầu của phép thử này chỉ bắt chuỗi ĐẦU TIÊN sau `api(`, nên nó kiểm
    # được "/v1/research/" rồi bỏ qua hẳn phần "/brief/review". Nó in ra 4 đường
    # dẫn và nói "mọi đường dẫn đều tồn tại" trong khi thực tế không hề nhìn
    # thấy 4 endpoint duyệt brief. Nay gom TOÀN BỘ biểu thức đối số thứ nhất.
    def extract_calls(source: str) -> List[str]:
        """Lấy biểu thức đối số thứ nhất của mỗi lệnh `api(...)`."""
        out: List[str] = []
        for match in re.finditer(r'\bapi\(', source):
            i = match.end()
            depth, arg = 1, []
            while i < len(source) and depth:
                ch = source[i]
                if ch in "([{":
                    depth += 1
                elif ch in ")]}":
                    depth -= 1
                    if depth == 0:
                        break
                elif ch == "," and depth == 1:
                    break            # hết đối số thứ nhất
                arg.append(ch)
                i += 1
            out.append("".join(arg).strip())
        return out

    def to_template(expr: str) -> str:
        """`"/a/" + f(x) + "/b"` -> `/a/{x}/b`. Mọi phần không phải chuỗi -> {x}."""
        parts, buf, in_str = [], [], False
        i = 0
        while i < len(expr):
            ch = expr[i]
            if ch == '"':
                if in_str:
                    parts.append("".join(buf))
                    buf = []
                in_str = not in_str
                i += 1
                continue
            if in_str:
                buf.append(ch)
            i += 1
        if not parts:
            return ""
        # Giữa hai chuỗi liên tiếp LUÔN có một biểu thức (nếu không thì tác giả
        # đã viết liền một chuỗi), nên chỗ đó luôn là một tham số đường dẫn.
        joined = "{x}".join(parts)
        if joined.endswith("/"):
            joined += "{x}"          # ".../research/" + id
        joined = re.sub(r"/{2,}", "/", joined.split("?")[0])
        return re.sub(r"/\{x\}/\{x\}/", "/{x}/", joined)

    spec_paths = set(client.get("/openapi.json").json()["paths"])

    def segments(path: str) -> List[str]:
        return [s for s in path.strip("/").split("/") if s]

    def resolve(template: str) -> str:
        """Khớp khuôn của dashboard với khuôn trong OpenAPI, theo từng đoạn."""
        want = segments(template)
        for candidate in sorted(spec_paths):
            have = segments(candidate)
            if len(have) != len(want):
                continue
            ok = True
            for a, b in zip(want, have):
                if a == b:
                    continue
                # `{x}` của dashboard khớp với tham số đường dẫn, HOẶC với một
                # đoạn cố định — vì dashboard nối cả biến giữ giá trị cố định
                # (ví dụ `action` nhận "approve"/"reject").
                if a == "{x}" and (b.startswith("{") or b.isidentifier()):
                    continue
                ok = False
                break
            if ok:
                return candidate
        return ""

    templates = sorted({t for t in (to_template(e) for e in extract_calls(html)) if t})
    print(f"    tìm thấy {len(extract_calls(html))} lệnh gọi, "
          f"{len(templates)} đường dẫn khác nhau")

    unknown = []
    for template in templates:
        hit = resolve(template)
        print(f"    {template:<44} -> {hit or 'KHÔNG TỒN TẠI'}")
        if not hit:
            unknown.append(template)

    # Chứng minh resolve() BIẾT NÓI KHÔNG. Thiếu phép kiểm này thì một hàm
    # resolve() luôn trả về giá trị thật sẽ làm cả nhóm phép thử thành vô nghĩa.
    negatives = {
        "/v1/khong-co-that": "endpoint không tồn tại",
        "/v1/research/{x}/brief/review/them": "thừa một đoạn",
        "/v2/research": "sai phiên bản",
        "/research/{x}/brief": "đường dẫn cũ, đã ẩn khỏi spec",
    }
    for path, why in negatives.items():
        assert resolve(path) == "", f"resolve() nhận sai '{path}' ({why})"
    print(f"    resolve() từ chối đúng {len(negatives)} đường dẫn sai")

    assert templates, "không tìm thấy lệnh gọi API nào — biểu thức tìm kiếm sai?"
    assert len(templates) >= 7, (
        f"chỉ bóc được {len(templates)} đường dẫn; dashboard gọi nhiều hơn thế, "
        f"nghĩa là bộ bóc tách đang bỏ sót và phép thử này không kiểm đủ"
    )
    # Những endpoint dashboard BẮT BUỘC phải dùng, để phép thử không xanh chỉ
    # vì bộ bóc tách bỏ sót hết
    must_use = {
        "/v1/research",
        "/v1/research/{research_id}",
        "/v1/research/{research_id}/brief",
        "/v1/research/{research_id}/brief/review",
        "/v1/research/{research_id}/brief/history",
        "/v1/research/{research_id}/brief/approve",
        "/health",
    }
    resolved = {resolve(t) for t in templates}
    missing = must_use - resolved
    assert not missing, f"dashboard chưa gọi những endpoint cốt lõi: {sorted(missing)}"
    assert not unknown, (
        f"dashboard gọi endpoint không tồn tại: {unknown}. Đây là lỗi im lặng: "
        f"trang vẫn mở được, chỉ là ô dữ liệu trống và không ai biết vì sao."
    )
    print("    -> OK")

    # ---------- 28. B3.4: dashboard chạy được khi không có mạng ----------
    print("\n[28] B3.4: không tải gì từ bên ngoài, không chèn dữ liệu bằng innerHTML")
    external = re.findall(r'(?:src|href)\s*=\s*"(https?://[^"]+)"', html)
    # Link cho người dùng bấm thì được; chỉ cấm TẢI TÀI NGUYÊN từ ngoài
    loaded = [u for u in re.findall(
        r'<(?:script|link|img)[^>]+(?:src|href)\s*=\s*"(https?://[^"]+)"', html)]
    print(f"    tài nguyên tải từ ngoài: {loaded or '(không có)'}")
    print(f"    liên kết http trong trang: {len(external)} (chỉ để bấm)")
    assert not loaded, (
        f"dashboard tải {loaded} từ internet — máy hội đồng có thể không có "
        f"mạng, và một trang trắng vì CDN chết là cách tệ nhất để mất điểm demo"
    )

    # Dữ liệu brief đến từ trang web agent cào về, tức là KHÔNG đáng tin. Gán
    # nó bằng innerHTML là mở đường cho mã chạy trong trang.
    risky = re.findall(r'innerHTML\s*=\s*[^";\n]*(?:\$\{|\+\s*\w)', html)
    print(f"    innerHTML có nội suy dữ liệu: {risky or '(không có)'}")
    assert not risky, f"dùng textContent thay vì innerHTML: {risky}"
    print("    -> OK")

    # ---------- 29. API nhận đủ 5 chế độ đầu vào ----------
    print("\n[29] API chuẩn hoá đầu vào: đọc file CSV, khử URL trùng, chặn đọc file lạ")
    clear_store()

    def run_one(rid: str, inputs: list) -> Dict[str, Any]:
        with contextlib.redirect_stdout(io.StringIO()):
            r = client.post("/v1/research", json={"request_id": rid, "inputs": inputs})
            if r.status_code != 200:
                return {"_status": r.status_code, "_detail": r.json().get("detail")}
            wait_terminal(client, rid)
        return client.get(f"/v1/research/{rid}/brief").json()

    csv_brief = run_one("rq_mode_d", [{"type": "file",
                                       "value": "shared/mock_data/input_file_sample.csv"}])
    kinds = csv_brief["metadata"]["evidence_by_kind"]
    norm = csv_brief["metadata"].get("normalizer") or {}
    print(f"    file CSV theo đường dẫn -> nguồn {kinds} · {norm.get('mode_label')}")
    assert kinds.get("user_file", 0) >= 1, (
        "API không đọc file CSV — trước 27/11/2026 chế độ D chỉ chạy ở dòng lệnh"
    )
    assert norm.get("files_parsed") == 1

    csv_text = pathlib.Path(REPO_ROOT / "shared/mock_data/input_file_sample.csv").read_text(
        encoding="utf-8")
    inline = run_one("rq_mode_d_inline", [{"type": "file", "content": csv_text}])
    print(f"    file CSV gửi nội dung  -> nguồn {inline['metadata']['evidence_by_kind']}")
    assert inline["metadata"]["evidence_by_kind"].get("user_file", 0) >= 1

    dup = run_one("rq_mode_e", [
        {"type": "url", "url": "https://shop.example.vn/ghe?utm_source=fb", "role": "product_page"},
        {"type": "url", "url": "https://shop.example.vn/ghe/", "role": "product_page"},
        {"type": "keyword", "value": "ghế công thái học"}])
    print(f"    2 URL trùng (utm, dấu /) -> khử {dup['metadata']['normalizer']['duplicates_removed']}")
    assert dup["metadata"]["normalizer"]["duplicates_removed"] == 1

    for path in ("module_1/.env", "../../Windows/win.ini", "C:/Users/Acer/.openclaw_gateway_token.txt"):
        bad = run_one(f"rq_lfi_{abs(hash(path)) % 1000}", [{"type": "file", "value": path}])
        print(f"    đọc '{path}' -> {bad.get('_status')}")
        assert bad.get("_status") == 422, f"API phải từ chối đọc {path}"
    print("    -> OK (đọc file ngoài thư mục cho phép = lộ .env có API key)")

    reopened.close()
    reset_tasks(None)
    shutil.rmtree(tmpdir, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ API ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
