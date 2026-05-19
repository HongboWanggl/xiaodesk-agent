"""
记忆管理 HTTP API：热记忆状态 + 温记忆 CRUD。
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from backend.constants import DEFAULT_CHAT_SESSION_ID
from backend.memory.sqlite_store import get_sqlite_memory_store

router = APIRouter(prefix="/memory", tags=["memory"])


class WarmFactBody(BaseModel):
    key: str = Field(..., min_length=1, max_length=128)
    value: str = Field(..., min_length=1, max_length=2000)


class MemoryStatusOutbound(BaseModel):
    session_id: str
    hot_message_count: int
    recent_hot_messages: list[dict[str, Any]]
    warm_facts: dict[str, str]
    warm_fact_count: int
    db_path: str


@router.get("/status", response_model=MemoryStatusOutbound)
def get_memory_status(session_id: str = DEFAULT_CHAT_SESSION_ID) -> MemoryStatusOutbound:
    """返回热记忆概况与全部温记忆事实。"""
    store = get_sqlite_memory_store()
    sid = (session_id or DEFAULT_CHAT_SESSION_ID).strip()
    try:
        recent = store.get_recent_history(sid, limit=20)
        facts = store.get_all_facts()
        count = store.count_messages(sid)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"memory read failed: {exc}") from exc

    return MemoryStatusOutbound(
        session_id=sid,
        hot_message_count=count,
        recent_hot_messages=recent,
        warm_facts=facts,
        warm_fact_count=len(facts),
        db_path=str(store.db_path),
    )


@router.put("/facts")
def put_warm_fact(body: WarmFactBody) -> dict[str, object]:
    """手动新增或更新温记忆。"""
    store = get_sqlite_memory_store()
    try:
        store.upsert_fact(body.key.strip(), body.value.strip())
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"upsert failed: {exc}") from exc
    return {"ok": True, "key": body.key.strip()}


@router.delete("/facts/{key}")
def delete_warm_fact(key: str) -> dict[str, object]:
    """删除一条温记忆。"""
    store = get_sqlite_memory_store()
    k = (key or "").strip()
    if not k:
        raise HTTPException(status_code=400, detail="key is required")
    try:
        deleted = store.delete_fact(k)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"delete failed: {exc}") from exc
    if not deleted:
        raise HTTPException(status_code=404, detail="fact not found")
    return {"ok": True, "key": k}


@router.get("/")
def get_memory_legacy() -> dict[str, object]:
    """兼容旧占位路径：重定向到 status 结构。"""
    status = get_memory_status()
    return {
        "mock": False,
        "items": status.recent_hot_messages,
        "warm_facts": status.warm_facts,
        "hot_message_count": status.hot_message_count,
    }
