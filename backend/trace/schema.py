from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class TraceStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    SUCCESS = "success"
    ERROR = "error"
    CANCELLED = "cancelled"


class RouteStage(BaseModel):
    decision: str
    confidence: float = 1.0
    reason: str = ""
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class ToolCallTraceRecord(BaseModel):
    tool_name: str
    input: Any = None
    output: Any = None


class ToolExecutionStage(BaseModel):
    calls: list[ToolCallTraceRecord] = Field(default_factory=list)
    total_rounds: int = 0
    started_at: str = ""
    finished_at: str = ""


class ResponseStage(BaseModel):
    answer: str = ""
    mode: str = ""
    latency_ms: float = 0.0
    rag_hit: bool | None = None
    error: str | None = None
    token_usage: dict[str, int] = Field(default_factory=dict)
    timestamp: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )


class RuntimeTrace(BaseModel):
    trace_id: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )
    status: TraceStatus = TraceStatus.PENDING
    query: str = ""
    session_id: str = ""
    route: RouteStage | None = None
    tools: ToolExecutionStage | None = None
    response: ResponseStage | None = None
