"""
Agent ReAct 工具循环：LLM → 解析/执行 tool → observation → 再次 LLM → final answer。

Thinking 模式：assistant 消息必须原样保留（含 reasoning_content），禁止重建 AIMessage。
"""

from __future__ import annotations

import logging
from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from backend.chat.message_preservation import append_assistant_as_is, invoke_llm
from backend.chat.response_contract import ToolCallRecord
from backend.trace.collector import TraceCollector
from backend.chat.tool_parser import (
    ParsedToolCall,
    content_implies_tool_use,
    extract_tool_calls,
    known_tool_names_from_tools,
    sanitize_agent_answer,
)
from backend.skills.base import execute_tool

_logger = logging.getLogger(__name__)

_FINAL_NUDGE = (
    "请仅根据上文工具返回的信息，用中文输出面向用户的最终回答。"
    "不要输出任何工具调用标记、JSON 或 <local> 标签。"
)


def _build_synthesizer_context(
    system_msg: BaseMessage,
    user_msg: BaseMessage,
    tool_records: list[ToolCallRecord],
) -> list[BaseMessage]:
    """构建 synthesizer（主模型）的干净上下文。

    只包含 system prompt、原始用户问题、格式化工具结果。
    不包含 planner（快模型）的 assistant 历史。
    """
    parts = ["工具执行结果如下：", ""]
    for i, rec in enumerate(tool_records, 1):
        preview = str(rec.output)[:1200]
        parts.append(f"### {rec.tool_name}（{i}）\n{preview}\n")
    parts.append("请基于以上工具返回的信息，用中文输出面向用户的最终回答。")
    return [
        system_msg,
        user_msg,
        HumanMessage(content="\n".join(parts)),
    ]


def _all_outputs_confirm_requests(records: list[ToolCallRecord]) -> bool:
    """是否所有工具输出都是确认请求，无需 Synthesizer 深度推理。"""
    if not records:
        return False
    return all("CONFIRM_REQUIRED" in (rec.output or "") for rec in records)


