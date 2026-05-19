"""
ToolRouter：根据 LLM tool_call 名称路由到对应 MCP Client。
"""

from __future__ import annotations

import logging
from typing import Any

from backend.mcp.models import ToolInvocation, ToolResult

_logger = logging.getLogger(__name__)


class ToolRouter:
    """将 tool_name 解析到 server 并委托 MCPClient.call_tool。"""

    def __init__(self, clients: dict[str, Any], registry: Any) -> None:
        self._clients = clients
        self._registry = registry

    def resolve(self, tool_name: str) -> ToolInvocation | None:
        spec = self._registry.get(tool_name) or self._registry.get(_normalize(tool_name))
        if spec is None:
            for candidate in self._registry.list_specs():
                if _normalize(candidate.name) == _normalize(tool_name):
                    spec = candidate
                    break
        if spec is None:
            return None
        return ToolInvocation(tool_name=spec.name, arguments={}, server=spec.server)

    async def invoke(self, tool_name: str, arguments: dict[str, Any]) -> ToolResult:
        spec = self._registry.get(tool_name)
        if spec is None:
            for candidate in self._registry.list_specs():
                if _normalize(candidate.name) == _normalize(tool_name):
                    spec = candidate
                    tool_name = candidate.name
                    break
        if spec is None:
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="",
                error=f"未找到工具: {tool_name}",
            )
        client = self._clients.get(spec.server)
        if client is None or not getattr(client, "healthy", False):
            return ToolResult(
                tool_name=tool_name,
                success=False,
                content="",
                degraded=True,
                error=f"MCP server '{spec.server}' 不可用",
            )
        return await client.call_tool(spec.name, arguments or {})


def _normalize(name: str) -> str:
    return name.replace("-", "_").lower()
