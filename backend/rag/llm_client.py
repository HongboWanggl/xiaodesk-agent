"""
轻量、无状态的 OpenAI 兼容 Chat Completions 客户端（直连 HTTP，不经过 LangChain ChatOpenAI）。

设计目标：
- 每次 invoke 独立请求，不保存 reasoning / session / tool state
- 出站消息剥离 reasoning_content，避免 DeepSeek thinking 模式 400
- 默认 DeepSeek: POST {base}/chat/completions
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

import requests

from backend.rag.exceptions import RAGInitializationError

_logger = logging.getLogger(__name__)

DEFAULT_API_BASE = "https://api.deepseek.com/v1"
DEFAULT_CHAT_MODEL = "deepseek-v4-pro"
# 会触发 reasoning_content 回传要求的模型名片段
_REASONING_MODEL_MARKERS = ("reasoner", "r1", "thinking")


@dataclass(frozen=True)
class ChatCompletionResult:
    """单次 completion 解析结果（不含 reasoning_content）。"""

    content: str
    tool_calls: list[dict[str, Any]] = field(default_factory=list)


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

    def complete(
        self,
        messages: list[dict[str, Any]],
        *,
        tools: list[dict[str, Any]] | None = None,
    ) -> ChatCompletionResult:
        """调用 chat/completions，解析 content 与 tool_calls。"""
        payload: dict[str, Any] = {
            "model": self._model,
            "messages": strip_reasoning_from_messages(messages),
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


def strip_reasoning_from_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """从出站 API 消息中移除 reasoning_content 等 thinking 字段。"""
    cleaned: list[dict[str, Any]] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        m = dict(msg)
        m.pop("reasoning_content", None)
        extra = m.get("additional_kwargs")
        if isinstance(extra, dict):
            extra = dict(extra)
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

    tool_calls = _parse_api_tool_calls(message.get("tool_calls"))
    return ChatCompletionResult(content=text.strip(), tool_calls=tool_calls)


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
