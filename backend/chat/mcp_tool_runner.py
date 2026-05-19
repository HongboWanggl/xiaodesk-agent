"""
MCP 工具调用执行器：bind_tools（MCP + 本地）→ 调用 → 二次生成。

MCP 未就绪时返回 None，由 rag_gateway 降级为 direct。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from backend.chat.conversation_invoke import history_to_messages
from backend.chat.memory_context import MemoryContext, format_warm_memory_block
from backend.mcp.manager import get_mcp_manager, mcp_invoke_for_langchain
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory
from backend.skills.base import execute_tool, get_local_tools

_logger = logging.getLogger(__name__)

_MCP_SYSTEM_PREFIX = """你是 XiaoDesk 桌面智能助手，当前处于 **MCP 工具模式**。
你可以调用已注册的 MCP 工具（文件系统 / Shell / Git 等）完成用户请求。
规则：
- 仅在需要操作本机文件、执行命令或查询 git 时调用工具。
- 根据工具返回结果用中文简洁汇报，不要编造未返回的内容。
- 若工具返回降级提示，如实告知用户并给出可手动完成的建议。
"""


def run_mcp_tool(
    question: str,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
) -> str | None:
    """
    执行 MCP 工具链。返回 None 表示应 fallback 到 direct/rag。
    """
    q = (question or "").strip()
    if not q:
        return "请输入有效问题。"

    mgr = get_mcp_manager()
    if not mgr.ready:
        _logger.info("[MCP] fallback triggered reason=manager_not_ready")
        return None

    mem = memory or MemoryContext()
    try:
        config = RAGConfig()
        llm = LLMFactory().create(config)
        tools = _tools_for_mcp_mode()
        if not tools:
            _logger.info("[MCP] fallback triggered reason=no_tools")
            return None

        llm_with_tools = llm.bind_tools(tools)
        messages = _build_messages(q, self_awareness=self_awareness, memory=mem)

        ai_msg = llm_with_tools.invoke(messages)
        if not getattr(ai_msg, "tool_calls", None):
            return _content_to_str(ai_msg)

        messages.append(ai_msg)
        for tc in ai_msg.tool_calls:
            tool_result = _run_single_tool_call(tc)
            messages.append(
                ToolMessage(
                    content=tool_result,
                    tool_call_id=str(tc.get("id", "")),
                )
            )

        final = llm_with_tools.invoke(messages)
        return _content_to_str(final)
    except RAGInitializationError as exc:
        _logger.warning("mcp_tool_runner LLM unavailable: %s", exc)
        return None
    except Exception as exc:
        _logger.warning("mcp_tool_runner failed: %s", exc)
        return f"MCP 工具执行遇到问题：{exc}"


def _tools_for_mcp_mode() -> list[Any]:
    """MCP 模式优先 MCP 工具，并保留本地桌面技能。"""
    mgr = get_mcp_manager()
    mcp_tools = mgr.registry.as_langchain_tools(mcp_invoke_for_langchain)
    local = get_local_tools()
    by_name: dict[str, Any] = {}
    for t in local + mcp_tools:
        by_name[t.name] = t
    return list(by_name.values())


def _build_messages(
    question: str,
    *,
    self_awareness: str,
    memory: MemoryContext,
) -> list[BaseMessage]:
    warm_block = format_warm_memory_block(memory.warm_facts)
    parts = [_MCP_SYSTEM_PREFIX.strip()]
    if self_awareness.strip():
        parts.append(self_awareness.strip())
    if warm_block:
        parts.append(warm_block)
    system = "\n\n".join(parts)

    messages: list[BaseMessage] = [SystemMessage(content=system)]
    messages.extend(history_to_messages(memory.hot_history))
    messages.append(HumanMessage(content=question))
    return messages


def _run_single_tool_call(tool_call: dict[str, Any]) -> str:
    name = str(tool_call.get("name", "")).strip()
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    _logger.info("[MCP] tool invoked (llm) name=%s args=%r", name, args)
    return execute_tool(name, args)


def _content_to_str(message: BaseMessage) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content.strip() or "（模型未返回文本）"
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            else:
                texts.append(str(block))
        return "\n".join(t for t in texts if t).strip() or "（模型未返回文本）"
    return str(content)
