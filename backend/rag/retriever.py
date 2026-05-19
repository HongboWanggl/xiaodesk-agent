"""
检索服务：在向量库之上提供「显式相似度搜索」与 Retriever 句柄。

设计动机：
- `VectorStoreService` 已封装 Chroma 细节；本类再包一层，便于：
  - 统一 `top_k` 策略（配置默认值 vs 调用覆盖）；
  - 未来加入重排序（CrossEncoderReranker）、混合检索（BM25 + Vector）等横切逻辑，
    而不污染 `RAGPipeline` 主流程。

依赖方向：
- 仅依赖 `VectorStoreService` 与 LangChain `Document` 类型，不反向引用 `RAGPipeline`，
  避免循环依赖。
"""

from __future__ import annotations

from langchain_core.documents import Document
from langchain_core.retrievers import BaseRetriever

from backend.rag.config import RAGConfig
from backend.rag.vector_store import VectorStoreService


class RetrieverService:
    """
    检索服务：对 `VectorStoreService` 的薄封装。

    典型用法：
    - `similarity_search`：调试或后台任务直接拿文档列表；
    - `as_langchain_retriever`：交给 LCEL 链作为 Runnable。
    """

    def __init__(self, vector: VectorStoreService, config: RAGConfig, top_k: int | None = None) -> None:
        self._vector = vector
        self._config = config
        self._top_k = top_k

    def _effective_k(self, k: int | None) -> int:
        if k is not None:
            return k
        if self._top_k is not None:
            return self._top_k
        return self._config.RETRIEVER_TOP_K

    def similarity_search(self, query: str, k: int | None = None) -> list[Document]:
        """
        对自然语言查询执行相似度检索，返回 `Document` 列表（含 metadata）。
        """
        return self._vector.similarity_search(query, k=self._effective_k(k))

    def similarity_search_with_relevance_scores(
        self, query: str, k: int | None = None
    ) -> list[tuple[Document, float]]:
        """带相关度分数的检索（分数越高越相关）。"""
        return self._vector.similarity_search_with_relevance_scores(
            query, k=self._effective_k(k)
        )

    def as_langchain_retriever(self, k: int | None = None) -> BaseRetriever:
        """
        返回 LangChain Retriever，供 `RAGPipeline` 组装 LCEL。
        """
        return self._vector.as_retriever(search_kwargs={"k": self._effective_k(k)})