def run_tool_loop(
    llm_with_tools: BaseChatModel,
    messages: list[BaseMessage],
    tools: list[Any],
    *,
    max_rounds: int = 3,
    final_nudge: str = _FINAL_NUDGE,
    collector: TraceCollector | None = None,
    llm_fast: BaseChatModel | None = None,
) -> tuple[str, list[ToolCallRecord]]:
    """
    执行完整 tool use → observation → reasoning 闭环。

    返回 (final_answer, tool_records)。仅对返回给前端的字符串做 sanitize。

    llm_fast 非 None 时用于所有工具决策轮次，llm_with_tools 仅用于最终回答生成。
    synthesizer 使用干净上下文（不含 planner assistant 历史），避免
    thinking 模型校验非 thinking 模型消息的 reasoning_content。
    """
    # 保存原始上下文，供 synthesizer 使用
    _system_msg = messages[0]
    _user_msg = messages[-1]

    _rid = getattr(collector, "request_id", "") if collector else ""

    def _cancelled() -> bool:
        if not _rid:
            return False
        from backend.chat.cancellation import is_cancelled
        return is_cancelled(_rid)

    tool_record_maker = llm_fast or llm_with_tools  # 工具决策用快模型
    tool_records: list[ToolCallRecord] = []
    known = known_tool_names_from_tools(tools)
    rounds = max(1, max_rounds)

    for round_idx in range(rounds):
        if _cancelled():
            return "已取消当前请求。", tool_records
        ai_msg = invoke_llm(tool_record_maker, messages, tag=f"agent_tool_loop_r{round_idx + 1}")
        native_calls = list(getattr(ai_msg, "tool_calls", None) or [])
        parsed_calls = (
            extract_tool_calls(ai_msg, known_tool_names=known) if not native_calls else []
        )

        if native_calls or parsed_calls:
            append_assistant_as_is(messages, ai_msg)

            if native_calls:
                _append_tool_results_from_native(messages, ai_msg, native_calls, tool_records, collector)
            else:
                _append_tool_results_from_parsed(messages, parsed_calls, tool_records, collector)

            _logger.info(
                "[agent] tool round %d/%d native=%d parsed=%d",
                round_idx + 1,
                rounds,
                len(native_calls),
                len(parsed_calls),
            )
            continue

        raw_answer = _content_to_str(ai_msg)
        if content_implies_tool_use(raw_answer):
            parsed_calls = extract_tool_calls(ai_msg, known_tool_names=known)
            if parsed_calls:
                append_assistant_as_is(messages, ai_msg)
                _append_tool_results_from_parsed(messages, parsed_calls, tool_records, collector)
                _logger.info("[agent] recovered tool calls from text round=%d", round_idx + 1)
                continue

        clean = sanitize_agent_answer(raw_answer)
        if clean:
            if tool_records and llm_fast is not None and not _all_outputs_confirm_requests(tool_records):
                if _cancelled():
                    return _fallback_from_tool_outputs(tool_records), tool_records
                synth_msgs = _build_synthesizer_context(_system_msg, _user_msg, tool_records)
                final_msg = invoke_llm(llm_with_tools, synth_msgs, tag="agent_tool_loop_main_final")
                final_clean = sanitize_agent_answer(_content_to_str(final_msg))
                return (final_clean or clean or _fallback_from_tool_outputs(tool_records)), tool_records
            return clean, tool_records

        if tool_records:
            messages.append(HumanMessage(content=final_nudge))
            continue

        return raw_answer or "[TASK_FAILED] 抱歉，我暂时无法处理这个请求，请稍后重试。", tool_records

    if _cancelled():
        return _fallback_from_tool_outputs(tool_records) if tool_records else "已取消当前请求。", tool_records
    messages.append(HumanMessage(content=final_nudge))
    final_msg = invoke_llm(tool_record_maker, messages, tag="agent_tool_loop_final")
    native_final = list(getattr(final_msg, "tool_calls", None) or [])
    parsed_final = (
        extract_tool_calls(final_msg, known_tool_names=known) if not native_final else []
    )

    if native_final or parsed_final:
        append_assistant_as_is(messages, final_msg)
        if native_final:
            _append_tool_results_from_native(messages, final_msg, native_final, tool_records, collector)
        else:
            _append_tool_results_from_parsed(messages, parsed_final, tool_records, collector)
        if not _all_outputs_confirm_requests(tool_records):
            if _cancelled():
                return _fallback_from_tool_outputs(tool_records), tool_records
            synth_msgs = _build_synthesizer_context(_system_msg, _user_msg, tool_records)
            final_msg = invoke_llm(llm_with_tools, synth_msgs, tag="agent_tool_loop_final_after_tools")

    clean = sanitize_agent_answer(_content_to_str(final_msg))
    if clean:
        return clean, tool_records
    if tool_records:
        return _fallback_from_tool_outputs(tool_records), tool_records
    return "[TASK_FAILED] 未能根据检索结果生成回答，请稍后重试。", tool_records


# ---------------------------------------------------------------------------
# Async 版本：用于全异步调用链
# ---------------------------------------------------------------------------

