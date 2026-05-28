"""
MCP 配置：从 `.env` 加载 MCP_ENABLED 与 MCP_SERVERS JSON。
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_logger = logging.getLogger(__name__)

_DEFAULT_SERVERS: list[dict[str, Any]] = [
    {
        "name": "filesystem",
        "command": "npx",
        "args": ["-y", "@modelcontextprotocol/server-filesystem", "./workspace"],
    },
    {
        "name": "shell",
        "command": "python",
        "args": ["-m", "backend.mcp.servers.shell_server"],
    },
    {
        "name": "git",
        "command": "python",
        "args": ["-m", "backend.mcp.servers.git_server"],
    },
    {
        "name": "meta_agent",
        "command": "python",
        "args": ["-m", "backend.mcp.servers.meta_agent_server"],
    },
]


class MCPConfig(BaseSettings):
    """MCP Server 进程配置。"""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    MCP_ENABLED: bool = Field(default=False, description="是否启用 MCP 工具调用")
    MCP_SERVERS: str = Field(
        default="",
        description='JSON 数组，每项含 name/command/args，例如 filesystem/shell/git',
    )
    MCP_TOOL_TIMEOUT_SEC: float = Field(default=90.0, ge=5.0, le=300.0)
    MCP_WORKSPACE: str = Field(
        default="./workspace",
        description="filesystem MCP 默认工作目录（相对仓库根）",
    )

    @field_validator("MCP_SERVERS", mode="before")
    @classmethod
    def _coerce_servers(cls, v: Any) -> str:
        if v is None:
            return ""
        if isinstance(v, (list, dict)):
            return json.dumps(v, ensure_ascii=False)
        return str(v).strip()

    def server_definitions(self, repo_root: Path | None = None) -> list[dict[str, Any]]:
        """解析 MCP_SERVERS；为空且启用时使用内置 demo 配置。"""
        if not self.MCP_ENABLED:
            return []
        raw = (self.MCP_SERVERS or "").strip()
        if not raw:
            defs = [dict(d) for d in _DEFAULT_SERVERS]
        else:
            try:
                parsed = json.loads(raw)
            except json.JSONDecodeError as exc:
                _logger.error("[MCP] MCP_SERVERS JSON 无效: %s", exc)
                return []
            if not isinstance(parsed, list):
                _logger.error("[MCP] MCP_SERVERS 必须是 JSON 数组")
                return []
            defs = [d for d in parsed if isinstance(d, dict)]

        root = repo_root or Path.cwd()
        workspace = (root / self.MCP_WORKSPACE).resolve()
        workspace.mkdir(parents=True, exist_ok=True)

        out: list[dict[str, Any]] = []
        for item in defs:
            d = dict(item)
            if d.get("name") == "filesystem" and d.get("command") == "npx":
                args = list(d.get("args") or [])
                if args and args[-1].startswith("./"):
                    args[-1] = str(workspace)
                d["args"] = args
            out.append(d)
        return out
