"""
多轮对话中保留 AIMessage 完整结构（thinking 模式要求 reasoning_content 原样回传）。
"""

from __future__ import annotations

import logging
import os
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

_logger = logging.getLogger(__name__)

_DEBUG_ENV = "AGENT_DEBUG_MESSAGES"


def extract_reasoning_content(message: BaseMessage) -> str | None:
    """从 AIMessage 提取 reasoning/thinking 正文。"""
    if not isinstance(message, AIMessage):
        return None

    extra = getattr(message, "additional_kwargs", None) or {}
    if isinstance(extra, dict):
        rc = extra.get("reasoning_content")
        if rc is not None and str(rc).strip():
            return str(rc)

    direct = getattr(message, "reasoning_content", None)
    if direct is not None and str(direct).strip():
        return str(direct)

    content = message.content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if not isinstance(block, dict):
                continue
            btype = str(block.get("type", "")).lower()
            if btype in ("reasoning", "thinking", "reasoning_content"):
                text = block.get("text") or block.get("reasoning") or block.get("content")
                if text:
                    parts.append(str(text))
        if parts:
            return "\n".join(parts)

    return None


def append_assistant_as_is(messages: list[BaseMessage], ai_msg: AIMessage) -> None:
    """将模型返回的 assistant 消息原样加入 history（禁止重建）。"""
    messages.append(ai_msg)


def assistant_message_keys(message: AIMessage) -> list[str]:
    """列出 assistant 消息上的字段名（含 additional_kwargs 子键）。"""
    keys: set[str] = set()
    if hasattr(message, "model_fields"):
        keys.update(message.model_fields.keys())
    if hasattr(message, "model_dump"):
        try:
            keys.update(message.model_dump().keys())
        except Exception:
            pass
    keys.update(k for k in vars(message) if not k.startswith("_"))

    extra = getattr(message, "additional_kwargs", None) or {}
    if isinstance(extra, dict):
        for k in extra:
            keys.add(f"additional_kwargs.{k}")

    if extract_reasoning_content(message):
        keys.add("reasoning_content(present)")

    native_tc = getattr(message, "tool_calls", None) or []
    if native_tc:
        keys.add("tool_calls(present)")

    return sorted(keys)


def log_assistant_messages_before_invoke(
    messages: list[BaseMessage],
    tag: str,
) -> None:
    """每次 LLM 调用前记录所有 assistant 消息的字段键（便于排查 reasoning 丢失）。"""
    for i, msg in enumerate(messages):
        if not isinstance(msg, AIMessage):
            continue
        keys = assistant_message_keys(msg)
        rc = extract_reasoning_content(msg)
        _logger.info(
            "[agent] %s before_invoke assistant[%d] keys=%s reasoning_present=%s tool_calls=%d",
            tag,
            i,
            keys,
            bool(rc),
            len(getattr(msg, "tool_calls", None) or []),
        )
        if _debug_enabled():
            print(f"[debug] {tag} assistant[{i}] keys:", keys)
            print(f"[debug] {tag} assistant[{i}] reasoning_content:", rc)
            print(f"[debug] {tag} assistant[{i}] full_message:", message_to_debug_dict(msg))


def _debug_enabled() -> bool:
    return os.getenv(_DEBUG_ENV, "").lower() in ("1", "true", "yes")


def message_to_debug_dict(message: BaseMessage) -> dict[str, Any]:
    """可安全打印的消息摘要。"""
    base: dict[str, Any] = {"type": message.type}
    content = getattr(message, "content", "")
    if isinstance(content, str):
        base["content"] = content[:200] + ("…" if len(content) > 200 else "")
    elif isinstance(content, list):
        base["content"] = f"<{len(content)} blocks>"
    else:
        base["content"] = str(content)[:200]

    if isinstance(message, AIMessage):
        extra = dict(getattr(message, "additional_kwargs", None) or {})
        base["reasoning_content"] = extra.get("reasoning_content") or getattr(
            message, "reasoning_content", None
        )
        base["tool_calls"] = getattr(message, "tool_calls", None) or []
        base["additional_kwargs"] = extra
        base["response_metadata"] = getattr(message, "response_metadata", None) or {}
        base["id"] = getattr(message, "id", None)

    return base


def invoke_llm(llm: Any, messages: list[BaseMessage], *, tag: str = "agent") -> AIMessage:
    """同步 invoke 前记录 assistant 字段；返回 AIMessage（不剥离 reasoning）。"""
    log_assistant_messages_before_invoke(messages, tag)
    result = llm.invoke(messages)
    if isinstance(result, AIMessage):
        return result
    _logger.warning("%s: LLM returned non-AIMessage type=%s", tag, type(result).__name__)
    return AIMessage(content=_content_to_str(result))


async def invoke_llm_async(llm: Any, messages: list[BaseMessage], *, tag: str = "agent") -> AIMessage:
    """异步 invoke；返回 AIMessage。"""
    log_assistant_messages_before_invoke(messages, tag)
    result = await llm.ainvoke(messages)
    if isinstance(result, AIMessage):
        return result
    _logger.warning("%s: LLM returned non-AIMessage type=%s", tag, type(result).__name__)
    return AIMessage(content=_content_to_str(result))


def ai_message_from_history_item(item: dict[str, Any]) -> AIMessage:
    """SQLite 历史 → AIMessage（若条目含 reasoning/tool 元数据则恢复）。"""
    content = item.get("content", "")
    if isinstance(content, str):
        content_str = content.strip()
    else:
        content_str = str(content)

    extra: dict[str, Any] = dict(item.get("additional_kwargs") or {})
    rc = item.get("reasoning_content")
    if rc is not None and str(rc).strip():
        extra["reasoning_content"] = str(rc)

    kwargs: dict[str, Any] = {
        "content": content_str,
        "additional_kwargs": extra,
    }
    tool_calls = item.get("tool_calls")
    if tool_calls:
        kwargs["tool_calls"] = tool_calls
    msg_id = item.get("id")
    if msg_id:
        kwargs["id"] = msg_id
    return AIMessage(**kwargs)


def _content_to_str(message: BaseMessage) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    return str(content)
