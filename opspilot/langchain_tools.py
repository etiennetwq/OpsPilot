"""
LangChain tool and retriever adapters wrapping OpsPilot's read-only investigation primitives.

Allows OpsPilot's Hybrid RAG (BM25 + BGE + FAISS) and SQLite read-only tools to plug
directly into standard LangChain / LangGraph ecosystems without duplicating business logic.
"""

from __future__ import annotations

import json
from typing import Any

from .agent import Agent
from .tool_agent import ContextArgs, SearchArgs, StatsArgs


def build_langchain_tools(agent: Agent) -> list[Any]:
    """
    Wrap OpsPilot's 4 read-only functions as native LangChain `StructuredTool` instances
    sharing the exact same strict Pydantic schemas used by `ToolAgent` and `LangGraphOpsPilot`.
    """
    from langchain_core.tools import StructuredTool

    def _search_logs(query: str, k: int = 5) -> str:
        return json.dumps(agent.logs.search(query, "hybrid", k), ensure_ascii=False)

    def _search_docs(query: str, k: int = 3) -> str:
        return json.dumps(agent.docs.search(query, "hybrid", min(k, 5)), ensure_ascii=False)

    def _get_context(line: int, radius: int = 2) -> str:
        return json.dumps(agent.tools.context(line, radius), ensure_ascii=False)

    def _log_stats(contains: str = "", level: str | None = None, start: int = 1, end: int | None = None) -> str:
        end_line = agent.tools.max_line if end is None else end
        rows = agent.tools.filtered_stats(contains, level, start, end_line)
        return json.dumps({"total": sum(r["count"] for r in rows), "by_level": rows}, ensure_ascii=False)

    return [
        StructuredTool.from_function(
            func=_search_logs,
            name="search_logs",
            description="Search redacted operational logs with BM25 + BGE Hybrid RAG.",
            args_schema=SearchArgs,
        ),
        StructuredTool.from_function(
            func=_search_docs,
            name="search_docs",
            description="Search troubleshooting runbooks (JSON / Markdown / PDF chunks).",
            args_schema=SearchArgs,
        ),
        StructuredTool.from_function(
            func=_get_context,
            name="get_context",
            description="Fetch neighboring log lines around a given line number.",
            args_schema=ContextArgs,
        ),
        StructuredTool.from_function(
            func=_log_stats,
            name="log_stats",
            description="Count matching log rows grouped by severity level.",
            args_schema=StatsArgs,
        ),
    ]
