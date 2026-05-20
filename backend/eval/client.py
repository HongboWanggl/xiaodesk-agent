"""
AgentEvalClient：统一封装 FastAPI 评测端点（/chat、/api/self、/api/tools）。

特性：超时、重试、延迟统计、降级检测、完整响应捕获。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass, field
from typing import Any

import requests
from requests import Response, Session

_logger = logging.getLogger(__name__)

# 回答中出现以下片段时视为「降级 / fallback」
_DEGRADED_MARKERS: tuple[str, ...] = (
    "MCP 降级",
    "MCP 工具服务未就绪",
    "已改为普通对话",
    "工具服务未就绪",
    "RAG_QUERY_FALLBACK",
    "无法调用大模型",
    "Agent 模式需要配置",
)


@dataclass
class ChatResponse:
    """POST /chat 解析结果。"""

    ok: bool
    answer: str = ""
    mode: str = ""
    latency_ms: float = 0.0
    retrieved_chunks: list[str] = field(default_factory=list)
    http_status: int = 0
    error: str | None = None
    degraded: bool = False
    raw: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1

    @property
    def empty(self) -> bool:
        return not (self.answer or "").strip()


@dataclass
class SelfResponse:
    """GET /api/self 解析结果。"""

    ok: bool
    snapshot: dict[str, Any] = field(default_factory=dict)
    explain: dict[str, Any] | None = None
    latency_ms: float = 0.0
    http_status: int = 0
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1


@dataclass
class ToolsResponse:
    """GET /api/tools 解析结果。"""

    ok: bool
    enabled: bool = False
    tools: list[dict[str, Any]] = field(default_factory=list)
    latency_ms: float = 0.0
    http_status: int = 0
    error: str | None = None
    raw: dict[str, Any] = field(default_factory=dict)
    attempts: int = 1


class AgentEvalClient:
    """
    评测用 HTTP 客户端，默认连接 ``http://127.0.0.1:8000``。

    用法::

        client = AgentEvalClient()
        r = client.chat("你好")
        snap = client.self_info()
        tools = client.tools()
    """

    def __init__(
        self,
        base_url: str = "http://127.0.0.1:8000",
        *,
        timeout_sec: float = 120.0,
        retries: int = 2,
        retry_backoff_sec: float = 0.5,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_sec = timeout_sec
        self.retries = max(0, retries)
        self.retry_backoff_sec = retry_backoff_sec
        self._session = Session()
        self._latencies: list[float] = []

    @property
    def latency_history(self) -> list[float]:
        """历次请求客户端观测延迟（毫秒）。"""
        return list(self._latencies)

    def health_check(self) -> bool:
        """探测后端是否可达（GET /api/health 或 /chat 前置检查）。"""
        try:
            resp = self._session.get(
                f"{self.base_url}/api/health",
                timeout=min(5.0, self.timeout_sec),
            )
            return resp.status_code == 200
        except requests.RequestException:
            return False

    def chat(self, message: str) -> ChatResponse:
        """POST /chat — 发送用户消息并解析响应。"""
        url = f"{self.base_url}/chat"
        payload = {"message": message}
        data, status, latency, attempts, err = self._request_json(
            "POST", url, json_body=payload
        )
        if err or data is None:
            return ChatResponse(
                ok=False,
                latency_ms=latency,
                http_status=status,
                error=err or "empty response",
                attempts=attempts,
            )

        answer = str(data.get("answer", ""))
        mode = str(data.get("mode", ""))
        meta = data.get("metadata") or {}
        latency_ms = float(
            meta.get("latency_ms", data.get("latency_ms", latency))
        )
        chunks = _chunks_from_agent_response(data)
        degraded = _detect_degraded(answer, mode)

        return ChatResponse(
            ok=True,
            answer=answer,
            mode=mode,
            latency_ms=latency_ms,
            retrieved_chunks=chunks,
            http_status=status,
            degraded=degraded,
            raw=data,
            attempts=attempts,
        )

    def self_info(self, question: str | None = None) -> SelfResponse:
        """GET /api/self — 可选 question 参数获取结构化能力解释。"""
        url = f"{self.base_url}/api/self"
        params = {"question": question} if question else None
        data, status, latency, attempts, err = self._request_json(
            "GET", url, params=params
        )
        if err or data is None:
            return SelfResponse(
                ok=False,
                latency_ms=latency,
                http_status=status,
                error=err or "empty response",
                attempts=attempts,
            )
        snap = data.get("snapshot") or {}
        explain = data.get("explain")
        return SelfResponse(
            ok=True,
            snapshot=snap if isinstance(snap, dict) else {},
            explain=explain if isinstance(explain, dict) else None,
            latency_ms=latency,
            http_status=status,
            raw=data,
            attempts=attempts,
        )

    def tools(self) -> ToolsResponse:
        """GET /api/tools — 列出 MCP / 本地工具。"""
        url = f"{self.base_url}/api/tools"
        data, status, latency, attempts, err = self._request_json("GET", url)
        if err or data is None:
            return ToolsResponse(
                ok=False,
                latency_ms=latency,
                http_status=status,
                error=err or "empty response",
                attempts=attempts,
            )
        tools = data.get("tools") or []
        if not isinstance(tools, list):
            tools = []
        return ToolsResponse(
            ok=True,
            enabled=bool(data.get("enabled")),
            tools=tools,
            latency_ms=latency,
            http_status=status,
            raw=data,
            attempts=attempts,
        )

    def _request_json(
        self,
        method: str,
        url: str,
        *,
        json_body: dict[str, Any] | None = None,
        params: dict[str, Any] | None = None,
    ) -> tuple[dict[str, Any] | None, int, float, int, str | None]:
        """带重试的 JSON 请求；返回 (data, status, latency_ms, attempts, error)。"""
        last_err: str | None = None
        status = 0
        latency = 0.0

        for attempt in range(1, self.retries + 2):
            t0 = time.perf_counter()
            try:
                resp: Response = self._session.request(
                    method,
                    url,
                    json=json_body,
                    params=params,
                    timeout=self.timeout_sec,
                )
                latency = (time.perf_counter() - t0) * 1000
                self._latencies.append(latency)
                status = resp.status_code

                if resp.status_code != 200:
                    last_err = f"HTTP {resp.status_code}: {resp.text[:300]}"
                    _logger.warning("%s %s failed: %s", method, url, last_err)
                else:
                    return resp.json(), status, latency, attempt, None
            except requests.Timeout as exc:
                latency = (time.perf_counter() - t0) * 1000
                last_err = f"timeout after {self.timeout_sec}s: {exc}"
                _logger.warning("%s %s timeout (attempt %d)", method, url, attempt)
            except requests.RequestException as exc:
                latency = (time.perf_counter() - t0) * 1000
                last_err = str(exc)
                _logger.warning("%s %s error: %s", method, url, exc)

            if attempt <= self.retries:
                time.sleep(self.retry_backoff_sec * attempt)

        return None, status, latency, self.retries + 1, last_err


def _chunks_from_agent_response(data: dict[str, Any]) -> list[str]:
    """从 v1 sections 或旧版 retrieved_chunks 提取检索片段。"""
    legacy = data.get("retrieved_chunks")
    if isinstance(legacy, list) and legacy:
        return [str(c) for c in legacy]
    sections = data.get("sections") or []
    if not isinstance(sections, list):
        return []
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        if sec.get("title") == "检索上下文":
            items = sec.get("items") or []
            if isinstance(items, list):
                return [str(i) for i in items]
    return []


def _detect_degraded(answer: str, mode: str) -> bool:
    text = (answer or "").lower()
    for marker in _DEGRADED_MARKERS:
        if marker.lower() in text:
            return True
    return False
