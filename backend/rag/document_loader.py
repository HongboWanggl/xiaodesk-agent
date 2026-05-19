"""
文档加载服务：将磁盘上的原始文本转为 LangChain `Document` 列表。

职责边界：
- 只负责「读文件 / 扫描目录 → Document」；
- 不做分块、嵌入、入库（由 `text_splitter` 与 `vector_store` 负责）。

依赖：
- `langchain_community` 的 `TextLoader` / `DirectoryLoader` / `PyPDFLoader`；
- 失败时抛出 `DocumentLoadError`，由 `RAGPipeline.ingest` 或 API 层决定是否转换 HTTP 状态码。
"""

from __future__ import annotations

import logging
from pathlib import Path

from langchain_community.document_loaders import DirectoryLoader, PyPDFLoader, TextLoader
from langchain_core.documents import Document

from backend.rag.exceptions import DocumentLoadError

_logger = logging.getLogger(__name__)


class DocumentLoaderService:
    """
    面向生产的文档加载器封装。

    扩展点：
    - 新增格式时在本类增加 `load_*` 并在 `load_file` 中注册后缀分发；
    - 或在此注入自定义 `BaseLoader` 工厂，实现多格式统一入口。
    """

    def load_pdf(self, file_path: str) -> list[Document]:
        """
        加载单个 PDF 文件为 `Document` 列表（通常每页一条，取决于 Loader 实现）。

        依赖 `langchain_community.PyPDFLoader`（底层需 `pypdf`）。失败时抛出 `DocumentLoadError`。
        """
        p = Path(file_path)
        if not p.is_file():
            raise DocumentLoadError(f"不是有效文件路径: {file_path}")
        if p.suffix.lower() != ".pdf":
            _logger.warning("load_pdf: 扩展名非 .pdf，仍尝试按 PDF 解析: %s", file_path)
        try:
            loader = PyPDFLoader(str(p.resolve()))
            docs = loader.load()
            if not docs:
                _logger.warning("load_pdf: 未解析出任何页面内容: %s", file_path)
            return docs
        except Exception as exc:
            raise DocumentLoadError(f"读取 PDF 失败: {file_path}") from exc

    def load_file(self, file_path: str) -> list[Document]:
        """
        按后缀分发到 `load_txt` / `load_pdf`，供 `RAGPipeline.ingest` 对单文件入库统一调用。

        支持：``.txt``、``.pdf``；其余格式抛出 `DocumentLoadError`。
        """
        p = Path(file_path)
        suf = p.suffix.lower()
        if suf == ".txt":
            return self.load_txt(file_path)
        if suf == ".pdf":
            return self.load_pdf(file_path)
        raise DocumentLoadError(f"不支持的文件类型: {suf}（仅支持 .txt / .pdf）")

    def load_txt(self, file_path: str) -> list[Document]:
        p = Path(file_path)

        if not p.is_file():
            raise DocumentLoadError(f"不是有效文件路径: {file_path}")

        raw_bytes = p.read_bytes()
        if not raw_bytes:
            raise DocumentLoadError(f"空文件: {file_path}")

        encodings = ["utf-8", "utf-8-sig", "gbk", "gb18030"]
        last_err: Exception | None = None

        for encoding in encodings:
            try:
                text = raw_bytes.decode(encoding)
                _logger.info("文本加载成功: %s (encoding=%s)", file_path, encoding)
                return [Document(page_content=text, metadata={"source": str(p.resolve())})]
            except UnicodeDecodeError:
                continue
            except Exception as exc:
                last_err = exc
                continue

        try:
            import chardet
            detected = chardet.detect(raw_bytes)
            encoding = detected.get("encoding")
            if encoding:
                try:
                    text = raw_bytes.decode(encoding)
                    return [Document(page_content=text, metadata={"source": str(p.resolve())})]
                except Exception as exc:
                    last_err = exc
        except ImportError:
            pass

        raise DocumentLoadError(
            f"读取文本文件失败: {file_path}, last_error={repr(last_err)}"
        )

    def load_directory(self, directory: str) -> list[Document]:
        """
        递归扫描目录下所有 `.txt` 文件并合并为 `Document` 列表。

        参数
        ----
        directory:
            根目录路径；不存在或非目录时抛 `DocumentLoadError`。

        说明
        ----
        - `glob="**/*.txt"`：递归匹配；大小写依文件系统；
        - `loader_cls=TextLoader`：每个匹配文件用文本加载器打开；
        - `show_progress=False`：避免在服务端日志刷 tqdm 进度条。
        """
        root = Path(directory)
        if not root.is_dir():
            raise DocumentLoadError(f"不是有效目录路径: {directory}")
        try:
            loader = DirectoryLoader(
                str(root.resolve()),
                glob="**/*.txt",
                recursive=True,
                loader_cls=TextLoader,
                loader_kwargs={"autodetect_encoding": True},
                show_progress=False,
            )
            docs = loader.load()
            if not docs:
                _logger.info("load_directory: 未发现任何 .txt: %s", directory)
            return docs
        except DocumentLoadError:
            raise
        except Exception as exc:
            raise DocumentLoadError(f"目录扫描加载失败: {directory}") from exc
