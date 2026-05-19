"""
将 `ScanResult` 与运行时配置合并为能力快照字典。
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from backend.core.config import get_settings
from backend.memory.conversation import NullMemoryStore
from backend.memory.sqlite_store import SQLiteMemoryStore
from backend.rag.config import RAGConfig
from backend.self_awareness.scanner import ScanResult, scan


def _llm_provider_label(config: RAGConfig) -> str:
    base = (config.OPENAI_API_BASE or "").lower()
    if "deepseek" in base:
        return "openai_compatible (DeepSeek)"
    if config.OPENAI_API_BASE:
        return "openai_compatible"
    return "openai"


def _memory_stats() -> dict[str, int | str]:
    try:
        from backend.memory.sqlite_store import get_sqlite_memory_store

        store = get_sqlite_memory_store()
        return {
            "type": "SQLiteMemoryStore",
            "hot_messages": store.count_messages(),
            "warm_facts": store.count_facts(),
            "db_path": str(store.db_path),
        }
    except Exception:
        return {"type": "unknown", "hot_messages": 0, "warm_facts": 0}


def _memory_type_label() -> str:
    try:
        from backend.chat.chat_service import get_chat_service

        svc = get_chat_service()
        store = svc._memory  # noqa: SLF001
        if isinstance(store, SQLiteMemoryStore):
            stats = _memory_stats()
            return (
                f"SQLiteMemoryStore (hot={stats['hot_messages']}, "
                f"warm={stats['warm_facts']})"
            )
        if isinstance(store, NullMemoryStore):
            return "NullMemoryStore (in-process, non-persistent)"
        return type(store).__name__
    except Exception:
        return "SQLiteMemoryStore (default)"


def build_snapshot(scan_result: ScanResult | None = None) -> dict[str, Any]:
    """构建完整能力快照。"""
    scanned = scan_result or scan()
    config = RAGConfig()
    settings = get_settings()

    chunking = [
        "RuleBasedChunkRouter",
        "recursive",
        "hierarchical",
        "semantic",
    ]
    try:
        from backend.chat.query_router import QueryRoute

        routing_modes = [r.value for r in QueryRoute]
    except Exception:
        routing_modes = ["direct", "rag", "hybrid", "agent", "mcp_tool"]

    skills = scanned.skills_metadata
    if not skills:
        try:
            from backend.skills.base import get_skills_metadata

            skills = get_skills_metadata()
        except Exception:
            skills = []

    mcp_summary: dict[str, Any] = {
        "mcp_enabled": False,
        "loaded_tools": [],
        "tool_count": 0,
        "available_skills": [],
    }
    try:
        from backend.mcp.config import MCPConfig
        from backend.mcp.registry import get_tool_registry

        cfg = MCPConfig()
        reg = get_tool_registry()
        mcp_summary = reg.summary_for_self_awareness()
        mcp_summary["mcp_enabled"] = bool(cfg.MCP_ENABLED and reg.enabled)
        combined = list(skills)
        for s in mcp_summary.get("available_skills") or []:
            combined.append(
                {
                    "name": s.get("name", ""),
                    "description": s.get("description", ""),
                    "source": s.get("source", "mcp"),
                }
            )
        mcp_summary["available_skills"] = combined
        mcp_summary["tool_count"] = len(mcp_summary.get("loaded_tools") or [])
    except Exception:
        combined = list(skills)
        mcp_summary["available_skills"] = combined

    snapshot: dict[str, Any] = {
        "agent_name": settings.api_title.replace(" API", "").strip() or "XiaoDesk",
        "llm_provider": _llm_provider_label(config),
        "llm_model": config.LLM_MODEL,
        "vector_store": f"Chroma ({config.CHROMA_COLLECTION_NAME})",
        "embedding_model": config.EMBEDDING_MODEL,
        "embedding_device": config.EMBEDDING_DEVICE,
        "chunking_strategy": chunking,
        "chunk_size": config.CHUNK_SIZE,
        "chunk_overlap": config.CHUNK_OVERLAP,
        "retrieval_top_k": config.RETRIEVER_TOP_K,
        "hybrid_relevance_threshold": config.HYBRID_RELEVANCE_THRESHOLD,
        "routing_modes": routing_modes,
        "local_skills": skills,
        "local_skills_count": len(skills),
        "memory_type": _memory_type_label(),
        "memory_stats": _memory_stats(),
        "hotkey": scanned.hotkey_from_desktop or "未配置",
        "backend_port": scanned.backend_port_hint or 8000,
        "chroma_db_path": str(config.chroma_persist_path()),
        "openai_api_base": config.OPENAI_API_BASE or "default",
        "llm_temperature": config.LLM_TEMPERATURE,
        "scanned_at": datetime.now(timezone.utc).isoformat(),
        "repo_root": scanned.repo_root,
        "env_keys": scanned.env_keys,
        "modules": {
            "backend_rag": scanned.backend_rag_files,
            "backend_chat": scanned.backend_chat_files,
            "backend_memory": scanned.backend_memory_files,
            "backend_skills": scanned.backend_skills_files,
            "desktop_src_ts": scanned.desktop_ts_files[:40],
        },
        "implementation_map": {
            "search_strategy": "backend/rag/pipeline.py + retriever.py + vector_store.py",
            "context_handling": "backend/rag/prompt.py + LCEL assign(context|retriever)",
            "knowledge_base": "Chroma persist + backend/rag/pipeline.ingest",
            "routing": "backend/chat/query_router.py + rag_gateway.execute",
            "memory": "backend/memory/conversation.py + chat_service",
            "selective_hybrid": "backend/rag/pipeline.query_selective_hybrid",
            "local_skills": "backend/skills/ + backend/chat/agent_runner.py",
            "mcp_tools": "backend/mcp/ + backend/chat/mcp_tool_runner.py",
        },
        **mcp_summary,
    }
    return snapshot
