"""
从 AIMessage 或纯文本中解析工具调用（兼容 OpenAI tool_calls、additional_kwargs 与 <local> 等伪格式）。
"""

from __future__ import annotations

import json
import re
import uuid
from dataclasses import dataclass
from typing import Any

from langchain_core.messages import AIMessage, BaseMessage

# 模型在正文中输出的工具标记（不应进入最终 answer）
_TOOL_MARKERS = re.compile(
    r"<local>|</local>|<tool_call>|</tool_call>|"
    r"<function_calls>|</function_calls>|<invoke\s|</invoke>|"
    r'"tool_calls"\s*:|"function_call"\s*:|"name"\s*:\s*"(?:search_web|web_search)"',
    re.IGNORECASE,
)

_LOCAL_TAG = re.compile(r"<local>\s*([^<\s]+)\s*</local>", re.IGNORECASE)
_TOOL_CALL_BLOCK = re.compile(
    r"<tool_call>\s*(\{.*?\})\s*</tool_call>",
    re.IGNORECASE | re.DOTALL,
)
_JSON_TOOL_OBJECT = re.compile(
    r'\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"arguments"\s*:\s*(\{.*?\})\s*\}',
    re.IGNORECASE | re.DOTALL,
)
_JSON_TOOL_OBJECT_ALT = re.compile(
    r'\{\s*"tool"\s*:\s*"([^"]+)"\s*,\s*"arguments"\s*:\s*(\{.*?\})\s*\}',
    re.IGNORECASE | re.DOTALL,
)
_FUNCTION_NAME_JSON = re.compile(
    r'"function"\s*:\s*\{\s*"name"\s*:\s*"([^"]+)"\s*,\s*"arguments"\s*:\s*(".*?"|\{.*?\})\s*\}',
    re.IGNORECASE | re.DOTALL,
)
_INVOKE_CALL = re.compile(
    r"\b(search_web|web_search|open_url_in_browser|get_system_status|[\w]+__[\w]+)\s*\(\s*(\{.*?\})\s*\)",
    re.IGNORECASE | re.DOTALL,
)
_FUNCTION_CALLS_BLOCK = re.compile(
    r"<function_calls>\s*(.*?)\s*</function_calls>",
    re.IGNORECASE | re.DOTALL,
)
_INVOKE_XML = re.compile(
    r"<invoke\s+name\s*=\s*[\"']([^\"']+)[\"']\s*>(.*?)</invoke>",
    re.IGNORECASE | re.DOTALL,
)
_PARAM_XML = re.compile(
    r"<parameter\s+name\s*=\s*[\"']([^\"']+)[\"']\s*>(.*?)</parameter>",
    re.IGNORECASE | re.DOTALL,
)

_STRIP_PATTERNS = (
    _LOCAL_TAG,
    _TOOL_CALL_BLOCK,
    _FUNCTION_CALLS_BLOCK,
    re.compile(r"<tool_call>.*?</tool_call>", re.IGNORECASE | re.DOTALL),
    re.compile(r"\{[^{}]*\"name\"\s*:\s*\"(?:search_web|web_search|[\w]+__[\w]+)\"[^{}]*\}", re.DOTALL),
)


@dataclass(frozen=True)
class ParsedToolCall:
    """归一化后的单次工具调用。"""

    id: str
    name: str
    args: dict[str, Any]


def new_tool_call_id() -> str:
    return f"call_{uuid.uuid4().hex[:12]}"


def known_tool_names_from_tools(tools: list[Any]) -> set[str]:
    names: set[str] = set()
    for t in tools:
        n = getattr(t, "name", None)
        if n:
            names.add(str(n))
    return names


def extract_tool_calls(
    message: BaseMessage,
    *,
    known_tool_names: set[str] | None = None,
) -> list[ParsedToolCall]:
    """
    从 AIMessage 提取工具调用：优先 LangChain `tool_calls`，再 additional_kwargs，最后解析正文。
    """
    if not isinstance(message, AIMessage):
        text = _message_text(message)
        return _parse_text_tool_calls(text, known_tool_names=known_tool_names)

    calls: list[ParsedToolCall] = []

    native = getattr(message, "tool_calls", None) or []
    for tc in native:
        parsed = _from_langchain_dict(tc)
        if parsed:
            calls.append(parsed)

    if calls:
        return calls

    extra = getattr(message, "additional_kwargs", None) or {}
    if isinstance(extra, dict):
        for raw in extra.get("tool_calls") or []:
            parsed = _from_openai_tool_chunk(raw)
            if parsed:
                calls.append(parsed)
        fc = extra.get("function_call")
        if fc and isinstance(fc, dict):
            parsed = _from_function_call_dict(fc)
            if parsed:
                calls.append(parsed)

    if calls:
        return calls

    text = _message_text(message)
    return _parse_text_tool_calls(text, known_tool_names=known_tool_names)


def content_implies_tool_use(text: str) -> bool:
    """正文是否像「仅工具调用、尚无最终回答」。"""
    t = (text or "").strip()
    if not t:
        return False
    if _TOOL_MARKERS.search(t):
        return True
    return bool(_parse_text_tool_calls(t))


_TASK_FAILED_MARKER = re.compile(r"\[TASK_FAILED\]\s*", re.IGNORECASE)


