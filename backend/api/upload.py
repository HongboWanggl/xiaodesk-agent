"""
模块职责：
    接收 multipart 文件并触发 RAG 入库，不写重复 LangChain 逻辑。

主要功能：
    - `POST /upload`：支持 `.txt` / `.pdf`，调用 `get_rag_pipeline().ingest`。

上下游依赖：
    - 下游：`backend.rag.rag_chain.get_rag_pipeline`、`backend.constants`（后缀与临时前缀）。
"""

from __future__ import annotations

import logging
import os
import tempfile
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile

from backend.constants import UPLOAD_ALLOWED_SUFFIXES, UPLOAD_TEMP_PREFIX
from backend.rag.exceptions import DocumentLoadError, RAGInitializationError, VectorStoreError
from backend.rag.rag_chain import get_rag_pipeline

_logger = logging.getLogger(__name__)

router = APIRouter(tags=["upload"])


@router.post("/upload")
async def post_upload(file: UploadFile = File(...)) -> dict[str, str]:
    """
    接收 multipart 单文件，写入临时路径后执行 `ingest`。

    参数:
        file: 表单字段名必须为 `file`。

    返回:
        成功时固定为 ``{"status": "indexed"}``。
    """
    if not file.filename:
        raise HTTPException(status_code=400, detail="缺少文件名")
    suffix = Path(file.filename).suffix.lower()
    if suffix not in UPLOAD_ALLOWED_SUFFIXES:
        raise HTTPException(status_code=400, detail="仅支持上传 .txt 或 .pdf")

    raw = await file.read()
    if not raw:
        raise HTTPException(status_code=400, detail="空文件")

    tmp_path: str | None = None
    try:
        fd, tmp_path = tempfile.mkstemp(prefix=UPLOAD_TEMP_PREFIX, suffix=suffix)
        try:
            os.write(fd, raw)
        finally:
            os.close(fd)

        pipeline = get_rag_pipeline()
        pipeline.ingest(tmp_path)
    except RAGInitializationError as exc:
        _logger.warning("upload ingest: RAG 未初始化: %s", exc)
        raise HTTPException(
            status_code=503,
            detail="RAG 服务未就绪（检查 OPENAI_API_KEY 等配置）",
        ) from exc
    except DocumentLoadError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except VectorStoreError as exc:
        _logger.warning("upload ingest: 向量库错误: %s", exc)
        raise HTTPException(status_code=500, detail="向量库写入失败") from exc
    except HTTPException:
        raise
    except Exception as exc:
        _logger.exception("upload ingest 未预期错误: %s", exc)
        raise HTTPException(status_code=500, detail="入库失败") from exc
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except OSError as unlink_err:
                _logger.debug("临时文件删除失败（可忽略）: %s", unlink_err)

    return {"status": "indexed"}
