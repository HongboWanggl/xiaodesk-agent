"""
带热记忆的 LangChain 消息序列调用（direct / RAG 共用）。
"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage


def history_to_messages(history: list[dict[str, Any]]) -> list[BaseMessage]:
    """将 sqlite 历史转为 LangChain 消息（不含当前用户问题）。"""
    out: list[BaseMessage] = []
    for item in history:
        role = str(item.get("role", "")).lower()
        content = str(item.get("content", "")).strip()
        if not content:
            continue
        if role == "user":
            out.append(HumanMessage(content=content))
        elif role == "assistant":
            out.append(AIMessage(content=content))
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
    response = llm.invoke(messages)
    content = getattr(response, "content", response)
    return str(content)
