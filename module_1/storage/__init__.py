"""
Gói `module_1.storage` — lưu trữ bền bằng SQLite (B3.1)
========================================================

    from module_1.storage import TaskRepository, SqliteURLCache, shared_db

Import lười để `python -m module_1.storage.db` không nạp file hai lần.
"""

from typing import Any

__all__ = [
    "Database",
    "shared_db",
    "reset_shared_db",
    "DEFAULT_DB_PATH",
    "SCHEMA_VERSION",
    "TaskRepository",
    "TaskAlreadyExists",
    "SqliteURLCache",
    "UsageRepository",
    "STATUS_PROCESSING",
    "STATUS_COMPLETED",
    "STATUS_FAILED",
    "TERMINAL_STATUSES",
    "REVIEW_PENDING",
    "REVIEW_APPROVED",
    "REVIEW_REJECTED",
]

_DB_NAMES = {"Database", "shared_db", "reset_shared_db", "DEFAULT_DB_PATH",
             "SCHEMA_VERSION"}


def __getattr__(name: str) -> Any:
    if name in _DB_NAMES:
        from . import db

        return getattr(db, name)
    if name in __all__:
        from . import repository

        return getattr(repository, name)
    raise AttributeError(f"module {__name__!r} không có thuộc tính {name!r}")