async def run_tool_loop_async(
    llm_with_tools: BaseChatModel,
    messages: list[BaseMessage],
    tools: list[Any],
    *,
    max_rounds: int = 3,
    final_nudge: str = _FINAL_NUDGE,
    collector: TraceCollector | None = None,
    llm_fast: BaseChatModel | None = None,
) -> tuple[str, list[ToolCallRecord]]:
    """异步版 run_tool_loop。"""
    from backend.chat.message_preservation import invoke_llm_async
    from backend.skills.base import execute_tool_async

    _system_msg = messages[0]
    _user_msg = messages[-1]
    _rid = getattr(collector, "request_id", "") if collector else ""

    def _cancelled_async() -> bool:
        if not _rid:
            return False
        from backend.chat.cancellation import is_cancelled
        return is_cancelled(_rid)

    tool_record_maker = llm_fast or llm_with_tools
    tool_records: list[ToolCallRecord] = []
    known = known_tool_names_from_tools(tools)
    rounds = max(1, max_rounds)

    for round_idx in range(rounds):
        if _cancelled_async():
            return "已取消当前请求。", tool_records
        ai_msg = await invoke_llm_async(tool_record_maker, messages, tag=f"agent_tool_loop_r{round_idx + 1}")
        native_calls = list(getattr(ai_msg, "tool_calls", None) or [])
        parsed_calls = (
            extract_tool_calls(ai_msg, known_tool_names=known) if not native_calls else []
        )

        if native_calls or parsed_calls:
            append_assistant_as_is(messages, ai_msg)
            if native_calls:
                for tc in native_calls:
                    rec = await _run_tool_call_dict_async(tc, collector)
                    tool_records.append(rec)
                    call_id = str(tc.get("id", "")).strip()
                    messages.append(ToolMessage(content=str(rec.output), tool_call_id=call_id))
            else:
                for p in parsed_calls:
                    rec = await _execute_parsed_async(p, collector)
                    tool_records.append(rec)
                    messages.append(ToolMessage(content=str(rec.output), tool_call_id=p.id))
            continue

        raw_answer = _content_to_str(ai_msg)
        if content_implies_tool_use(raw_answer):
            parsed_calls = extract_tool_calls(ai_msg, known_tool_names=known)
            if parsed_calls:
                append_assistant_as_is(messages, ai_msg)
                for p in parsed_calls:
                    rec = await _execute_parsed_async(p, collector)
                    tool_records.append(rec)
                    messages.append(ToolMessage(content=str(rec.output), tool_call_id=p.id))
                continue

        clean = sanitize_agent_answer(raw_answer)
        if clean:
            if tool_records and llm_fast is not None and not _all_outputs_confirm_requests(tool_records):
                if _cancelled_async():
                    return _fallback_from_tool_outputs(tool_records), tool_records
                synth_msgs = _build_synthesizer_context(_system_msg, _user_msg, tool_records)
                final_msg = await invoke_llm_async(llm_with_tools, synth_msgs, tag="agent_tool_loop_main_final")
                final_clean = sanitize_agent_answer(_content_to_str(final_msg))
                return (final_clean or clean or _fallback_from_tool_outputs(tool_records)), tool_records
            return clean, tool_records

        if tool_records:
            messages.append(HumanMessage(content=final_nudge))
            continue
        return raw_answer or "[TASK_FAILED] 抱歉，我暂时无法处理这个请求，请稍后重试。", tool_records

    if _cancelled_async():
        return _fallback_from_tool_outputs(tool_records) if tool_records else "已取消当前请求。", tool_records
    messages.append(HumanMessage(content=final_nudge))
    final_msg = await invoke_llm_async(tool_record_maker, messages, tag="agent_tool_loop_final")
    native_final = list(getattr(final_msg, "tool_calls", None) or [])
    parsed_final = (
        extract_tool_calls(final_msg, known_tool_names=known) if not native_final else []
    )

    if native_final or parsed_final:
        append_assistant_as_is(messages, final_msg)
        if native_final:
            for tc in native_final:
                rec = await _run_tool_call_dict_async(tc, collector)
                tool_records.append(rec)
        else:
            for p in parsed_final:
                rec = await _execute_parsed_async(p, collector)
                tool_records.append(rec)
        if not _all_outputs_confirm_requests(tool_records):
            if _cancelled_async():
                return _fallback_from_tool_outputs(tool_records), tool_records
            synth_msgs = _build_synthesizer_context(_system_msg, _user_msg, tool_records)
            final_msg = await invoke_llm_async(llm_with_tools, synth_msgs, tag="agent_tool_loop_final_after_tools")

    clean = sanitize_agent_answer(_content_to_str(final_msg))
    if clean:
        return clean, tool_records
    if tool_records:
        return _fallback_from_tool_outputs(tool_records), tool_records
    return "[TASK_FAILED] 未能根据检索结果生成回答，请稍后重试。", tool_records


async def _run_tool_call_dict_async(tc: dict[str, Any], collector: TraceCollector | None = None) -> ToolCallRecord:
    from backend.skills.base import execute_tool_async

    name = str(tc.get("name", "")).strip()
    args = tc.get("args") or {}
    try:
        output = await execute_tool_async(name, args)
    except Exception:
        if collector is not None:
            collector.record_tool_call(tool_name=name, input=args, output="<error>")
        raise
    if collector is not None:
        collector.record_tool_call(tool_name=name, input=args, output=output)
    return ToolCallRecord(tool_name=name, input=args, output=output)


