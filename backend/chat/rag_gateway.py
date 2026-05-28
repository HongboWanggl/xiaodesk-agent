"""
RAG / 对话网关：按路由执行，注入自我认知与双层记忆，输出 AgentResponse v1。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from langchain_core.output_parsers import StrOutputParser

from backend.chat.agent_runner import run_agent
from backend.chat.conversation_invoke import invoke_with_memory
from backend.chat.memory_context import MemoryContext, format_warm_memory_block
from backend.chat.query_router import QueryRoute
from backend.chat.response_contract import (
    AgentResponse,
    build_direct_response,
    build_fallback_response,
    build_rag_response,
    build_tool_response,
)
from backend.constants import RAG_QUERY_FALLBACK_MESSAGE
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory
from backend.rag.pipeline import get_rag_pipeline
from backend.rag.prompt import build_direct_prompt
from backend.trace.collector import TraceCollector
_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GatewayResult:
    """单次问答网关结果（统一协议）。"""

    response: AgentResponse
    rag_hit: bool | None = None
    run_failed: bool = False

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


def execute(
    query: str,
    route: QueryRoute,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
    collector: TraceCollector | None = None,
) -> GatewayResult:
    """按初始路由执行并计时。"""
    q = (query or "").strip()
    mem = memory or MemoryContext()
    warm_block = format_warm_memory_block(
        mem.warm_facts,
        memories=mem.retrieved_memories,
    )

    if not q:
        resp = build_fallback_response(
            RAG_QUERY_FALLBACK_MESSAGE,
            route=route.value,
            mode="direct",
        )
        return GatewayResult(response=resp, rag_hit=None)

    t0 = time.perf_counter()

    def _elapsed() -> float:
        return (time.perf_counter() - t0) * 1000

    try:
        if route is QueryRoute.AGENT or route is QueryRoute.MCP_TOOL:
            result = _run_agent(q, self_awareness=self_awareness, memory=mem, latency_ms=_elapsed(), collector=collector)
        elif route is QueryRoute.DIRECT:
            result = _run_direct(
                q,
                self_awareness=self_awareness,
                warm_block=warm_block,
                memory=mem,
                latency_ms=_elapsed(),
            )
        elif route is QueryRoute.RAG:
            result = _run_rag(
                q,
                self_awareness=self_awareness,
                warm_block=warm_block,
                memory=mem,
                latency_ms=_elapsed(),
            )
        else:
            result = _run_selective_hybrid(
                q,
                self_awareness=self_awareness,
                warm_block=warm_block,
                memory=mem,
                latency_ms=_elapsed(),
            )
    except RAGInitializationError as exc:
        _logger.warning("网关 RAG/LLM 未就绪: %s", exc)
        resp = build_fallback_response(
            RAG_QUERY_FALLBACK_MESSAGE,
            route=route.value,
            latency_ms=_elapsed(),
        )
        return GatewayResult(response=resp, rag_hit=False)
    except Exception as exc:
        _logger.warning("execute failed route=%s: %s", route.value, exc)
        resp = build_fallback_response(
            RAG_QUERY_FALLBACK_MESSAGE,
            route=route.value,
            latency_ms=_elapsed(),
        )
        return GatewayResult(response=resp, rag_hit=False)

    if result.response.metadata:
        result.response.metadata.latency_ms = _elapsed()
    return result


def _run_agent(
    q: str,
    *,
    self_awareness: str,
    memory: MemoryContext,
    latency_ms: float,
    collector: TraceCollector | None = None,
) -> GatewayResult:
    run = run_agent(q, self_awareness=self_awareness, memory=memory, collector=collector)
    resp = build_tool_response(
        run.answer,
        mode="agent",
        route=QueryRoute.AGENT.value,
        tool_calls=run.tool_calls,
        latency_ms=latency_ms,
    )
    return GatewayResult(response=resp, rag_hit=None, run_failed=run.failed)


def _run_direct(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
    latency_ms: float,
) -> GatewayResult:
    config = RAGConfig()
    llm = LLMFactory().create(config)

    if memory.has_hot:
        from backend.rag.prompt import build_direct_system_text

        system = build_direct_system_text(self_awareness, warm_block)
        answer = invoke_with_memory(
            llm,
            system=system,
            history=memory.hot_history,
            question=q,
        )
    else:
        prompt = build_direct_prompt(self_awareness, warm_block)
        chain = prompt | llm | StrOutputParser()
        answer = str(chain.invoke({"question": q}))

    resp = build_direct_response(
        answer,
        route=QueryRoute.DIRECT.value,
        latency_ms=latency_ms,
    )
    return GatewayResult(response=resp, rag_hit=None)


def _run_rag(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
    latency_ms: float,
) -> GatewayResult:
    pipeline = get_rag_pipeline()
    answer, chunks = pipeline.query_with_chunks(
        q,
        self_awareness=self_awareness,
        warm_memory_block=warm_block,
        hot_history=memory.hot_history if memory.has_hot else None,
    )
    resp = build_rag_response(
        answer,
        route=QueryRoute.RAG.value,
        mode="rag",
        retrieved_chunks=chunks,
        latency_ms=latency_ms,
        rag_hit=True,
    )
    return GatewayResult(response=resp, rag_hit=True)


def _run_selective_hybrid(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
    latency_ms: float,
) -> GatewayResult:
    pipeline = get_rag_pipeline()
    selective = pipeline.query_selective_hybrid(
        q,
        self_awareness=self_awareness,
        warm_memory_block=warm_block,
        hot_history=memory.hot_history if memory.has_hot else None,
    )
    if selective.rag_hit and selective.retrieved_chunks:
        resp = build_rag_response(
            selective.answer,
            route=QueryRoute.HYBRID.value,
            mode="hybrid",
            retrieved_chunks=selective.retrieved_chunks,
            latency_ms=latency_ms,
            rag_hit=selective.rag_hit,
        )
    else:
        resp = build_direct_response(
            selective.answer,
            route=QueryRoute.HYBRID.value,
            mode="hybrid",
            latency_ms=latency_ms,
            rag_hit=selective.rag_hit,
        )
    return GatewayResult(response=resp, rag_hit=selective.rag_hit)


async def execute_async(
    query: str,
    route: QueryRoute,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
    collector: TraceCollector | None = None,
) -> GatewayResult:
    """异步版 execute：agent/mcp 路径走原生 async，其他路径用 asyncio.to_thread。"""
    import asyncio as _asyncio
    from backend.chat.agent_runner import run_agent_async

    q = (query or "").strip()
    mem = memory or MemoryContext()
    warm_block = format_warm_memory_block(mem.warm_facts, memories=mem.retrieved_memories)

    if not q:
        resp = build_fallback_response(RAG_QUERY_FALLBACK_MESSAGE, route=route.value, mode="direct")
        return GatewayResult(response=resp, rag_hit=None)

    t0 = time.perf_counter()

    def _elapsed() -> float:
        return (time.perf_counter() - t0) * 1000

    try:
        if route is QueryRoute.AGENT or route is QueryRoute.MCP_TOOL:
            run = await run_agent_async(q, self_awareness=self_awareness, memory=mem, collector=collector)
            resp = build_tool_response(run.answer, mode="agent", route=route.value,
                                       tool_calls=run.tool_calls, latency_ms=_elapsed())
            return GatewayResult(response=resp, rag_hit=None, run_failed=run.failed)
        else:
            # DIRECT / RAG / HYBRID — 同步路径，用 to_thread
            result = await _asyncio.to_thread(
                execute, q, route,
                self_awareness=self_awareness,
                memory=mem,
                collector=collector,
            )
            return result
    except RAGInitializationError as exc:
        _logger.warning("网关 RAG/LLM 未就绪: %s", exc)
        resp = build_fallback_response(RAG_QUERY_FALLBACK_MESSAGE, route=route.value, latency_ms=_elapsed())
        return GatewayResult(response=resp, rag_hit=False)
    except Exception as exc:
        _logger.warning("execute_async failed route=%s: %s", route.value, exc)
        resp = build_fallback_response(RAG_QUERY_FALLBACK_MESSAGE, route=route.value, latency_ms=_elapsed())
        return GatewayResult(response=resp, rag_hit=False)

    if resp.metadata:
        resp.metadata.latency_ms = _elapsed()
    return GatewayResult(response=resp, rag_hit=None)


def query_direct(query: str) -> str:
    return execute(query, QueryRoute.DIRECT).answer


def query_knowledge_base(query: str) -> str:
    return execute(query, QueryRoute.RAG).answer


def query_hybrid(query: str) -> str:
    return execute(query, QueryRoute.HYBRID).answer
