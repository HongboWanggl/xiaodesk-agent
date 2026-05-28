"""Agent / MCP 工具链执行结果（含 tool_calls 记录）。"""

from __future__ import annotations

from dataclasses import dataclass, field

from backend.chat.response_contract import ToolCallRecord


@dataclass
class ToolRunResult:
    """工具模式运行结果。"""

    answer: str
    tool_calls: list[ToolCallRecord] = field(default_factory=list)
    failed: bool = False
