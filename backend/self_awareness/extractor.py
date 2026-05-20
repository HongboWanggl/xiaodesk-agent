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


def merge_live_runtime_config(snapshot_data: dict[str, Any]) -> dict[str, Any]:
    """在缓存快照上覆盖当前进程内的激活配置与工具清单（无需全量 rescan）。"""
    merged = dict(snapshot_data or {})
    try:
        config = RAGConfig()
        merged.update(
            {
                "llm_model": config.LLM_MODEL,
                "llm_temperature": config.LLM_TEMPERATURE,
                "openai_api_base": config.OPENAI_API_BASE or "default",
                "chroma_db_path": str(config.chroma_persist_path()),
                "vector_store": f"Chroma ({config.CHROMA_COLLECTION_NAME})",
                "embedding_model": config.EMBEDDING_MODEL,
                "embedding_device": config.EMBEDDING_DEVICE,
                "retrieval_top_k": config.RETRIEVER_TOP_K,
                "hybrid_relevance_threshold": config.HYBRID_RELEVANCE_THRESHOLD,
                "chunk_size": config.CHUNK_SIZE,
                "chunk_overlap": config.CHUNK_OVERLAP,
            }
        )
    except Exception:
        pass

    try:
        from backend.skills.base import get_skills_metadata

        skills = get_skills_metadata()
        merged["local_skills"] = skills
        merged["local_skills_count"] = len(skills)
    except Exception:
        pass

    try:
        from backend.mcp.config import MCPConfig
        from backend.mcp.registry import get_tool_registry

        cfg = MCPConfig()
        reg = get_tool_registry()
        mcp_summary = reg.summary_for_self_awareness()
        mcp_summary["mcp_enabled"] = bool(cfg.MCP_ENABLED and reg.enabled)
        merged.update(mcp_summary)
        combined = list(merged.get("local_skills") or [])
        for s in mcp_summary.get("available_skills") or []:
            if s.get("source") == "mcp":
                combined.append(s)
        merged["available_skills"] = combined
    except Exception:
        pass

    merged["memory_type"] = _memory_type_label()
    merged["memory_stats"] = _memory_stats()
    return merged


def generate_architect_document(snapshot_data: dict[str, Any]) -> str:
    """
    将运行时快照拼装为 Architect 蓝图 Markdown（自省问句专用上下文）。
    """
    snap = snapshot_data or {}
    impl = snap.get("implementation_map") or {}
    modules = snap.get("modules") or {}

    def _bullet_files(key: str, label: str) -> list[str]:
        files = modules.get(key) or []
        if not files:
            return [f"- *{label}*: （扫描列表为空）"]
        lines = [f"- *{label}* (`{len(files)}` 个模块文件):"]
        for f in files[:24]:
            lines.append(f"  - `{f}`")
        if len(files) > 24:
            lines.append(f"  - … 另有 `{len(files) - 24}` 个文件")
        return lines

    topology_lines: list[str] = []
    for cap, path in impl.items():
        topology_lines.append(f"- **{cap}**: `{path}`")
    topology_lines.extend(_bullet_files("backend_rag", "RAG 子系统"))
    topology_lines.extend(_bullet_files("backend_chat", "对话编排"))
    topology_lines.extend(_bullet_files("backend_memory", "记忆层"))
    topology_lines.extend(_bullet_files("backend_skills", "本地技能"))

    routing = snap.get("routing_modes") or []
    chunking = snap.get("chunking_strategy") or []
    if isinstance(chunking, list):
        chunking_s = " → ".join(str(c) for c in chunking)
    else:
        chunking_s = str(chunking)

    config_lines = [
        f"- **LLM 模型**: `{snap.get('llm_model', 'unknown')}` "
        f"（provider: {snap.get('llm_provider', 'unknown')}）",
        f"- **API Base**: `{snap.get('openai_api_base', 'default')}`",
        f"- **Temperature**: `{snap.get('llm_temperature', 'N/A')}`",
        f"- **Chroma 持久化路径**: `{snap.get('chroma_db_path', 'N/A')}`",
        f"- **向量集合**: `{snap.get('vector_store', 'N/A')}`",
        f"- **嵌入模型**: `{snap.get('embedding_model', 'N/A')}` "
        f"（device: `{snap.get('embedding_device', 'N/A')}`）",
        f"- **retrieval_top_k**: `{snap.get('retrieval_top_k', 'N/A')}`",
        f"- **hybrid_relevance_threshold**: `{snap.get('hybrid_relevance_threshold', 'N/A')}`",
        f"- **分块策略**: {chunking_s}",
        f"- **chunk_size / overlap**: `{snap.get('chunk_size')}` / `{snap.get('chunk_overlap')}`",
        f"- **Query 路由模式**: {', '.join(f'`{m}`' for m in routing) or 'N/A'}",
        f"- **记忆**: {snap.get('memory_type', 'N/A')}",
        f"- **MCP 已启用**: `{snap.get('mcp_enabled', False)}`",
        f"- **后端端口 / 快捷键**: `{snap.get('backend_port')}` / `{snap.get('hotkey')}`",
        f"- **快照时间 (UTC)**: `{snap.get('scanned_at', 'N/A')}`",
    ]

    tool_lines: list[str] = []
    local = snap.get("local_skills") or []
    if local:
        tool_lines.append("### 本地 Skills（LangChain `@tool`）")
        for s in local:
            name = s.get("name", "?")
            desc = (s.get("description") or "").strip()
            tool_lines.append(f"- `{name}`: {desc[:200] or '（无描述）'}")
    else:
        tool_lines.append("### 本地 Skills\n- （当前快照未登记本地技能）")

    mcp_ready = snap.get("loaded_tools") or []
    mcp_skills = [
        s for s in (snap.get("available_skills") or []) if s.get("source") == "mcp"
    ]
    tool_lines.append(
        f"\n### MCP Tools（就绪: `{len(mcp_ready)}` / enabled=`{snap.get('mcp_enabled', False)}`）"
    )
    if mcp_ready:
        for name in mcp_ready:
            tool_lines.append(f"- `{name}`")
    elif mcp_skills:
        for s in mcp_skills:
            tool_lines.append(
                f"- `{s.get('name', '?')}` "
                f"[server: `{s.get('server', '')}`]: "
                f"{(s.get('description') or '')[:160]}"
            )
    else:
        tool_lines.append("- （MCP 未启用或无已加载工具）")

    return "\n".join(
        [
            "# XiaoDesk 运行时架构自省文档",
            "",
            "> 本文档由 `build_snapshot` + `generate_architect_document` 在运行时生成，"
            "反映当前进程内的激活配置与代码拓扑。",
            "",
            "## 1. 核心代码拓扑",
            "",
            "### 实现映射（capability → 源码路径）",
            *topology_lines,
            "",
            "### 编排入口",
            "- `backend/chat/chat_service.py` → `QueryRouter` → `rag_gateway.execute`",
            "- 对话 LLM: `backend/rag/llm_client.py` + `stateless_chat_model.py`",
            "- 自省问句: **强制 `DIRECT` 路由**，注入本 Architect 文档（不触发 Chroma 检索）",
            "",
            "## 2. 激活的系统配置",
            "",
            *config_lines,
            "",
            "## 3. 当前可调用的工具箱清单",
            "",
            *tool_lines,
        ]
    )
