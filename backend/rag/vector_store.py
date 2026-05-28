"""
向量存储服务：基于 Chroma 的本地持久化与检索封装。

职责：
- `create_or_load`：在磁盘目录上打开或创建集合；
- `add_documents`：写入（嵌入由 Chroma + LangChain Embeddings 自动完成）；
- `reset`：删除当前业务集合并重建空集合（慎用：不可逆）；
- `as_retriever`：暴露 LangChain `BaseRetriever`，供 LCEL 链接入。

可替换性：
- 若需切换 FAISS / PGVector，可实现与 `VectorStoreService` 同构的新类，
  并在 `RAGPipeline` 中注入；本文件仅耦合 `langchain_chroma.Chroma`。
"""

from __future__ import annotations

import logging
from typing import Any

import chromadb
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_core.embeddings import Embeddings
from langchain_core.retrievers import BaseRetriever

from backend.rag.config import RAGConfig
from backend.rag.exceptions import VectorStoreError

_logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# 全局单例 Chroma 客户端（进程生命周期内唯一实例）
# ---------------------------------------------------------------------------
_chroma_client: chromadb.PersistentClient | None = None


def get_chroma_client(persist_dir: str | None = None) -> chromadb.PersistentClient:
    """返回全局唯一的 Chroma PersistentClient。"""
    global _chroma_client
    if _chroma_client is not None:
        return _chroma_client
    from backend.rag.config import RAGConfig

    path = persist_dir or str(RAGConfig().chroma_persist_path())
    _chroma_client = chromadb.PersistentClient(path=path)
    return _chroma_client


class VectorStoreService:
    """
    Chroma 向量库服务（单集合 + 单持久化目录）。

    线程安全说明：
    - Chroma 客户端在多线程下并非始终安全；`RAGPipeline` 外层使用锁串行化写入与查询，
      本类不额外加锁，避免双重锁导致死锁。
    """

    def __init__(self, config: RAGConfig, embeddings: Embeddings) -> None:
        self._config = config
        self._embeddings = embeddings
        self._store: Chroma | None = None

    @property
    def raw(self) -> Chroma:
        """
        返回底层 `Chroma` 实例；调用前须已 `create_or_load()`。

        说明：供 `RetrieverService` 或高级调试使用；常规业务请优先使用本类封装方法。
        """
        if self._store is None:
            raise VectorStoreError("向量库尚未初始化，请先调用 create_or_load()。")
        return self._store

    def create_or_load(self) -> Chroma:
        """
        在配置的持久化目录上创建或加载 Chroma 集合。

        返回
        ----
        Chroma
            LangChain 向量存储实例；多次调用在同进程内返回同一已加载实例（幂等）。
        """
        if self._store is not None:
            return self._store
        persist = str(self._config.chroma_persist_path())
        persist_path = self._config.chroma_persist_path()
        persist_path.mkdir(parents=True, exist_ok=True)
        try:
            client = get_chroma_client(persist)
            self._store = Chroma(
                client=client,
                collection_name=self._config.CHROMA_COLLECTION_NAME,
                embedding_function=self._embeddings,
            )
            _logger.info(
                "Chroma 已就绪: persist=%s collection=%s",
                persist,
                self._config.CHROMA_COLLECTION_NAME,
            )
            return self._store
        except Exception as exc:
            self._store = None
            raise VectorStoreError(f"初始化 Chroma 失败: {exc}") from exc

    def add_documents(self, documents: list[Document], **kwargs: Any) -> list[str]:
        """
        将文档写入向量库并返回内部 id 列表。

        参数
        ----
        documents:
            通常为分块后的 `Document`；metadata 建议包含 `source`。
        kwargs:
            透传给 `Chroma.add_documents`（如自定义 ids）。
        """
        store = self.create_or_load()
        try:
            return store.add_documents(documents, **kwargs)
        except Exception as exc:
            raise VectorStoreError(f"写入向量库失败: {exc}") from exc

    def reset(self) -> None:
        """
        删除配置名对应的 Chroma collection，并清空内存句柄。

        说明：
        - 使用底层 `chromadb.PersistentClient` 删除集合，避免 LangChain 包装层
          在「已删除集合」与「缓存客户端」之间出现不一致；
        - 删除后下次 `create_or_load` 会创建空集合。
        """
        name = self._config.CHROMA_COLLECTION_NAME
        try:
            client = get_chroma_client()
            try:
                client.delete_collection(name)
            except Exception:
                # 集合不存在时视为幂等成功
                _logger.info("reset: 删除集合时忽略异常（可能不存在）: %s", name)
        except Exception as exc:
            raise VectorStoreError(f"reset 向量库失败: {exc}") from exc
        finally:
            self._store = None

    def as_retriever(self, *, search_kwargs: dict[str, Any] | None = None) -> BaseRetriever:
        """
        构造 LangChain Retriever，用于 LCEL `|` 组合。

        参数
        ----
        search_kwargs:
            例如 `{"k": 4}`；为 None 时使用 `RETRIEVER_TOP_K`。
        """
        store = self.create_or_load()
        sk = search_kwargs or {"k": self._config.RETRIEVER_TOP_K}
        try:
            return store.as_retriever(search_kwargs=sk)
        except Exception as exc:
            raise VectorStoreError(f"创建 Retriever 失败: {exc}") from exc

    def similarity_search(self, query: str, k: int | None = None) -> list[Document]:
        """
        直接相似度检索（不经过 LCEL）；供 `RetrieverService` 或管理接口复用。
        """
        store = self.create_or_load()
        kk = k if k is not None else self._config.RETRIEVER_TOP_K
        try:
            return store.similarity_search(query, k=kk)
        except Exception as exc:
            raise VectorStoreError(f"相似度检索失败: {exc}") from exc

    def similarity_search_with_relevance_scores(
        self, query: str, k: int | None = None
    ) -> list[tuple[Document, float]]:
        """
        相似度检索并返回归一化相关度（越高越相关，范围约 0~1）。

        说明：Chroma 底层常为距离分数；此处统一转换为 ``1 / (1 + distance)``。
        """
        store = self.create_or_load()
        kk = k if k is not None else self._config.RETRIEVER_TOP_K
        try:
            raw = store.similarity_search_with_score(query, k=kk)
            return [(doc, _distance_to_relevance(score)) for doc, score in raw]
        except Exception as exc:
            raise VectorStoreError(f"带分数的相似度检索失败: {exc}") from exc


def _distance_to_relevance(distance: float) -> float:
    """将向量距离映射为 0~1 相关度（越大越相关）。"""
    d = max(0.0, float(distance))
    return 1.0 / (1.0 + d)
