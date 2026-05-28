"""
LangChain BaseChatModel 适配层：内部使用 stateless LLMClient，保持 RAG / Agent 链路不变。
"""

from __future__ import annotations

import json
from typing import Any, Callable, Sequence

from langchain_core.callbacks import CallbackManagerForLLMRun
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool
from pydantic import Field

from backend.rag.llm_client import LLMClient, strip_reasoning_from_messages


class StatelessChatModel(BaseChatModel):
    """
    可嵌入 LangChain LCEL（prompt | llm | StrOutputParser）及 bind_tools Agent 流程。

    不保存 reasoning state；每次 invoke 为独立 HTTP 请求。
    """

    client: LLMClient
    bound_tools: list[Any] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "stateless_http_chat"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {
            "model": self.client.model,
            "base_url": self.client.base_url,
        }

    def bind_tools(
        self,
        tools: Sequence[dict[str, Any] | type | Callable[..., Any] | BaseTool],
        *,
        tool_choice: str | None = None,
        **kwargs: Any,
    ) -> StatelessChatModel:
        """与 ChatOpenAI 一致：返回绑定工具的新实例（无额外 state）。"""
        del tool_choice, kwargs
        return self.model_copy(update={"bound_tools": list(tools)})

    def _generate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        del stop, run_manager, kwargs
        api_messages = messages_to_api_dicts(messages)
        openai_tools = (
            [langchain_tool_to_openai_schema(t) for t in self.bound_tools]
            if self.bound_tools
            else None
        )
        result = self.client.complete(api_messages, tools=openai_tools)

        extra_kwargs: dict[str, Any] = {}
        if result.reasoning_content:
            extra_kwargs["reasoning_content"] = result.reasoning_content
        ai = AIMessage(
            content=result.content or "",
            tool_calls=result.tool_calls or [],
            additional_kwargs=extra_kwargs,
        )
        return ChatResult(generations=[ChatGeneration(message=ai)])

    async def _agenerate(
        self,
        messages: list[BaseMessage],
        stop: list[str] | None = None,
        run_manager: CallbackManagerForLLMRun | None = None,
        **kwargs: Any,
    ) -> ChatResult:
        """异步 LLM 调用（LangChain async 入口）。"""
        del stop, run_manager, kwargs
        api_messages = messages_to_api_dicts(messages)
        openai_tools = (
            [langchain_tool_to_openai_schema(t) for t in self.bound_tools]
            if self.bound_tools
            else None
        )
        result = await self.client.complete_async(api_messages, tools=openai_tools)

        extra_kwargs: dict[str, Any] = {}
        if result.reasoning_content:
            extra_kwargs["reasoning_content"] = result.reasoning_content
        ai = AIMessage(
            content=result.content or "",
            tool_calls=result.tool_calls or [],
            additional_kwargs=extra_kwargs,
        )
        return ChatResult(generations=[ChatGeneration(message=ai)])

    async def ainvoke(self, input: Any, config: Any = None, **kwargs: Any) -> AIMessage:
        """异步 invoke（返回 AIMessage）。"""
        from langchain_core.messages import BaseMessage as _BM

        out = await super().ainvoke(input, config=config, **kwargs)
        if isinstance(out, AIMessage):
            return out
        if isinstance(out, _BM):
            return AIMessage(content=str(getattr(out, "content", out)))
        return AIMessage(content=str(out))

    def invoke(self, input: Any, config: Any = None, **kwargs: Any) -> AIMessage:
        """显式返回 AIMessage（Agent / memory_extractor 依赖 .content / .tool_calls）。"""
        out = super().invoke(input, config=config, **kwargs)
        if isinstance(out, AIMessage):
            return out
        if isinstance(out, BaseMessage):
            return AIMessage(content=str(getattr(out, "content", out)))
        return AIMessage(content=str(out))


def messages_to_api_dicts(messages: list[BaseMessage]) -> list[dict[str, Any]]:
    """LangChain Message → OpenAI Chat API 字典（含 reasoning_content）。"""
    out: list[dict[str, Any]] = []
    preserve_reasoning = False
    for msg in messages:
        if isinstance(msg, AIMessage):
            # 检查 msg 是否有 reasoning_content 属性或 additional_kwargs 中包含
            if hasattr(msg, "reasoning_content") and msg.reasoning_content:
                preserve_reasoning = True
                break
            # 如果使用 additional_kwargs
            kwargs = getattr(msg, "additional_kwargs", {})
            if kwargs.get("reasoning_content"):
                preserve_reasoning = True
                break
    for msg in messages:
        converted = _message_to_api_dict(msg)
        if converted:
            out.append(converted)
    return strip_reasoning_from_messages(out, preserve_reasoning=preserve_reasoning)


def _message_to_api_dict(msg: BaseMessage) -> dict[str, Any] | None:
    if isinstance(msg, SystemMessage):
        return {"role": "system", "content": _content_to_str(msg.content)}
    if isinstance(msg, HumanMessage):
        return {"role": "user", "content": _content_to_str(msg.content)}
    if isinstance(msg, ToolMessage):
        return {
            "role": "tool",
            "content": _content_to_str(msg.content),
            "tool_call_id": str(getattr(msg, "tool_call_id", "") or ""),
        }
    if isinstance(msg, AIMessage):
        payload: dict[str, Any] = {
            "role": "assistant",
            "content": _content_to_str(msg.content) or None,
        }
        extra = getattr(msg, "additional_kwargs", None) or {}
        rc = extra.get("reasoning_content") or getattr(msg, "reasoning_content", None)
        if rc:
            payload["reasoning_content"] = str(rc)
        tool_calls = getattr(msg, "tool_calls", None) or []
        if tool_calls:
            payload["tool_calls"] = [_lc_tool_call_to_api(tc) for tc in tool_calls]
        return payload
    role = getattr(msg, "type", "user")
    if role == "human":
        role = "user"
    elif role == "ai":
        role = "assistant"
    return {"role": role, "content": _content_to_str(getattr(msg, "content", ""))}


def _lc_tool_call_to_api(tc: dict[str, Any]) -> dict[str, Any]:
    name = str(tc.get("name", ""))
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    return {
        "id": str(tc.get("id", "")),
        "type": "function",
        "function": {
            "name": name,
            "arguments": json.dumps(args, ensure_ascii=False),
        },
    }


def langchain_tool_to_openai_schema(tool: Any) -> dict[str, Any]:
    """LangChain BaseTool → OpenAI tools[] 条目。"""
    name = str(getattr(tool, "name", "") or "")
    description = str(getattr(tool, "description", "") or "")[:2000]
    parameters: dict[str, Any] = {"type": "object", "properties": {}, "required": []}

    schema = getattr(tool, "args_schema", None)
    if schema is not None:
        try:
            if hasattr(schema, "model_json_schema"):
                parameters = schema.model_json_schema()
            elif hasattr(schema, "schema"):
                parameters = schema.schema()
        except Exception:
            pass
        parameters = _simplify_json_schema(parameters)

    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": parameters,
        },
    }


def _simplify_json_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """去掉部分 JSON Schema 扩展键，降低不兼容 provider 的拒绝率。"""
    if not isinstance(schema, dict):
        return {"type": "object", "properties": {}}
    out = dict(schema)
    out.pop("$defs", None)
    out.pop("definitions", None)
    return out


def _content_to_str(content: Any) -> str:
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                elif "text" in block:
                    parts.append(str(block["text"]))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content)


