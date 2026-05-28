"""
HybridMemoryStore：SQLite（元数据）+ Chroma（向量）双存储温记忆。

自动迁移旧 ``warm_facts`` 表数据；向后兼容 ``get_all_facts()``。
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.memory.schema import (
    ALL_CATEGORIES,
    CHROMA_COLLECTION,
    MIGRATE_OLD_FACTS_DDL,
    WARM_MEMORIES_DDL,
    new_memory_id,
    utc_now_iso,
)

_logger = logging.getLogger(__name__)


@dataclass
class WarmMemory:
    """单条温记忆。"""
    id: str
    category: str
    content: str
    importance: int = 5
    tags: list[str] = field(default_factory=list)
    metadata: dict[str, Any] = field(default_factory=dict)
    created_at: str = ""
    updated_at: str = ""
    expires_at: str | None = None
    access_count: int = 0
    last_accessed_at: str | None = None
    similarity: float = 0.0       # 向量相似度（检索时注入）
    rerank_score: float = 0.0     # 综合排序分数（检索时注入）


class HybridMemoryStore:
    """
    温记忆双存储。

    写入同时更新 SQLite + Chroma；读取优先走向量检索 + Rerank。
    """

    def __init__(
        self,
        db_path: str | Path | None = None,
        chroma_collection: Any = None,
    ) -> None:
        from backend.rag.config import RAGConfig

        cfg = RAGConfig()
        persist_dir = str(cfg.chroma_persist_path())
        self._db_path = str(db_path or Path(persist_dir) / "xiaodesk_memory.db")
        self._lock = threading.RLock()
        self._chroma = chroma_collection  # 外部注入，避免循环导入
        self._init_db()

    # ------------------------------------------------------------------
    # 初始化 + 迁移
    # ------------------------------------------------------------------

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self._db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock:
            with self._connect() as conn:
                conn.executescript(WARM_MEMORIES_DDL)
                conn.commit()
        self._migrate_old_facts()

    def _migrate_old_facts(self) -> None:
        """将旧 warm_facts 表数据迁移到 warm_memories。"""
        try:
            with self._lock:
                with self._connect() as conn:
                    has_old = conn.execute(
                        "SELECT name FROM sqlite_master WHERE type='table' AND name='warm_facts'"
                    ).fetchone()
                    if not has_old:
                        return
                    has_new = conn.execute("SELECT COUNT(*) AS c FROM warm_memories").fetchone()
                    if has_new and has_new["c"] > 0:
                        return  # 已有数据，跳过
                    conn.executescript(MIGRATE_OLD_FACTS_DDL)
                    conn.commit()
                    count = conn.execute("SELECT COUNT(*) AS c FROM warm_memories WHERE id LIKE 'legacy_%'").fetchone()
                    if count and count["c"] > 0:
                        _logger.info("Migrated %d old warm_facts to hybrid store", count["c"])
        except Exception as exc:
            _logger.warning("Warm memory migration skipped: %s", exc)

    # ------------------------------------------------------------------
    # CRUD
    # ------------------------------------------------------------------

    def upsert(
        self,
        content: str,
        *,
        category: str = "fact",
        importance: int = 5,
        tags: str = "",
        metadata: dict[str, Any] | None = None,
        expires_at: str | None = None,
        memory_id: str | None = None,
    ) -> str:
        mid = memory_id or new_memory_id()
        cat = category if category in ALL_CATEGORIES else "fact"
        imp = max(1, min(int(importance), 10))
        now = utc_now_iso()
        meta_json = json.dumps(metadata or {}, ensure_ascii=False)

        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    """
                    INSERT INTO warm_memories (id, category, content, metadata_json,
                        importance, tags, created_at, updated_at, expires_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(id) DO UPDATE SET
                        content = excluded.content,
                        category = excluded.category,
                        importance = excluded.importance,
                        tags = excluded.tags,
                        metadata_json = excluded.metadata_json,
                        updated_at = excluded.updated_at,
                        expires_at = excluded.expires_at
                    """,
                    (mid, cat, content, meta_json, imp, tags, now, now, expires_at),
                )
                conn.commit()

        # 向量层 upsert
        if self._chroma is not None:
            try:
                self._chroma.upsert(
                    ids=[mid],
                    documents=[content],
                    metadatas=[{"category": cat, "importance": imp, "tags": tags}],
                )
            except Exception as exc:
                _logger.warning("Chroma upsert failed id=%s: %s", mid, exc)

        return mid

    def delete(self, memory_id: str) -> bool:
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute("DELETE FROM warm_memories WHERE id = ?", (memory_id,))
                conn.commit()
                deleted = cur.rowcount > 0
        if deleted and self._chroma is not None:
            try:
                self._chroma.delete(ids=[memory_id])
            except Exception as exc:
                _logger.warning("Chroma delete failed id=%s: %s", memory_id, exc)
        return deleted

    def get(self, memory_id: str) -> WarmMemory | None:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute(
                    "SELECT * FROM warm_memories WHERE id = ?", (memory_id,)
                ).fetchone()
        return self._row_to_memory(row) if row else None

    def list_all(self) -> list[WarmMemory]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM warm_memories ORDER BY importance DESC, updated_at DESC"
                ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def list_by_category(self, category: str, limit: int = 50) -> list[WarmMemory]:
        with self._lock:
            with self._connect() as conn:
                rows = conn.execute(
                    "SELECT * FROM warm_memories WHERE category = ? "
                    "ORDER BY importance DESC LIMIT ?",
                    (category, limit),
                ).fetchall()
        return [self._row_to_memory(r) for r in rows]

    def touch(self, memory_id: str) -> None:
        now = utc_now_iso()
        with self._lock:
            with self._connect() as conn:
                conn.execute(
                    "UPDATE warm_memories SET access_count = access_count + 1, "
                    "last_accessed_at = ? WHERE id = ?",
                    (now, memory_id),
                )
                conn.commit()

    def count(self) -> int:
        with self._lock:
            with self._connect() as conn:
                row = conn.execute("SELECT COUNT(*) AS c FROM warm_memories").fetchone()
        return int(row["c"]) if row else 0

    def purge_expired(self) -> int:
        now = utc_now_iso()
        with self._lock:
            with self._connect() as conn:
                cur = conn.execute(
                    "DELETE FROM warm_memories WHERE expires_at IS NOT NULL AND expires_at < ?",
                    (now,),
                )
                conn.commit()
                return cur.rowcount

    # ------------------------------------------------------------------
    # 向后兼容
    # ------------------------------------------------------------------

    def get_all_facts(self) -> dict[str, str]:
        """兼容旧版 warm_facts 调用方（key → value）。"""
        rows = self.list_all()
        return {m.id: m.content for m in rows}

    def upsert_fact(self, key: str, value: str) -> None:
        """兼容旧版 upsert_fact。"""
        cat = "preference" if key.startswith("pref:") else "fact"
        self.upsert(content=value, category=cat, tags=key)

    # ------------------------------------------------------------------
    # 内部
    # ------------------------------------------------------------------

    def _row_to_memory(self, row: sqlite3.Row) -> WarmMemory:
        meta_raw = row["metadata_json"] or "{}"
        try:
            meta = json.loads(meta_raw)
        except (json.JSONDecodeError, TypeError):
            meta = {}
        if not isinstance(meta, dict):
            meta = {}
        return WarmMemory(
            id=row["id"],
            category=row["category"] or "fact",
            content=row["content"] or "",
            importance=int(row["importance"] or 5),
            tags=[t.strip() for t in (row["tags"] or "").split(",") if t.strip()],
            metadata=meta,
            created_at=row["created_at"] or "",
            updated_at=row["updated_at"] or "",
            expires_at=row["expires_at"] or None,
            access_count=int(row["access_count"] or 0),
            last_accessed_at=row["last_accessed_at"] or None,
        )


# 进程级单例
_store_singleton: HybridMemoryStore | None = None
_store_lock = threading.Lock()


def get_hybrid_memory_store() -> HybridMemoryStore:
    global _store_singleton
    with _store_lock:
        if _store_singleton is None:
            _store_singleton = HybridMemoryStore()
        return _store_singleton
