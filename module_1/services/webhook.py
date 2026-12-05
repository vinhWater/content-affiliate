"""
Webhook — đẩy sự kiện sang Module 2 (và sang n8n ở B4.3)
=========================================================
Bước B3.3.

Vì sao cần, không phải cho đẹp kiến trúc
-----------------------------------------
Trước bước này Module 2 chỉ có một cách biết brief đã xong: gọi
`GET /research/{id}` lặp lại cho tới khi thấy `COMPLETED`. Một brief chạy
70–86 giây (số đo thật ở B2.1), nên poll 2 giây một lần là khoảng 40 lượt gọi
rỗng cho mỗi brief, và Module 2 phải tự viết vòng lặp chờ. Webhook đảo chiều:
Module 1 gọi sang Module 2 đúng một lần khi có việc.

Bốn sự kiện, và lý do có đúng bốn
----------------------------------
* ``research.completed`` — nghiên cứu xong, brief đã có và đang chờ người duyệt.
  Người nhận điển hình là dashboard (B3.4) hoặc n8n (B4.3), **không phải** bước
  viết bài: brief chưa duyệt thì chưa được viết (quy tắc của B3.2).
* ``research.failed``   — thất bại. Không có sự kiện này thì bên nhận vẫn phải
  poll để biết mình đừng chờ nữa, tức là webhook chỉ giải quyết được nửa vấn đề.
* ``brief.approved``    — ĐÂY là sự kiện Module 2 chờ để bắt đầu viết.
* ``brief.rejected``    — để n8n báo lại cho người tạo yêu cầu.

Ký HMAC: ký ``timestamp.body``, không ký riêng body
---------------------------------------------------
Chỉ ký body thì chữ ký dùng lại được vô hạn: ai chặn được một request hợp lệ có
thể phát lại nó mãi mãi và bên nhận không phân biệt được. Ký kèm dấu thời gian
cho bên nhận quyền từ chối gói quá cũ (xem ``verify_signature(max_age_s=...)``).
Đây là cách GitHub và Stripe làm, và nó không tốn thêm gì.

So sánh bằng ``hmac.compare_digest`` chứ không phải ``==``: so sánh chuỗi thường
dừng ở byte đầu khác nhau nên thời gian chạy tiết lộ chữ ký đúng dài tới đâu.

Chính sách thử lại: thử lại lỗi của SERVER, không thử lại lỗi của PAYLOAD
-------------------------------------------------------------------------
* Thử lại: lỗi mạng, hết thời gian chờ, 5xx, 429, 408.
* KHÔNG thử lại các 4xx còn lại. 400/404/422 nghĩa là bên nhận đã đọc gói tin và
  từ chối nó; gửi lại y nguyên 3 lần chỉ là spam và làm chậm những sự kiện sau.
* 429 thì tôn trọng ``Retry-After`` nếu bên nhận khai.

Backoff có jitter: nhiều brief xong gần nhau mà dùng đúng cùng một khoảng chờ
thì chúng cùng thử lại một lúc, dồn tải vào đúng lúc bên nhận đang yếu.

Tự kiểm tra:  python -m module_1.services.webhook
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import random
import sys
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print

# ------------------------------------------------------------
# Tên sự kiện — hợp đồng với Module 2, đổi là phá tích hợp
# ------------------------------------------------------------
EVENT_RESEARCH_COMPLETED = "research.completed"
EVENT_RESEARCH_FAILED = "research.failed"
EVENT_BRIEF_APPROVED = "brief.approved"
EVENT_BRIEF_REJECTED = "brief.rejected"

ALL_EVENTS: Sequence[str] = (
    EVENT_RESEARCH_COMPLETED,
    EVENT_RESEARCH_FAILED,
    EVENT_BRIEF_APPROVED,
    EVENT_BRIEF_REJECTED,
)

# Phiên bản gói tin. Nằm trong payload để bên nhận biết mình đang đọc hợp đồng
# nào mà không phải đoán theo các trường có mặt.
PAYLOAD_VERSION = "webhook.v1"

# ------------------------------------------------------------
# Header
# ------------------------------------------------------------
HEADER_EVENT = "X-Module1-Event"
HEADER_EVENT_ID = "X-Module1-Event-Id"
HEADER_TIMESTAMP = "X-Module1-Timestamp"
HEADER_SIGNATURE = "X-Module1-Signature"
HEADER_ATTEMPT = "X-Module1-Delivery-Attempt"

SIGNATURE_PREFIX = "sha256="

#  Mã trạng thái đáng thử lại. Xem phần giải thích ở đầu file.
RETRY_STATUS_CODES = frozenset({408, 425, 429, 500, 502, 503, 504, 507, 509})

#  Trần thời gian chờ giữa hai lần thử. Không có trần thì max_retries lớn sẽ
#  giữ thread nền sống rất lâu.
MAX_BACKOFF_S = 30.0

#  Dấu thời gian cũ hơn mức này thì bên nhận nên từ chối (chống phát lại).
DEFAULT_MAX_AGE_S = 300


# ============================================================
# Ký và xác minh
# ============================================================

def sign_payload(secret: str, timestamp: str, body: bytes) -> str:
    """
    Chữ ký HMAC-SHA256 của ``timestamp.body``.

    Trả về dạng ``sha256=<hex>`` để header tự nói rõ thuật toán — đổi thuật toán
    về sau không phá được bên nhận đang kiểm đúng tiền tố.
    """
    message = timestamp.encode("utf-8") + b"." + body
    digest = hmac.new(secret.encode("utf-8"), message, hashlib.sha256).hexdigest()
    return SIGNATURE_PREFIX + digest


def verify_signature(
    secret: str,
    timestamp: str,
    body: bytes,
    signature: str,
    *,
    max_age_s: Optional[int] = DEFAULT_MAX_AGE_S,
) -> bool:
    """
    Kiểm chữ ký của một gói tin nhận được.

    Hàm này để **Module 2 sao chép sang code của mình**, và cũng chính là hàm mà
    phép thử ở cuối file dùng, nên nó không thể phân kỳ với bản đang chạy.

        >>> verify_signature(secret, ts, raw_body, request.headers["X-Module1-Signature"])

    `max_age_s=None` là bỏ kiểm tuổi gói tin. Chỉ nên dùng khi phát lại gói tin
    cũ có chủ ý (ví dụ chạy lại một flow n8n đã lưu).
    """
    if not secret or not signature or not timestamp:
        return False

    if max_age_s is not None:
        try:
            age = abs(time.time() - float(timestamp))
        except (TypeError, ValueError):
            return False
        if age > max_age_s:
            return False

    expected = sign_payload(secret, timestamp, body)
    # compare_digest: thời gian chạy không phụ thuộc chỗ hai chuỗi khác nhau
    return hmac.compare_digest(expected, signature)


# ============================================================
# Cấu hình
# ============================================================

@dataclass
class WebhookConfig:
    """Đọc từ biến môi trường; mọi trường đều có mặc định an toàn."""

    url: str = ""
    secret: str = ""
    mode: str = "live"            # live | mock | off
    events: Sequence[str] = ALL_EVENTS
    timeout_s: float = 10.0
    max_attempts: int = 3         # tổng số lần gửi, KỂ CẢ lần đầu
    backoff_base_s: float = 1.0
    include_brief: bool = False
    verbose: bool = True

    @classmethod
    def from_env(cls) -> "WebhookConfig":
        raw_events = (os.getenv("WEBHOOK_EVENTS") or "").strip()
        events = (
            tuple(e.strip() for e in raw_events.split(",") if e.strip())
            if raw_events else ALL_EVENTS
        )
        url = (os.getenv("WEBHOOK_URL") or "").strip()
        mode = (os.getenv("WEBHOOK_MODE") or "").strip().lower()
        if not mode:
            # Không khai URL thì mặc định TẮT, không phải "live nhưng lỗi".
            # Nhờ vậy ai chưa cấu hình gì cũng không thấy log lỗi mỗi phiên.
            mode = "live" if url else "off"
        return cls(
            url=url,
            secret=(os.getenv("WEBHOOK_SECRET") or "").strip(),
            mode=mode,
            events=events,
            timeout_s=_env_float("WEBHOOK_TIMEOUT_S", 10.0),
            max_attempts=max(1, int(_env_float("WEBHOOK_MAX_ATTEMPTS", 3))),
            backoff_base_s=_env_float("WEBHOOK_BACKOFF_BASE_S", 1.0),
            include_brief=(os.getenv("WEBHOOK_INCLUDE_BRIEF") or "").strip().lower()
            in ("1", "true", "yes", "on"),
            verbose=True,
        )

    @property
    def enabled(self) -> bool:
        if self.mode == "off":
            return False
        if self.mode == "mock":
            return True          # mock không cần URL
        return bool(self.url)

    def wants(self, event: str) -> bool:
        return event in self.events

    def describe(self) -> Dict[str, Any]:
        """Số liệu cho `/health` — KHÔNG bao giờ in secret hay URL đầy đủ."""
        return {
            "mode": self.mode,
            "enabled": self.enabled,
            "url_configured": bool(self.url),
            "url_host": _host_only(self.url),
            "signed": bool(self.secret),
            "events": list(self.events),
            "max_attempts": self.max_attempts,
            "include_brief": self.include_brief,
        }


def _env_float(name: str, default: float) -> float:
    raw = (os.getenv(name) or "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        return default


def _host_only(url: str) -> str:
    """Chỉ lấy host để log — URL webhook thường chứa token trong đường dẫn."""
    if not url:
        return ""
    try:
        from urllib.parse import urlparse

        parsed = urlparse(url)
        return parsed.netloc or ""
    except Exception:            # noqa: BLE001
        return ""


# ============================================================
# Kết quả gửi
# ============================================================

@dataclass
class DeliveryAttempt:
    attempt: int
    status_code: Optional[int] = None
    error: str = ""
    duration_ms: int = 0
    waited_s: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "attempt": self.attempt,
            "status_code": self.status_code,
            "error": self.error,
            "duration_ms": self.duration_ms,
            "waited_s": round(self.waited_s, 3),
        }


@dataclass
class DeliveryResult:
    event: str
    event_id: str
    request_id: str
    url_host: str = ""
    ok: bool = False
    skipped_reason: str = ""
    status_code: Optional[int] = None
    error: str = ""
    attempts: List[DeliveryAttempt] = field(default_factory=list)
    payload_bytes: int = 0

    @property
    def attempt_count(self) -> int:
        return len(self.attempts)

    @property
    def total_ms(self) -> int:
        return sum(a.duration_ms for a in self.attempts)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "event": self.event,
            "event_id": self.event_id,
            "request_id": self.request_id,
            "url_host": self.url_host,
            "ok": self.ok,
            "skipped_reason": self.skipped_reason,
            "status_code": self.status_code,
            "error": self.error,
            "attempts": [a.to_dict() for a in self.attempts],
            "attempt_count": self.attempt_count,
            "total_ms": self.total_ms,
            "payload_bytes": self.payload_bytes,
        }


# ============================================================
# Dựng payload
# ============================================================

def build_payload(
    event: str,
    request_id: str,
    *,
    brief: Optional[Dict[str, Any]] = None,
    task: Optional[Dict[str, Any]] = None,
    review: Optional[Dict[str, Any]] = None,
    base_url: str = "",
    include_brief: bool = False,
    event_id: str = "",
) -> Dict[str, Any]:
    """
    Gói tin gửi đi.

    Mặc định KHÔNG nhúng cả brief, mà gửi bản tóm tắt cộng đường dẫn để lấy bản
    đầy đủ. Lý do đo được: một brief đầy đủ là 20–60 KB JSON; nhân với số lần
    thử lại và với bản ghi nhật ký thì mỗi sự kiện phình lên vài trăm KB, trong
    khi bên nhận hầu như luôn cần gọi lại API để lấy dữ liệu mới nhất (brief có
    thể đã bị từ chối rồi sửa). Bật `WEBHOOK_INCLUDE_BRIEF=true` nếu bên nhận
    thật sự muốn tự chứa.
    """
    brief = brief or {}
    task = task or {}
    metadata = brief.get("metadata") or {}
    validation = metadata.get("validation") or {}
    usage = metadata.get("usage") or {}
    budget = metadata.get("budget") or {}

    payload: Dict[str, Any] = {
        "payload_version": PAYLOAD_VERSION,
        "event": event,
        "event_id": event_id or new_event_id(),
        "occurred_at": datetime.now(timezone.utc).isoformat(),
        "request_id": request_id,
        "status": task.get("status"),
        "links": {
            "status": f"{base_url}/v1/research/{request_id}",
            "brief": f"{base_url}/v1/research/{request_id}/brief",
            "review": f"{base_url}/v1/research/{request_id}/brief/review",
        },
    }

    if event == EVENT_RESEARCH_FAILED:
        payload["error"] = task.get("error") or "không rõ lý do"
        return payload

    if brief:
        payload["brief"] = {
            "brief_id": brief.get("brief_id"),
            "schema_version": brief.get("schema_version"),
            "topic": brief.get("topic"),
            "lang": brief.get("lang"),
            "pain_point_count": len(brief.get("pain_points") or []),
            "product_count": len(brief.get("products") or []),
            "outline_section_count": len(brief.get("outline") or []),
            "gap_count": len(brief.get("gaps") or []),
            # G2 là chỉ số then chốt của đề tài: bên nhận có thể tự đặt ngưỡng
            # và bỏ qua brief không đạt mà không cần tải cả brief về.
            "g2_coverage_pct": validation.get("coverage_after_pct"),
            "validation_passed": validation.get("passed"),
            "cost_usd": usage.get("cost_usd"),
            "stop_reason": budget.get("stop_reason"),
        }
        if include_brief:
            payload["brief_full"] = brief

    if review:
        payload["review"] = {
            "review_status": review.get("review_status"),
            "reviewed_by": review.get("reviewed_by"),
            "reviewed_at": review.get("reviewed_at"),
            "review_comment": review.get("review_comment"),
        }

    return payload


def new_event_id() -> str:
    return f"evt_{uuid.uuid4().hex[:16]}"


# ============================================================
# Gửi
# ============================================================

class WebhookDeliverer:
    """
    Gửi một sự kiện, có thử lại và backoff.

    Gọi hàm này ở **tiến trình nền**, không phải trong lúc xử lý request: tổng
    thời gian xấu nhất là `timeout_s * max_attempts` cộng thời gian chờ giữa các
    lần, với mặc định là khoảng 33 giây. Chặn một request HTTP lâu như vậy là
    biến webhook của mình thành sự cố của người gọi.
    """

    def __init__(
        self,
        config: Optional[WebhookConfig] = None,
        *,
        base_url: str = "",
        transport: Optional[Callable[..., Any]] = None,
        sleep: Optional[Callable[[float], None]] = None,
        on_delivered: Optional[Callable[[DeliveryResult, Dict[str, Any]], None]] = None,
    ):
        """
        Args:
            transport:    hàm gửi thật `f(url, content, headers, timeout) -> response`.
                          Tiêm vào để phép thử không cần mạng.
            sleep:        tiêm vào để phép thử không phải chờ backoff thật.
            on_delivered: gọi sau khi gửi xong (kể cả thất bại) — `main.py` dùng
                          để ghi nhật ký vào SQLite.
        """
        self.config = config or WebhookConfig.from_env()
        self.base_url = base_url.rstrip("/")
        self._transport = transport
        self._sleep = sleep or time.sleep
        self._on_delivered = on_delivered
        self.sent: List[Dict[str, Any]] = []        # chỉ dùng ở chế độ mock

    # ------------------------------------------------------------

    def deliver(
        self,
        event: str,
        request_id: str,
        *,
        brief: Optional[Dict[str, Any]] = None,
        task: Optional[Dict[str, Any]] = None,
        review: Optional[Dict[str, Any]] = None,
    ) -> DeliveryResult:
        """Gửi một sự kiện. KHÔNG bao giờ ném ngoại lệ ra ngoài."""
        cfg = self.config
        event_id = new_event_id()
        result = DeliveryResult(event=event, event_id=event_id,
                                request_id=request_id,
                                url_host=_host_only(cfg.url))

        if not cfg.enabled:
            result.skipped_reason = (
                "webhook tắt (WEBHOOK_MODE=off)" if cfg.mode == "off"
                else "chưa đặt WEBHOOK_URL"
            )
            return self._finish(result, {})
        if not cfg.wants(event):
            result.skipped_reason = f"sự kiện '{event}' không có trong WEBHOOK_EVENTS"
            return self._finish(result, {})

        payload = build_payload(
            event, request_id, brief=brief, task=task, review=review,
            base_url=self.base_url, include_brief=cfg.include_brief,
            event_id=event_id,
        )
        # Tuần tự hoá MỘT LẦN rồi gửi đúng những byte đó ở mọi lần thử: ký trên
        # bản này mà gửi bản khác (ví dụ serialise lại với thứ tự khoá khác) là
        # chữ ký sai, và lỗi đó rất khó tìm.
        body = json.dumps(payload, ensure_ascii=False, sort_keys=True).encode("utf-8")
        result.payload_bytes = len(body)

        if cfg.mode == "mock":
            self.sent.append(payload)
            result.ok = True
            result.status_code = 200
            result.attempts.append(DeliveryAttempt(attempt=1, status_code=200))
            if cfg.verbose:
                safe_print(f"  [Webhook][mock] {event} · {request_id} "
                           f"· {len(body)} byte")
            return self._finish(result, payload)

        for attempt in range(1, cfg.max_attempts + 1):
            record = self._attempt(attempt, body, event, event_id)
            result.attempts.append(record)
            result.status_code = record.status_code
            result.error = record.error

            if record.status_code is not None and 200 <= record.status_code < 300:
                result.ok = True
                result.error = ""
                if cfg.verbose:
                    safe_print(f"  [Webhook] {event} · {request_id} -> "
                               f"{record.status_code} (lần {attempt})")
                break

            retryable = self._should_retry(record.status_code)
            last = attempt >= cfg.max_attempts

            if cfg.verbose:
                why = record.error or f"HTTP {record.status_code}"
                verdict = ("thử lại" if retryable and not last
                           else "không thử lại" if not retryable else "hết lượt")
                safe_print(f"  [Webhook] {event} lần {attempt}/{cfg.max_attempts} "
                           f"thất bại: {why} — {verdict}")

            if last or not retryable:
                if not retryable and record.status_code is not None:
                    result.error = (
                        f"HTTP {record.status_code} — bên nhận từ chối gói tin, "
                        f"không thử lại"
                    )
                break

            wait = self._backoff(attempt, record)
            record.waited_s = wait
            self._sleep(wait)

        return self._finish(result, payload)

    # ------------------------------------------------------------

    def _attempt(self, attempt: int, body: bytes, event: str,
                 event_id: str) -> DeliveryAttempt:
        cfg = self.config
        timestamp = str(int(time.time()))
        headers = {
            "Content-Type": "application/json; charset=utf-8",
            "User-Agent": "module1-research-insight/1.2",
            HEADER_EVENT: event,
            HEADER_EVENT_ID: event_id,
            HEADER_TIMESTAMP: timestamp,
            HEADER_ATTEMPT: str(attempt),
        }
        if cfg.secret:
            headers[HEADER_SIGNATURE] = sign_payload(cfg.secret, timestamp, body)

        started = time.perf_counter()
        try:
            response = self._send(cfg.url, body, headers, cfg.timeout_s)
            took = int((time.perf_counter() - started) * 1000)
            record = DeliveryAttempt(attempt=attempt,
                                     status_code=int(response.status_code),
                                     duration_ms=took)
            # Giữ lại Retry-After để bước backoff dùng
            retry_after = getattr(response, "headers", {}) or {}
            try:
                value = retry_after.get("Retry-After") or retry_after.get("retry-after")
            except AttributeError:
                value = None
            if value:
                record.error = ""
                setattr(record, "retry_after", value)
            return record
        except BaseException as exc:          # noqa: BLE001 - lỗi mạng đủ loại
            took = int((time.perf_counter() - started) * 1000)
            return DeliveryAttempt(attempt=attempt, status_code=None,
                                   error=f"{type(exc).__name__}: {exc}",
                                   duration_ms=took)

    def _send(self, url: str, body: bytes, headers: Dict[str, str],
              timeout: float) -> Any:
        if self._transport is not None:
            return self._transport(url=url, content=body, headers=headers,
                                   timeout=timeout)
        import httpx

        return httpx.post(url, content=body, headers=headers, timeout=timeout)

    def _should_retry(self, status_code: Optional[int]) -> bool:
        """None là lỗi mạng -> thử lại. Xem phần giải thích ở đầu file."""
        if status_code is None:
            return True
        return status_code in RETRY_STATUS_CODES

    def _backoff(self, attempt: int, record: DeliveryAttempt) -> float:
        """Luỹ thừa 2 cộng jitter, tôn trọng Retry-After nếu bên nhận khai."""
        hinted = getattr(record, "retry_after", None)
        if hinted:
            try:
                return min(float(hinted), MAX_BACKOFF_S)
            except (TypeError, ValueError):
                pass        # Retry-After dạng ngày HTTP: bỏ qua, dùng backoff thường
        base = self.config.backoff_base_s * (2 ** (attempt - 1))
        jitter = random.uniform(0, self.config.backoff_base_s)
        return min(base + jitter, MAX_BACKOFF_S)

    def _finish(self, result: DeliveryResult,
                payload: Dict[str, Any]) -> DeliveryResult:
        if self._on_delivered is not None:
            try:
                self._on_delivered(result, payload)
            except Exception:            # noqa: BLE001 - ghi log không được làm hỏng gì
                pass
        return result


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.services.webhook
# ============================================================

def _self_test() -> int:
    from module_1.llm import enable_utf8_console

    enable_utf8_console()

    class FakeResponse:
        def __init__(self, status_code: int, headers: Optional[Dict[str, str]] = None):
            self.status_code = status_code
            self.headers = headers or {}

    class Recorder:
        """Transport giả: trả về lần lượt các phản hồi đã nạp trước."""

        def __init__(self, *responses: Any):
            self.queue = list(responses)
            self.calls: List[Dict[str, Any]] = []

        def __call__(self, url, content, headers, timeout):
            self.calls.append({"url": url, "body": content,
                               "headers": dict(headers), "timeout": timeout})
            item = self.queue.pop(0) if self.queue else FakeResponse(200)
            if isinstance(item, BaseException):
                raise item
            return item

    waits: List[float] = []

    def fake_sleep(seconds: float) -> None:
        waits.append(seconds)

    def cfg(**kw: Any) -> WebhookConfig:
        base = dict(url="https://module2.example.vn/hooks/m1",
                    secret="bi-mat-dung-chung", mode="live",
                    backoff_base_s=0.01, verbose=False)
        base.update(kw)
        return WebhookConfig(**base)

    SAMPLE_BRIEF = {
        "brief_id": "br_abc123",
        "schema_version": "brief.v2",
        "topic": "Hướng dẫn chọn mua ghế công thái học dưới 5 triệu",
        "lang": "vi",
        "pain_points": [{"text": "mỏi lưng"}, {"text": "đệm xẹp"}],
        "products": [{"name": "Ghế X"}],
        "outline": [{"h2": "a"}, {"h2": "b"}, {"h2": "c"}],
        "gaps": ["chưa có giá"],
        "metadata": {
            "validation": {"passed": True, "coverage_after_pct": 100.0},
            "usage": {"cost_usd": 0.0129},
            "budget": {"stop_reason": "evidence_sufficient"},
        },
    }

    print("=" * 70)
    print("B3.3 — Kiểm tra Webhook")
    print("=" * 70)

    # ---------- 1. Ký và xác minh ----------
    print("\n[1] ký HMAC rồi xác minh lại được")
    secret = "bi-mat-dung-chung"
    body = b'{"event":"research.completed"}'
    ts = str(int(time.time()))
    sig = sign_payload(secret, ts, body)
    print(f"    chữ ký: {sig[:34]}... ({len(sig)} ký tự)")
    assert sig.startswith(SIGNATURE_PREFIX)
    assert len(sig) == len(SIGNATURE_PREFIX) + 64, "SHA256 hex phải 64 ký tự"
    assert verify_signature(secret, ts, body, sig) is True
    print("    -> OK")

    # ---------- 2. Mọi cách giả mạo đều bị bắt ----------
    print("\n[2] sai secret / sai body / sai dấu thời gian -> từ chối")
    checks = [
        ("secret sai", verify_signature("secret-khac", ts, body, sig)),
        ("body bị sửa", verify_signature(secret, ts, body + b" ", sig)),
        ("timestamp bị sửa", verify_signature(secret, str(int(ts) + 1), body, sig)),
        ("chữ ký rỗng", verify_signature(secret, ts, body, "")),
        ("chữ ký rác", verify_signature(secret, ts, body, "sha256=00")),
        ("không có secret", verify_signature("", ts, body, sig)),
    ]
    for name, ok in checks:
        print(f"    {name:<20} -> {'NHẬN (SAI!)' if ok else 'từ chối'}")
        assert ok is False, f"{name} phải bị từ chối"
    print("    -> OK")

    # ---------- 3. Chống phát lại ----------
    print("\n[3] gói tin quá cũ -> từ chối (chống phát lại)")
    old_ts = str(int(time.time()) - 3600)
    old_sig = sign_payload(secret, old_ts, body)
    fresh = verify_signature(secret, old_ts, body, old_sig, max_age_s=300)
    forever = verify_signature(secret, old_ts, body, old_sig, max_age_s=None)
    print(f"    chữ ký ĐÚNG nhưng 1 giờ trước, max_age=300s -> "
          f"{'nhận (SAI!)' if fresh else 'từ chối'}")
    print(f"    cùng gói tin với max_age=None               -> "
          f"{'nhận' if forever else 'từ chối (SAI!)'}")
    assert fresh is False, "ký đúng nhưng quá cũ vẫn phải từ chối"
    assert forever is True, "bỏ kiểm tuổi thì gói tin cũ phải nhận được"
    print("    -> OK (đây là lý do ký timestamp.body thay vì chỉ ký body)")

    # ---------- 4. Gửi thành công lần đầu ----------
    print("\n[4] bên nhận trả 200 -> gửi 1 lần, không thử lại")
    rec = Recorder(FakeResponse(200))
    waits.clear()
    deliverer = WebhookDeliverer(cfg(), base_url="http://localhost:8000",
                                 transport=rec, sleep=fake_sleep)
    res = deliverer.deliver(EVENT_RESEARCH_COMPLETED, "rq_1",
                            brief=SAMPLE_BRIEF, task={"status": "COMPLETED"})
    print(f"    ok={res.ok} · số lần gửi={res.attempt_count} · "
          f"HTTP {res.status_code} · {res.payload_bytes} byte")
    assert res.ok and res.attempt_count == 1 and not waits
    print("    -> OK")

    # ---------- 5. Gói tin gửi đi đúng hình dạng và ký được xác minh ----------
    print("\n[5] header và payload đúng hợp đồng, bên nhận xác minh được")
    call = rec.calls[0]
    headers = call["headers"]
    sent = json.loads(call["body"].decode("utf-8"))
    for key in (HEADER_EVENT, HEADER_EVENT_ID, HEADER_TIMESTAMP,
                HEADER_SIGNATURE, HEADER_ATTEMPT):
        print(f"    {key:<28}: {str(headers.get(key))[:46]}")
        assert headers.get(key), f"thiếu header {key}"
    assert headers[HEADER_EVENT] == EVENT_RESEARCH_COMPLETED
    # Bên nhận làm đúng việc nó phải làm, trên đúng những byte đã gửi
    assert verify_signature(secret, headers[HEADER_TIMESTAMP], call["body"],
                            headers[HEADER_SIGNATURE]) is True
    print(f"    payload_version={sent['payload_version']} · "
          f"event_id={sent['event_id']}")
    print(f"    brief: {sent['brief']['brief_id']} · G2 "
          f"{sent['brief']['g2_coverage_pct']}% · ${sent['brief']['cost_usd']}")
    print(f"    links.brief = {sent['links']['brief']}")
    assert sent["payload_version"] == PAYLOAD_VERSION
    assert sent["event_id"] == headers[HEADER_EVENT_ID], \
        "event_id trong header và trong payload phải trùng, để bên nhận khử trùng lặp"
    assert sent["brief"]["pain_point_count"] == 2
    assert sent["brief"]["g2_coverage_pct"] == 100.0
    assert sent["links"]["brief"].startswith("http://localhost:8000/v1/")
    assert "brief_full" not in sent, "mặc định KHÔNG nhúng cả brief"
    print("    -> OK")

    # ---------- 6. Thử lại khi 5xx rồi thành công ----------
    print("\n[6] 503 rồi 503 rồi 200 -> thử lại và cuối cùng thành công")
    rec = Recorder(FakeResponse(503), FakeResponse(503), FakeResponse(200))
    waits.clear()
    res = WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
        EVENT_BRIEF_APPROVED, "rq_2", brief=SAMPLE_BRIEF)
    print(f"    ok={res.ok} · số lần gửi={res.attempt_count} · "
          f"mã nhận được={[a.status_code for a in res.attempts]}")
    print(f"    khoảng chờ: {[round(w, 4) for w in waits]}")
    assert res.ok is True and res.attempt_count == 3
    assert len(waits) == 2, "chờ giữa các lần, không chờ sau lần cuối"
    assert waits[1] > waits[0], f"backoff phải tăng: {waits}"
    print("    -> OK")

    # ---------- 7. Lỗi mạng cũng thử lại ----------
    print("\n[7] lỗi mạng (ConnectError) -> thử lại")

    class ConnectError(Exception):
        pass

    rec = Recorder(ConnectError("không nối được tới host"), FakeResponse(200))
    waits.clear()
    res = WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_3")
    print(f"    lần 1: {res.attempts[0].error[:46]}")
    print(f"    lần 2: HTTP {res.attempts[1].status_code} · ok={res.ok}")
    assert res.ok is True and res.attempt_count == 2
    print("    -> OK")

    # ---------- 8. 4xx thì KHÔNG thử lại ----------
    print("\n[8] 400/404/422 -> KHÔNG thử lại (bên nhận đã từ chối gói tin)")
    for code in (400, 401, 404, 422):
        rec = Recorder(FakeResponse(code), FakeResponse(200))
        waits.clear()
        res = WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
            EVENT_RESEARCH_COMPLETED, "rq_4")
        print(f"    HTTP {code} -> gửi {res.attempt_count} lần, ok={res.ok}, "
              f"chờ {len(waits)} lần")
        assert res.attempt_count == 1, f"HTTP {code} không được thử lại"
        assert res.ok is False and not waits
        assert "không thử lại" in res.error
    print("    -> OK (gửi lại y nguyên gói tin bị từ chối chỉ là spam)")

    # ---------- 9. Hết lượt thử ----------
    print("\n[9] 500 mãi -> hết lượt, báo thất bại rõ ràng, không ném ngoại lệ")
    rec = Recorder(*[FakeResponse(500)] * 5)
    waits.clear()
    res = WebhookDeliverer(cfg(max_attempts=3), transport=rec,
                           sleep=fake_sleep).deliver(EVENT_RESEARCH_COMPLETED, "rq_5")
    print(f"    ok={res.ok} · gửi {res.attempt_count} lần · chờ {len(waits)} lần "
          f"· HTTP cuối {res.status_code}")
    assert res.ok is False and res.attempt_count == 3 and len(waits) == 2
    print("    -> OK")

    # ---------- 10. Tôn trọng Retry-After của 429 ----------
    print("\n[10] 429 kèm Retry-After -> chờ đúng số giây bên nhận yêu cầu")
    rec = Recorder(FakeResponse(429, {"Retry-After": "7"}), FakeResponse(200))
    waits.clear()
    res = WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_6")
    print(f"    chờ {waits} giây (backoff thường sẽ là ~0.01) · ok={res.ok}")
    assert res.ok is True and waits == [7.0], f"phải chờ 7 giây, nhận {waits}"
    print("    -> OK")

    print("\n[10b] Retry-After dạng ngày HTTP -> không sập, dùng backoff thường")
    rec = Recorder(FakeResponse(429, {"Retry-After": "Wed, 21 Oct 2026 07:28:00 GMT"}),
                   FakeResponse(200))
    waits.clear()
    res = WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_6b")
    print(f"    chờ {[round(w, 4) for w in waits]} · ok={res.ok}")
    assert res.ok is True and len(waits) == 1 and waits[0] < 1.0
    print("    -> OK")

    # ---------- 11. Backoff có trần ----------
    print("\n[11] backoff có trần, không chờ vô hạn")
    rec = Recorder(*[FakeResponse(503)] * 12)
    waits.clear()
    WebhookDeliverer(cfg(max_attempts=10, backoff_base_s=5.0), transport=rec,
                     sleep=fake_sleep).deliver(EVENT_RESEARCH_COMPLETED, "rq_7")
    print(f"    khoảng chờ: {[round(w, 1) for w in waits]}")
    print(f"    lớn nhất {max(waits):.1f}s (trần {MAX_BACKOFF_S}s)")
    assert max(waits) <= MAX_BACKOFF_S
    print("    -> OK")

    # ---------- 12. Tắt và lọc sự kiện ----------
    print("\n[12] WEBHOOK_MODE=off và lọc theo WEBHOOK_EVENTS")
    rec = Recorder(FakeResponse(200))
    off = WebhookDeliverer(cfg(mode="off"), transport=rec).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_8")
    print(f"    mode=off -> ok={off.ok}, bỏ qua vì: {off.skipped_reason}")
    assert off.ok is False and off.skipped_reason and not rec.calls

    only_approved = WebhookDeliverer(cfg(events=(EVENT_BRIEF_APPROVED,)),
                                     transport=rec)
    a = only_approved.deliver(EVENT_RESEARCH_COMPLETED, "rq_9")
    b = only_approved.deliver(EVENT_BRIEF_APPROVED, "rq_9", brief=SAMPLE_BRIEF)
    print(f"    chỉ đăng ký brief.approved: research.completed -> "
          f"bỏ qua ({a.skipped_reason[:34]}...) · brief.approved -> ok={b.ok}")
    assert a.ok is False and b.ok is True
    print("    -> OK")

    print("\n[12b] không đặt WEBHOOK_URL -> tự tắt, không báo lỗi mỗi phiên")
    saved = {k: os.environ.get(k) for k in ("WEBHOOK_URL", "WEBHOOK_MODE")}
    try:
        os.environ.pop("WEBHOOK_URL", None)
        os.environ.pop("WEBHOOK_MODE", None)
        auto = WebhookConfig.from_env()
        print(f"    mode={auto.mode} · enabled={auto.enabled}")
        assert auto.mode == "off" and auto.enabled is False
    finally:
        for k, v in saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
    print("    -> OK")

    # ---------- 13. Chế độ mock ----------
    print("\n[13] chế độ mock -> không ra mạng, vẫn kiểm được hình dạng payload")
    mock = WebhookDeliverer(cfg(mode="mock"))
    r = mock.deliver(EVENT_BRIEF_APPROVED, "rq_10", brief=SAMPLE_BRIEF,
                     review={"review_status": "approved", "reviewed_by": "bao"})
    print(f"    ok={r.ok} · đã ghi {len(mock.sent)} gói tin")
    print(f"    review trong payload: {mock.sent[0]['review']}")
    assert r.ok and len(mock.sent) == 1
    assert mock.sent[0]["review"]["reviewed_by"] == "bao"
    print("    -> OK (B4.3 chạy thử flow n8n không cần dựng server thật)")

    # ---------- 14. Sự kiện thất bại mang theo lý do ----------
    print("\n[14] research.failed mang theo lý do, không mang brief")
    mock = WebhookDeliverer(cfg(mode="mock"))
    mock.deliver(EVENT_RESEARCH_FAILED, "rq_11",
                 task={"status": "FAILED", "error": "LLMError: hết hạn mức"})
    sent = mock.sent[0]
    print(f"    status={sent['status']} · error={sent['error']}")
    assert sent["error"] == "LLMError: hết hạn mức"
    assert "brief" not in sent
    print("    -> OK (không có sự kiện này thì bên nhận vẫn phải poll)")

    # ---------- 15. include_brief ----------
    print("\n[15] WEBHOOK_INCLUDE_BRIEF=true -> nhúng cả brief")
    mock = WebhookDeliverer(cfg(mode="mock", include_brief=True))
    mock.deliver(EVENT_RESEARCH_COMPLETED, "rq_12", brief=SAMPLE_BRIEF)
    print(f"    có brief_full: {'brief_full' in mock.sent[0]} · "
          f"topic: {mock.sent[0]['brief_full']['topic'][:40]}")
    assert mock.sent[0]["brief_full"]["brief_id"] == "br_abc123"
    print("    -> OK")

    # ---------- 16. on_delivered luôn được gọi ----------
    print("\n[16] on_delivered được gọi cả khi thành công và khi thất bại")
    logged: List[DeliveryResult] = []
    rec = Recorder(FakeResponse(200))
    WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep,
                     on_delivered=lambda r, p: logged.append(r)).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_13")
    rec = Recorder(*[FakeResponse(500)] * 3)
    WebhookDeliverer(cfg(max_attempts=2), transport=rec, sleep=fake_sleep,
                     on_delivered=lambda r, p: logged.append(r)).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_14")
    WebhookDeliverer(cfg(mode="off"),
                     on_delivered=lambda r, p: logged.append(r)).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_15")
    print(f"    {len(logged)} bản ghi: "
          f"{[(x.request_id, x.ok, x.skipped_reason[:12]) for x in logged]}")
    assert len(logged) == 3, "cả trường hợp bỏ qua cũng phải ghi nhật ký"
    assert [x.ok for x in logged] == [True, False, False]
    print("    -> OK")

    print("\n[16b] on_delivered ném lỗi -> không làm hỏng việc gửi")
    rec = Recorder(FakeResponse(200))

    def boom(result, payload):
        raise RuntimeError("bảng nhật ký bị khoá")

    res = WebhookDeliverer(cfg(), transport=rec, on_delivered=boom).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_16")
    print(f"    gửi vẫn ok={res.ok} dù ghi nhật ký lỗi")
    assert res.ok is True
    print("    -> OK")

    # ---------- 17. describe() không lộ secret ----------
    print("\n[17] describe() cho /health KHÔNG lộ secret hay URL đầy đủ")
    info = cfg(url="https://module2.example.vn/hooks/token-rat-bi-mat").describe()
    print(f"    {info}")
    blob = json.dumps(info)
    assert "bi-mat-dung-chung" not in blob, "LỘ SECRET"
    assert "token-rat-bi-mat" not in blob, "LỘ TOKEN TRONG URL"
    assert info["url_host"] == "module2.example.vn"
    assert info["signed"] is True
    print("    -> OK")

    # ---------- 18. Không ký khi không có secret, nhưng vẫn gửi ----------
    print("\n[18] không đặt WEBHOOK_SECRET -> gửi không ký, có cảnh báo ở /health")
    rec = Recorder(FakeResponse(200))
    res = WebhookDeliverer(cfg(secret=""), transport=rec).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_17")
    print(f"    ok={res.ok} · có header chữ ký: "
          f"{HEADER_SIGNATURE in rec.calls[0]['headers']}")
    assert res.ok is True
    assert HEADER_SIGNATURE not in rec.calls[0]["headers"]
    assert cfg(secret="").describe()["signed"] is False
    print("    -> OK")

    # ---------- 19. Cùng những byte đã ký là những byte gửi đi ----------
    print("\n[19] mọi lần thử gửi ĐÚNG những byte đã ký")
    rec = Recorder(FakeResponse(503), FakeResponse(503), FakeResponse(200))
    waits.clear()
    WebhookDeliverer(cfg(), transport=rec, sleep=fake_sleep).deliver(
        EVENT_RESEARCH_COMPLETED, "rq_18", brief=SAMPLE_BRIEF)
    bodies = {c["body"] for c in rec.calls}
    print(f"    {len(rec.calls)} lần gửi · {len(bodies)} nội dung khác nhau")
    for c in rec.calls:
        assert verify_signature(secret, c["headers"][HEADER_TIMESTAMP],
                                c["body"], c["headers"][HEADER_SIGNATURE]), \
            f"lần {c['headers'][HEADER_ATTEMPT]} có chữ ký không khớp body"
    assert len(bodies) == 1, "thử lại phải gửi đúng gói tin cũ, không serialise lại"
    ids = {json.loads(c["body"])["event_id"] for c in rec.calls}
    assert len(ids) == 1, "event_id phải giữ nguyên qua các lần thử, để khử trùng lặp"
    print("    -> OK (ký bản này gửi bản khác là lỗi rất khó tìm)")

    # ---------- 20. Payload tuần tự hoá được và không phình ----------
    print("\n[20] payload gọn: không nhúng brief thì nhỏ hơn nhiều")
    small = len(json.dumps(build_payload(EVENT_RESEARCH_COMPLETED, "rq",
                                         brief=SAMPLE_BRIEF)).encode())
    big = len(json.dumps(build_payload(EVENT_RESEARCH_COMPLETED, "rq",
                                       brief=SAMPLE_BRIEF,
                                       include_brief=True)).encode())
    print(f"    tóm tắt {small} byte · nhúng cả brief {big} byte "
          f"({big / small:.1f} lần)")
    assert big > small
    print("    -> OK")

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ Webhook ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
