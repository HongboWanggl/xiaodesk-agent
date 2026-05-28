"""
MCP 工具调用执行器：bind_tools（MCP + 本地）→ 调用 → 二次生成。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from backend.chat.conversation_invoke import history_to_messages
from backend.chat.message_preservation import invoke_llm
from backend.chat.memory_context import MemoryContext, format_warm_memory_block
from backend.chat.response_contract import ToolCallRecord
from backend.chat.tool_run_result import ToolRunResult
from backend.mcp.manager import get_mcp_manager, mcp_invoke_for_langchain
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory
from backend.skills.base import execute_tool, get_local_tools
from backend.trace.collector import TraceCollector
_logger = logging.getLogger(__name__)

_MCP_SYSTEM_PREFIX = """你是 XiaoDesk 桌面智能助手，当前处于 **MCP 工具模式**。
你可以调用已注册的 MCP 工具（文件系统 / Shell / Git 等）完成用户请求。
规则：
- 仅在需要操作本机文件、执行命令或查询 git 时调用工具。
- 根据工具返回结果用中文简洁汇报，不要编造未返回的内容。
- 若工具返回降级提示，如实告知用户并给出可手动完成的建议。
"""


def _build_mcp_synthesizer_context(
    system_msg: BaseMessage,
    user_msg: BaseMessage,
    tool_records: list[ToolCallRecord],
) -> list[BaseMessage]:
    """构建 MCP synthesizer（主模型）的干净上下文。"""
    parts = ["MCP 工具执行结果如下：", ""]
    for i, rec in enumerate(tool_records, 1):
        preview = str(rec.output)[:1200]
        parts.append(f"### {rec.tool_name}（{i}）\n{preview}\n")
    parts.append("请基于以上 MCP 工具返回的信息，用中文简洁汇报结果。")
    return [
        system_msg,
        user_msg,
        HumanMessage(content="\n".join(parts)),
    ]


def run_mcp_tool(
    question: str,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
    collector: TraceCollector | None = None,
) -> ToolRunResult | None:
    """
    执行 MCP 工具链。返回 None 表示应 fallback 到 direct。
    """
    q = (question or "").strip()
    if not q:
        return ToolRunResult(answer="请输入有效问题。")

    mgr = get_mcp_manager()
    if not mgr.ready:
        _logger.info("[MCP] fallback triggered reason=manager_not_ready")
        return None

    mem = memory or MemoryContext()
    try:
        config = RAGConfig()
        llm = LLMFactory().create(config)
        fast_model = config.LLM_MODEL_FAST
        llm_fast = (
            LLMFactory().create(config, model=fast_model) if fast_model else None
        )
        tools = _tools_for_mcp_mode()
        if not tools:
            _logger.info("[MCP] fallback triggered reason=no_tools")
            return None

        llm_with_tools = llm.bind_tools(tools)
        llm_fast_with_tools = llm_fast.bind_tools(tools) if llm_fast else None
        messages = _build_messages(q, self_awareness=self_awareness, memory=mem)

        _system_msg = messages[0]
        _user_msg = messages[-1]

        tool_decider = llm_fast_with_tools or llm_with_tools
        _logger.warning(
            "[diag] mcp models: main=%s fast=%s (config_fast=%s) tool_decider=%s",
            getattr(getattr(llm_with_tools, 'client', None), 'model', '?'),
            getattr(getattr(llm_fast_with_tools, 'client', None), 'model', None) if llm_fast_with_tools else 'None',
            fast_model or 'None',
            'llm_fast' if llm_fast_with_tools else 'llm_main',
        )
        ai_msg = invoke_llm(tool_decider, messages, tag="mcp_tool_runner")
        if not getattr(ai_msg, "tool_calls", None):
            answer = _content_to_str(ai_msg)
            if not answer or answer == "（抱歉，我暂时无法处理这个请求，请稍后重试。）":
                _logger.info("[MCP] LLM returned empty content, fallback to direct")
                return None
            return ToolRunResult(answer=answer)

        tool_records: list[ToolCallRecord] = []
        messages.append(ai_msg)  # 原样保留 reasoning_content / additional_kwargs
        for tc in ai_msg.tool_calls:
            rec = _run_single_tool_call(tc, collector)
            tool_records.append(rec)
            messages.append(
                ToolMessage(
                    content=str(rec.output),
                    tool_call_id=str(tc.get("id", "")),
                )
            )

        # 最终回答使用主模型 + 干净上下文（不含 planner assistant 历史）
        synth_msgs = _build_mcp_synthesizer_context(
            _system_msg, _user_msg, tool_records
        )
        final = invoke_llm(llm_with_tools, synth_msgs, tag="mcp_tool_runner_final")
        return ToolRunResult(answer=_content_to_str(final), tool_calls=tool_records)
    except RAGInitializationError as exc:
        _logger.warning("mcp_tool_runner LLM unavailable: %s", exc)
        return None
    except Exception as exc:
        _logger.warning("mcp_tool_runner failed: %s", exc)
        return ToolRunResult(answer=f"MCP 工具执行遇到问题：{exc}")


async def run_mcp_tool_async(
    question: str,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
    collector: TraceCollector | None = None,
    max_rounds: int = 2,
) -> ToolRunResult | None:
    """异步版 run_mcp_tool，支持多轮重试。"""
    from backend.chat.message_preservation import invoke_llm_async
    from backend.skills.base import execute_tool_async

    q = (question or "").strip()
    if not q:
        return ToolRunResult(answer="请输入有效问题。")

    mgr = get_mcp_manager()
    if not mgr.ready:
        return None

    mem = memory or MemoryContext()
    try:
        config = RAGConfig()
        llm = LLMFactory().create(config)
        fast_model = config.LLM_MODEL_FAST
        llm_fast = LLMFactory().create(config, model=fast_model) if fast_model else None
        tools = _tools_for_mcp_mode()
        if not tools:
            return None

        llm_with_tools = llm.bind_tools(tools)
        llm_fast_with_tools = llm_fast.bind_tools(tools) if llm_fast else None
        messages = _build_messages(q, self_awareness=self_awareness, memory=mem)
        _system_msg = messages[0]
        _user_msg = messages[-1]

        _rid = getattr(collector, "request_id", "") if collector else ""

        def _cancelled() -> bool:
            if not _rid:
                return False
            from backend.chat.cancellation import is_cancelled
            return is_cancelled(_rid)

        tool_decider = llm_fast_with_tools or llm_with_tools
        tool_records: list[ToolCallRecord] = []
        rounds = max(1, min(max_rounds, 3))

        for _round in range(rounds):
            if _cancelled():
                return ToolRunResult(answer="已取消当前请求。")
            ai_msg = await invoke_llm_async(tool_decider, messages, tag=f"mcp_tool_runner_r{_round + 1}")
            if not getattr(ai_msg, "tool_calls", None):
                answer = _content_to_str(ai_msg)
                if answer and answer != "（抱歉，我暂时无法处理这个请求，请稍后重试。）" and tool_records:
                    break  # LLM 给出文本回答，结束决策循环
                if not answer or answer == "（抱歉，我暂时无法处理这个请求，请稍后重试。）":
                    if not tool_records:
                        _logger.info("[MCP] LLM returned empty content, fallback to direct")
                        return None
                    break
                break

            messages.append(ai_msg)
            for tc in ai_msg.tool_calls:
                name = str(tc.get("name", "")).strip()
                args = tc.get("args") or {}
                output = await execute_tool_async(name, args)
                if collector is not None:
                    collector.record_tool_call(tool_name=name, input=args, output=output)
                rec = ToolCallRecord(tool_name=name, input=args, output=output)
                tool_records.append(rec)
                messages.append(ToolMessage(content=str(output), tool_call_id=str(tc.get("id", ""))))

        if _cancelled():
            return ToolRunResult(answer="已取消当前请求。")
        synth_msgs = _build_mcp_synthesizer_context(_system_msg, _user_msg, tool_records)
        final = await invoke_llm_async(llm_with_tools, synth_msgs, tag="mcp_tool_runner_final")
        return ToolRunResult(answer=_content_to_str(final), tool_calls=tool_records)
    except RAGInitializationError as exc:
        _logger.warning("mcp_tool_runner async LLM unavailable: %s", exc)
        return None
    except Exception as exc:
        _logger.warning("mcp_tool_runner async failed: %s", exc)
        return ToolRunResult(answer=f"MCP 工具执行遇到问题：{exc}")


def _tools_for_mcp_mode() -> list[Any]:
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
    warm_block = format_warm_memory_block(
        memory.warm_facts, memories=memory.retrieved_memories
    )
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


def _run_single_tool_call(
    tool_call: dict[str, Any], collector: TraceCollector | None = None
) -> ToolCallRecord:
    name = str(tool_call.get("name", "")).strip()
    args = tool_call.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    _logger.info("[MCP] tool invoked (llm) name=%s args=%r", name, args)
    try:
        output = execute_tool(name, args)
    except Exception:
        if collector is not None:
            collector.record_tool_call(tool_name=name, input=args, output="<error>")
        raise
    if collector is not None:
        collector.record_tool_call(tool_name=name, input=args, output=output)
    return ToolCallRecord(tool_name=name, input=args, output=output)


def _content_to_str(message: BaseMessage) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content.strip() or "（抱歉，我暂时无法处理这个请求，请稍后重试。）"
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            else:
                texts.append(str(block))
        return "\n".join(t for t in texts if t).strip() or "（抱歉，我暂时无法处理这个请求，请稍后重试。）"
    return str(content)
