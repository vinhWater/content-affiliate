"""
Endpoint duyệt brief — human-in-the-loop
=========================================
Bước B3.2.

README mục 4.6 và danh sách bàn giao mục 4.7 đều yêu cầu có người duyệt trước
khi brief đi sang Module 2. Lý do thực tế, không phải hình thức: hệ thống đã tự
chặn được nhiều loại sai (id nguồn bịa, giá nằm trong khối khuyến mãi, sản phẩm
trùng), nhưng có những thứ **chỉ người đọc mới phát hiện được** — ví dụ hai bản
Xiaomi vừa bị gộp thật ra là hai phiên bản khác nhau, hay một pain point có
nguồn hợp lệ nhưng không liên quan tới sản phẩm đang xét.

Vòng trạng thái::

    pending_review ──approve──> approved
         │  ▲                      │
         │  └──────approve─────────┘   (duyệt lại sau khi đổi ý)
         └──reject──> rejected ──approve──> approved

Hai quy tắc được đặt ra, cả hai đều có lý do:

1. **Từ chối phải kèm lý do.** Từ chối không nói vì sao thì không ai sửa được
   gì, và báo cáo đánh giá ở B4.2 cũng không trích dẫn được.
2. **Brief không đạt kiểm chứng thì không duyệt được.** Nếu
   `metadata.validation.passed` là `false` thì còn claim không có nguồn trong
   brief; duyệt nó nghĩa là phá cam kết G2. Phải sửa rồi chạy lại, không phải
   duyệt qua.

Module 2 lấy brief ở `GET /v1/briefs?review_status=approved`, nên brief chưa
duyệt không bao giờ chảy sang bước viết.
"""

from __future__ import annotations

import os
from typing import Any, Dict, List, Optional

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Query,
)
from pydantic import BaseModel, Field

from module_1.storage.repository import (
    REVIEW_APPROVED,
    REVIEW_PENDING,
    REVIEW_REJECTED,
    STATUS_COMPLETED,
    TaskRepository,
)

REVIEW_STATUSES = (REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED)


# ============================================================
# Khai báo kiểu cho OpenAPI (mục tiêu G3: API có spec rõ ràng)
# ============================================================

class ReviewAction(BaseModel):
    """Thân request khi duyệt hoặc từ chối một brief."""

    comment: str = Field(
        "", max_length=2000,
        description="Lý do. BẮT BUỘC khi từ chối — từ chối không nói vì sao thì "
                    "không ai sửa được gì.",
    )
    reviewer: str = Field(
        "", max_length=120,
        description="Ai duyệt. Để trống thì ghi 'unknown'.",
    )


class ReviewState(BaseModel):
    """Trạng thái duyệt hiện hành của một brief."""

    request_id: str
    brief_id: Optional[str] = None
    review_status: str
    review_comment: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    from_status: Optional[str] = Field(
        None, description="Trạng thái trước khi đổi, chỉ có trong phản hồi của approve/reject"
    )


class BriefSummary(BaseModel):
    """Một dòng trong danh sách brief — dùng cho dashboard B3.4 và cho Module 2."""

    brief_id: str
    request_id: str
    topic: Optional[str] = None
    schema_version: Optional[str] = None
    cost_usd: Optional[float] = None
    g2_coverage: Optional[float] = None
    review_status: str
    review_comment: Optional[str] = None
    reviewed_by: Optional[str] = None
    reviewed_at: Optional[str] = None
    created_at: Optional[str] = None


class ReviewHistoryEntry(BaseModel):
    from_status: Optional[str] = None
    to_status: str
    comment: Optional[str] = None
    reviewer: Optional[str] = None
    created_at: str


# ============================================================
# Router
# ============================================================

router = APIRouter(tags=["Duyệt brief (human-in-the-loop)"])

# `main.py` gán các hàm này vào lúc nạp, để router không phải tự biết cách lấy
# repository, cách xác thực, hay cách gửi webhook — nhờ vậy phép thử thay được
# cả ba.
_get_repo: Any = None
_auth_dep: Any = None
_on_review: Any = None


def configure(get_repo: Any, auth_dependency: Any = None,
              on_review: Any = None) -> None:
    """
    `main.py` gọi một lần khi khởi động.

    Args:
        on_review: `f(request_id, review_state) -> None`, gọi SAU khi đổi trạng
                   thái duyệt thành công. B3.3 dùng để gửi webhook
                   `brief.approved` / `brief.rejected`. Để `None` thì không gửi
                   gì — router vẫn chạy đủ chức năng của B3.2.
    """
    global _get_repo, _auth_dep, _on_review
    _get_repo = get_repo
    _auth_dep = auth_dependency
    _on_review = on_review


def repo() -> TaskRepository:
    if _get_repo is None:
        raise HTTPException(status_code=500,
                            detail="routes_brief chưa được configure()")
    return _get_repo()


def _auth(x_api_key: Optional[str] = Header(default=None)) -> None:
    """
    Chuyển tiếp sang hàm xác thực của `main.py` nếu có.

    Phải khai `Header(default=None)` chứ không phải `None`: thiếu `Header` thì
    FastAPI coi `x_api_key` là **query parameter** và không bao giờ đọc header
    `X-API-Key`, nên các endpoint duyệt lặng lẽ không được bảo vệ. Lỗi này lọt
    qua lần đầu và chỉ bị phép thử 17f bắt được.
    """
    if _auth_dep is not None:
        _auth_dep(x_api_key)


