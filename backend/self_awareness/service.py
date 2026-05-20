"""
SelfAwarenessService：快照读写、能力解释、对话用 system 片段。
"""

from __future__ import annotations

import json
import logging
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from backend.self_awareness.extractor import (
    build_snapshot,
    generate_architect_document,
    merge_live_runtime_config,
)
from backend.self_awareness.scanner import scan

_logger = logging.getLogger(__name__)

_SNAPSHOT_PATH = Path(__file__).resolve().parent / "snapshot.json"

# 能力问答关键词 → (capability, implementation_source, snapshot_key)
_CAPABILITY_RULES: tuple[tuple[re.Pattern[str], str, str, str], ...] = (
    (
        re.compile(r"搜索策略|检索策略|如何检索|similarity|top.?k", re.I),
        "search_strategy",
        "backend/rag/pipeline.py, retriever.py, vector_store.py",
        "retrieval_top_k",
    ),
    (
        re.compile(r"上下文|context|怎么处理.*检索", re.I),
        "context_handling",
        "backend/rag/prompt.py + LCEL context assign",
        "routing_modes",
    ),
    (
        re.compile(r"知识库|向量库|chroma|入库|ingest|结构", re.I),
        "knowledge_base_structure",
        "backend/rag/pipeline.py, vector_store.py, document_loader.py",
        "vector_store",
    ),
    (
        re.compile(r"记忆|memory|会话|多轮", re.I),
        "memory_mechanism",
        "backend/memory/conversation.py, chat_service.py",
        "memory_type",
    ),
    (
        re.compile(r"路由|routing|direct|hybrid|选择性", re.I),
        "query_routing",
        "backend/chat/query_router.py, rag_gateway.py",
        "routing_modes",
    ),
    (
        re.compile(r"分块|chunk|embedding", re.I),
        "chunking_and_embedding",
        "backend/rag/text_splitter.py, embeddings_setup.py",
        "chunking_strategy",
    ),
    (
        re.compile(r"快捷键|hotkey|全局", re.I),
        "global_hotkey",
        "desktop/src-tauri/src/lib.rs",
        "hotkey",
    ),
    (
        re.compile(r"技能|工具|skill|tool|能做什么|本地能力|mcp", re.I),
        "local_skills_and_mcp",
        "backend/skills/, backend/mcp/",
        "available_skills",
    ),
    (
        re.compile(r"端口|port|api", re.I),
        "backend_api",
        "backend/main.py, desktop/src/services/api.ts",
        "backend_port",
    ),
)


@dataclass(frozen=True)
class CapabilityExplanation:
    """结构化能力说明。"""

    capability: str
    implementation_source: str
    current_runtime_value: Any

    def to_dict(self) -> dict[str, Any]:
        return {
            "capability": self.capability,
            "implementation_source": self.implementation_source,
            "current_runtime_value": self.current_runtime_value,
        }


