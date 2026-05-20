"""
带热记忆的 LangChain 消息序列调用（direct / RAG 共用）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage

from backend.chat.message_preservation import ai_message_from_history_item, invoke_llm


def history_to_messages(history: list[dict[str, Any]]) -> list[BaseMessage]:
    """将 sqlite 历史转为 LangChain 消息（保留 reasoning_content / tool_calls 若存在）。"""
    out: list[BaseMessage] = []
    for item in history:
        role = str(item.get("role", "")).lower()
        content = str(item.get("content", "")).strip()
        if role == "user":
            if not content:
                continue
            out.append(HumanMessage(content=content))
        elif role == "assistant":
            if not content and not item.get("reasoning_content") and not item.get("tool_calls"):
                continue
            out.append(ai_message_from_history_item(item))
    return out


def invoke_with_memory(
    llm: BaseChatModel,
    *,
    system: str,
    history: list[dict[str, Any]],
    question: str,
) -> str:
    """System + 热记忆历史 + 当前 human 问题。"""
    messages: list[BaseMessage] = [SystemMessage(content=system)]
    messages.extend(history_to_messages(history))
    messages.append(HumanMessage(content=(question or "").strip()))
    response = invoke_llm(llm, messages, tag="invoke_with_memory")
    content = getattr(response, "content", response)
    return str(content)
