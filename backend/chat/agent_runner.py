"""
Agent 工具调用执行器：与 RAGPipeline 平级，专责 bind_tools + 工具闭环。

流程：
1. 组装 System（自我认知 + 温记忆 + 工具使用说明）+ 热记忆 + 用户问题
2. llm.bind_tools → 首次 invoke
3. 若有 tool_calls → 本地执行 → ToolMessage → 二次 invoke 生成自然语言回答
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from backend.chat.conversation_invoke import history_to_messages
from backend.chat.memory_context import MemoryContext, format_warm_memory_block
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory
from backend.skills.base import execute_tool, get_all_tools

_logger = logging.getLogger(__name__)

_AGENT_SYSTEM_PREFIX = """你是 XiaoDesk 桌面智能助手，当前处于 **Agent（本地工具）模式**。
你可以调用已注册的本地 Python 工具完成用户请求（如打开浏览器、查询本机状态）。
规则：
- 仅在确有需要时调用工具；纯聊天或知识问答无需强行调用。
- 调用工具后，根据工具返回结果用中文向用户简洁汇报。
- 工具执行在本机进行，不要编造未返回的数据。
"""


def run_agent(
    question: str,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
) -> str:
    """
    同步执行 Agent 工具链；由 rag_gateway 在线程池中调用。
    """
    q = (question or "").strip()
    if not q:
        return "请输入有效问题。"

    mem = memory or MemoryContext()
    try:
        config = RAGConfig()
        llm = LLMFactory().create(config)
        tools = get_all_tools()
        if not tools:
            return "当前未注册任何本地技能，无法执行 Agent 模式。"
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
        _logger.warning("agent_runner LLM unavailable: %s", exc)
        return "Agent 模式需要配置有效的对话 API Key，当前无法调用大模型。"
    except Exception as exc:
        _logger.warning("agent_runner failed: %s", exc)
        return f"本地技能执行遇到问题，请稍后重试。（{exc}）"


def _build_messages(
    question: str,
    *,
    self_awareness: str,
    memory: MemoryContext,
) -> list[BaseMessage]:
    warm_block = format_warm_memory_block(memory.warm_facts)
    parts = [_AGENT_SYSTEM_PREFIX.strip()]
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
    _logger.info("agent tool_call name=%s args=%r", name, args)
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
