"""
内置 demo：通过 stdio 暴露 git 只读工具（status / log）。
"""

from __future__ import annotations

import asyncio
import subprocess
from pathlib import Path

import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

server = Server("git")


def _run_git(args: list[str], cwd: str | None) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=cwd or None,
        capture_output=True,
        text=True,
        timeout=30,
        encoding="utf-8",
        errors="replace",
    )
    out = (proc.stdout or "") + (proc.stderr or "")
    if proc.returncode != 0 and not out.strip():
        out = f"git exit {proc.returncode}"
    return out[:16000]


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="git_status",
            description="查看 git 仓库状态 (git status -sb)",
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {
                        "type": "string",
                        "description": "仓库路径，默认当前目录",
                    },
                },
            },
        ),
        types.Tool(
            name="git_log",
            description="查看最近提交 (git log --oneline)",
            inputSchema={
                "type": "object",
                "properties": {
                    "repo_path": {"type": "string", "description": "仓库路径"},
                    "limit": {
                        "type": "integer",
                        "description": "条数，默认 10",
                    },
                },
            },
        ),
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    repo = str(arguments.get("repo_path") or ".").strip()
    path = Path(repo).resolve()
    if name == "git_status":
        text = await asyncio.to_thread(_run_git, ["status", "-sb"], str(path))
        return [types.TextContent(type="text", text=text)]
    if name == "git_log":
        limit = int(arguments.get("limit") or 10)
        limit = max(1, min(limit, 50))
        text = await asyncio.to_thread(
            _run_git,
            ["log", f"-{limit}", "--oneline", "--decorate"],
            str(path),
        )
        return [types.TextContent(type="text", text=text)]
    raise ValueError(f"unknown tool: {name}")


async def main() -> None:
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
