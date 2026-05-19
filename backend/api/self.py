"""
自我认知 API：
- GET  /api/self — 能力快照（可选 question 结构化解释）
- POST /api/self/refresh — 手动刷新快照
"""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Query
from pydantic import BaseModel, Field

from backend.self_awareness.service import get_self_awareness_service

router = APIRouter(tags=["self"])


class CapabilityExplainOutbound(BaseModel):
    capability: str
    implementation_source: str
    current_runtime_value: Any


class SelfSnapshotOutbound(BaseModel):
    snapshot: dict[str, Any] = Field(..., description="完整能力快照")
    explain: CapabilityExplainOutbound | None = Field(
        default=None,
        description="当提供 question 查询参数时返回结构化解释",
    )


class SelfRefreshOutbound(BaseModel):
    ok: bool = True
    refreshed_at: str = Field(..., description="快照刷新时间（UTC ISO）")


@router.get("/self", response_model=SelfSnapshotOutbound)
def get_self(
    question: str | None = Query(default=None, description="可选：针对某项能力的自然语言提问"),
) -> SelfSnapshotOutbound:
    svc = get_self_awareness_service()
    snap = svc.get_snapshot()
    explain = None
    if question and question.strip():
        ex = svc.explain_capability(question)
        explain = CapabilityExplainOutbound(**ex.to_dict())
    return SelfSnapshotOutbound(snapshot=snap, explain=explain)


@router.post("/self/refresh", response_model=SelfRefreshOutbound)
def post_self_refresh() -> SelfRefreshOutbound:
    """手动触发能力快照重新扫描（生产环境或配置变更后使用）。"""
    snap = get_self_awareness_service().refresh_snapshot()
    refreshed_at = str(snap.get("scanned_at", ""))
    return SelfRefreshOutbound(ok=True, refreshed_at=refreshed_at)
