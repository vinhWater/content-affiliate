"""
Gói `module_1.graph` — điều phối bằng LangGraph (B2.1)
======================================================

    from module_1.graph import build_research_graph, run_research_graph

Import được làm **lười** (lazy): nạp `research_graph` ngay tại đây sẽ khiến
`python -m module_1.graph.research_graph` nạp file đó hai lần (một lần qua
package, một lần thành `__main__`), vừa in RuntimeWarning vừa tạo hai đối tượng
module riêng biệt — đúng cái bẫy đã gặp ở `module_1/main.py`.
"""

from typing import Any

__all__ = [
    "build_research_graph",
    "run_research_graph",
    "progress_percent",
    "to_langchain_todos",
    "GraphState",
    "GRAPH_VERSION",
    "NODE_SEQUENCE",
    "NODE_LABELS",
]


def __getattr__(name: str) -> Any:
    if name in __all__:
        from . import research_graph

        return getattr(research_graph, name)
    raise AttributeError(f"module {__name__!r} không có thuộc tính {name!r}")
