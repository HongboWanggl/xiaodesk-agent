"""
轻量、无状态的 OpenAI 兼容 Chat Completions 客户端（直连 HTTP，不经过 LangChain ChatOpenAI）。

设计目标：
- 每次 invoke 独立请求，不保存 reasoning / session / tool state
- 默认 DeepSeek: POST {base}/chat/completions
"""

from __future__ import annotations

import json
import logging
import threading
from dataclasses import dataclass, field
from typing import Any

import requests

from backend.rag.exceptions import RAGInitializationError

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 线程级 token 累加器（每个请求积累其所有 LLM 调用的 token 消耗）
# ---------------------------------------------------------------------------
_token_local = threading.local()


def reset_token_accumulator() -> None:
    _token_local.prompt_tokens = 0
    _token_local.completion_tokens = 0
    _token_local.total_tokens = 0


def _accumulate_tokens(usage: dict[str, int]) -> None:
    for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
        v = usage.get(k, 0)
        if v:
            setattr(_token_local, k, getattr(_token_local, k, 0) + v)


def get_cumulative_tokens() -> dict[str, int]:
    return {
        "prompt_tokens": getattr(_token_local, "prompt_tokens", 0),
        "completion_tokens": getattr(_token_local, "completion_tokens", 0),
        "total_tokens": getattr(_token_local, "total_tokens", 0),
    }

DEFAULT_API_BASE = "https://api.deepseek.com/v1"
DEFAULT_CHAT_MODEL = "deepseek-chat"
# 会触发 reasoning_content 回传要求的模型名片段
_REASONING_MODEL_MARKERS = ("reasoner", "r1", "thinking")


@dataclass(frozen=True)
class ChatCompletionResult:
    """单次 completion 解析结果。"""

    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    reasoning_content: str | None = None
    token_usage: dict[str, int] = field(default_factory=dict)  # prompt_tokens, completion_tokens, total_tokens


