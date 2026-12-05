"""
Kết nối và lược đồ SQLite cho Module 1
=======================================
Bước B3.1.

Trước bước này mọi thứ nằm trong RAM: `RESEARCH_STORE` của `main.py` mất sạch
khi restart tiến trình, và `URLCache` của Product Fact Collector cũng vậy. Hai
hệ quả thật, không phải lý thuyết:

* Người dùng gửi yêu cầu, đóng terminal hoặc uvicorn reload là **mất brief** dù
  đã trả tiền cho LLM để sinh ra nó.
* Chạy lại cùng một URL ở phiên sau là **cào lại và trả tiền lại**. B4.1 phải
  sinh 20 brief, nhiều brief trong đó dùng chung trang sản phẩm.

Vì sao SQLite chứ không PostgreSQL
-----------------------------------
Đề cương mục 6 gợi ý PostgreSQL + pgvector. SQLite được chọn cho giai đoạn này
vì: không cần dịch vụ chạy kèm nên chạy được trên máy sinh viên và trên máy hội
đồng mà không cài gì; đủ cho mức tải của đề tài (một người dùng, hàng chục brief);
và lớp `repository.py` tách riêng nên đổi sang PostgreSQL về sau chỉ phải thay
phần dựng câu lệnh, không phải sửa `main.py`. Hạn chế đã biết: SQLite không chịu
được nhiều tiến trình ghi đồng thời, nên nếu chạy uvicorn nhiều worker thì phải
đổi sang PostgreSQL. Đã ghi vào luận văn phần đánh giá.

Về luồng và kết nối
-------------------
`BackgroundTasks` của FastAPI chạy trên thread khác với thread xử lý request,
nên kết nối SQLite phải theo từng thread (`threading.local`) — một đối tượng
`Connection` dùng chung giữa các thread sẽ ném
`ProgrammingError: SQLite objects created in a thread can only be used in that
same thread`. Bật WAL để một người ghi không chặn người đọc.

Tự kiểm tra:  python -m module_1.storage.db
"""

from __future__ import annotations

import os
import pathlib
import sqlite3
import sys
import threading
from typing import Any, Dict, Iterable, List, Optional, Sequence

if __package__ in (None, ""):
    sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from module_1.llm import safe_print

# Vị trí mặc định của file dữ liệu. Đặt trong module_1/data/ và đã được
# .gitignore bỏ qua (*.sqlite3), vì nó chứa brief và log chi phí thật.
DEFAULT_DB_PATH = "module_1/data/research.sqlite3"

SCHEMA_VERSION = 3

# ------------------------------------------------------------
# Lược đồ
# ------------------------------------------------------------
# `request_json` và `brief_json` lưu nguyên bản JSON thay vì tách thành cột:
# `research_request.v1` và `brief.v2` là HỢP ĐỒNG với Module 2 và còn đổi tiếp
# (v1 → v2 đã xảy ra), nên tách cột sẽ phải migrate mỗi lần schema đổi. Những
# trường cần truy vấn (trạng thái, chi phí, tỉ lệ G2) được rút ra thành cột
# riêng để lọc và thống kê không phải đọc JSON.

