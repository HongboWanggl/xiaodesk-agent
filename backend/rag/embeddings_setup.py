"""
嵌入模型工厂：本地 HuggingFace 嵌入（无 OpenAI API 依赖）。

可替换性：
- 将具体实现收敛在 `EmbeddingFactory.create`；
- 更换模型时修改 `EMBEDDING_MODEL`（须与 Chroma 既有向量维度一致，否则需换集合或 reset）。

说明：
- 使用 `langchain_huggingface.HuggingFaceEmbeddings`，默认 `sentence-transformers/all-MiniLM-L6-v2`；
- 首次运行会从 HuggingFace Hub 下载权重（需网络，或提前配置本地缓存）。
"""

from __future__ import annotations

from langchain_core.embeddings import Embeddings
from langchain_huggingface import HuggingFaceEmbeddings

from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError


class EmbeddingFactory:
    """本地嵌入模型工厂（HuggingFace / sentence-transformers）。"""

    def create(self, config: RAGConfig) -> Embeddings:
        """
        根据 `RAGConfig` 构造本地 `Embeddings` 实例。

        参数:
            config: 提供 `EMBEDDING_MODEL`、`EMBEDDING_DEVICE` 等。

        返回:
            可直接交给 Chroma 的 LangChain Embeddings 实现。
        """
        model_name = (config.EMBEDDING_MODEL or "").strip()
        if not model_name:
            raise RAGInitializationError("EMBEDDING_MODEL 为空，无法创建本地嵌入模型。")
        try:
            return HuggingFaceEmbeddings(
                model_name=model_name,
                model_kwargs={"device": config.EMBEDDING_DEVICE},
                encode_kwargs={"normalize_embeddings": True},
            )
        except Exception as exc:
            raise RAGInitializationError(f"创建 HuggingFaceEmbeddings 失败: {exc}") from exc
