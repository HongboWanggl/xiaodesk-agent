"""
XiaoDesk RAG 子系统公共导出。

说明：
- 对外稳定 API 为 `RAGPipeline` 与 `get_rag_pipeline`；
- 配置与异常类型供扩展模块或测试夹具使用。
"""

from backend.rag.config import RAGConfig
from backend.rag.exceptions import (
    DocumentLoadError,
    RAGInitializationError,
    VectorStoreError,
)
from backend.rag.pipeline import RAGPipeline, get_rag_pipeline, reset_rag_pipeline_singleton

__all__ = [
    "RAGConfig",
    "RAGPipeline",
    "DocumentLoadError",
    "RAGInitializationError",
    "VectorStoreError",
    "get_rag_pipeline",
    "reset_rag_pipeline_singleton",
]