def sanitize_agent_answer(text: str) -> str:
    """移除可能泄露给用户的工具调用标记、JSON 块、内部标记。"""
    out = (text or "").strip()
    if not out:
        return ""
    for pat in _STRIP_PATTERNS:
        out = pat.sub("", out)
    out = _TASK_FAILED_MARKER.sub("", out)
    # 剥离工具参数残留 JSON（如 <local> 标签去掉后剩 {"query": "..."}）
    out = re.sub(
        r'^\s*\{\s*"(?:query|arguments|args)"\s*:\s*[^}]+\}\s*$',
        "",
        out,
        flags=re.MULTILINE,
    ).strip()
    out = re.sub(r"\n{3,}", "\n\n", out).strip()
    if not out or content_implies_tool_use(out):
        return ""
    return out


def _message_text(message: BaseMessage) -> str:
    content = getattr(message, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
            else:
                parts.append(str(block))
        return "\n".join(parts)
    return str(content or "")


def _from_langchain_dict(tc: Any) -> ParsedToolCall | None:
    if not isinstance(tc, dict):
        return None
    name = str(tc.get("name", "")).strip()
    if not name:
        return None
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    tid = str(tc.get("id") or "").strip() or new_tool_call_id()
    return ParsedToolCall(id=tid, name=name, args=args)


def _from_openai_tool_chunk(raw: Any) -> ParsedToolCall | None:
    if not isinstance(raw, dict):
        return None
    fn = raw.get("function")
    if not isinstance(fn, dict):
        return None
    name = str(fn.get("name", "")).strip()
    if not name:
        return None
    args_raw = fn.get("arguments", "{}")
    args = _parse_args_value(args_raw)
    tid = str(raw.get("id") or "").strip() or new_tool_call_id()
    return ParsedToolCall(id=tid, name=name, args=args)


def _from_function_call_dict(fc: dict[str, Any]) -> ParsedToolCall | None:
    name = str(fc.get("name", "")).strip()
    if not name:
        return None
    args = _parse_args_value(fc.get("arguments", "{}"))
    return ParsedToolCall(id=new_tool_call_id(), name=name, args=args)


def _parse_args_value(raw: Any) -> dict[str, Any]:
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    s = raw.strip()
    if not s:
        return {}
    try:
        parsed = json.loads(s)
        return parsed if isinstance(parsed, dict) else {}
    except json.JSONDecodeError:
        return {}


def _parse_text_tool_calls(
    text: str,
    *,
    known_tool_names: set[str] | None = None,
) -> list[ParsedToolCall]:
    t = (text or "").strip()
    if not t:
        return []

    seen: set[tuple[str, str]] = set()
    out: list[ParsedToolCall] = []

    def _add(name: str, args: dict[str, Any]) -> None:
        name = name.strip()
        if not name:
            return
        if known_tool_names and name not in known_tool_names:
            # 允许 MCP 安全名或未在 bind 列表中的名称，由 execute_tool 解析
            pass
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen:
            return
        seen.add(key)
        out.append(ParsedToolCall(id=new_tool_call_id(), name=name, args=args))

    for m in _TOOL_CALL_BLOCK.finditer(t):
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                name = str(obj.get("name") or obj.get("tool") or "").strip()
                args = obj.get("arguments") or obj.get("args") or {}
                if name:
                    _add(name, args if isinstance(args, dict) else {})
        except json.JSONDecodeError:
            continue

    for pat in (_JSON_TOOL_OBJECT, _JSON_TOOL_OBJECT_ALT):
        for m in pat.finditer(t):
            name = m.group(1).strip()
            try:
                args = json.loads(m.group(2))
            except json.JSONDecodeError:
                args = {}
            _add(name, args if isinstance(args, dict) else {})

    for m in _FUNCTION_NAME_JSON.finditer(t):
        name = m.group(1).strip()
        args = _parse_args_value(m.group(2))
        _add(name, args)

    for m in _INVOKE_CALL.finditer(t):
        try:
            args = json.loads(m.group(2))
        except json.JSONDecodeError:
            args = {}
        _add(m.group(1), args if isinstance(args, dict) else {})

    # <local>web_search</local> 后常跟 JSON 或 query 行
    for m in _LOCAL_TAG.finditer(t):
        name = m.group(1).strip()
        tail = t[m.end() : m.end() + 400]
        args: dict[str, Any] = {}
        jm = re.search(r"\{[^{}]*\}", tail, re.DOTALL)
        if jm:
            try:
                obj = json.loads(jm.group(0))
                if isinstance(obj, dict):
                    args = obj.get("arguments") or obj.get("args") or obj
                    if not isinstance(args, dict):
                        args = obj
            except json.JSONDecodeError:
                pass
        if not args and name in ("search_web", "web_search"):
            qm = re.search(r'["\']?query["\']?\s*[:=]\s*["\']([^"\']+)["\']', tail)
            if qm:
                args = {"query": qm.group(1)}
        _add(name, args)

    # <function_calls><invoke name="X">[...]</invoke></function_calls> (Anthropic XML fallback)
    for m in _FUNCTION_CALLS_BLOCK.finditer(t):
        block = m.group(1)
        for im in _INVOKE_XML.finditer(block):
            name = im.group(1).strip()
            body = im.group(2).strip()
            args: dict[str, Any] = {}
            if body:
                try:
                    parsed = json.loads(body)
                    if isinstance(parsed, dict):
                        args = parsed
                except json.JSONDecodeError:
                    pass
                if not args:
                    for pm in _PARAM_XML.finditer(body):
                        key = pm.group(1).strip()
                        val = pm.group(2).strip()
                        args[key] = val
            _add(name, args)

    return out


def parsed_to_langchain_dicts(calls: list[ParsedToolCall]) -> list[dict[str, Any]]:
    return [{"id": c.id, "name": c.name, "args": c.args} for c in calls]