class SelfAwarenessService:
    """Agent 自我认知服务（线程安全快照缓存）。"""

    def __init__(self, snapshot_path: Path | None = None) -> None:
        self._path = snapshot_path or _SNAPSHOT_PATH
        self._lock = threading.RLock()
        self._snapshot: dict[str, Any] = {}

    def get_snapshot(self) -> dict[str, Any]:
        """返回当前快照（内存缓存；冷启动时从磁盘或扫描加载）。"""
        with self._lock:
            if not self._snapshot:
                if self._path.is_file():
                    try:
                        self._snapshot = json.loads(
                            self._path.read_text(encoding="utf-8")
                        )
                    except (json.JSONDecodeError, OSError) as exc:
                        _logger.warning("读取 snapshot.json 失败，将重新扫描: %s", exc)
                if not self._snapshot:
                    self._snapshot = self.refresh_snapshot()
            return dict(self._snapshot)

    def refresh_snapshot(self) -> dict[str, Any]:
        """重新扫描并写入 snapshot.json。"""
        with self._lock:
            scanned = scan()
            snap = build_snapshot(scanned)
            self._write_snapshot_file(snap)
            self._snapshot = snap
            _logger.info("Self-awareness snapshot refreshed at %s", snap.get("scanned_at"))
            return dict(snap)

    def _write_snapshot_file(self, snap: dict[str, Any]) -> None:
        try:
            self._path.write_text(
                json.dumps(snap, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as exc:
            _logger.warning("写入 snapshot.json 失败: %s", exc)

    def explain_capability(self, question: str) -> CapabilityExplanation:
        """根据用户问题返回结构化能力解释。"""
        snap = self.get_snapshot()
        text = (question or "").strip()

        for pattern, capability, source, snap_key in _CAPABILITY_RULES:
            if pattern.search(text):
                value = snap.get(snap_key)
                if snap_key == "routing_modes" and "上下文" in text:
                    value = {
                        "routing_modes": snap.get("routing_modes"),
                        "context_flow": (
                            "RAG/HYBRID: retriever → format_docs → system prompt {context}; "
                            "DIRECT: no retrieval; HYBRID may downgrade to direct if "
                            f"top1 relevance < {snap.get('hybrid_relevance_threshold')}"
                        ),
                    }
                return CapabilityExplanation(
                    capability=capability,
                    implementation_source=source,
                    current_runtime_value=value,
                )

        return CapabilityExplanation(
            capability="agent_overview",
            implementation_source="backend/self_awareness/",
            current_runtime_value={
                k: snap.get(k)
                for k in (
                    "agent_name",
                    "llm_model",
                    "vector_store",
                    "routing_modes",
                    "memory_type",
                    "retrieval_top_k",
                )
            },
        )

    def format_architect_system_block(self) -> str:
        """
        Architect 蓝图全文 + 作答约束（仅自省问句经 ChatService 注入）。
        """
        snap = merge_live_runtime_config(self.get_snapshot())
        doc = generate_architect_document(snap)
        return (
            "【XiaoDesk Architect 蓝图 — 自省模式】\n"
            "你必须严格依据下列实时代码拓扑、激活配置与工具清单作答；"
            "不得编造未列出的模块、路径、参数、工具或服务。\n"
            "若问题超出文档范围，应说明「当前运行时快照未包含该信息」，禁止猜测。\n\n"
            f"{doc}"
        )

    def format_for_system_prompt(self) -> str:
        """压缩快照为 system prompt 附录（遗留 API / GET /api/self 等，非主对话默认注入）。"""
        snap = self.get_snapshot()
        lines = [
            "【XiaoDesk 运行时自我认知 — 回答「自身能力」类问题时必须依据以下内容，勿编造未列出的实现】",
            f"- 名称: {snap.get('agent_name')}",
            f"- LLM: {snap.get('llm_provider')} / {snap.get('llm_model')} (temperature={snap.get('llm_temperature')})",
            f"- 向量库: {snap.get('vector_store')} @ {snap.get('chroma_db_path')}",
            f"- 嵌入: {snap.get('embedding_model')} ({snap.get('embedding_device')})",
            f"- 分块: {snap.get('chunking_strategy')} size={snap.get('chunk_size')} overlap={snap.get('chunk_overlap')}",
            f"- 检索: top_k={snap.get('retrieval_top_k')}; HYBRID 阈值={snap.get('hybrid_relevance_threshold')}",
            f"- 路由模式: {', '.join(snap.get('routing_modes', []))} — direct=直答; rag=知识库; hybrid=选择性检索; agent=本地工具; mcp_tool=MCP 工具",
            f"- MCP: enabled={snap.get('mcp_enabled', False)}; 已加载工具数={snap.get('tool_count', 0)}",
            f"- 记忆: {snap.get('memory_type')}（热记忆注入对话；温记忆在 system）",
            f"- 本地技能({snap.get('local_skills_count', 0)}): "
            + ", ".join(s["name"] for s in (snap.get("local_skills") or []))
            or "无",
        ]
        for skill in snap.get("local_skills") or []:
            lines.append(f"  · [local] {skill.get('name')}: {skill.get('description', '')[:120]}")
        for skill in snap.get("available_skills") or []:
            if skill.get("source") == "mcp":
                lines.append(
                    f"  · [mcp/{skill.get('server', '')}] {skill.get('name')}: "
                    f"{skill.get('description', '')[:120]}"
                )
        lines.extend(
            [
            f"- 桌面: 全局快捷键 {snap.get('hotkey')}; 后端端口 {snap.get('backend_port')}",
            f"- 快照时间(UTC): {snap.get('scanned_at')}",
            ]
        )
        return "\n".join(lines)

    def is_self_awareness_question(self, message: str) -> bool:
        """是否像在询问 Agent 自身实现/能力。"""
        text = (message or "").strip()
        if not text:
            return False
        triggers = (
            r"你是谁|你能做什么|你的.*策略|你的.*知识库|你的.*记忆",
            r"有什么\s*skill|哪些工具|能操作哪些|mcp\s*工具",
            r"搜索策略|如何处理上下文|知识库结构|记忆机制",
            r"self.?aware|架构|怎么实现的",
        )
        return any(re.search(p, text, re.I) for p in triggers)


_service: SelfAwarenessService | None = None


def get_self_awareness_service() -> SelfAwarenessService:
    global _service
    if _service is None:
        _service = SelfAwarenessService()
    return _service
