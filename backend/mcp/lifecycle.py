"""
FastAPI lifespan 钩子：在应用启动时初始化 MCP，关闭时释放子进程。
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path

from backend.mcp.config import MCPConfig
from backend.mcp.manager import MCPManager, get_mcp_manager, set_app_event_loop, set_mcp_manager

_logger = logging.getLogger(__name__)


async def mcp_startup(repo_root: Path | None = None) -> MCPManager:
    set_app_event_loop(asyncio.get_running_loop())
    config = MCPConfig()
    manager = MCPManager(config=config, repo_root=repo_root)
    set_mcp_manager(manager)
    await manager.startup()
    return manager


async def mcp_shutdown() -> None:
    mgr = get_mcp_manager()
    await mgr.shutdown()