def _require_brief(request_id: str) -> Dict[str, Any]:
    """Lấy task kèm brief, hoặc báo lỗi đúng nguyên nhân."""
    task = repo().get(request_id)
    if task is None:
        raise HTTPException(status_code=404, detail="Research ID not found")
    if task.get("brief") is None:
        raise HTTPException(
            status_code=409,
            detail=(f"Chưa có brief cho '{request_id}' (trạng thái: "
                    f"{task.get('status')}). Chỉ brief của task {STATUS_COMPLETED} "
                    f"mới duyệt được."),
        )
    return task


def _set_review(request_id: str, status: str, action: ReviewAction) -> ReviewState:
    task = _require_brief(request_id)

    if status == REVIEW_REJECTED and not action.comment.strip():
        raise HTTPException(
            status_code=422,
            detail="Từ chối phải kèm 'comment' nêu lý do — không có lý do thì "
                   "không ai sửa được gì.",
        )

    if status == REVIEW_APPROVED:
        validation = ((task["brief"].get("metadata") or {}).get("validation") or {})
        if validation and validation.get("passed") is False:
            raise HTTPException(
                status_code=409,
                detail=(
                    "Brief không đạt kiểm chứng bằng chứng nên không duyệt được "
                    f"(còn {validation.get('unsourced_remaining', '?')} claim thiếu "
                    "nguồn, G2 sau khi dọn "
                    f"{validation.get('coverage_after_pct')}%). Phải sửa rồi chạy lại, "
                    "duyệt qua là phá cam kết G2 với Module 2."
                ),
            )

    record = repo().review(
        request_id, status,
        comment=action.comment.strip(),
        reviewer=action.reviewer.strip() or "unknown",
    )
    if record is None:                       # không xảy ra vì đã kiểm ở trên
        raise HTTPException(status_code=404, detail="Không tìm thấy brief")
    return ReviewState(**record)


def _notify(background_tasks: BackgroundTasks, request_id: str,
            state: ReviewState) -> None:
    """
    Đẩy sự kiện duyệt sang webhook (B3.3), ở TIẾN TRÌNH NỀN.

    Phải ở nền: một lượt gửi xấu nhất là `timeout_s * max_attempts` cộng thời
    gian backoff, khoảng 33 giây với cấu hình mặc định. Chặn người duyệt 33 giây
    vì bên nhận webhook đang sập là biến sự cố của người khác thành sự cố của
    mình. Người duyệt nhận phản hồi ngay; việc gửi diễn ra sau.
    """
    if _on_review is None:
        return
    background_tasks.add_task(_on_review, request_id, state.model_dump())


# ------------------------------------------------------------

@router.post(
    "/research/{research_id}/brief/approve",
    response_model=ReviewState,
    summary="Duyệt brief — chỉ brief đã duyệt mới giao cho Module 2",
)
async def approve_brief(research_id: str,
                        background_tasks: BackgroundTasks,
                        action: ReviewAction = ReviewAction(),
                        _: None = Depends(_auth)) -> ReviewState:
    state = _set_review(research_id, REVIEW_APPROVED, action)
    _notify(background_tasks, research_id, state)
    return state


@router.post(
    "/research/{research_id}/brief/reject",
    response_model=ReviewState,
    summary="Từ chối brief (bắt buộc nêu lý do trong 'comment')",
)
async def reject_brief(research_id: str,
                       background_tasks: BackgroundTasks,
                       action: ReviewAction = ReviewAction(),
                       _: None = Depends(_auth)) -> ReviewState:
    state = _set_review(research_id, REVIEW_REJECTED, action)
    _notify(background_tasks, research_id, state)
    return state


@router.get(
    "/research/{research_id}/brief/review",
    response_model=ReviewState,
    summary="Trạng thái duyệt hiện hành của một brief",
)
async def get_review(research_id: str, _: None = Depends(_auth)) -> ReviewState:
    _require_brief(research_id)
    state = repo().get_review(research_id)
    if state is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy brief")
    return ReviewState(request_id=research_id, **state)


@router.get(
    "/research/{research_id}/brief/history",
    response_model=List[ReviewHistoryEntry],
    summary="Lịch sử duyệt — ai đổi trạng thái gì, lúc nào, vì sao",
)
async def get_history(research_id: str,
                      _: None = Depends(_auth)) -> List[ReviewHistoryEntry]:
    _require_brief(research_id)
    return [ReviewHistoryEntry(**row) for row in repo().review_history(research_id)]


@router.get(
    # Đường dẫn khai TƯƠNG ĐỐI: `main.py` gắn router này vào `/v1`, nên endpoint
    # thật là `/v1/briefs` — đúng như trước B3.3. Viết sẵn "/v1/briefs" ở đây sẽ
    # thành "/v1/v1/briefs".
    "/briefs",
    response_model=List[BriefSummary],
    summary="Danh sách brief — Module 2 gọi với review_status=approved",
)
async def list_briefs(
    review_status: Optional[str] = Query(
        None, description=f"Lọc theo trạng thái duyệt: {', '.join(REVIEW_STATUSES)}"
    ),
    limit: int = Query(50, ge=1, le=500),
    _: None = Depends(_auth),
) -> List[BriefSummary]:
    if review_status and review_status not in REVIEW_STATUSES:
        raise HTTPException(
            status_code=422,
            detail=f"review_status không hợp lệ. Chọn: {', '.join(REVIEW_STATUSES)}",
        )
    rows = repo().list_briefs(review_status=review_status, limit=limit)
    return [BriefSummary(**row) for row in rows]


@router.get(
    "/briefs/stats",
    summary="Đếm brief theo trạng thái duyệt",
)
async def review_stats(_: None = Depends(_auth)) -> Dict[str, Any]:
    counts = repo().count_by_review_status()
    return {
        "by_review_status": counts,
        "total": sum(counts.values()),
        "approved_ready_for_module_2": counts.get(REVIEW_APPROVED, 0),
    }