MIGRATIONS: Dict[int, Sequence[str]] = {
    1: (
        """
        CREATE TABLE IF NOT EXISTS research_tasks (
            request_id    TEXT PRIMARY KEY,
            status        TEXT NOT NULL,
            progress      INTEGER NOT NULL DEFAULT 0,
            current_node  TEXT,
            error         TEXT,
            traceback     TEXT,
            request_json  TEXT,
            todos_json    TEXT,
            metrics_json  TEXT,
            logs_json     TEXT,
            started_at    TEXT,
            finished_at   TEXT,
            updated_at    TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_tasks_status ON research_tasks(status)",
        "CREATE INDEX IF NOT EXISTS idx_tasks_updated ON research_tasks(updated_at)",
        """
        CREATE TABLE IF NOT EXISTS briefs (
            brief_id       TEXT PRIMARY KEY,
            request_id     TEXT NOT NULL,
            schema_version TEXT,
            topic          TEXT,
            cost_usd       REAL,
            g2_coverage    REAL,
            review_status  TEXT NOT NULL DEFAULT 'pending_review',
            brief_json     TEXT NOT NULL,
            created_at     TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_briefs_request ON briefs(request_id)",
        "CREATE INDEX IF NOT EXISTS idx_briefs_review ON briefs(review_status)",
        """
        CREATE TABLE IF NOT EXISTS url_cache (
            cache_key   TEXT PRIMARY KEY,
            url         TEXT NOT NULL,
            engine      TEXT NOT NULL,
            result_json TEXT NOT NULL,
            page_chars  INTEGER NOT NULL DEFAULT 0,
            hits        INTEGER NOT NULL DEFAULT 0,
            fetched_at  TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_url_cache_url ON url_cache(url)",
        "CREATE INDEX IF NOT EXISTS idx_url_cache_fetched ON url_cache(fetched_at)",
        """
        CREATE TABLE IF NOT EXISTS usage_log (
            id                INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id        TEXT,
            agent             TEXT,
            tier              TEXT,
            model             TEXT,
            mode              TEXT,
            prompt_tokens     INTEGER NOT NULL DEFAULT 0,
            completion_tokens INTEGER NOT NULL DEFAULT 0,
            cost_usd          REAL NOT NULL DEFAULT 0,
            latency_s         REAL NOT NULL DEFAULT 0,
            purpose           TEXT,
            created_at        TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_usage_request ON usage_log(request_id)",
        "CREATE INDEX IF NOT EXISTS idx_usage_agent ON usage_log(agent)",
    ),
    # B3.2 — human-in-the-loop: ai duyệt, lúc nào, và vì sao từ chối.
    # Thêm cột thay vì tạo bảng mới: một brief chỉ có một trạng thái duyệt hiện
    # hành. Lịch sử duyệt (duyệt rồi đổi ý) nằm ở bảng review_log bên dưới.
    2: (
        "ALTER TABLE briefs ADD COLUMN review_comment TEXT",
        "ALTER TABLE briefs ADD COLUMN reviewed_at TEXT",
        "ALTER TABLE briefs ADD COLUMN reviewed_by TEXT",
        """
        CREATE TABLE IF NOT EXISTS review_log (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            request_id  TEXT NOT NULL,
            brief_id    TEXT,
            from_status TEXT,
            to_status   TEXT NOT NULL,
            comment     TEXT,
            reviewer    TEXT,
            created_at  TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_review_log_request ON review_log(request_id)",
    ),
    # B3.3 — nhật ký gửi webhook.
    #
    # Vì sao phải lưu, không chỉ in log: webhook thất bại là chuyện IM LẶNG. Bên
    # nhận đổi URL, hết hạn token, hay sập vài giờ — Module 1 vẫn chạy bình
    # thường và không ai biết Module 2 đã không nhận được gì. Bảng này cho
    # `GET /v1/webhooks/deliveries` trả lời được "sự kiện nào chưa tới đích".
    #
    # `attempts_json` lưu chi tiết từng lần thử (mã trạng thái, lỗi, thời gian
    # chờ) để chẩn đoán được là bên nhận chậm hay bên nhận từ chối.
    3: (
        """
        CREATE TABLE IF NOT EXISTS webhook_log (
            event_id      TEXT PRIMARY KEY,
            request_id    TEXT,
            event         TEXT NOT NULL,
            url_host      TEXT,
            ok            INTEGER NOT NULL DEFAULT 0,
            skipped       INTEGER NOT NULL DEFAULT 0,
            status_code   INTEGER,
            attempt_count INTEGER NOT NULL DEFAULT 0,
            total_ms      INTEGER NOT NULL DEFAULT 0,
            payload_bytes INTEGER NOT NULL DEFAULT 0,
            error         TEXT,
            attempts_json TEXT,
            created_at    TEXT NOT NULL
        )
        """,
        "CREATE INDEX IF NOT EXISTS idx_webhook_request ON webhook_log(request_id)",
        "CREATE INDEX IF NOT EXISTS idx_webhook_event ON webhook_log(event)",
        "CREATE INDEX IF NOT EXISTS idx_webhook_ok ON webhook_log(ok)",
    ),
}


class Database:
    """
    Quản lý kết nối SQLite theo từng thread và áp lược đồ khi khởi tạo.

        db = Database("module_1/data/research.sqlite3")
        with db.write() as conn:
            conn.execute("INSERT INTO ...")
    """

    def __init__(self, path: Optional[str] = None, *, verbose: bool = True):
        raw = path or os.getenv("RESEARCH_DB") or DEFAULT_DB_PATH
        self.path = raw
        self.verbose = verbose
        self._local = threading.local()
        self._write_lock = threading.RLock()

        # Cơ sở dữ liệu trong RAM phải DÙNG CHUNG giữa các thread.
        #
        # Lỗi tìm ra 24/11/2026: `sqlite3.connect(":memory:")` tạo một cơ sở dữ
        # liệu RIÊNG cho mỗi kết nối. Vì kết nối ở đây là theo từng thread, thread
        # xử lý request sẽ nhận một cơ sở dữ liệu RỖNG — lược đồ đã áp ở thread
        # chính không có mặt. Hậu quả: đặt `RESEARCH_DB=:memory:` làm API trả 500
        # "no such table: briefs", và thông điệp đó không nói gì về nguyên nhân
        # thật. Phép thử của db.py không bắt được vì nó chạy một thread.
        #
        # Cách sửa: dùng URI `mode=memory&cache=shared` với một tên riêng cho
        # từng đối tượng Database, và giữ một kết nối "neo" mở suốt vòng đời —
        # cơ sở dữ liệu chia sẻ trong RAM bị xoá khi kết nối CUỐI CÙNG đóng lại.
        self._uri = False
        self._keeper: Optional[sqlite3.Connection] = None

        if raw == ":memory:":
            self._dsn = f"file:m1mem_{id(self):x}?mode=memory&cache=shared"
            self._uri = True
            self._keeper = sqlite3.connect(self._dsn, uri=True)
        else:
            parent = pathlib.Path(raw).expanduser().resolve().parent
            parent.mkdir(parents=True, exist_ok=True)
            self.path = str(pathlib.Path(raw).expanduser().resolve())
            self._dsn = self.path

        self._migrate()

    # ------------------------------------------------------------

    @property
    def connection(self) -> sqlite3.Connection:
        """
        Kết nối của thread hiện tại.

        Mỗi thread một kết nối: BackgroundTasks của FastAPI chạy ở thread khác
        thread xử lý request, và SQLite không cho dùng chung đối tượng
        Connection giữa các thread.
        """
        conn = getattr(self._local, "conn", None)
        if conn is None:
            conn = sqlite3.connect(self._dsn, timeout=15.0, uri=self._uri)
            conn.row_factory = sqlite3.Row
            if not self._uri:
                # WAL cần file thật; cơ sở dữ liệu trong RAM không hỗ trợ.
                conn.execute("PRAGMA journal_mode=WAL")   # ghi không chặn đọc
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=15000")
            self._local.conn = conn
        return conn

    class _WriteContext:
        """Giao dịch ghi có lock, tự commit hoặc rollback."""

        def __init__(self, db: "Database"):
            self._db = db

        def __enter__(self) -> sqlite3.Connection:
            self._db._write_lock.acquire()
            self._conn = self._db.connection
            return self._conn

        def __exit__(self, exc_type, exc, tb) -> bool:
            try:
                if exc_type is None:
                    self._conn.commit()
                else:
                    self._conn.rollback()
            finally:
                self._db._write_lock.release()
            return False

    def write(self) -> "Database._WriteContext":
        return Database._WriteContext(self)

    def query(self, sql: str, params: Iterable[Any] = ()) -> List[sqlite3.Row]:
        return list(self.connection.execute(sql, tuple(params)).fetchall())

    def query_one(self, sql: str, params: Iterable[Any] = ()) -> Optional[sqlite3.Row]:
        return self.connection.execute(sql, tuple(params)).fetchone()

    # ------------------------------------------------------------

    def _migrate(self) -> None:
        """Áp các bước nâng lược đồ còn thiếu, theo thứ tự số phiên bản."""
        with self.write() as conn:
            conn.execute(
                "CREATE TABLE IF NOT EXISTS schema_version ("
                "  version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
            )
            row = conn.execute(
                "SELECT MAX(version) AS v FROM schema_version"
            ).fetchone()
            current = (row["v"] if row and row["v"] is not None else 0)

            for version in sorted(MIGRATIONS):
                if version <= current:
                    continue
                for statement in MIGRATIONS[version]:
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_version (version, applied_at) "
                    "VALUES (?, datetime('now'))",
                    (version,),
                )
                if self.verbose:
                    safe_print(f"  [DB] áp lược đồ phiên bản {version}")

        if self.verbose and current == 0:
            safe_print(f"  [DB] sẵn sàng: {self.path}")

    # ------------------------------------------------------------

    def tables(self) -> List[str]:
        rows = self.query(
            "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
        )
        return [r["name"] for r in rows]

    def stats(self) -> Dict[str, Any]:
        """Số liệu cho `/health` và cho báo cáo đánh giá."""
        out: Dict[str, Any] = {"path": self.path, "schema_version": SCHEMA_VERSION}
        for table in ("research_tasks", "briefs", "url_cache", "usage_log",
                      "review_log", "webhook_log"):
            try:
                row = self.query_one(f"SELECT COUNT(*) AS n FROM {table}")
                out[table] = row["n"] if row else 0
            except sqlite3.Error:
                out[table] = None
        if self.path != ":memory:" and os.path.exists(self.path):
            out["size_kb"] = round(os.path.getsize(self.path) / 1024, 1)
        return out

    def close(self) -> None:
        conn = getattr(self._local, "conn", None)
        if conn is not None:
            conn.close()
            self._local.conn = None
        # Đóng kết nối neo SAU CÙNG: đóng trước thì cơ sở dữ liệu trong RAM bị
        # xoá ngay, trong khi thread khác có thể còn đang đọc.
        if self._keeper is not None:
            self._keeper.close()
            self._keeper = None

    def __repr__(self) -> str:
        return f"Database({self.path})"


# Kết nối dùng chung của tiến trình
_shared: Optional[Database] = None
_shared_lock = threading.Lock()


def shared_db(path: Optional[str] = None) -> Database:
    """
    Kết nối dùng chung cho cả tiến trình.

    `main.py` và Product Fact Collector phải dùng cùng một file dữ liệu để cache
    URL thật sự được chia sẻ giữa các request.
    """
    global _shared
    with _shared_lock:
        if _shared is None or (path and path != _shared.path):
            _shared = Database(path)
        return _shared


def reset_shared_db() -> None:
    """Chỉ dùng trong phép thử: bỏ kết nối dùng chung."""
    global _shared
    with _shared_lock:
        if _shared is not None:
            _shared.close()
        _shared = None


# ============================================================
# TỰ KIỂM TRA:  python -m module_1.storage.db
# ============================================================

def _self_test() -> int:
    import tempfile

    from module_1.llm import enable_utf8_console

    enable_utf8_console()
    print("=" * 70)
    print("B3.1 — Kiểm tra Database (SQLite)")
    print("=" * 70)

    tmp = pathlib.Path(tempfile.mkdtemp(prefix="m1_db_"))
    db_path = tmp / "test.sqlite3"

    # ---------- 1. Tạo file và áp lược đồ ----------
    print("\n[1] khởi tạo tạo file và áp đủ 6 bảng")
    db = Database(str(db_path), verbose=False)
    print(f"    file: {db_path.name} | tồn tại: {db_path.exists()}")
    print(f"    bảng: {db.tables()}")
    expected = {"research_tasks", "briefs", "url_cache", "usage_log", "review_log",
                "webhook_log", "schema_version"}
    assert expected <= set(db.tables()), f"thiếu bảng: {expected - set(db.tables())}"
    assert db_path.exists()
    print("    -> OK")

    # ---------- 2. Tự tạo thư mục cha ----------
    print("\n[2] tự tạo thư mục cha nếu chưa có")
    nested = tmp / "a" / "b" / "c" / "deep.sqlite3"
    Database(str(nested), verbose=False)
    print(f"    {nested.relative_to(tmp)} tồn tại: {nested.exists()}")
    assert nested.exists()
    print("    -> OK")

    # ---------- 3. Migration chạy một lần ----------
    print("\n[3] mở lại cùng file -> KHÔNG áp lại lược đồ")
    db2 = Database(str(db_path), verbose=False)
    rows = db2.query("SELECT version FROM schema_version ORDER BY version")
    print(f"    schema_version trong bảng: {[r['version'] for r in rows]}")
    assert [r["version"] for r in rows] == sorted(MIGRATIONS), \
        "mỗi bước nâng lược đồ phải được ghi đúng một lần"
    print("    -> OK")

    # ---------- 3b. Nâng lược đồ từ bản cũ, KHÔNG mất dữ liệu ----------
    print("\n[3b] cơ sở dữ liệu đang ở lược đồ v1 -> nâng lên v2, dữ liệu còn nguyên")
    legacy_path = tmp / "legacy.sqlite3"
    legacy = sqlite3.connect(str(legacy_path))
    legacy.executescript("".join(s + ";" for s in MIGRATIONS[1]))
    legacy.execute(
        "CREATE TABLE schema_version (version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
    )
    legacy.execute("INSERT INTO schema_version VALUES (1, datetime('now'))")
    legacy.execute(
        "INSERT INTO briefs (brief_id, request_id, brief_json, created_at) "
        "VALUES ('br_old', 'rq_old', '{\"topic\":\"brief cũ\"}', datetime('now'))"
    )
    legacy.commit()
    legacy.close()

    upgraded = Database(str(legacy_path), verbose=False)
    cols = [r["name"] for r in upgraded.query("PRAGMA table_info(briefs)")]
    row = upgraded.query_one("SELECT brief_json FROM briefs WHERE brief_id='br_old'")
    print(f"    cột mới có mặt: {[c for c in cols if c.startswith('review')]}")
    print(f"    bảng review_log: {'review_log' in upgraded.tables()}")
    print(f"    brief cũ còn nguyên: {row['brief_json']}")
    assert {"review_comment", "reviewed_at", "reviewed_by"} <= set(cols)
    assert "review_log" in upgraded.tables()
    assert row is not None, "nâng lược đồ KHÔNG được mất dữ liệu cũ"
    upgraded.close()
    print("    -> OK")

    # ---------- 3c. Nâng từ v2 lên v3 (B3.3) ----------
    print("\n[3c] cơ sở dữ liệu đang ở v2 -> nâng lên v3, brief đã duyệt còn nguyên")
    v2_path = tmp / "v2.sqlite3"
    v2 = sqlite3.connect(str(v2_path))
    v2.executescript("".join(s + ";" for s in MIGRATIONS[1]))
    v2.executescript("".join(s + ";" for s in MIGRATIONS[2]))
    v2.execute(
        "CREATE TABLE schema_version (version INTEGER NOT NULL, applied_at TEXT NOT NULL)"
    )
    v2.executemany("INSERT INTO schema_version VALUES (?, datetime('now'))",
                   [(1,), (2,)])
    v2.execute(
        "INSERT INTO briefs (brief_id, request_id, brief_json, review_status, "
        "reviewed_by, created_at) VALUES ('br_v2', 'rq_v2', '{}', 'approved', "
        "'bao', datetime('now'))"
    )
    v2.commit()
    v2.close()

    up3 = Database(str(v2_path), verbose=False)
    versions = [r["version"] for r in up3.query("SELECT version FROM schema_version")]
    kept = up3.query_one("SELECT review_status, reviewed_by FROM briefs "
                         "WHERE brief_id='br_v2'")
    print(f"    schema_version: {versions}")
    print(f"    bảng webhook_log: {'webhook_log' in up3.tables()}")
    print(f"    brief đã duyệt còn nguyên: {kept['review_status']} by {kept['reviewed_by']}")
    assert versions == [1, 2, 3], f"phải áp đúng bước còn thiếu, nhận {versions}"
    assert "webhook_log" in up3.tables()
    assert kept["review_status"] == "approved", "nâng lược đồ không được mất trạng thái duyệt"
    up3.close()
    print("    -> OK")

    # ---------- 4. WAL và pragma ----------
    print("\n[4] bật WAL để ghi không chặn đọc")
    mode = db.query_one("PRAGMA journal_mode")
    fk = db.query_one("PRAGMA foreign_keys")
    print(f"    journal_mode={mode[0]} | foreign_keys={fk[0]}")
    assert str(mode[0]).lower() == "wal"
    print("    -> OK")

    # ---------- 5. Giao dịch ghi: rollback khi lỗi ----------
    print("\n[5] lỗi giữa giao dịch -> rollback, không ghi nửa vời")
    with db.write() as conn:
        conn.execute(
            "INSERT INTO research_tasks (request_id, status, updated_at) "
            "VALUES ('rq_ok', 'PROCESSING', datetime('now'))"
        )
    try:
        with db.write() as conn:
            conn.execute(
                "INSERT INTO research_tasks (request_id, status, updated_at) "
                "VALUES ('rq_rollback', 'PROCESSING', datetime('now'))"
            )
            raise RuntimeError("lỗi giả lập giữa giao dịch")
    except RuntimeError:
        pass
    ids = [r["request_id"] for r in db.query("SELECT request_id FROM research_tasks")]
    print(f"    còn lại trong bảng: {ids}")
    assert ids == ["rq_ok"], "bản ghi của giao dịch lỗi phải bị rollback"
    print("    -> OK")

    # ---------- 6. Kết nối riêng theo thread ----------
    print("\n[6] thread khác -> kết nối riêng, vẫn đọc ghi được")
    result: Dict[str, Any] = {}

    def worker():
        try:
            with db.write() as conn:
                conn.execute(
                    "INSERT INTO research_tasks (request_id, status, updated_at) "
                    "VALUES ('rq_thread', 'PROCESSING', datetime('now'))"
                )
            row = db.query_one(
                "SELECT status FROM research_tasks WHERE request_id='rq_thread'"
            )
            result["status"] = row["status"]
        except Exception as exc:                 # noqa: BLE001
            result["error"] = f"{type(exc).__name__}: {exc}"

    thread = threading.Thread(target=worker)
    thread.start()
    thread.join()
    print(f"    kết quả từ thread phụ: {result}")
    assert "error" not in result, result.get("error")
    assert result["status"] == "PROCESSING"
    # Thread chính đọc lại được bản ghi do thread phụ ghi
    row = db.query_one("SELECT status FROM research_tasks WHERE request_id='rq_thread'")
    assert row is not None, "thread chính phải thấy dữ liệu thread phụ đã commit"
    print("    -> OK (đây là lý do phải dùng threading.local cho kết nối)")

    # ---------- 7. Dữ liệu còn sau khi 'restart' ----------
    print("\n[7] đóng rồi mở lại -> dữ liệu vẫn còn (mục đích của cả bước B3.1)")
    db.close()
    db3 = Database(str(db_path), verbose=False)
    rows = db3.query("SELECT request_id FROM research_tasks ORDER BY request_id")
    print(f"    đọc lại: {[r['request_id'] for r in rows]}")
    assert len(rows) == 2
    print("    -> OK")

    # ---------- 8. stats() ----------
    print("\n[8] stats() cho /health và báo cáo")
    stats = db3.stats()
    print(f"    {stats}")
    assert stats["research_tasks"] == 2 and stats["briefs"] == 0
    assert stats["schema_version"] == SCHEMA_VERSION and "size_kb" in stats
    print("    -> OK")

    # ---------- 9. Chế độ :memory: ----------
    print("\n[9] chế độ :memory: dùng được cho phép thử")
    mem = Database(":memory:", verbose=False)
    print(f"    {mem} | bảng: {len(mem.tables())}")
    assert expected <= set(mem.tables())
    assert mem.stats()["path"] == ":memory:"
    print("    -> OK")

    # ---------- 9b. :memory: phải dùng chung được giữa các thread ----------
    print("\n[9b] :memory: — thread khác phải thấy ĐÚNG cơ sở dữ liệu đó")
    # Lỗi tìm ra 24/11/2026: sqlite3.connect(":memory:") cho mỗi kết nối một cơ
    # sở dữ liệu riêng. Vì kết nối là theo từng thread, thread xử lý request
    # nhận một cơ sở dữ liệu RỖNG và API trả 500 "no such table: briefs".
    # Phép thử [9] không bắt được vì nó chỉ chạy một thread.
    with mem.write() as conn:
        conn.execute(
            "INSERT INTO research_tasks (request_id, status, updated_at) "
            "VALUES ('rq_mem', 'PROCESSING', datetime('now'))"
        )
    seen: Dict[str, Any] = {}

    def mem_worker() -> None:
        try:
            seen["tables"] = len(mem.tables())
            row = mem.query_one(
                "SELECT status FROM research_tasks WHERE request_id='rq_mem'"
            )
            seen["status"] = row["status"] if row else None
        except Exception as exc:                 # noqa: BLE001
            seen["error"] = f"{type(exc).__name__}: {exc}"

    t = threading.Thread(target=mem_worker)
    t.start()
    t.join()
    print(f"    thread phụ thấy: {seen}")
    assert "error" not in seen, (
        f"thread phụ không đọc được cơ sở dữ liệu trong RAM: {seen.get('error')}"
    )
    assert seen["status"] == "PROCESSING", \
        "thread phụ phải thấy đúng bản ghi thread chính đã ghi"
    assert expected <= set(mem.tables())
    print("    -> OK (đây là lý do dùng URI mode=memory&cache=shared + kết nối neo)")

    print("\n[9c] hai Database :memory: KHÔNG được dùng chung dữ liệu")
    mem_a = Database(":memory:", verbose=False)
    mem_b = Database(":memory:", verbose=False)
    with mem_a.write() as conn:
        conn.execute(
            "INSERT INTO research_tasks (request_id, status, updated_at) "
            "VALUES ('rq_a', 'PROCESSING', datetime('now'))"
        )
    in_b = mem_b.query_one("SELECT 1 FROM research_tasks WHERE request_id='rq_a'")
    print(f"    bản ghi của A xuất hiện trong B: {in_b is not None}")
    assert in_b is None, (
        "hai phép thử chạy song song sẽ nhìn thấy dữ liệu của nhau — mỗi "
        "Database phải có tên riêng"
    )
    mem_a.close()
    mem_b.close()
    print("    -> OK")

    # ---------- 10. shared_db ----------
    print("\n[10] shared_db() trả cùng một kết nối cho cả tiến trình")
    reset_shared_db()
    a = shared_db(str(db_path))
    b = shared_db()
    print(f"    cùng đối tượng: {a is b} | {a.path == b.path}")
    assert a is b, "main.py và Fact Collector phải dùng chung một file dữ liệu"
    reset_shared_db()
    print("    -> OK")

    db3.close()
    mem.close()
    import shutil
    shutil.rmtree(tmp, ignore_errors=True)

    print("\n" + "=" * 70)
    print("TẤT CẢ PHÉP THỬ Database ĐẠT")
    print("=" * 70)
    return 0


if __name__ == "__main__":
    sys.exit(_self_test())
