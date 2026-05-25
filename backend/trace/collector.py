from __future__ import annotations

import asyncio
import logging
import os
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.trace.schema import (
    ResponseStage,
    RouteStage,
    RuntimeTrace,
    ToolCallTraceRecord,
    ToolExecutionStage,
    TraceStatus,
)

_logger = logging.getLogger(__name__)

TRACES_DIR = Path(__file__).resolve().parent.parent / "traces"


class TraceCollector:

    def __init__(self, query: str = "", session_id: str = "") -> None:
        self._trace = RuntimeTrace(
            trace_id=uuid.uuid4().hex,
            query=query,
            session_id=session_id,
        )
        self._pending_path = TRACES_DIR / f".pending_{self._trace.trace_id}.json"
        self._write_pending()

    # ------------------------------------------------------------------
    # internal helpers
    # ------------------------------------------------------------------

    def _write_pending(self) -> None:
        TRACES_DIR.mkdir(parents=True, exist_ok=True)
        self._pending_path.write_text(
            self._trace.model_dump_json(indent=2), encoding="utf-8"
        )

    # ------------------------------------------------------------------
    # recording API
    # ------------------------------------------------------------------

    def record_route(
        self,
        decision: str,
        *,
        confidence: float = 1.0,
        reason: str = "",
    ) -> None:
        if not (0.0 <= confidence <= 1.0):
            raise ValueError(f"confidence must be 0~1, got {confidence}")
        self._trace.route = RouteStage(
            decision=decision,
            confidence=confidence,
            reason=reason,
        )
        self._trace.status = TraceStatus.RUNNING
        self._write_pending()

    def record_tool_call(
        self,
        tool_name: str,
        *,
        input: Any = None,
        output: Any = None,
        total_rounds: int = 0,
    ) -> None:
        if self._trace.tools is None:
            self._trace.tools = ToolExecutionStage(
                started_at=datetime.now(timezone.utc).isoformat(),
            )
        self._trace.tools.calls.append(
            ToolCallTraceRecord(tool_name=tool_name, input=input, output=output)
        )
        self._trace.tools.total_rounds = total_rounds
        self._write_pending()

    def record_response(
        self,
        answer: str = "",
        *,
        mode: str = "",
        latency_ms: float = 0.0,
        rag_hit: bool | None = None,
        error: str | None = None,
        token_usage: dict[str, int] | None = None,
    ) -> None:
        if self._trace.tools is not None:
            self._trace.tools.finished_at = datetime.now(timezone.utc).isoformat()
        self._trace.response = ResponseStage(
            answer=answer,
            mode=mode,
            latency_ms=latency_ms,
            rag_hit=rag_hit,
            error=error,
            token_usage=token_usage or {},
        )

    def finalize(self, status: TraceStatus | None = None) -> None:
        if status is not None:
            self._trace.status = status
        elif self._trace.response is not None and self._trace.response.error is not None:
            self._trace.status = TraceStatus.ERROR
        else:
            self._trace.status = TraceStatus.SUCCESS
        self._write_pending()

    # ------------------------------------------------------------------
    # persistence
    # ------------------------------------------------------------------

    def save(self, target: str | Path | None = None) -> Path:
        dest = (
            Path(target)
            if target is not None
            else TRACES_DIR / f"{self._trace.trace_id}.json"
        )
        dest.parent.mkdir(parents=True, exist_ok=True)

        tmp = dest.parent / f".{self._trace.trace_id}.tmp"
        tmp.write_text(self._trace.model_dump_json(indent=2), encoding="utf-8")
        os.replace(tmp, dest)

        try:
            if self._pending_path.exists():
                self._pending_path.unlink()
        except OSError:
            pass

        return dest

    async def async_save(self, target: str | Path | None = None) -> Path:
        return await asyncio.to_thread(self.save, target)
