"""
内置 demo：通过 stdio 暴露 shell 命令执行工具（无需 npx）。
"""

from __future__ import annotations

import asyncio
import subprocess
import mcp.types as types
from mcp.server import Server
from mcp.server.stdio import stdio_server

server = Server("shell")


@server.list_tools()
async def list_tools() -> list[types.Tool]:
    return [
        types.Tool(
            name="run_shell_command",
            description="在本地 shell 执行命令并返回 stdout/stderr（超时 30s）",
            inputSchema={
                "type": "object",
                "properties": {
                    "command": {
                        "type": "string",
                        "description": "要执行的 shell 命令",
                    },
                    "cwd": {
                        "type": "string",
                        "description": "工作目录，可选",
                    },
                },
                "required": ["command"],
            },
        )
    ]


@server.call_tool()
async def call_tool(name: str, arguments: dict) -> list[types.TextContent]:
    if name != "run_shell_command":
        raise ValueError(f"unknown tool: {name}")
    command = str(arguments.get("command", "")).strip()
    if not command:
        return [types.TextContent(type="text", text="错误：command 不能为空")]
    cwd = arguments.get("cwd")
    try:
        proc = await asyncio.to_thread(
            subprocess.run,
            command,
            shell=True,
            cwd=cwd or None,
            capture_output=True,
            text=True,
            timeout=30,
            encoding="utf-8",
            errors="replace",
        )
        out = (proc.stdout or "") + (proc.stderr or "")
        if not out.strip():
            out = f"(exit code {proc.returncode}, 无输出)"
        return [types.TextContent(type="text", text=out[:16000])]
    except subprocess.TimeoutExpired:
        return [types.TextContent(type="text", text="错误：命令执行超时 (30s)")]
    except Exception as exc:
        return [types.TextContent(type="text", text=f"错误：{exc}")]


async def main() -> None:
    async with stdio_server() as (read, write):
        await server.run(read, write, server.create_initialization_options())


if __name__ == "__main__":
    asyncio.run(main())
