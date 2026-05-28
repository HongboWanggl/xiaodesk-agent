"""
模块职责：
    FastAPI `lifespan`：启动时刷新自我认知快照（一次）。

开发态配合 `uvicorn --reload` 在代码变更后自动重启并重新刷新。
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI

_logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """应用生命周期：启动时执行一次 `refresh_snapshot()`。"""
    del app

    repo_root = None
    try:
        from backend.self_awareness.scanner import find_repo_root

        repo_root = find_repo_root()
    except Exception:
        pass

    try:
        from backend.mcp.lifecycle import mcp_startup

        await mcp_startup(repo_root=repo_root)
    except Exception as exc:
        _logger.warning("MCP startup skipped: %s", exc)

    try:
        from backend.self_awareness.service import get_self_awareness_service

        snap = get_self_awareness_service().refresh_snapshot()
        _logger.info("Self-awareness snapshot refreshed at %s", snap.get("scanned_at"))
    except Exception as exc:
        _logger.warning("Self-awareness startup refresh skipped: %s", exc)

    # 清理过期温记忆
    try:
        from backend.memory.hybrid_store import get_hybrid_memory_store

        purged = get_hybrid_memory_store().purge_expired()
        if purged:
            _logger.info("Purged %d expired warm memories", purged)
    except Exception as exc:
        _logger.warning("Memory purge skipped: %s", exc)

    # 内置 Skill 注册 + Silent-bypass 检测
    try:
        from backend.skills.skill_pool import get_skill_pool

        pool = get_skill_pool()
        added = pool.bootstrap_builtin_skills()
        if added:
            _logger.info("Bootstrapped %d builtin skill(s)", added)
        bypassed = pool.detect_silent_bypass()
        if bypassed:
            _logger.info("Silent-bypass deprecated: %s", bypassed)
    except Exception as exc:
        _logger.warning("Builtin skill bootstrap skipped: %s", exc)

    yield

    try:
        from backend.mcp.lifecycle import mcp_shutdown

        await mcp_shutdown()
    except Exception as exc:
        _logger.warning("MCP shutdown skipped: %s", exc)
