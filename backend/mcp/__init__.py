"""MCP（Model Context Protocol）客户端、注册表与路由。"""

from backend.mcp.manager import get_mcp_manager
from backend.mcp.registry import get_tool_registry

__all__ = ["get_mcp_manager", "get_tool_registry"]
