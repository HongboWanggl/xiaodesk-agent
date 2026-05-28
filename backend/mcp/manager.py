"""
MCPManager：启动/关闭所有 MCP Server，维护 Router 与同步调用入口。
"""

from __future__ import annotations

import asyncio
import logging
import threading
import time
from contextlib import AsyncExitStack
from pathlib import Path
from typing import Any

from backend.mcp.client import MCPClient
from backend.mcp.config import MCPConfig
from backend.mcp.models import ToolResult
from backend.mcp.registry import ToolRegistry, get_tool_registry
from backend.mcp.router import ToolRouter

_logger = logging.getLogger(__name__)

_manager: "MCPManager | None" = None
_manager_lock = threading.Lock()
_app_loop: asyncio.AbstractEventLoop | None = None


class MCPManager:
    def __init__(self, config: MCPConfig | None = None, repo_root: Path | None = None) -> None:
        self.config = config or MCPConfig()
        self.repo_root = repo_root or Path.cwd()
        self._exit_stack = AsyncExitStack()
        self._clients: dict[str, MCPClient] = {}
        self._router: ToolRouter | None = None
        self._ready = False
        self._registry = get_tool_registry()

    @property
    def ready(self) -> bool:
        return self._ready and self._registry.enabled

    @property
    def router(self) -> ToolRouter | None:
        return self._router

    @property
    def registry(self) -> ToolRegistry:
        return self._registry

    async def startup(self) -> None:
        if not self.config.MCP_ENABLED:
            _logger.info("[MCP] disabled (MCP_ENABLED=false)")
            self._registry.clear()
            return

        defs = self.config.server_definitions(self.repo_root)
        if not defs:
            _logger.warning("[MCP] no server definitions")
            return

        all_specs = []
        for item in defs:
            name = str(item.get("name", "")).strip()
            command = str(item.get("command", "")).strip()
            if not name or not command:
                continue
            args = [str(a) for a in (item.get("args") or [])]
            env = item.get("env")
            client = MCPClient(name=name, command=command, args=args, env=env)
            ok = await client.start(self._exit_stack)
            if ok:
                self._clients[name] = client
                all_specs.extend(client.tools)

        self._router = ToolRouter(self._clients, self._registry)
        self._registry.register_specs(all_specs, enabled=bool(all_specs))
        self._ready = bool(self._clients)
        if not self._ready:
            _logger.warning("[MCP] no healthy servers; tool calling degraded")

    async def shutdown(self) -> None:
        try:
            await self._exit_stack.aclose()
        except Exception as exc:
            _logger.debug("[MCP] shutdown: %s", exc)
        self._clients.clear()
        self._router = None
        self._ready = False
        self._registry.clear()

    async def invoke_tool(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        if not self._router:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="MCP 未初始化",
                degraded=True,
            )
        return await self._router.invoke(tool_name, arguments)

    def invoke_tool_sync(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        """从 chat 工作线程调用 MCP（委托到 FastAPI 事件循环）。"""
        loop = _app_loop
        if loop is None or not loop.is_running():
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="MCP 事件循环未就绪",
                degraded=True,
            )
        t0 = time.perf_counter()
        try:
            future = asyncio.run_coroutine_threadsafe(
                self.invoke_tool(tool_name, arguments),
                loop,
            )
            result = future.result(timeout=self.config.MCP_TOOL_TIMEOUT_SEC)
            return result
        except Exception as exc:
            latency = (time.perf_counter() - t0) * 1000
            _logger.warning("[MCP] sync invoke failed: %s", exc)
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="",
                latency_ms=latency,
                degraded=True,
                error=str(exc),
            )


def get_mcp_manager() -> MCPManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = MCPManager()
        return _manager


def set_mcp_manager(manager: MCPManager) -> None:
    global _manager
    with _manager_lock:
        _manager = manager


def set_app_event_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _app_loop
    _app_loop = loop


def mcp_invoke_for_langchain(tool_name: str, arguments: dict[str, Any]) -> str:
    _logger.info("[mcp] invoke_for_langchain tool=%s", tool_name)
    mgr = get_mcp_manager()
    if not mgr.ready:
        _logger.info("[MCP] fallback triggered reason=not_ready tool=%s", tool_name)
        return "[MCP 降级] 工具服务未就绪，请改用普通对话。"
    result = mgr.invoke_tool_sync(tool_name, arguments)
    if result.degraded or not result.success:
        _logger.info(
            "[MCP] fallback triggered reason=invoke_failed tool=%s err=%s",
            tool_name,
            result.error,
        )
    return result.to_message_text()
