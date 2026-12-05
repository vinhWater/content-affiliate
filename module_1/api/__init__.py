"""
Gói `module_1.api` — các nhóm endpoint tách khỏi `main.py`
===========================================================

    from module_1.api.routes_brief import router as brief_router
"""

from typing import Any

__all__ = ["router"]


def __getattr__(name: str) -> Any:
    if name == "router":
        from .routes_brief import router

        return router
    raise AttributeError(f"module {__name__!r} không có thuộc tính {name!r}")
