"""
向后兼容导出：实现已迁至 `backend.rag.pipeline`。
"""

from backend.rag.pipeline import (
    RAGPipeline,
    SelectiveHybridResult,
    get_rag_pipeline,
    reset_rag_pipeline_singleton,
)

__all__ = [
    "RAGPipeline",
    "SelectiveHybridResult",
    "get_rag_pipeline",
    "reset_rag_pipeline_singleton",
]