async def _execute_parsed_async(call: ParsedToolCall, collector: TraceCollector | None = None) -> ToolCallRecord:
    from backend.skills.base import execute_tool_async

    try:
        output = await execute_tool_async(call.name, call.args if isinstance(call.args, dict) else {})
    except Exception:
        if collector is not None:
            collector.record_tool_call(tool_name=call.name, input=call.args, output="<error>")
        raise
    if collector is not None:
        collector.record_tool_call(tool_name=call.name, input=call.args, output=output)
    return ToolCallRecord(tool_name=call.name, input=call.args, output=output)


def _append_tool_results_from_native(
    messages: list[BaseMessage],
    ai_msg: AIMessage,
    native_calls: list[dict[str, Any]],
    tool_records: list[ToolCallRecord],
    collector: TraceCollector | None = None,
) -> None:
    """使用模型原生 tool_calls（id 与 assistant 消息一致）。"""
    for tc in native_calls:
        rec = _run_tool_call_dict(tc, collector)
        tool_records.append(rec)
        call_id = str(tc.get("id", "")).strip()
        if not call_id:
            from backend.chat.tool_parser import new_tool_call_id
            _logger.warning("[agent] native tool_call missing id name=%s", tc.get("name"))
            call_id = new_tool_call_id()
        messages.append(
            ToolMessage(
                content=str(rec.output),
                tool_call_id=call_id,
            )
        )


def _append_tool_results_from_parsed(
    messages: list[BaseMessage],
    parsed_calls: list[ParsedToolCall],
    tool_records: list[ToolCallRecord],
    collector: TraceCollector | None = None,
) -> None:
    """正文解析出的工具调用（无原生 tool_calls 时的兜底；assistant 已 as-is 追加）。"""
    for p in parsed_calls:
        rec = _execute_parsed(p, collector)
        tool_records.append(rec)
        messages.append(
            ToolMessage(
                content=str(rec.output),
                tool_call_id=p.id,
            )
        )


def _run_tool_call_dict(
    tc: dict[str, Any], collector: TraceCollector | None = None
) -> ToolCallRecord:
    name = str(tc.get("name", "")).strip()
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    _logger.info("[agent] tool_call name=%s args=%r", name, args)
    try:
        output = execute_tool(name, args)
    except Exception:
        if collector is not None:
            collector.record_tool_call(tool_name=name, input=args, output="<error>")
        raise
    if collector is not None:
        collector.record_tool_call(tool_name=name, input=args, output=output)
    return ToolCallRecord(tool_name=name, input=args, output=output)


def _execute_parsed(
    call: ParsedToolCall, collector: TraceCollector | None = None
) -> ToolCallRecord:
    _logger.info("[agent] tool_call name=%s args=%r", call.name, call.args)
    try:
        output = execute_tool(call.name, call.args if isinstance(call.args, dict) else {})
    except Exception:
        if collector is not None:
            collector.record_tool_call(
                tool_name=call.name, input=call.args, output="<error>"
            )
        raise
    if collector is not None:
        collector.record_tool_call(tool_name=call.name, input=call.args, output=output)
    return ToolCallRecord(
        tool_name=call.name,
        input=call.args,
        output=output,
    )


def _fallback_from_tool_outputs(records: list[ToolCallRecord]) -> str:
    parts = ["[TASK_FAILED] 根据检索结果，摘要如下：", ""]
    for i, rec in enumerate(records, 1):
        preview = str(rec.output)[:1200]
        parts.append(f"### 工具 {rec.tool_name}（{i}）\n{preview}\n")
    parts.append("（模型未返回终稿，以上为工具原始输出。）")
    return "\n".join(parts)


def _content_to_str(message: BaseMessage) -> str:
    content = getattr(message, "content", message)
    if isinstance(content, str):
        return content.strip() or ""
    if isinstance(content, list):
        texts = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                texts.append(str(block.get("text", "")))
            else:
                texts.append(str(block))
        return "\n".join(t for t in texts if t).strip()
    return str(content).strip()
