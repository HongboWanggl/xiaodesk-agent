"""
MCP 领域模型：工具规格、调用请求与执行结果。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any


@dataclass(frozen=True)
class ToolSpec:
    """注册表中的工具元数据（可来自 MCP Server 或本地技能）。"""

    name: str
    description: str
    input_schema: dict[str, Any] = field(default_factory=dict)
    server: str = ""
    source: str = "mcp"  # mcp | local
    mcp_tool_name: str = ""  # MCP server 内原始工具名


@dataclass(frozen=True)
class ToolInvocation:
    """一次工具调用请求。"""

    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)
    server: str = ""


@dataclass
class ToolResult:
    """工具执行结果。"""

    tool_name: str
    success: bool
    content: str
    latency_ms: float = 0.0
    degraded: bool = False
    error: str | None = None

    def to_message_text(self) -> str:
        if self.degraded:
            return f"[MCP 降级] {self.content}"
        if not self.success:
            return f"工具执行失败：{self.error or self.content}"
        return self.content
