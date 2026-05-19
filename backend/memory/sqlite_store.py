"""
SQLite 双层记忆：热记忆（chat_history）+ 温记忆（warm_facts）。

数据库路径：`{CHROMA_DB_PATH}/xiaodesk_memory.db`（与向量库同目录）。
"""

from __future__ import annotations

import logging
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.rag.config import RAGConfig

_logger = logging.getLogger(__name__)

_DB_FILENAME = "xiaodesk_memory.db"


def memory_db_path(config: RAGConfig | None = None) -> Path:
    """解析记忆库路径（位于 Chroma 持久化目录下）。"""
    cfg = config or RAGConfig()
    base = cfg.chroma_persist_path()
    base.mkdir(parents=True, exist_ok=True)
    return base / _DB_FILENAME


class SQLiteMemoryStore:
    """
    双层记忆存储；读写失败时记录 error 日志，由调用方决定是否降级。
    """

    def __init__(self, db_path: Path | None = None) -> None:
        self._db_path = db_path or memory_db_path()
        self._lock = threading.RLock()
        self._init_db()

    @property
    def db_path(self) -> Path:
        return self._db_path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        try:
            with self._lock:
                with self._connect() as conn:
                    conn.executescript(
                        """
                        CREATE TABLE IF NOT EXISTS chat_history (
                            id INTEGER PRIMARY KEY AUTOINCREMENT,
                            session_id TEXT NOT NULL,
                            role TEXT NOT NULL,
                            content TEXT NOT NULL,
                            timestamp TEXT NOT NULL
                        );
                        CREATE INDEX IF NOT EXISTS idx_chat_session_ts
                            ON chat_history(session_id, id DESC);

                        CREATE TABLE IF NOT EXISTS warm_facts (
                            key TEXT PRIMARY KEY,
                            value TEXT NOT NULL,
                            updated_at TEXT NOT NULL
                        );
                        """
                    )
                    conn.commit()
        except Exception as exc:
            _logger.error("SQLite memory init failed: %s", exc)

    def append_message(self, session_id: str, role: str, content: str) -> None:
        """写入热记忆（单条消息）。"""
        sid = (session_id or "default").strip()
        r = (role or "user").strip()
        text = (content or "").strip()
        if not text:
            return
        ts = datetime.now(timezone.utc).isoformat()
        try:
            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO chat_history (session_id, role, content, timestamp)
                        VALUES (?, ?, ?, ?)
                        """,
                        (sid, r, text, ts),
                    )
                    conn.commit()
        except Exception as exc:
            _logger.error("append_message failed session=%s: %s", sid, exc)

    def append(self, session_id: str, role: str, content: str) -> None:
        """`MemoryStore` 协议兼容。"""
        self.append_message(session_id, role, content)

    def get_recent_history(self, session_id: str, limit: int = 6) -> list[dict[str, Any]]:
        """获取最近 N 条对话（时间正序）。"""
        sid = (session_id or "default").strip()
        lim = max(1, min(int(limit), 50))
        try:
            with self._lock:
                with self._connect() as conn:
                    rows = conn.execute(
                        """
                        SELECT role, content, timestamp
                        FROM chat_history
                        WHERE session_id = ?
                        ORDER BY id DESC
                        LIMIT ?
                        """,
                        (sid, lim),
                    ).fetchall()
            items = [
                {
                    "role": str(row["role"]),
                    "content": str(row["content"]),
                    "timestamp": str(row["timestamp"]),
                }
                for row in reversed(rows)
            ]
            return items
        except Exception as exc:
            _logger.error("get_recent_history failed session=%s: %s", sid, exc)
            return []

    def list_messages(self, session_id: str, limit: int = 50) -> list[dict]:
        return self.get_recent_history(session_id, limit=limit)

    def count_messages(self, session_id: str | None = None) -> int:
        try:
            with self._lock:
                with self._connect() as conn:
                    if session_id:
                        row = conn.execute(
                            "SELECT COUNT(*) AS c FROM chat_history WHERE session_id = ?",
                            (session_id.strip(),),
                        ).fetchone()
                    else:
                        row = conn.execute("SELECT COUNT(*) AS c FROM chat_history").fetchone()
            return int(row["c"]) if row else 0
        except Exception as exc:
            _logger.error("count_messages failed: %s", exc)
            return 0

    def clear_session(self, session_id: str) -> None:
        sid = (session_id or "default").strip()
        try:
            with self._lock:
                with self._connect() as conn:
                    conn.execute("DELETE FROM chat_history WHERE session_id = ?", (sid,))
                    conn.commit()
        except Exception as exc:
            _logger.error("clear_session failed: %s", exc)

    def upsert_fact(self, key: str, value: str) -> None:
        k = (key or "").strip()
        v = (value or "").strip()
        if not k or not v:
            return
        ts = datetime.now(timezone.utc).isoformat()
        try:
            with self._lock:
                with self._connect() as conn:
                    conn.execute(
                        """
                        INSERT INTO warm_facts (key, value, updated_at)
                        VALUES (?, ?, ?)
                        ON CONFLICT(key) DO UPDATE SET
                            value = excluded.value,
                            updated_at = excluded.updated_at
                        """,
                        (k, v, ts),
                    )
                    conn.commit()
        except Exception as exc:
            _logger.error("upsert_fact failed key=%r: %s", k, exc)

    def get_all_facts(self) -> dict[str, str]:
        try:
            with self._lock:
                with self._connect() as conn:
                    rows = conn.execute(
                        "SELECT key, value FROM warm_facts ORDER BY key ASC"
                    ).fetchall()
            return {str(row["key"]): str(row["value"]) for row in rows}
        except Exception as exc:
            _logger.error("get_all_facts failed: %s", exc)
            return {}

    def delete_fact(self, key: str) -> bool:
        k = (key or "").strip()
        if not k:
            return False
        try:
            with self._lock:
                with self._connect() as conn:
                    cur = conn.execute("DELETE FROM warm_facts WHERE key = ?", (k,))
                    conn.commit()
                    return cur.rowcount > 0
        except Exception as exc:
            _logger.error("delete_fact failed key=%r: %s", k, exc)
            return False

    def count_facts(self) -> int:
        try:
            with self._lock:
                with self._connect() as conn:
                    row = conn.execute("SELECT COUNT(*) AS c FROM warm_facts").fetchone()
            return int(row["c"]) if row else 0
        except Exception as exc:
            _logger.error("count_facts failed: %s", exc)
            return 0


_store_singleton: SQLiteMemoryStore | None = None
_store_lock = threading.Lock()


def get_sqlite_memory_store() -> SQLiteMemoryStore:
    """进程内单例记忆库。"""
    global _store_singleton
    with _store_lock:
        if _store_singleton is None:
            _store_singleton = SQLiteMemoryStore()
        return _store_singleton
