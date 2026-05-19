"""
RAG 主管线（选择性检索增强）：ingest / query / selective hybrid。

- **ingest**：load → split → embed+store；
- **query**：标准 RAG 链；
- **query_selective_hybrid**：先检索，top1 相关度不足则降级 direct，否则 RAG。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from operator import itemgetter
from pathlib import Path
from typing import Any

from langchain_core.documents import Document
from langchain_core.output_parsers import StrOutputParser
from langchain_core.runnables import Runnable, RunnableLambda, RunnablePassthrough
from pydantic import ValidationError

from backend.constants import RAG_QUERY_FALLBACK_MESSAGE
from backend.rag.config import RAGConfig
from backend.rag.document_loader import DocumentLoaderService
from backend.rag.embeddings_setup import EmbeddingFactory
from backend.rag.exceptions import DocumentLoadError, RAGInitializationError, VectorStoreError
from backend.rag.llm_setup import LLMFactory
from backend.chat.conversation_invoke import history_to_messages, invoke_with_memory
from backend.rag.prompt import build_direct_system_text, build_rag_prompt
from backend.rag.retriever import RetrieverService
from backend.rag.text_splitter import TextSplitterService
from backend.rag.vector_store import VectorStoreService

_logger = logging.getLogger(__name__)

_pipeline_singleton: RAGPipeline | None = None
_singleton_lock = threading.Lock()


@dataclass(frozen=True)
class SelectiveHybridResult:
    """选择性 HYBRID 执行结果。"""

    answer: str
    effective_mode: str  # "direct" | "rag"
    retrieved_chunks: list[str]
    top_relevance_score: float | None
    rag_hit: bool


def get_rag_pipeline() -> RAGPipeline:
    """获取（或创建）全局 `RAGPipeline` 单例。"""
    global _pipeline_singleton
    with _singleton_lock:
        if _pipeline_singleton is None:
            try:
                _pipeline_singleton = RAGPipeline()
            except ValidationError as exc:
                raise RAGInitializationError(f"RAG 配置校验失败: {exc}") from exc
        return _pipeline_singleton


def reset_rag_pipeline_singleton() -> None:
    """测试或重建配置时清空单例。"""
    global _pipeline_singleton
    with _singleton_lock:
        _pipeline_singleton = None


class RAGPipeline:
    """标准 RAG 管线：ingest、query、选择性 hybrid。"""

    def __init__(self, config: RAGConfig | None = None) -> None:
        self._config = config or RAGConfig()
        self._embedding_factory = EmbeddingFactory()
        self._llm_factory = LLMFactory()
        self._loader = DocumentLoaderService()
        self._splitter = TextSplitterService(self._config)
        self._vector: VectorStoreService | None = None
        self._lock = threading.RLock()
        self._query_chain: Runnable[..., Any] | None = None
        self._query_chain_key: tuple[Any, ...] | None = None

    @property
    def config(self) -> RAGConfig:
        return self._config

    def _ensure_vector(self) -> VectorStoreService:
        if self._vector is not None:
            return self._vector
        embeddings = self._embedding_factory.create(self._config)
        self._vector = VectorStoreService(self._config, embeddings)
        self._vector.create_or_load()
        return self._vector

    def _invalidate_query_chain(self) -> None:
        self._query_chain = None
        self._query_chain_key = None

    def reset_store(self) -> None:
        with self._lock:
            vec = self._ensure_vector()
            vec.reset()
            self._invalidate_query_chain()

    def ingest(self, path: str) -> dict[str, int]:
        with self._lock:
            vec = self._ensure_vector()
            p = Path(path)
            if p.is_file():
                docs = self._loader.load_file(str(p.resolve()))
            elif p.is_dir():
                docs = self._loader.load_directory(str(p.resolve()))
            else:
                raise DocumentLoadError(f"路径既不是文件也不是目录: {path}")

            splits = self._splitter.split_documents(docs)
            if not splits:
                _logger.warning("ingest: 无分块产出，跳过写入: %s", path)
                return {"document_count": len(docs), "chunk_count": 0, "ids_count": 0}

            try:
                ids = vec.add_documents(splits)
            except VectorStoreError:
                raise
            except Exception as exc:
                raise VectorStoreError(f"ingest 写入失败: {exc}") from exc

            self._invalidate_query_chain()
            return {
                "document_count": len(docs),
                "chunk_count": len(splits),
                "ids_count": len(ids),
            }

    def search_with_relevance(
        self, question: str, *, top_k: int | None = None
    ) -> list[tuple[Document, float]]:
        """带分数的相似度检索。"""
        q = (question or "").strip()
        if not q:
            return []
        with self._lock:
            vec = self._ensure_vector()
            retriever_svc = RetrieverService(vec, self._config, top_k=top_k)
            return retriever_svc.similarity_search_with_relevance_scores(q, k=top_k)

    def query_selective_hybrid(
        self,
        question: str,
        *,
        temperature: float | None = None,
        streaming: bool = False,
        top_k: int | None = None,
        threshold: float | None = None,
        self_awareness: str = "",
        warm_memory_block: str = "",
        hot_history: list[dict] | None = None,
    ) -> SelectiveHybridResult:
        """
        选择性 HYBRID：先检索；top1 相关度 < 阈值 → direct，否则 RAG。
        """
        q = (question or "").strip()
        if not q:
            return SelectiveHybridResult(
                answer=RAG_QUERY_FALLBACK_MESSAGE,
                effective_mode="direct",
                retrieved_chunks=[],
                top_relevance_score=None,
                rag_hit=False,
            )

        thresh = (
            threshold
            if threshold is not None
            else self._config.HYBRID_RELEVANCE_THRESHOLD
        )

        with self._lock:
            vec = self._ensure_vector()
            retriever_svc = RetrieverService(vec, self._config, top_k=top_k)
            scored = retriever_svc.similarity_search_with_relevance_scores(q, k=top_k)
            chunks = _chunks_from_scored(scored)
            top_score = scored[0][1] if scored else None

            if top_score is None or top_score < thresh:
                answer = self._query_direct_locked(
                    q,
                    temperature=temperature,
                    streaming=streaming,
                    self_awareness=self_awareness,
                    warm_memory_block=warm_memory_block,
                    hot_history=hot_history,
                )
                return SelectiveHybridResult(
                    answer=answer,
                    effective_mode="direct",
                    retrieved_chunks=chunks,
                    top_relevance_score=top_score,
                    rag_hit=False,
                )

            answer = self._invoke_rag_locked(
                q,
                temperature=temperature,
                streaming=streaming,
                top_k=top_k,
                self_awareness=self_awareness,
                warm_memory_block=warm_memory_block,
                hot_history=hot_history,
            )
            return SelectiveHybridResult(
                answer=answer,
                effective_mode="rag",
                retrieved_chunks=chunks,
                top_relevance_score=top_score,
                rag_hit=True,
            )

    def _query_direct_locked(
        self,
        question: str,
        *,
        temperature: float | None,
        streaming: bool,
        self_awareness: str = "",
        warm_memory_block: str = "",
        hot_history: list[dict] | None = None,
    ) -> str:
        llm = self._llm_factory.create(
            self._config, temperature=temperature, streaming=streaming
        )
        history = hot_history or []
        if history:
            system = build_direct_system_text(self_awareness, warm_memory_block)
            return invoke_with_memory(
                llm,
                system=system,
                history=history,
                question=question,
            )
        from backend.rag.prompt import build_direct_prompt

        prompt = build_direct_prompt(self_awareness, warm_memory_block)
        chain = prompt | llm | StrOutputParser()
        return str(chain.invoke({"question": question}))

    def _invoke_rag_locked(
        self,
        question: str,
        *,
        temperature: float | None,
        streaming: bool,
        top_k: int | None,
        self_awareness: str,
        warm_memory_block: str,
        hot_history: list[dict] | None,
    ) -> str:
        history = hot_history or []
        if history:
            chain = self._build_query_chain(
                temperature=temperature,
                streaming=streaming,
                top_k=top_k,
                self_awareness=self_awareness,
                warm_memory_block=warm_memory_block,
                with_chat_history=True,
            )
            return str(
                chain.invoke(
                    {
                        "question": question,
                        "chat_history": history_to_messages(history),
                    }
                )
            )
        chain = self._get_cached_query_chain(
            temperature=temperature,
            streaming=streaming,
            top_k=top_k,
            self_awareness=self_awareness,
            warm_memory_block=warm_memory_block,
        )
        return str(chain.invoke({"question": question}))

    def _build_query_chain(
        self,
        *,
        temperature: float | None,
        streaming: bool,
        top_k: int | None,
        self_awareness: str = "",
        warm_memory_block: str = "",
        with_chat_history: bool = False,
    ) -> Runnable[..., Any]:
        vec = self._ensure_vector()
        retriever_svc = RetrieverService(vec, self._config, top_k=top_k)
        retriever = retriever_svc.as_langchain_retriever()
        llm = self._llm_factory.create(
            self._config, temperature=temperature, streaming=streaming
        )
        prompt = build_rag_prompt(
            self_awareness,
            warm_memory_block,
            with_chat_history=with_chat_history,
        )

        def format_docs(docs: list[Document]) -> str:
            return _format_docs_for_context(docs)

        chain: Runnable[Any, Any] = (
            RunnablePassthrough.assign(
                context=itemgetter("question") | retriever | RunnableLambda(format_docs)
            )
            | prompt
            | llm
            | StrOutputParser()
        )
        return chain

    def _get_cached_query_chain(
        self,
        *,
        temperature: float | None,
        streaming: bool,
        top_k: int | None,
        self_awareness: str = "",
        warm_memory_block: str = "",
    ) -> Runnable[..., Any]:
        awareness_key = hash((self_awareness or "")[:512])
        warm_key = hash((warm_memory_block or "")[:512])
        key = (
            temperature if temperature is not None else self._config.LLM_TEMPERATURE,
            streaming,
            top_k if top_k is not None else self._config.RETRIEVER_TOP_K,
            awareness_key,
            warm_key,
        )
        if self._query_chain is None or self._query_chain_key != key:
            self._query_chain = self._build_query_chain(
                temperature=temperature,
                streaming=streaming,
                top_k=top_k,
                self_awareness=self_awareness,
                warm_memory_block=warm_memory_block,
                with_chat_history=False,
            )
            self._query_chain_key = key
        return self._query_chain

    def query(
        self,
        question: str,
        *,
        temperature: float | None = None,
        streaming: bool = False,
        top_k: int | None = None,
        self_awareness: str = "",
        warm_memory_block: str = "",
        hot_history: list[dict] | None = None,
    ) -> str:
        q = (question or "").strip()
        if not q:
            return RAG_QUERY_FALLBACK_MESSAGE

        with self._lock:
            return self._invoke_rag_locked(
                q,
                temperature=temperature,
                streaming=streaming,
                top_k=top_k,
                self_awareness=self_awareness,
                warm_memory_block=warm_memory_block,
                hot_history=hot_history,
            )

    def query_with_chunks(
        self,
        question: str,
        *,
        top_k: int | None = None,
        temperature: float | None = None,
        streaming: bool = False,
        self_awareness: str = "",
        warm_memory_block: str = "",
        hot_history: list[dict] | None = None,
    ) -> tuple[str, list[str]]:
        """RAG 问答并返回检索到的分块预览列表。"""
        q = (question or "").strip()
        if not q:
            return RAG_QUERY_FALLBACK_MESSAGE, []

        with self._lock:
            vec = self._ensure_vector()
            retriever_svc = RetrieverService(vec, self._config, top_k=top_k)
            scored = retriever_svc.similarity_search_with_relevance_scores(q, k=top_k)
            chunks = _chunks_from_scored(scored)
            answer = self._invoke_rag_locked(
                q,
                temperature=temperature,
                streaming=streaming,
                top_k=top_k,
                self_awareness=self_awareness,
                warm_memory_block=warm_memory_block,
                hot_history=hot_history,
            )
            return answer, chunks


def _format_docs_for_context(docs: list[Document]) -> str:
    if not docs:
        return "（无检索结果）"
    return "\n\n".join(d.page_content for d in docs)


def _chunks_from_scored(scored: list[tuple[Document, float]], max_len: int = 240) -> list[str]:
    out: list[str] = []
    for doc, score in scored:
        text = (doc.page_content or "").strip().replace("\n", " ")
        if len(text) > max_len:
            text = text[: max_len - 3] + "..."
        out.append(f"[{score:.3f}] {text}")
    return out
