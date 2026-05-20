"""
技能注册表：收集 `@tool` 函数、执行工具调用、导出自我认知元数据。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.tools import BaseTool

_logger = logging.getLogger(__name__)

_TOOLS: list[BaseTool] | None = None


def _load_tools() -> list[BaseTool]:
    global _TOOLS
    if _TOOLS is not None:
        return _TOOLS
    from backend.skills.desktop_skills import get_system_status, open_url_in_browser, search_web

    _TOOLS = [open_url_in_browser, get_system_status, search_web]
    return _TOOLS


def get_local_tools() -> list[BaseTool]:
    """仅本地 Python 技能（不含 MCP）。"""
    return list(_load_tools())


def get_all_tools() -> list[BaseTool]:
    """返回本地 + MCP 注册的 LangChain Tool 列表。"""
    tools = get_local_tools()
    try:
        from backend.mcp.manager import get_mcp_manager, mcp_invoke_for_langchain

        mgr = get_mcp_manager()
        if mgr.ready:
            mcp_tools = mgr.registry.as_langchain_tools(mcp_invoke_for_langchain)
            by_name = {t.name: t for t in tools}
            for t in mcp_tools:
                by_name[t.name] = t
            return list(by_name.values())
    except Exception as exc:
        _logger.debug("MCP tools not loaded: %s", exc)
    return tools


def get_tool_by_name(name: str) -> BaseTool | None:
    for t in get_all_tools():
        if t.name == name:
            return t
    return None


def _resolve_tool_name(name: str) -> str:
    """LangChain 安全名 → 注册名。"""
    tool = get_tool_by_name(name)
    if tool is not None:
        return name
    try:
        from backend.mcp.registry import get_tool_registry, _langchain_safe_name

        reg = get_tool_registry()
        if reg.has(name):
            return name
        for spec in reg.list_specs():
            if _langchain_safe_name(spec.name) == name:
                return spec.name
    except Exception:
        pass
    return name


def execute_tool(name: str, arguments: dict[str, Any]) -> str:
    """执行单个工具（本地或 MCP）；异常时返回可读错误字符串。"""
    resolved = _resolve_tool_name(name)
    tool = get_tool_by_name(resolved) or get_tool_by_name(name)
    if tool is not None:
        try:
            result = tool.invoke(arguments or {})
            return str(result)
        except Exception as exc:
            _logger.warning("tool %s invoke failed: %s", name, exc)
            return f"工具「{name}」执行失败：{exc}"

    try:
        from backend.mcp.registry import get_tool_registry
        from backend.mcp.manager import mcp_invoke_for_langchain

        reg = get_tool_registry()
        if reg.has(resolved):
            return mcp_invoke_for_langchain(resolved, arguments or {})
    except Exception as exc:
        _logger.debug("MCP execute skip: %s", exc)

    return f"错误：未知工具「{name}」。"


def get_skills_metadata() -> list[dict[str, str]]:
    """提取本地技能 name / description，供 Self-Awareness 快照。"""
    meta: list[dict[str, str]] = []
    for t in get_local_tools():
        desc = (t.description or "").strip().replace("\n", " ")
        if len(desc) > 240:
            desc = desc[:237] + "..."
        meta.append({"name": t.name, "description": desc, "source": "local"})
    return meta