class LLMClient:
    """
    纯 stateless HTTP 客户端。

    - `invoke(messages)` → 仅返回 assistant 文本
    - `complete(messages, tools=...)` → 文本 + 标准 tool_calls（供 Agent 使用）
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str,
        base_url: str = DEFAULT_API_BASE,
        temperature: float = 0.2,
        timeout: float = 120.0,
    ) -> None:
        key = (api_key or "").strip()
        if not key:
            raise RAGInitializationError("API Key 为空，无法创建 LLMClient。")
        self._api_key = key
        self._model = normalize_chat_model(model)
        self._base_url = (base_url or DEFAULT_API_BASE).rstrip("/")
        self._temperature = temperature
        self._timeout = timeout

    @property
    def model(self) -> str:
        return self._model

    @property
    def base_url(self) -> str:
        return self._base_url

    def invoke(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None) -> str:
        """无状态调用，仅返回最终 assistant 文本（丢弃 reasoning）。"""
        return self.complete(messages, tools=tools).content

    async def invoke_async(self, messages: list[dict[str, Any]], *, tools: list[dict[str, Any]] | None = None) -> str:
        """异步调用，返回 assistant 文本。"""
        result = await self.complete_async(messages, tools=tools)
        return result.content

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> ChatCompletionResult:
        """调用 chat/completions，解析 content 与 tool_calls。"""
        cleaned = strip_reasoning_from_messages(messages)
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": cleaned,
            "temperature": self._temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        # ---- 诊断日志 ----
        rc_msgs = []
        for i, m in enumerate(cleaned):
            if m.get("reasoning_content"):
                rc_msgs.append(f"  [{i}] role={m.get('role')} has_reasoning=True "
                               f"rc_len={len(str(m.get('reasoning_content', '')))}")
        if rc_msgs:
            _logger.warning(
                "[diag] model=%s tools=%s messages=%d reasoning_in=%d:\n%s",
                self._model, bool(tools), len(cleaned), len(rc_msgs),
                "\n".join(rc_msgs),
            )
        # ---- 诊断日志结束 ----

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            resp = requests.post(
                url,
                headers=headers,
                json=payload,
                timeout=self._timeout,
            )
        except requests.RequestException as exc:
            raise RAGInitializationError(f"LLM HTTP 请求失败: {exc}") from exc

        if resp.status_code >= 400:
            detail = _safe_error_body(resp)
            raise RAGInitializationError(
                f"LLM API 错误 HTTP {resp.status_code}: {detail}"
            )

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise RAGInitializationError(f"LLM 响应非 JSON: {exc}") from exc

        return _parse_completion_response(data)

    async def complete_async(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> ChatCompletionResult:
        """异步调用 chat/completions（httpx）。"""
        import httpx

        cleaned = strip_reasoning_from_messages(messages)
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": cleaned,
            "temperature": self._temperature,
            "stream": False,
        }
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"

        url = f"{self._base_url}/chat/completions"
        headers = {
            "Authorization": f"Bearer {self._api_key}",
            "Content-Type": "application/json",
        }

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                resp = await client.post(url, headers=headers, json=payload)
        except Exception as exc:
            raise RAGInitializationError(f"LLM HTTP 请求失败: {exc}") from exc

        if resp.status_code >= 400:
            detail = _safe_error_body_httpx(resp)
            raise RAGInitializationError(
                f"LLM API 错误 HTTP {resp.status_code}: {detail}"
            )

        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise RAGInitializationError(f"LLM 响应非 JSON: {exc}") from exc

        return _parse_completion_response(data)


def normalize_chat_model(model: str) -> str:
    """避免使用会进入 reasoning/thinking 模式的模型名。"""
    name = (model or "").strip() or DEFAULT_CHAT_MODEL
    lower = name.lower()
    if any(m in lower for m in _REASONING_MODEL_MARKERS):
        _logger.warning(
            "模型 %s 可能启用 reasoning 模式，已切换为 %s（stateless 架构）",
            name,
            DEFAULT_CHAT_MODEL,
        )
        return DEFAULT_CHAT_MODEL
    return name


def strip_reasoning_from_messages(messages: list[dict[str, Any]], *, preserve_reasoning: bool = True) -> list[dict[str, Any]]:
    """清洗出站消息。默认 保留 reasoning_content（thinking 模型需要回传）。
    设置 preserve_reasoning=False 显式移除。"""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        m = dict(msg)
        if not preserve_reasoning:
            m.pop("reasoning_content", None)
        extra = m.get("additional_kwargs")
        if isinstance(extra, dict):
            extra = dict(extra)
            if not preserve_reasoning:
                extra.pop("reasoning_content", None)
            if extra:
                m["additional_kwargs"] = extra
            else:
                m.pop("additional_kwargs", None)
        cleaned.append(m)
    return cleaned


def _parse_completion_response(data: dict[str, Any]) -> ChatCompletionResult:
    choices = data.get("choices") or []
    if not choices:
        raise RAGInitializationError("LLM 响应缺少 choices。")

    message = choices[0].get("message") or {}
    if not isinstance(message, dict):
        raise RAGInitializationError("LLM 响应 message 格式无效。")

    content = message.get("content")
    if content is None:
        text = ""
    elif isinstance(content, str):
        text = content
    else:
        text = str(content)

    reasoning = message.get("reasoning_content")
    if reasoning is None:
        reasoning = None
    elif isinstance(reasoning, str):
        reasoning = reasoning.strip() or None
    else:
        reasoning = str(reasoning)

    tool_calls = _parse_api_tool_calls(message.get("tool_calls"))

    usage = data.get("usage") or {}
    token_usage: dict[str, int] = {}
    if isinstance(usage, dict):
        for k in ("prompt_tokens", "completion_tokens", "total_tokens"):
            v = usage.get(k)
            if isinstance(v, (int, float)):
                token_usage[k] = int(v)
    if token_usage:
        _accumulate_tokens(token_usage)

    return ChatCompletionResult(
        content=text.strip(),
        tool_calls=tool_calls,
        reasoning_content=reasoning,
        token_usage=token_usage,
    )


def _parse_api_tool_calls(raw: Any) -> list[dict[str, Any]]:
    if not raw or not isinstance(raw, list):
        return []

    out: list[dict[str, Any]] = []
    for tc in raw:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function") or {}
        if not isinstance(fn, dict):
            continue
        name = str(fn.get("name", "")).strip()
        if not name:
            continue
        args_raw = fn.get("arguments", "{}")
        if isinstance(args_raw, dict):
            args = args_raw
        else:
            try:
                args = json.loads(str(args_raw))
            except json.JSONDecodeError:
                args = {}
        if not isinstance(args, dict):
            args = {}
        out.append(
            {
                "id": str(tc.get("id", "")),
                "name": name,
                "args": args,
                "type": "tool_call",
            }
        )
    return out


def _safe_error_body(resp: requests.Response) -> str:
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else body
        if isinstance(err, dict):
            return str(err.get("message", err))
        return str(err)[:500]
    except Exception:
        return (resp.text or "")[:500]


def _safe_error_body_httpx(resp: Any) -> str:
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else body
        if isinstance(err, dict):
            return str(err.get("message", err))[:300]
        return str(err)[:300]
    except Exception:
        return (resp.text or "")[:500]
