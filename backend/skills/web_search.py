"""
已弃用：请使用 `backend.skills.desktop_skills.search_web`。

保留 `web_search` 名称别名，避免旧会话/解析器报错。
"""

from __future__ import annotations

from langchain_core.tools import tool

from backend.skills.search_engine import run_search_web


@tool
def web_search(query: str) -> str:
    """（别名）请优先使用 search_web。在互联网搜索最新信息。"""
    return run_search_web(query)
