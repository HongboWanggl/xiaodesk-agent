"""
模块职责：
    封装「用户提问 → 选择性路由 → AgentResponse v1」，供 HTTP `/chat` 调用。
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass

from backend.chat import rag_gateway
from backend.chat.memory_context import MemoryContext
from backend.chat.memory_extractor import extract_warm_facts_sync
from backend.chat.query_router import QueryRoute, QueryRouter, classify_detailed
from backend.chat.response_contract import AgentResponse, build_fallback_response
from backend.trace.collector import TraceCollector
from backend.trace.schema import TraceStatus
from backend.constants import (
    DEFAULT_CHAT_SESSION_ID,
    HOT_MEMORY_LIMIT,
    RAG_QUERY_FALLBACK_MESSAGE,
)
from backend.memory.sqlite_store import SQLiteMemoryStore, get_sqlite_memory_store
from backend.self_awareness.service import get_self_awareness_service

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class ChatResult:
    """问答结果（AgentResponse v1 + 内部字段）。"""

    response: AgentResponse
    rag_hit: bool | None = None

    @property
    def answer(self) -> str:
        return self.response.answer

    @property
    def mode(self) -> str:
        return self.response.mode

    @property
    def latency_ms(self) -> float:
        if self.response.metadata:
            return self.response.metadata.latency_ms
        return 0.0

    @property
    def retrieved_chunks(self) -> list[str]:
        if not self.response.sections:
            return []
        for sec in self.response.sections:
            if sec.title == "检索上下文" and sec.items:
                return list(sec.items)
        return []


class ChatService:
    """选择性 RAG 聊天服务（SQLite 双层记忆）。"""

    def __init__(self, memory: SQLiteMemoryStore | None = None) -> None:
        self._memory = memory or get_sqlite_memory_store()

    async def ask(self, message: str, session_id: str | None = None) -> ChatResult:
        text = (message or "").strip()
        sid = (session_id or DEFAULT_CHAT_SESSION_ID).strip()
        from backend.rag.llm_client import reset_token_accumulator

        reset_token_accumulator()
        collector = TraceCollector(query=text, session_id=sid)

        if not text:
            collector.record_route(QueryRoute.DIRECT.value, reason="empty_query")
            collector.record_response(
                answer=RAG_QUERY_FALLBACK_MESSAGE,
                mode="direct",
                error="empty_query",
            )
            collector.finalize()
            await collector.async_save()
            resp = build_fallback_response(
                RAG_QUERY_FALLBACK_MESSAGE,
                route=QueryRoute.DIRECT.value,
            )
            return ChatResult(response=resp)

        hot_history = await asyncio.to_thread(self._safe_get_history, sid, HOT_MEMORY_LIMIT)
        warm_facts = await asyncio.to_thread(self._safe_get_facts)
        memory_ctx = MemoryContext(hot_history=hot_history, warm_facts=warm_facts)

        awareness_svc = get_self_awareness_service()
        self_awareness = ""

        route, is_self_aware = await asyncio.to_thread(classify_detailed, text)
        if is_self_aware:
            route = QueryRoute.DIRECT
            self_awareness = awareness_svc.format_architect_system_block()
            _logger.info(
                "Self-awareness question → DIRECT route (architect blueprint injected)"
            )

        _logger.info("QueryRoute=%s preview=%r", route.value, text[:80])

        collector.record_route(route.value)

        try:
            gw = await asyncio.to_thread(
                rag_gateway.execute,
                text,
                route,
                self_awareness=self_awareness,
                memory=memory_ctx,
                collector=collector,
            )
        except Exception as exc:
            _logger.exception("ChatService.ask gateway failed")
            collector.record_response(error=str(exc), mode=route.value)
            collector.finalize(TraceStatus.ERROR)
            await collector.async_save()
            raise

        from backend.rag.llm_client import get_cumulative_tokens

        result = ChatResult(response=gw.response, rag_hit=gw.rag_hit)

        collector.record_response(
            answer=result.answer,
            mode=result.mode,
            latency_ms=result.latency_ms,
            rag_hit=result.rag_hit,
            token_usage=get_cumulative_tokens(),
        )
        collector.finalize()
        await collector.async_save()

        await asyncio.to_thread(self._safe_memory_append, sid, "user", text)
        await asyncio.to_thread(self._safe_memory_append, sid, "assistant", result.response.memory_text())

        asyncio.create_task(
            self._extract_warm_facts_async(text, result.response.memory_text())
        )

        return result

    async def _extract_warm_facts_async(self, user: str, assistant: str) -> None:
        try:
            await asyncio.to_thread(extract_warm_facts_sync, user, assistant)
        except Exception as exc:
            _logger.error("async memory_extractor failed: %s", exc)

    def _safe_get_history(self, session_id: str, limit: int) -> list[dict]:
        try:
            return self._memory.get_recent_history(session_id, limit=limit)
        except Exception as exc:
            _logger.error("get_recent_history failed: %s", exc)
            return []

    def _safe_get_facts(self) -> dict[str, str]:
        try:
            return self._memory.get_all_facts()
        except Exception as exc:
            _logger.error("get_all_facts failed: %s", exc)
            return {}

    def _safe_memory_append(self, session_id: str, role: str, content: str) -> None:
        try:
            self._memory.append_message(session_id, role, content)
        except Exception as exc:
            _logger.error("MemoryStore.append failed (%s/%s): %s", session_id, role, exc)


_service: ChatService | None = None


def get_chat_service() -> ChatService:
    global _service
    if _service is None:
        _service = ChatService()
    return _service
