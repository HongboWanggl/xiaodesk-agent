"""
MCPClient：通过 stdio subprocess 连接单个 MCP Server 并调用工具。
"""

from __future__ import annotations

import logging
import time
from contextlib import AsyncExitStack
from typing import Any

from backend.mcp.models import ToolResult, ToolSpec

_logger = logging.getLogger(__name__)


class MCPClient:
    """管理单个 MCP Server 会话（stdio transport）。"""

    def __init__(
        self,
        name: str,
        command: str,
        args: list[str] | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.command = command
        self.args = list(args or [])
        self.env = env
        self._session: Any = None
        self._stack: AsyncExitStack | None = None
        self._tools: list[ToolSpec] = []
        self._healthy = False

    @property
    def healthy(self) -> bool:
        return self._healthy and self._session is not None

    @property
    def tools(self) -> list[ToolSpec]:
        return list(self._tools)

    async def start(self, exit_stack: AsyncExitStack) -> bool:
        """连接并 initialize；失败时记录日志且不抛出。"""
        try:
            from mcp import ClientSession, StdioServerParameters
            from mcp.client.stdio import stdio_client
        except ImportError as exc:
            _logger.warning("[MCP] 未安装 mcp 包，跳过 server %s: %s", self.name, exc)
            return False

        try:
            self._stack = exit_stack
            params = StdioServerParameters(
                command=self.command,
                args=self.args,
                env=self.env,
            )
            read, write = await exit_stack.enter_async_context(stdio_client(params))
            session = await exit_stack.enter_async_context(ClientSession(read, write))
            await session.initialize()
            self._session = session
            await self._refresh_tools()
            self._healthy = True
            _logger.info(
                "[MCP] server started name=%s command=%s tools=%d",
                self.name,
                self.command,
                len(self._tools),
            )
            return True
        except Exception as exc:
            _logger.warning("[MCP] server start failed name=%s: %s", self.name, exc)
            self._healthy = False
            return False

    async def _refresh_tools(self) -> None:
        if self._session is None:
            self._tools = []
            return
        listed = await self._session.list_tools()
        specs: list[ToolSpec] = []
        for t in listed.tools:
            raw_name = str(t.name)
            reg_name = f"{self.name}__{raw_name}"
            schema = getattr(t, "inputSchema", None) or {}
            desc = (t.description or "").strip() or raw_name
            specs.append(
                ToolSpec(
                    name=reg_name,
                    description=f"[{self.name}] {desc}",
                    input_schema=schema if isinstance(schema, dict) else {},
                    server=self.name,
                    source="mcp",
                    mcp_tool_name=raw_name,
                )
            )
        self._tools = specs

    async def call_tool(self, registry_name: str, arguments: dict[str, Any]) -> ToolResult:
        """调用工具；registry_name 为带 server 前缀的注册名。"""
        t0 = time.perf_counter()
        spec = next((t for t in self._tools if t.name == registry_name), None)
        if spec is None:
            return ToolResult(
                tool_name=registry_name,
                success=False,
                content="",
                latency_ms=(time.perf_counter() - t0) * 1000,
                error=f"server {self.name} 未注册工具 {registry_name}",
            )
        if self._session is None:
            return ToolResult(
                tool_name=registry_name,
                success=False,
                content="",
                latency_ms=(time.perf_counter() - t0) * 1000,
                error="MCP session 未就绪",
            )

        try:
            result = await self._session.call_tool(spec.mcp_tool_name, arguments or {})
            text = _extract_call_result_text(result)
            latency = (time.perf_counter() - t0) * 1000
            _logger.info(
                "[MCP] tool invoked server=%s tool=%s latency_ms=%.0f",
                self.name,
                spec.mcp_tool_name,
                latency,
            )
            return ToolResult(
                tool_name=registry_name,
                success=True,
                content=text,
                latency_ms=latency,
            )
        except Exception as exc:
            latency = (time.perf_counter() - t0) * 1000
            _logger.warning(
                "[MCP] tool invoke failed server=%s tool=%s: %s",
                self.name,
                registry_name,
                exc,
            )
            return ToolResult(
                tool_name=registry_name,
                success=False,
                content="",
                latency_ms=latency,
                error=str(exc),
            )


def _extract_call_result_text(result: Any) -> str:
    parts: list[str] = []
    for block in getattr(result, "content", []) or []:
        if hasattr(block, "text"):
            parts.append(str(block.text))
        elif isinstance(block, dict) and block.get("type") == "text":
            parts.append(str(block.get("text", "")))
        else:
            parts.append(str(block))
    return "\n".join(p for p in parts if p).strip() or "(工具无文本输出)"
