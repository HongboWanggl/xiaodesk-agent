"""
RAG / 对话网关：按路由执行，注入自我认知与双层记忆。
"""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from langchain_core.output_parsers import StrOutputParser

from backend.chat.agent_runner import run_agent
from backend.chat.mcp_tool_runner import run_mcp_tool
from backend.chat.conversation_invoke import invoke_with_memory
from backend.chat.memory_context import MemoryContext, format_warm_memory_block
from backend.constants import RAG_QUERY_FALLBACK_MESSAGE
from backend.chat.query_router import QueryRoute
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory
from backend.rag.pipeline import get_rag_pipeline
from backend.rag.prompt import build_direct_prompt

_logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class GatewayResult:
    """单次问答网关结果。"""

    answer: str
    mode: str
    latency_ms: float
    retrieved_chunks: list[str]
    route: str
    rag_hit: bool | None = None


def execute(
    query: str,
    route: QueryRoute,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
) -> GatewayResult:
    """按初始路由执行并计时。"""
    q = (query or "").strip()
    mem = memory or MemoryContext()
    warm_block = format_warm_memory_block(mem.warm_facts)

    if not q:
        return GatewayResult(
            answer=RAG_QUERY_FALLBACK_MESSAGE,
            mode="direct",
            latency_ms=0.0,
            retrieved_chunks=[],
            route=route.value,
            rag_hit=None,
        )

    t0 = time.perf_counter()
    try:
        if route is QueryRoute.AGENT:
            result = _run_agent(q, self_awareness=self_awareness, memory=mem)
        elif route is QueryRoute.MCP_TOOL:
            result = _run_mcp_tool(q, self_awareness=self_awareness, memory=mem)
        elif route is QueryRoute.DIRECT:
            result = _run_direct(q, self_awareness=self_awareness, warm_block=warm_block, memory=mem)
        elif route is QueryRoute.RAG:
            result = _run_rag(q, self_awareness=self_awareness, warm_block=warm_block, memory=mem)
        else:
            result = _run_selective_hybrid(
                q, self_awareness=self_awareness, warm_block=warm_block, memory=mem
            )
    except RAGInitializationError as exc:
        _logger.warning("网关 RAG/LLM 未就绪: %s", exc)
        return GatewayResult(
            answer=RAG_QUERY_FALLBACK_MESSAGE,
            mode="direct",
            latency_ms=(time.perf_counter() - t0) * 1000,
            retrieved_chunks=[],
            route=route.value,
            rag_hit=False,
        )
    except Exception as exc:
        _logger.warning("execute failed route=%s: %s", route.value, exc)
        return GatewayResult(
            answer=RAG_QUERY_FALLBACK_MESSAGE,
            mode="direct",
            latency_ms=(time.perf_counter() - t0) * 1000,
            retrieved_chunks=[],
            route=route.value,
            rag_hit=False,
        )

    return GatewayResult(
        answer=result.answer,
        mode=result.mode,
        latency_ms=(time.perf_counter() - t0) * 1000,
        retrieved_chunks=result.retrieved_chunks,
        route=route.value,
        rag_hit=result.rag_hit,
    )


def _run_mcp_tool(
    q: str,
    *,
    self_awareness: str,
    memory: MemoryContext,
) -> GatewayResult:
    answer = run_mcp_tool(q, self_awareness=self_awareness, memory=memory)
    if answer is None:
        _logger.info("[MCP] fallback triggered route=mcp_tool → direct")
        direct = _run_direct(q, self_awareness=self_awareness, warm_block=format_warm_memory_block(memory.warm_facts), memory=memory)
        return GatewayResult(
            answer=direct.answer + "\n\n（提示：MCP 工具服务未就绪，已改为普通对话回答。）",
            mode="direct",
            latency_ms=0.0,
            retrieved_chunks=[],
            route=QueryRoute.MCP_TOOL.value,
            rag_hit=None,
        )
    return GatewayResult(
        answer=answer,
        mode="mcp_tool",
        latency_ms=0.0,
        retrieved_chunks=[],
        route=QueryRoute.MCP_TOOL.value,
        rag_hit=None,
    )


def _run_agent(
    q: str,
    *,
    self_awareness: str,
    memory: MemoryContext,
) -> GatewayResult:
    answer = run_agent(q, self_awareness=self_awareness, memory=memory)
    return GatewayResult(
        answer=answer,
        mode="agent",
        latency_ms=0.0,
        retrieved_chunks=[],
        route=QueryRoute.AGENT.value,
        rag_hit=None,
    )


def _run_direct(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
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

    return GatewayResult(
        answer=answer,
        mode="direct",
        latency_ms=0.0,
        retrieved_chunks=[],
        route=QueryRoute.DIRECT.value,
        rag_hit=None,
    )


def _run_rag(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
) -> GatewayResult:
    pipeline = get_rag_pipeline()
    answer, chunks = pipeline.query_with_chunks(
        q,
        self_awareness=self_awareness,
        warm_memory_block=warm_block,
        hot_history=memory.hot_history if memory.has_hot else None,
    )
    return GatewayResult(
        answer=answer,
        mode="rag",
        latency_ms=0.0,
        retrieved_chunks=chunks,
        route=QueryRoute.RAG.value,
        rag_hit=True,
    )


def _run_selective_hybrid(
    q: str,
    *,
    self_awareness: str,
    warm_block: str,
    memory: MemoryContext,
) -> GatewayResult:
    pipeline = get_rag_pipeline()
    selective = pipeline.query_selective_hybrid(
        q,
        self_awareness=self_awareness,
        warm_memory_block=warm_block,
        hot_history=memory.hot_history if memory.has_hot else None,
    )
    return GatewayResult(
        answer=selective.answer,
        mode=selective.effective_mode,
        latency_ms=0.0,
        retrieved_chunks=selective.retrieved_chunks,
        route=QueryRoute.HYBRID.value,
        rag_hit=selective.rag_hit,
    )


def query_direct(query: str) -> str:
    return execute(query, QueryRoute.DIRECT).answer


def query_knowledge_base(query: str) -> str:
    return execute(query, QueryRoute.RAG).answer


def query_hybrid(query: str) -> str:
    return execute(query, QueryRoute.HYBRID).answer
