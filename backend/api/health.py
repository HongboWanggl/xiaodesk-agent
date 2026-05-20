"""
模块职责：
    提供存活探测接口，供桌面端或编排系统在启动前检查 API 是否就绪。

主要功能：
    - `GET /api/health`：返回服务状态摘要。

上下游依赖：
    - 无业务依赖；可扩展为读取版本号、RAG 子系统自检等。
"""

from __future__ import annotations

from fastapi import APIRouter

router = APIRouter(tags=["health"])


@router.get("/health")
def health() -> dict[str, str | bool]:
    """
    健康检查。

    返回:
        `status` 为 ok；`mock` 为 True 表示部分子系统（如 `/api/memory`）仍为占位实现。
    """
    from backend.rag.config import RAGConfig

    from backend.core.env_loader import env_file_path

    cfg = RAGConfig()
    key = (cfg.OPENAI_API_KEY or "").strip()
    env_path = env_file_path()
    return {
        "status": "ok",
        "mock": True,
        "llm_configured": bool(key),
        "llm_model": cfg.LLM_MODEL,
        "config_source": str(env_path) if env_path.is_file() else None,
        "api_base": (cfg.OPENAI_API_BASE or "").strip() or "https://api.deepseek.com/v1",
        "api_key_suffix": key[-4:] if len(key) >= 4 else None,
    }
