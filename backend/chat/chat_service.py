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
from backend.chat.query_router import QueryRoute, classify_detailed
from backend.chat.response_contract import AgentResponse, build_direct_response, build_fallback_response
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

    async def ask(self, message: str, session_id: str | None = None, *, request_id: str = "") -> ChatResult:
        text = (message or "").strip()
        sid = (session_id or DEFAULT_CHAT_SESSION_ID).strip()
        from backend.rag.llm_client import reset_token_accumulator

        reset_token_accumulator()
        collector = TraceCollector(query=text, session_id=sid, request_id=request_id)

        # 用户确认消息 → 直接执行待确认操作，不经过 LLM
        if _is_confirmation(text):
            _logger.info("[confirm] detected confirmation message: %r", text[:50])
            try:
                result_text = _execute_all_pending()
                _logger.info("[confirm] execution done, result=%r", (result_text or "")[:120])
            except Exception as exc:
                _logger.exception("Confirmation execution failed")
                result_text = f"[FAILURE] 确认执行异常：{exc}"
            if not result_text:
                result_text = "没有待确认的操作。"
                _logger.info("[confirm] no pending actions")
            try:
                collector.record_route(QueryRoute.DIRECT.value, reason="confirmation")
                collector.record_response(answer=result_text, mode="direct")
                collector.finalize()
                _logger.info("[confirm] trace recorded, saving...")
                await collector.async_save()
                _logger.info("[confirm] trace saved, writing memory...")
                await asyncio.to_thread(self._safe_memory_append, sid, "user", text)
                await asyncio.to_thread(self._safe_memory_append, sid, "assistant", result_text)
                _logger.info("[confirm] memory written")
            except Exception as exc:
                _logger.exception("[confirm] build failed: %s", exc)
            _logger.info("[confirm] building response...")
            resp = build_direct_response(result_text, route=QueryRoute.DIRECT.value)
            _logger.info("[confirm] returning response")
            return ChatResult(response=resp)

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

        # Hybrid Memory: 检索与当前 query 相关的温记忆
        retrieved_memories = None
        try:
            retriever = await asyncio.to_thread(
                lambda: __import__("backend.memory.retriever", fromlist=["MemoryRetriever"]).MemoryRetriever()
            )
            retrieved_memories = await asyncio.to_thread(
                retriever.retrieve, text, top_k=10, max_tokens=800
            )
        except Exception as exc:
            _logger.warning("MemoryRetriever init failed, using legacy warm_facts: %s", exc)

        memory_ctx = MemoryContext(
            hot_history=hot_history,
            warm_facts=warm_facts,
            retrieved_memories=retrieved_memories,
        )

        awareness_svc = get_self_awareness_service()
        self_awareness = ""

        route, is_self_aware = await asyncio.to_thread(classify_detailed, text)
        if is_self_aware:
            route = QueryRoute.DIRECT
            awareness_svc.refresh_snapshot()
            self_awareness = awareness_svc.format_architect_system_block()
            _logger.info(
                "Self-awareness question → DIRECT route (architect blueprint injected)"
            )

        _logger.info("QueryRoute=%s preview=%r", route.value, text[:80])

        collector.record_route(route.value)

        try:
            gw = await rag_gateway.execute_async(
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
        from backend.chat.cancellation import is_cancelled, clear

        if request_id and is_cancelled(request_id):
            collector.finalize(TraceStatus.CANCELLED)
            await collector.async_save()
            clear(request_id)
            result = ChatResult(
                response=build_fallback_response(
                    "已取消当前请求。", route=route.value
                )
            )
            return result

        collector.finalize()
        await collector.async_save()

        # 后台：Skill 进化（仅 agent 路径失败时触发）
        if result.mode == "agent" and "抱歉" in (result.answer or ""):
            asyncio.create_task(
                _trigger_skill_evolution(text, collector)
            )

        await asyncio.to_thread(self._safe_memory_append, sid, "user", text)
        await asyncio.to_thread(self._safe_memory_append, sid, "assistant", result.response.memory_text())

        asyncio.create_task(
            self._extract_warm_facts_async(text, result.response.memory_text())
        )

        clear(request_id)
        return result

    async def _extract_warm_facts_async(self, user: str, assistant: str) -> None:
        try:
            from backend.memory.async_extractor import extract_and_store
            await extract_and_store(user, assistant)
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


def _is_confirmation(message: str) -> bool:
    """检测用户消息是否为纯确认（绕过 LLM 直接执行 pending 操作）。"""
    text = (message or "").strip().lower()
    confirm_words = ("确认", "确认删除", "确认写入", "确认执行", "yes", "confirm", "ok", "y", "好的")
    return text in confirm_words or text in ("是", "是的", "行", "可以", "好")


def _execute_all_pending() -> str:
    """执行所有待确认操作，返回结果文本。"""
    from backend.chat.confirmation import execute_pending, get_pending_ids, has_pending

    if not has_pending():
        return ""

    results: list[str] = []
    for pid in get_pending_ids():
        result = execute_pending(pid)
        results.append(result)
    return "\n".join(results)


async def _trigger_skill_evolution(task: str, collector: TraceCollector) -> None:
    """后台任务：检测失败 trace 并触发 Skill 进化。"""
    try:
        import json as _json
        from backend.skills.evolver import evolve_if_needed

        trace = _json.dumps(
            _json.loads(
                collector._trace.model_dump_json()
            ),
            ensure_ascii=False,
        )
        await evolve_if_needed(task, trace)
    except Exception as exc:
        _logger.warning("Skill evolution trigger failed: %s", exc)


def get_chat_service() -> ChatService:
    global _service
    if _service is None:
        _service = ChatService()
    return _service
