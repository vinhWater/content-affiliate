"""
Repository — lớp truy cập dữ liệu của Module 1
===============================================
Bước B3.1.

Tách khỏi `main.py` để đổi cơ sở dữ liệu về sau chỉ phải sửa file này. Đề cương
mục 6 gợi ý PostgreSQL + pgvector; khi đổi, `main.py` không phải thay một dòng
nào vì nó chỉ gọi qua các lớp ở đây.

Bốn repository, ứng với bốn bảng:

* `TaskRepository`   — vòng đời một yêu cầu nghiên cứu và brief của nó
* `UrlCacheRepository` / `SqliteURLCache` — cache trang đã cào, **dùng chung
  giữa các request**. Đây là phần tiết kiệm tiền thật: trước bước này, chạy lại
  cùng một URL ở phiên sau là cào lại và trả tiền LLM lại.
* `UsageRepository`  — nhật ký từng lượt gọi LLM, để B4.2 dựng báo cáo chi phí
  mà không phải mở từng brief.

Tự kiểm tra:  python -m module_1.storage.repository
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import asdict
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print
from module_1.storage.db import Database, shared_db

# Trạng thái của một yêu cầu nghiên cứu (giữ trùng với main.py)
STATUS_PROCESSING = "PROCESSING"
STATUS_COMPLETED = "COMPLETED"
STATUS_FAILED = "FAILED"
TERMINAL_STATUSES = (STATUS_COMPLETED, STATUS_FAILED)

# Trạng thái duyệt brief — dựng sẵn cho B3.2 (human-in-the-loop)
REVIEW_PENDING = "pending_review"
REVIEW_APPROVED = "approved"
REVIEW_REJECTED = "rejected"

# Cache trang mặc định sống 7 ngày. Giá và khuyến mãi đổi thường xuyên nên để
# dài hơn sẽ cho brief số liệu cũ; để ngắn hơn thì B4.1 (sinh 20 brief liên
# tiếp) mất tác dụng cache.
DEFAULT_CACHE_TTL_HOURS = 24 * 7

MAX_LOG_LINES = 400          # trần số dòng log lưu cho mỗi task


class TaskAlreadyExists(Exception):
    """Ném khi tạo task với `request_id` đã tồn tại."""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _loads(raw: Optional[str], default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return default


# ============================================================
# TaskRepository
# ============================================================

class TaskRepository:
    """
    Vòng đời một yêu cầu nghiên cứu: tạo → cập nhật tiến độ → xong hoặc thất bại.

        repo = TaskRepository()
        repo.create("rq_1", request_dict)
        repo.update_progress("rq_1", progress=42, node="pain", todos=[...])
        repo.complete("rq_1", brief_dict, logs)
        task = repo.get("rq_1")
    """

    def __init__(self, db: Optional[Database] = None):
        self.db = db or shared_db()

    # ---------- ghi ----------

    def create(self, request_id: str, request: Optional[Dict[str, Any]] = None,
               logs: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Tạo bản ghi mới. Ném `TaskAlreadyExists` nếu id đã có.

        Chống ghi đè bằng ràng buộc PRIMARY KEY của cơ sở dữ liệu, không phải
        bằng kiểm tra trong code — hai request đến cùng lúc thì kiểm tra trong
        code vẫn lọt, còn ràng buộc thì không.
        """
        import sqlite3

        try:
            with self.db.write() as conn:
                conn.execute(
                    "INSERT INTO research_tasks "
                    "(request_id, status, progress, request_json, logs_json, "
                    " todos_json, metrics_json, started_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, '[]', '{}', ?, ?)",
                    (request_id, STATUS_PROCESSING, 10,
                     json.dumps(request or {}, ensure_ascii=False),
                     json.dumps(logs or [], ensure_ascii=False),
                     _now(), _now()),
                )
        except sqlite3.IntegrityError as exc:
            raise TaskAlreadyExists(request_id) from exc

        return self.get(request_id) or {}

    def update_progress(
        self,
        request_id: str,
        *,
        progress: Optional[int] = None,
        node: Optional[str] = None,
        todos: Optional[List[Dict[str, Any]]] = None,
        metrics: Optional[Dict[str, Any]] = None,
        logs: Optional[List[str]] = None,
    ) -> bool:
        """
        Cập nhật tiến độ giữa lúc đang chạy (B2.1 gọi sau mỗi node).

        Chỉ cập nhật task còn ở `PROCESSING`: task đã xong hoặc đã thất bại thì
        một callback đến muộn không được phép ghi đè kết quả cuối.
        """
        sets, params = ["updated_at = ?"], [_now()]
        if progress is not None:
            sets.append("progress = ?")
            params.append(int(progress))
        if node is not None:
            sets.append("current_node = ?")
            params.append(node)
        if todos is not None:
            sets.append("todos_json = ?")
            params.append(json.dumps(todos, ensure_ascii=False))
        if metrics is not None:
            sets.append("metrics_json = ?")
            params.append(json.dumps(metrics, ensure_ascii=False))
        if logs is not None:
            sets.append("logs_json = ?")
            params.append(json.dumps(logs[-MAX_LOG_LINES:], ensure_ascii=False))

        params.extend([request_id, STATUS_PROCESSING])
        with self.db.write() as conn:
            cursor = conn.execute(
                f"UPDATE research_tasks SET {', '.join(sets)} "
                f"WHERE request_id = ? AND status = ?",
                tuple(params),
            )
        return cursor.rowcount > 0

    def complete(self, request_id: str, brief: Dict[str, Any],
                 logs: Optional[List[str]] = None) -> None:
        """Ghi brief và đóng task. Brief được lưu sang bảng riêng."""
        metadata = brief.get("metadata") or {}
        validation = metadata.get("validation") or {}
        usage = metadata.get("usage") or {}

        with self.db.write() as conn:
            conn.execute(
                "UPDATE research_tasks SET status = ?, progress = 100, "
                "current_node = 'finalize', error = NULL, logs_json = ?, "
                "finished_at = ?, updated_at = ? WHERE request_id = ?",
                (STATUS_COMPLETED,
                 json.dumps((logs or [])[-MAX_LOG_LINES:], ensure_ascii=False),
                 _now(), _now(), request_id),
            )
            conn.execute(
                "INSERT OR REPLACE INTO briefs "
                "(brief_id, request_id, schema_version, topic, cost_usd, "
                " g2_coverage, review_status, brief_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (brief.get("brief_id") or f"br_{request_id}", request_id,
                 brief.get("schema_version"), (brief.get("topic") or "")[:300],
                 float(usage.get("cost_usd") or 0.0),
                 float(validation.get("coverage_after_pct") or 0.0),
                 REVIEW_PENDING,
                 json.dumps(brief, ensure_ascii=False), _now()),
            )

    def fail(self, request_id: str, error: str, traceback_text: str = "",
             logs: Optional[List[str]] = None) -> None:
        """
        Đánh dấu thất bại. Đây là lỗi đã sửa ở bản trước của `main.py`: không có
        trạng thái này thì task treo vĩnh viễn ở PROCESSING và Module 2 poll
        vô hạn.
        """
        with self.db.write() as conn:
            conn.execute(
                "UPDATE research_tasks SET status = ?, progress = 100, error = ?, "
                "traceback = ?, logs_json = ?, finished_at = ?, updated_at = ? "
                "WHERE request_id = ?",
                (STATUS_FAILED, error[:1000], traceback_text[-2000:],
                 json.dumps((logs or [])[-MAX_LOG_LINES:], ensure_ascii=False),
                 _now(), _now(), request_id),
            )

    def delete(self, request_id: str) -> bool:
        with self.db.write() as conn:
            conn.execute("DELETE FROM briefs WHERE request_id = ?", (request_id,))
            cursor = conn.execute(
                "DELETE FROM research_tasks WHERE request_id = ?", (request_id,)
            )
        return cursor.rowcount > 0

    def set_review_status(self, request_id: str, status: str) -> bool:
        """Đổi trạng thái duyệt, không ghi chú. Giữ cho tương thích."""
        return self.review(request_id, status) is not None

    def review(self, request_id: str, status: str, comment: str = "",
               reviewer: str = "") -> Optional[Dict[str, Any]]:
        """
        Duyệt hoặc từ chối brief (B3.2).

        Ghi cả trạng thái hiện hành vào bảng `briefs` và một dòng vào
        `review_log`. Có lịch sử vì người duyệt đổi ý là chuyện thường, và luận
        văn cần dẫn được số liệu "bao nhiêu brief bị từ chối, vì lý do gì".

        Trả về bản ghi duyệt mới, hoặc `None` nếu không có brief nào cho
        `request_id` đó.
        """
        if status not in (REVIEW_PENDING, REVIEW_APPROVED, REVIEW_REJECTED):
            raise ValueError(f"trạng thái duyệt không hợp lệ: {status}")

        row = self.db.query_one(
            "SELECT brief_id, review_status FROM briefs WHERE request_id = ?",
            (request_id,),
        )
        if row is None:
            return None

        stamp = _now()
        with self.db.write() as conn:
            conn.execute(
                "UPDATE briefs SET review_status = ?, review_comment = ?, "
                "reviewed_at = ?, reviewed_by = ? WHERE request_id = ?",
                (status, comment[:2000] or None, stamp, reviewer[:120] or None,
                 request_id),
            )
            conn.execute(
                "INSERT INTO review_log (request_id, brief_id, from_status, to_status, "
                "comment, reviewer, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (request_id, row["brief_id"], row["review_status"], status,
                 comment[:2000] or None, reviewer[:120] or None, stamp),
            )

        return {
            "request_id": request_id,
            "brief_id": row["brief_id"],
            "from_status": row["review_status"],
            "review_status": status,
            "review_comment": comment or None,
            "reviewed_by": reviewer or None,
            "reviewed_at": stamp,
        }

    def get_review(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Trạng thái duyệt hiện hành của brief."""
        row = self.db.query_one(
            "SELECT brief_id, review_status, review_comment, reviewed_at, reviewed_by "
            "FROM briefs WHERE request_id = ?", (request_id,)
        )
        return dict(row) if row else None

    def review_history(self, request_id: str) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT from_status, to_status, comment, reviewer, created_at "
            "FROM review_log WHERE request_id = ? ORDER BY id",
            (request_id,),
        )
        return [dict(r) for r in rows]

    def list_briefs(self, review_status: Optional[str] = None,
                    limit: int = 50) -> List[Dict[str, Any]]:
        """
        Danh sách brief kèm trạng thái duyệt.

        Module 2 gọi với `review_status="approved"` để chỉ lấy brief đã được
        người duyệt thông qua — đúng yêu cầu human-in-the-loop của đề cương.
        """
        sql = ("SELECT brief_id, request_id, topic, schema_version, cost_usd, "
               "g2_coverage, review_status, review_comment, reviewed_at, reviewed_by, "
               "created_at FROM briefs")
        params: List[Any] = []
        if review_status:
            sql += " WHERE review_status = ?"
            params.append(review_status)
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query(sql, params)]

    def count_by_review_status(self) -> Dict[str, int]:
        rows = self.db.query(
            "SELECT review_status, COUNT(*) AS n FROM briefs GROUP BY review_status"
        )
        return {r["review_status"]: r["n"] for r in rows}

    # ---------- đọc ----------

    def get(self, request_id: str) -> Optional[Dict[str, Any]]:
        """Trả về task ở dạng dict giống hệt `RESEARCH_STORE` cũ."""
        row = self.db.query_one(
            "SELECT * FROM research_tasks WHERE request_id = ?", (request_id,)
        )
        if row is None:
            return None

        brief_row = self.db.query_one(
            "SELECT brief_json, review_status FROM briefs WHERE request_id = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (request_id,),
        )
        return {
            "request_id": row["request_id"],
            "status": row["status"],
            "progress": row["progress"],
            "current_node": row["current_node"],
            "logs": _loads(row["logs_json"], []),
            "todos": _loads(row["todos_json"], []),
            "metrics": _loads(row["metrics_json"], {}),
            "error": row["error"],
            "traceback": row["traceback"],
            "started_at": row["started_at"],
            "finished_at": row["finished_at"],
            "brief": _loads(brief_row["brief_json"], None) if brief_row else None,
            "review_status": brief_row["review_status"] if brief_row else None,
        }

    def exists(self, request_id: str) -> bool:
        return self.db.query_one(
            "SELECT 1 FROM research_tasks WHERE request_id = ?", (request_id,)
        ) is not None

    def list_tasks(self, status: Optional[str] = None, limit: int = 50) -> List[Dict[str, Any]]:
        """Danh sách task mới nhất — dùng cho dashboard ở B3.4."""
        sql = ("SELECT t.request_id, t.status, t.progress, t.current_node, "
               "t.started_at, t.finished_at, b.topic, b.cost_usd, b.g2_coverage, "
               "b.review_status FROM research_tasks t "
               "LEFT JOIN briefs b ON b.request_id = t.request_id")
        params: List[Any] = []
        if status:
            sql += " WHERE t.status = ?"
            params.append(status)
        sql += " ORDER BY t.updated_at DESC LIMIT ?"
        params.append(int(limit))
        return [dict(r) for r in self.db.query(sql, params)]

    def count_by_status(self) -> Dict[str, int]:
        rows = self.db.query(
            "SELECT status, COUNT(*) AS n FROM research_tasks GROUP BY status"
        )
        return {r["status"]: r["n"] for r in rows}


# ============================================================
# Cache trang đã cào — dùng chung giữa các request
# ============================================================

class SqliteURLCache:
    """
    Thay `URLCache` trong RAM của Product Fact Collector.

    Cố tình giữ ĐÚNG ba thành phần mà `ProductFactCollector` đang dùng
    (`get`, `put`, `size`) để tiêm vào được mà không phải sửa logic cào —
    chỉ đổi chỗ lưu, không đổi hành vi.

        collector = ProductFactCollector(cache=SqliteURLCache())

    Có TTL vì giá và khuyến mãi đổi thường xuyên: một bản cache 3 tháng tuổi sẽ
    cho brief số liệu cũ mà không ai biết.
    """

    def __init__(self, db: Optional[Database] = None, *,
                 ttl_hours: float = DEFAULT_CACHE_TTL_HOURS, verbose: bool = False):
        self.db = db or shared_db()
        self.ttl_hours = ttl_hours
        self.verbose = verbose
        self.stats = {"hits": 0, "misses": 0, "expired": 0, "writes": 0}

    @staticmethod
    def _make_key(url: str, engine: str = "") -> str:
        import hashlib

        return hashlib.md5(f"{engine}|{url.strip().lower()}".encode()).hexdigest()

    # ---------- API trùng với URLCache ----------

    def get(self, url: str, engine: str = "") -> Optional[Any]:
        from module_1.services.product_fact_collector import CrawlResult, ProductFact

        key = self._make_key(url, engine)
        row = self.db.query_one(
            "SELECT result_json, fetched_at FROM url_cache WHERE cache_key = ?", (key,)
        )
        if row is None:
            self.stats["misses"] += 1
            return None

        if self._expired(row["fetched_at"]):
            self.stats["expired"] += 1
            with self.db.write() as conn:
                conn.execute("DELETE FROM url_cache WHERE cache_key = ?", (key,))
            if self.verbose:
                safe_print(f"  [Cache] bản cũ quá {self.ttl_hours}h, bỏ: {url[:56]}")
            return None

        data = _loads(row["result_json"], None)
        if not isinstance(data, dict):
            self.stats["misses"] += 1
            return None

        facts = [ProductFact(**f) for f in data.pop("facts", []) if isinstance(f, dict)]
        result = CrawlResult(**{**data, "facts": facts})
        result.status = "cached"
        self.stats["hits"] += 1
        with self.db.write() as conn:
            conn.execute(
                "UPDATE url_cache SET hits = hits + 1 WHERE cache_key = ?", (key,)
            )
        if self.verbose:
            safe_print(f"  [Cache] dùng lại bản đã lưu: {url[:56]}")
        return result

    def put(self, url: str, result: Any, engine: str = "") -> None:
        key = self._make_key(url, engine or getattr(result, "engine", ""))
        result.cache_key = key
        payload = asdict(result)
        with self.db.write() as conn:
            conn.execute(
                "INSERT OR REPLACE INTO url_cache "
                "(cache_key, url, engine, result_json, page_chars, hits, fetched_at) "
                "VALUES (?, ?, ?, ?, ?, "
                "  COALESCE((SELECT hits FROM url_cache WHERE cache_key = ?), 0), ?)",
                (key, url, engine or getattr(result, "engine", ""),
                 json.dumps(payload, ensure_ascii=False),
                 len(getattr(result, "page_text", "") or ""), key, _now()),
            )
        self.stats["writes"] += 1

    @property
    def size(self) -> int:
        row = self.db.query_one("SELECT COUNT(*) AS n FROM url_cache")
        return row["n"] if row else 0

    # ---------- phụ trợ ----------

    def _expired(self, fetched_at: str) -> bool:
        if self.ttl_hours <= 0:
            return False
        try:
            stamp = datetime.fromisoformat(fetched_at)
        except (TypeError, ValueError):
            return True
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=timezone.utc)
        return datetime.now(timezone.utc) - stamp > timedelta(hours=self.ttl_hours)

    def purge_expired(self) -> int:
        """Xoá bản cache quá hạn. Trả về số bản đã xoá."""
        if self.ttl_hours <= 0:
            return 0
        cutoff = (datetime.now(timezone.utc)
                  - timedelta(hours=self.ttl_hours)).isoformat()
        with self.db.write() as conn:
            cursor = conn.execute("DELETE FROM url_cache WHERE fetched_at < ?", (cutoff,))
        return cursor.rowcount

    def report(self) -> Dict[str, Any]:
        return {**self.stats, "entries": self.size, "ttl_hours": self.ttl_hours}


# ============================================================
# UsageRepository
# ============================================================

class UsageRepository:
    """
    Nhật ký từng lượt gọi LLM.

    Vì sao cần, dù brief đã có `metadata.usage`: B4.2 phải trả lời những câu như
    "chi phí trung bình mỗi brief theo từng chế độ đầu vào" và "vai nào tốn
    nhiều nhất trên 20 brief". Lấy từ metadata nghĩa là phải mở từng brief và
    tự cộng; có bảng thì một câu lệnh SQL là xong.
    """

    def __init__(self, db: Optional[Database] = None):
        self.db = db or shared_db()

    def log_ledger(self, request_id: str, ledger: Any) -> int:
        """Ghi mọi lượt gọi trong một `UsageLedger` vào bảng."""
        records = list(getattr(ledger, "records", []) or [])
        if not records:
            return 0

        rows = []
        for record in records:
            rows.append((
                request_id,
                getattr(record, "agent", "") or "",
                getattr(record, "tier", "") or "",
                getattr(record, "model", "") or "",
                getattr(record, "mode", "") or "",
                int(getattr(record, "prompt_tokens", 0) or 0),
                int(getattr(record, "completion_tokens", 0) or 0),
                float(getattr(record, "cost_usd", 0.0) or 0.0),
                float(getattr(record, "latency_s", 0.0) or 0.0),
                (getattr(record, "purpose", "") or "")[:300],
                _now(),
            ))

        with self.db.write() as conn:
            conn.executemany(
                "INSERT INTO usage_log (request_id, agent, tier, model, mode, "
                "prompt_tokens, completion_tokens, cost_usd, latency_s, purpose, "
                "created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
        return len(rows)

    def cost_by_agent(self) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT agent, COUNT(*) AS calls, SUM(cost_usd) AS cost, "
            "SUM(prompt_tokens + completion_tokens) AS tokens "
            "FROM usage_log GROUP BY agent ORDER BY cost DESC"
        )
        return [dict(r) for r in rows]

    def cost_by_request(self, limit: int = 50) -> List[Dict[str, Any]]:
        rows = self.db.query(
            "SELECT request_id, COUNT(*) AS calls, SUM(cost_usd) AS cost "
            "FROM usage_log GROUP BY request_id ORDER BY cost DESC LIMIT ?",
            (limit,),
        )
        return [dict(r) for r in rows]

    def total(self) -> Dict[str, Any]:
        row = self.db.query_one(
            "SELECT COUNT(*) AS calls, COALESCE(SUM(cost_usd), 0) AS cost, "
            "COALESCE(SUM(prompt_tokens + completion_tokens), 0) AS tokens "
            "FROM usage_log"
        )
        return dict(row) if row else {"calls": 0, "cost": 0.0, "tokens": 0}


# ============================================================
# Nhật ký gửi webhook (B3.3)
# ============================================================

class WebhookRepository:
    """
    Lưu lại mọi lượt gửi webhook, kể cả lượt bị bỏ qua.

    Vì sao cần: webhook thất bại là chuyện IM LẶNG. Bên nhận đổi URL, hết hạn
    token, hay sập vài giờ — Module 1 vẫn chạy bình thường và không ai biết
    Module 2 đã không nhận được gì. Có bảng này thì câu "sự kiện nào chưa tới
    đích" trả lời được bằng một câu SQL, và `/v1/webhooks/deliveries` hiển thị
    được cho người vận hành.
    """

    def __init__(self, db: Optional[Database] = None):
        self.db = db or shared_db()

    def log(self, result: Any) -> None:
        """
        Ghi một `DeliveryResult`. KHÔNG ném ngoại lệ ra ngoài: ghi nhật ký thất
        bại không được phép làm hỏng việc gửi hay làm sập task nền.
        """
        try:
            attempts = [a.to_dict() for a in getattr(result, "attempts", [])]
            with self.db.write() as conn:
                conn.execute(
                    "INSERT OR REPLACE INTO webhook_log "
                    "(event_id, request_id, event, url_host, ok, skipped, "
                    " status_code, attempt_count, total_ms, payload_bytes, "
                    " error, attempts_json, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (
                        result.event_id,
                        result.request_id,
                        result.event,
                        result.url_host,
                        1 if result.ok else 0,
                        1 if result.skipped_reason else 0,
                        result.status_code,
                        result.attempt_count,
                        result.total_ms,
                        result.payload_bytes,
                        result.error or result.skipped_reason or None,
                        json.dumps(attempts, ensure_ascii=False),
                        _now(),
                    ),
                )
        except Exception as exc:                 # noqa: BLE001
            safe_print(f"  [Webhook] không ghi được nhật ký: {exc}")

    def list_deliveries(self, *, request_id: Optional[str] = None,
                        event: Optional[str] = None,
                        only_failed: bool = False,
                        limit: int = 50) -> List[Dict[str, Any]]:
        sql = ("SELECT event_id, request_id, event, url_host, ok, skipped, "
               "status_code, attempt_count, total_ms, payload_bytes, error, "
               "attempts_json, created_at FROM webhook_log WHERE 1=1")
        params: List[Any] = []
        if request_id:
            sql += " AND request_id = ?"
            params.append(request_id)
        if event:
            sql += " AND event = ?"
            params.append(event)
        if only_failed:
            # Lượt bị bỏ qua (webhook tắt) KHÔNG phải thất bại — đừng để nó
            # làm nhiễu danh sách sự cố cần xử lý.
            sql += " AND ok = 0 AND skipped = 0"
        sql += " ORDER BY created_at DESC LIMIT ?"
        params.append(limit)

        rows = []
        for row in self.db.query(sql, params):
            item = dict(row)
            item["ok"] = bool(item["ok"])
            item["skipped"] = bool(item["skipped"])
            try:
                item["attempts"] = json.loads(item.pop("attempts_json") or "[]")
            except (TypeError, ValueError):
                item["attempts"] = []
                item.pop("attempts_json", None)
            rows.append(item)
        return rows

    def stats(self) -> Dict[str, Any]:
        """Số liệu cho `/health` và cho báo cáo đánh giá ở B4.2."""
        row = self.db.query_one(
            "SELECT COUNT(*) AS total, "
            " COALESCE(SUM(ok), 0) AS delivered, "
            " COALESCE(SUM(skipped), 0) AS skipped, "
            " COALESCE(SUM(attempt_count), 0) AS attempts "
            "FROM webhook_log"
        )
        total = row["total"] if row else 0
        delivered = row["delivered"] if row else 0
        skipped = row["skipped"] if row else 0
        attempted = total - skipped
        return {
            "total": total,
            "delivered": delivered,
            "skipped": skipped,
            "failed": max(0, attempted - delivered),
            "attempts": row["attempts"] if row else 0,
            # Tỉ lệ tính trên số lượt THẬT SỰ GỬI, không tính lượt bỏ qua —
            # nếu không thì tắt webhook sẽ làm tỉ lệ thành công tụt xuống 0%
            # và con số mất hết ý nghĩa.
            "success_rate_pct": (round(delivered / attempted * 100, 1)
                                 if attempted else None),
            "by_event": {
                r["event"]: {"total": r["n"], "delivered": r["ok_n"]}
                for r in self.db.query(
                    "SELECT event, COUNT(*) AS n, COALESCE(SUM(ok), 0) AS ok_n "
                    "FROM webhook_log GROUP BY event"
                )
            },
        }


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.storage.repository
# ============================================================

def _self_test() -> int:  # noqa: C901
    import pathlib
    import tempfile
    import threading

    from module_1.llm import enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("B3.1 — Kiểm tra Repository (SQLite)")
    print("=" * 70)

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_repo_"))
    db = Database(str(tmp / "r.sqlite3"), verbose=False)
    tasks = TaskRepository(db)

    BRIEF = {
        "brief_id": "br_abc", "research_id": "rq_1", "schema_version": "brief.v2",
        "topic": "Chọn ghế công thái học", "outline": [],
        "metadata": {"usage": {"cost_usd": 0.0132},
                     "validation": {"coverage_after_pct": 100.0}},
    }

    # ---------- 1. Tạo và đọc ----------
    print("\n[1] tạo task rồi đọc lại")
    tasks.create("rq_1", {"request_id": "rq_1", "inputs": []}, ["đã nhận yêu cầu"])
    task = tasks.get("rq_1")
    print(f"    status={task['status']} progress={task['progress']} "
          f"logs={len(task['logs'])} brief={task['brief']}")
    assert task["status"] == STATUS_PROCESSING and task["progress"] == 10
    assert task["started_at"] and task["brief"] is None
    print("    -> OK")

    # ---------- 2. Chống ghi đè bằng ràng buộc CSDL ----------
    print("\n[2] tạo lại cùng request_id -> TaskAlreadyExists (ràng buộc PRIMARY KEY)")
    try:
        tasks.create("rq_1")
        raise AssertionError("lẽ ra phải ném TaskAlreadyExists")
    except TaskAlreadyExists:
        print("    -> OK (chặn ở tầng CSDL, không phải kiểm tra trong code)")

    # ---------- 3. Cập nhật tiến độ ----------
    print("\n[3] cập nhật tiến độ giữa lúc chạy")
    for progress, node, done in ((14, "plan", 1), (42, "pain", 3), (71, "gap", 5)):
        todos = [{"id": f"t{i}", "task": f"bước {i}",
                  "status": "done" if i <= done else "pending", "note": ""}
                 for i in range(1, 8)]
        ok = tasks.update_progress("rq_1", progress=progress, node=node, todos=todos,
                                   metrics={"pain_points": done},
                                   logs=[f"log {i}" for i in range(progress)])
        assert ok
        snap = tasks.get("rq_1")
        print(f"    {node:<6} progress={snap['progress']:<4} "
              f"todo xong={sum(1 for t in snap['todos'] if t['status']=='done')} "
              f"logs={len(snap['logs'])}")
    snap = tasks.get("rq_1")
    assert snap["progress"] == 71 and snap["current_node"] == "gap"
    assert snap["metrics"]["pain_points"] == 5
    print("    -> OK")

    # ---------- 4. Hoàn thành -> brief sang bảng riêng ----------
    print("\n[4] complete() lưu brief, rút cột để truy vấn được")
    tasks.complete("rq_1", BRIEF, ["xong"])
    done_task = tasks.get("rq_1")
    print(f"    status={done_task['status']} progress={done_task['progress']} "
          f"review={done_task['review_status']}")
    print(f"    brief_id={done_task['brief']['brief_id']} "
          f"schema={done_task['brief']['schema_version']}")
    row = db.query_one("SELECT topic, cost_usd, g2_coverage FROM briefs "
                       "WHERE request_id='rq_1'")
    print(f"    cột rút ra: topic='{row['topic'][:30]}' cost={row['cost_usd']} "
          f"G2={row['g2_coverage']}")
    assert done_task["status"] == STATUS_COMPLETED and done_task["progress"] == 100
    assert done_task["review_status"] == REVIEW_PENDING
    assert abs(row["cost_usd"] - 0.0132) < 1e-9 and row["g2_coverage"] == 100.0
    assert done_task["finished_at"]
    print("    -> OK")

    # ---------- 5. Callback đến muộn KHÔNG ghi đè kết quả ----------
    print("\n[5] cập nhật tiến độ đến muộn -> bị từ chối, không đè kết quả cuối")
    late = tasks.update_progress("rq_1", progress=42, node="pain")
    after = tasks.get("rq_1")
    print(f"    update_progress trả về {late} | progress vẫn {after['progress']} "
          f"| status vẫn {after['status']}")
    assert late is False and after["progress"] == 100
    assert after["status"] == STATUS_COMPLETED
    print("    -> OK")

    # ---------- 6. Thất bại ----------
    print("\n[6] fail() ghi lỗi, task kết thúc chứ không treo")
    tasks.create("rq_fail")
    tasks.fail("rq_fail", "RuntimeError: lỗi giả lập", "Traceback...", ["bước 1"])
    failed = tasks.get("rq_fail")
    print(f"    status={failed['status']} error={failed['error']} "
          f"finished={bool(failed['finished_at'])}")
    assert failed["status"] == STATUS_FAILED and "RuntimeError" in failed["error"]
    assert failed["finished_at"] and failed["brief"] is None
    print("    -> OK")

    # ---------- 7. DỮ LIỆU CÒN SAU KHI RESTART ----------
    print("\n[7] 'restart tiến trình' -> brief vẫn còn (mục đích của B3.1)")
    db.close()
    db_again = Database(str(tmp / "r.sqlite3"), verbose=False)
    repo_again = TaskRepository(db_again)
    recovered = repo_again.get("rq_1")
    print(f"    đọc lại: status={recovered['status']} "
          f"brief_id={recovered['brief']['brief_id']} "
          f"topic='{recovered['brief']['topic']}'")
    assert recovered["brief"]["brief_id"] == "br_abc"
    assert recovered["brief"]["metadata"]["usage"]["cost_usd"] == 0.0132
    print("    -> OK (trước đây restart là mất sạch brief đã trả tiền để sinh ra)")

    # ---------- 8. Danh sách và thống kê ----------
    print("\n[8] list_tasks() và count_by_status() cho dashboard B3.4")
    listed = repo_again.list_tasks()
    for t in listed:
        print(f"    {t['request_id']:<10} {t['status']:<11} "
              f"topic={str(t['topic'])[:24]:<24} cost={t['cost_usd']}")
    counts = repo_again.count_by_status()
    print(f"    đếm theo trạng thái: {counts}")
    assert len(listed) == 2 and counts == {STATUS_COMPLETED: 1, STATUS_FAILED: 1}
    only_done = repo_again.list_tasks(status=STATUS_COMPLETED)
    assert len(only_done) == 1 and only_done[0]["request_id"] == "rq_1"
    print("    -> OK")

    # ---------- 9. Duyệt brief (B3.2) ----------
    print("\n[9] review() — duyệt, từ chối, và lịch sử duyệt")
    record = repo_again.review("rq_1", REVIEW_APPROVED, "Đủ nguồn, dùng được",
                               reviewer="bao")
    print(f"    duyệt: {record['from_status']} -> {record['review_status']} "
          f"by {record['reviewed_by']}")
    assert record["review_status"] == REVIEW_APPROVED
    assert record["from_status"] == REVIEW_PENDING

    # Đổi ý: từ chối lại
    record2 = repo_again.review("rq_1", REVIEW_REJECTED,
                                "Thiếu giá của 1 sản phẩm", reviewer="duy")
    current = repo_again.get_review("rq_1")
    print(f"    đổi ý : {record2['from_status']} -> {record2['review_status']}")
    print(f"    hiện hành: {current['review_status']} | "
          f"ghi chú: {current['review_comment']}")
    assert current["review_status"] == REVIEW_REJECTED
    assert current["review_comment"] == "Thiếu giá của 1 sản phẩm"
    assert current["reviewed_by"] == "duy" and current["reviewed_at"]

    history = repo_again.review_history("rq_1")
    print(f"    lịch sử {len(history)} bước:")
    for h in history:
        print(f"      {h['from_status']} -> {h['to_status']} "
              f"by {h['reviewer']}: {h['comment']}")
    assert len(history) == 2, "phải giữ lịch sử, người duyệt đổi ý là chuyện thường"
    assert history[0]["to_status"] == REVIEW_APPROVED
    assert history[1]["to_status"] == REVIEW_REJECTED

    assert repo_again.review("khong-co-that", REVIEW_APPROVED) is None
    try:
        repo_again.review("rq_1", "bay_bien")
        raise AssertionError("trạng thái lạ phải bị từ chối")
    except ValueError:
        pass
    print("    -> OK")

    print("\n[9b] list_briefs() lọc theo trạng thái duyệt — Module 2 chỉ lấy approved")
    repo_again.review("rq_1", REVIEW_APPROVED, "Đã bổ sung giá", reviewer="bao")
    approved = repo_again.list_briefs(review_status=REVIEW_APPROVED)
    rejected = repo_again.list_briefs(review_status=REVIEW_REJECTED)
    print(f"    approved: {[b['brief_id'] for b in approved]} | "
          f"rejected: {[b['brief_id'] for b in rejected]}")
    print(f"    đếm theo trạng thái duyệt: {repo_again.count_by_review_status()}")
    assert len(approved) == 1 and approved[0]["brief_id"] == "br_abc"
    assert approved[0]["review_comment"] == "Đã bổ sung giá"
    assert rejected == []
    assert repo_again.count_by_review_status() == {REVIEW_APPROVED: 1}
    print("    -> OK")

    # ---------- 10. delete ----------
    print("\n[10] delete() xoá cả task và brief của nó")
    assert repo_again.delete("rq_fail")
    print(f"    còn lại: {[t['request_id'] for t in repo_again.list_tasks()]}")
    assert repo_again.get("rq_fail") is None
    assert repo_again.delete("khong-co-that") is False
    print("    -> OK")

    # ---------- 11. Cache URL dùng chung giữa các request ----------
    print("\n[11] cache trang đã cào — dùng chung giữa các request")
    from module_1.services.product_fact_collector import CrawlResult, ProductFact

    cache = SqliteURLCache(db_again, verbose=False)
    url = "https://shop.vn/ghe-ergomax"
    result = CrawlResult(
        source_url=url, page_title="Ghế ErgoMax Pro", product_name="Ghế ErgoMax Pro",
        page_text="Ghế ErgoMax Pro\n4.890.000 ₫\nBảo hành 36 tháng",
        engine="httpx", collected_at=_now(),
        facts=[ProductFact(field_name="price", value="4.890.000 ₫",
                           source_url=url, collected_at=_now())],
        reviews=["Ngồi êm"],
    )
    print(f"    trước khi lưu: size={cache.size}, get -> {cache.get(url, 'httpx')}")
    cache.put(url, result, engine="httpx")
    hit = cache.get(url, "httpx")
    print(f"    sau khi lưu  : size={cache.size}, status={hit.status}")
    print(f"    fact đọc lại : {[(f.field_name, f.value) for f in hit.facts]}")
    assert hit is not None and hit.status == "cached"
    assert hit.product_name == "Ghế ErgoMax Pro"
    assert len(hit.facts) == 1 and hit.facts[0].value == "4.890.000 ₫"
    assert hit.reviews == ["Ngồi êm"]
    assert cache.get(url, "openclaw") is None, "engine khác -> cache khác"
    print(f"    thống kê: {cache.report()}")
    print("    -> OK")

    print("\n[12] cache sống qua 'restart' -> không cào lại, không trả tiền lại")
    db_again.close()
    db_third = Database(str(tmp / "r.sqlite3"), verbose=False)
    cache2 = SqliteURLCache(db_third, verbose=False)
    survived = cache2.get(url, "httpx")
    print(f"    đọc lại sau restart: {survived.product_name} | "
          f"{len(survived.page_text)} ký tự | hits trong CSDL = "
          f"{db_third.query_one('SELECT hits FROM url_cache')['hits']}")
    assert survived is not None and survived.product_name == "Ghế ErgoMax Pro"
    print("    -> OK (đây là phần tiết kiệm tiền thật của B3.1)")

    # ---------- 13. TTL ----------
    print("\n[13] bản cache quá hạn -> bỏ, không dùng số liệu cũ")
    with db_third.write() as conn:
        old = (datetime.now(timezone.utc) - timedelta(hours=200)).isoformat()
        conn.execute("UPDATE url_cache SET fetched_at = ?", (old,))
    short = SqliteURLCache(db_third, ttl_hours=24, verbose=False)
    print(f"    get sau khi làm cũ 200 giờ (TTL 24h): {short.get(url, 'httpx')}")
    assert short.get(url, "httpx") is None
    assert short.stats["expired"] >= 1
    print("    -> OK (giá và khuyến mãi đổi thường xuyên nên cache phải có hạn)")

    print("\n[13b] ttl_hours=0 -> không bao giờ hết hạn")
    cache3 = SqliteURLCache(db_third, ttl_hours=0, verbose=False)
    cache3.put(url, result, engine="httpx")
    with db_third.write() as conn:
        conn.execute("UPDATE url_cache SET fetched_at = ?",
                     ((datetime.now(timezone.utc) - timedelta(days=400)).isoformat(),))
    assert cache3.get(url, "httpx") is not None
    print("    -> OK")

    # ---------- 14. Nhật ký chi phí ----------
    print("\n[14] usage_log — truy vấn chi phí bằng SQL, không phải mở từng brief")
    from module_1.llm import LLMUsage, UsageLedger

    ledger = UsageLedger(label="rq_1")
    for agent, tier, cost in (("fact_collector", "cheap", 0.00432),
                              ("pain_point", "cheap", 0.00246),
                              ("synthesizer", "strong", 0.00358)):
        ledger.record(LLMUsage(model="m", tier=tier, agent=agent, cost_usd=cost,
                               prompt_tokens=100, completion_tokens=50, mode="live"))
    usage = UsageRepository(db_third)
    written = usage.log_ledger("rq_1", ledger)
    print(f"    ghi {written} lượt gọi")
    for row in usage.cost_by_agent():
        print(f"      {row['agent']:<16} {row['calls']} lượt  "
              f"${row['cost']:.6f}  {row['tokens']} token")
    total = usage.total()
    print(f"    tổng: {total['calls']} lượt, ${total['cost']:.6f}")
    assert written == 3 and total["calls"] == 3
    assert abs(total["cost"] - 0.01036) < 1e-6
    top = usage.cost_by_agent()[0]
    assert top["agent"] == "fact_collector", "vai tốn nhiều nhất phải lên đầu"
    print("    -> OK (B4.2 cần đúng kiểu truy vấn này)")

    # ---------- 15. Ghi từ nhiều thread ----------
    print("\n[15] ghi từ nhiều thread cùng lúc -> không mất bản ghi, không lỗi")
    errors: List[str] = []

    def worker(index: int) -> None:
        try:
            repo = TaskRepository(db_third)
            repo.create(f"rq_t{index}")
            repo.update_progress(f"rq_t{index}", progress=50, node="pain")
        except Exception as exc:                 # noqa: BLE001
            errors.append(f"{type(exc).__name__}: {exc}")

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    created = [t for t in TaskRepository(db_third).list_tasks(limit=100)
               if t["request_id"].startswith("rq_t")]
    print(f"    8 thread -> {len(created)} task được tạo | lỗi: {errors}")
    assert not errors, errors
    assert len(created) == 8
    print("    -> OK (BackgroundTasks chạy ở thread khác thread request)")

    # ---------- 16. B3.3: nhật ký gửi webhook ----------
    print("\n[16] B3.3: nhật ký webhook — ghi, lọc thất bại, thống kê")
    from module_1.services.webhook import (
        EVENT_BRIEF_APPROVED,
        EVENT_RESEARCH_COMPLETED,
        DeliveryAttempt,
        DeliveryResult,
    )

    hooks = WebhookRepository(db)

    def fake_result(event: str, rid: str, *, ok: bool, skipped: str = "",
                    code: Optional[int] = 200, attempts: int = 1) -> DeliveryResult:
        res = DeliveryResult(event=event, event_id=f"evt_{rid}_{event[:4]}",
                             request_id=rid, url_host="module2.example.vn",
                             ok=ok, skipped_reason=skipped, status_code=code,
                             error="" if ok else f"HTTP {code}", payload_bytes=700)
        res.attempts = [DeliveryAttempt(attempt=i + 1, status_code=code,
                                        duration_ms=120)
                        for i in range(attempts)]
        return res

    hooks.log(fake_result(EVENT_RESEARCH_COMPLETED, "rq_h1", ok=True))
    hooks.log(fake_result(EVENT_BRIEF_APPROVED, "rq_h1", ok=True))
    hooks.log(fake_result(EVENT_RESEARCH_COMPLETED, "rq_h2", ok=False,
                          code=500, attempts=3))
    hooks.log(fake_result(EVENT_RESEARCH_COMPLETED, "rq_h3", ok=False,
                          skipped="webhook tắt (WEBHOOK_MODE=off)", code=None))

    all_rows = hooks.list_deliveries()
    failed = hooks.list_deliveries(only_failed=True)
    by_request = hooks.list_deliveries(request_id="rq_h1")
    stats = hooks.stats()
    print(f"    tổng {len(all_rows)} lượt · thất bại thật {len(failed)} "
          f"· của rq_h1: {len(by_request)}")
    print(f"    thống kê: giao được {stats['delivered']}, thất bại {stats['failed']}, "
          f"bỏ qua {stats['skipped']}, tỉ lệ {stats['success_rate_pct']}%")
    print(f"    theo sự kiện: {stats['by_event']}")
    assert len(all_rows) == 4
    assert len(failed) == 1 and failed[0]["request_id"] == "rq_h2", \
        "lượt BỎ QUA không phải lượt THẤT BẠI — đừng để nó làm nhiễu danh sách sự cố"
    assert failed[0]["attempt_count"] == 3 and len(failed[0]["attempts"]) == 3
    assert len(by_request) == 2
    assert stats["delivered"] == 2 and stats["failed"] == 1 and stats["skipped"] == 1
    # 2 giao được / 3 lượt thật sự gửi = 66.7%, KHÔNG phải 2/4 = 50%
    assert stats["success_rate_pct"] == 66.7, stats["success_rate_pct"]
    print("    -> OK")

    print("\n[16b] gửi lại cùng event_id -> không nhân đôi dòng nhật ký")
    before = len(hooks.list_deliveries())
    hooks.log(fake_result(EVENT_RESEARCH_COMPLETED, "rq_h1", ok=True))
    after = len(hooks.list_deliveries())
    print(f"    {before} dòng -> {after} dòng (event_id là PRIMARY KEY)")
    assert before == after
    print("    -> OK")

    db_third.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ Repository ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
