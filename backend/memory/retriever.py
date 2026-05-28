"""
Hybrid 记忆检索：SQL 预过滤 → 向量相似度 → Rerank 综合排序 → Token 截断。
"""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.memory.hybrid_store import HybridMemoryStore, WarmMemory
from backend.memory.schema import CHROMA_COLLECTION

_logger = logging.getLogger(__name__)


@dataclass
class RetrieveOptions:
    query: str = ""
    category: str | None = None
    top_k: int = 10
    max_tokens: int = 800
    pref_boost: float = 1.5     # preference 类别的权重放大
    sim_weight: float = 0.5     # 相似度权重
    imp_weight: float = 0.3     # 重要性权重
    recency_weight: float = 0.2 # 时效性权重

    _candidates: list[WarmMemory] = field(default_factory=list, repr=False)
    _filtered: list[WarmMemory] = field(default_factory=list, repr=False)


class MemoryRetriever:
    """
    三步检索：SQL 过滤 → 向量搜索 → Rerank。
    """

    def __init__(
        self,
        store: HybridMemoryStore | None = None,
        embedding_fn: Any = None,
        chroma_persist_dir: str | Path | None = None,
    ) -> None:
        from backend.memory.hybrid_store import get_hybrid_memory_store
        from backend.rag.config import RAGConfig

        self._store = store or get_hybrid_memory_store()
        self._embed_fn = embedding_fn
        self._chroma_dir = str(chroma_persist_dir or RAGConfig().chroma_persist_path())
        self._collection = self._init_chroma()

    # ------------------------------------------------------------------
    # Chroma
    # ------------------------------------------------------------------

    def _init_chroma(self) -> Any:
        try:
            from backend.rag.vector_store import get_chroma_client

            client = get_chroma_client(self._chroma_dir)
            return client.get_or_create_collection(name=CHROMA_COLLECTION)
        except Exception as exc:
            _logger.warning("Chroma init failed, vector search disabled: %s", exc)
            return None

    def _get_embedding(self, text: str) -> list[float]:
        if self._embed_fn is None:
            try:
                from backend.rag.embeddings_setup import EmbeddingFactory
                from backend.rag.config import RAGConfig

                self._embed_fn = EmbeddingFactory().create(RAGConfig())
            except Exception as exc:
                _logger.warning("Embedding init failed: %s", exc)
                return []
        try:
            return list(self._embed_fn.embed_query(text))
        except Exception:
            return []

    # ------------------------------------------------------------------
    # 检索
    # ------------------------------------------------------------------

    def retrieve(
        self,
        query: str,
        *,
        category: str | None = None,
        top_k: int = 10,
        max_tokens: int = 800,
    ) -> list[WarmMemory]:
        opts = RetrieveOptions(
            query=query,
            category=category,
            top_k=top_k,
            max_tokens=max_tokens,
        )
        return self._retrieve(opts)

    def _retrieve(self, opts: RetrieveOptions) -> list[WarmMemory]:
        # Step 1: SQL 预过滤
        all_mems = self._store.list_all()
        now_iso = __import__("datetime").datetime.now(__import__("datetime").timezone.utc).isoformat()
        candidates = [
            m for m in all_mems
            if (m.expires_at is None or m.expires_at > now_iso)
            and (opts.category is None or m.category == opts.category)
        ]
        if not candidates:
            return []
        opts._candidates = candidates

        # Step 2: 向量检索
        embedding = self._get_embedding(opts.query)
        if embedding and self._collection is not None:
            try:
                candidate_ids = [m.id for m in candidates]
                results = self._collection.query(
                    query_embeddings=[embedding],
                    n_results=min(len(candidate_ids), 50),
                    include=["distances"],
                )
                id_to_distance: dict[str, float] = {}
                if results.get("ids") and results.get("distances"):
                    for mid, dist in zip(results["ids"][0], results["distances"][0]):
                        id_to_distance[mid] = float(dist)
                for m in candidates:
                    if m.id in id_to_distance:
                        # cosine distance → 0=identical, 2=opposite
                        m.similarity = 1.0 / (1.0 + id_to_distance[m.id])
            except Exception as exc:
                _logger.warning("Vector search failed: %s", exc)

        # Step 3: Rerank
        if any(m.similarity > 0 for m in candidates):
            sim_max = max(m.similarity for m in candidates) or 1.0
        else:
            sim_max = 1.0
        imp_max = max(m.importance for m in candidates) or 10

        for m in candidates:
            sim_norm = m.similarity / sim_max if sim_max else 0.0
            imp_norm = m.importance / imp_max if imp_max else 0.0

            # recency: 最近访问/更新的得分更高
            recency_norm = 0.0
            if m.last_accessed_at:
                recency_norm = 0.9
            elif m.updated_at:
                recency_norm = 0.5
            else:
                recency_norm = 0.1

            # 访问衰减：从未被访问且超过 30 天未更新 → 降分
            age_days = 0
            if m.updated_at:
                try:
                    from datetime import datetime, timezone
                    updated = datetime.fromisoformat(m.updated_at.replace("Z", "+00:00"))
                    age_days = (datetime.now(timezone.utc) - updated).days
                except Exception:
                    pass
            if m.access_count == 0 and age_days > 30:
                decay = max(0.3, 1.0 - (age_days - 30) / 60)  # 30→90 天内从 1.0 线性降到 0.3
                imp_norm *= decay

            # preference 类型放大
            pref_mult = opts.pref_boost if m.category == "preference" else 1.0

            m.rerank_score = (
                opts.sim_weight * sim_norm
                + opts.imp_weight * imp_norm
                + opts.recency_weight * recency_norm
            ) * pref_mult

        candidates.sort(key=lambda m: m.rerank_score, reverse=True)

        # Step 4: Token 截断
        return _trim_by_token_budget(candidates, opts.max_tokens, opts.top_k)


def _trim_by_token_budget(
    memories: list[WarmMemory],
    max_tokens: int,
    top_k: int,
) -> list[WarmMemory]:
    """逐条累加 content，超过 max_tokens 截断。中文约 2 字符 ≈ 1 token。"""
    selected: list[WarmMemory] = []
    used = 0
    for m in memories:
        est = max(1, len(m.content) // 2)
        if selected and used + est > max_tokens:
            break
        selected.append(m)
        used += est
        if len(selected) >= top_k:
            break
    return selected
