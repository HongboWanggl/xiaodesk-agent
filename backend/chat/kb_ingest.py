"""
模块职责：
    知识库文件入库桥接，复用 `RAGPipeline` 与 `DocumentLoaderService`。

主要功能：
    - `ingest_txt_file`：单文件路径入库；可选 `reset_collection` 清空集合后写入。

上下游依赖：
    - 下游：`backend.rag.rag_chain.get_rag_pipeline`（与 `rag_gateway` 共享单例）。

说明：
    - 管线侧已支持 `.txt` / `.pdf` 单文件与目录 `.txt` 扫描；本函数名保留历史语义。
"""

from __future__ import annotations

from pathlib import Path

from backend.rag.rag_chain import get_rag_pipeline


def ingest_txt_file(path: str, *, reset_collection: bool = False) -> dict[str, int | str]:
    """
    将磁盘上的知识文件入库。

    参数:
        path: 文件或目录路径（目录行为见 `RAGPipeline.ingest`）。
        reset_collection: 为 True 时先 `reset_store` 再写入。

    返回:
        包含 `chunks`、`vector_ids`、`persist_dir` 的字典（字段名兼容历史 API）。
    """
    pl = get_rag_pipeline()
    if reset_collection:
        pl.reset_store()
    result = pl.ingest(path)
    return {
        "chunks": int(result.get("chunk_count", 0)),
        "vector_ids": int(result.get("ids_count", 0)),
        "persist_dir": str(Path(pl.config.chroma_persist_path())),
    }
