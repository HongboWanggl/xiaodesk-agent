"""
文本分块服务：将长文档切分为适合嵌入与检索的片段。

设计要点：
- 默认 `RecursiveCharacterTextSplitter` 作为全局 fallback；
- `RuleBasedChunkRouter` 按文档前段样本选择 hierarchical / semantic / recursive；
- 任一策略失败或依赖缺失时，单文档降级为 recursive，不中断 ingest。

上下游：
- 仅由 `RAGPipeline.ingest` 调用 `TextSplitterService.split_documents`，接口保持不变。
"""

from __future__ import annotations

import logging
import re
import uuid
from abc import ABC, abstractmethod
from typing import Literal

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

from backend.rag.config import RAGConfig

_logger = logging.getLogger(__name__)

# 路由样本窗口（规范：取文档前 N 字符判断结构；与 CHUNK_ROUTER_* 阈值配合）
_ROUTER_SAMPLE_CHARS = 1000

# 中文友好分隔符优先级：段落 → 行 → 句末 → 逗号 → 空格 → 字符级兜底。
_DEFAULT_SEPARATORS = ["\n\n", "\n", "。", "！", "？", "，", " ", ""]

ChunkStrategyName = Literal["recursive", "hierarchical", "semantic"]

# Markdown 标题、多级编号、中文章节
_RE_MD_HEADING = re.compile(r"^#{1,6}\s+\S", re.MULTILINE)
_RE_NUMBERED_HEADING = re.compile(
    r"^(?:\d+(?:\.\d+)*[.)、\s]|[一二三四五六七八九十百千]+[、.．]\s*)",
    re.MULTILINE,
)
_RE_CHAPTER = re.compile(r"^第[一二三四五六七八九十百千\d]+章", re.MULTILINE)


def _merge_metadata(base: dict, extra: dict) -> dict:
    """在保留 loader 原有 metadata（如 source）的前提下合并分块字段。"""
    merged = dict(base or {})
    merged.update(extra)
    return merged


def _non_empty_documents(documents: list[Document]) -> list[Document]:
    """过滤 page_content 为空的文档，避免下游 splitter 异常。"""
    out: list[Document] = []
    for doc in documents:
        if (doc.page_content or "").strip():
            out.append(doc)
        else:
            _logger.debug("跳过空 page_content 文档: metadata=%s", doc.metadata)
    return out


class BaseChunkStrategy(ABC):
    """分块策略抽象：输入/输出均为 LangChain Document 列表。"""

    @abstractmethod
    def split_documents(self, documents: list[Document]) -> list[Document]:
        """将文档列表切分为更小的块。"""


class RecursiveChunkStrategy(BaseChunkStrategy):
    """
    递归字符分块（默认 fallback）。

    与历史实现一致，保证行为可预期。
    """

    def __init__(self, config: RAGConfig) -> None:
        self._splitter = RecursiveCharacterTextSplitter(
            chunk_size=config.CHUNK_SIZE,
            chunk_overlap=config.CHUNK_OVERLAP,
            separators=_DEFAULT_SEPARATORS,
            length_function=len,
            is_separator_regex=False,
        )

    def split_documents(self, documents: list[Document]) -> list[Document]:
        if not documents:
            return []
        chunks = self._splitter.split_documents(documents)
        return [
            Document(
                page_content=c.page_content,
                metadata=_merge_metadata(c.metadata, {"chunk_strategy": "recursive"}),
            )
            for c in chunks
        ]


class HierarchicalChunkStrategy(BaseChunkStrategy):
    """
    层级分块：先父块（CHUNK_SIZE * multiplier），再子块（CHUNK_SIZE）。

    父块与子块均写入向量库，子块 metadata 带 parent_id 便于溯源。
    """

    def __init__(self, config: RAGConfig) -> None:
        self._config = config
        parent_size = config.CHUNK_SIZE * config.HIERARCHICAL_PARENT_MULTIPLIER
        self._parent_splitter = RecursiveCharacterTextSplitter(
            chunk_size=parent_size,
            chunk_overlap=config.CHUNK_OVERLAP,
            separators=_DEFAULT_SEPARATORS,
            length_function=len,
            is_separator_regex=False,
        )
        self._child_splitter = RecursiveCharacterTextSplitter(
            chunk_size=config.CHUNK_SIZE,
            chunk_overlap=config.CHUNK_OVERLAP,
            separators=_DEFAULT_SEPARATORS,
            length_function=len,
            is_separator_regex=False,
        )

    def split_documents(self, documents: list[Document]) -> list[Document]:
        if not documents:
            return []
        result: list[Document] = []
        for doc in documents:
            try:
                parents = self._parent_splitter.split_documents([doc])
                for parent in parents:
                    parent_id = str(uuid.uuid4())
                    parent_doc = Document(
                        page_content=parent.page_content,
                        metadata=_merge_metadata(
                            parent.metadata,
                            {
                                "chunk_strategy": "hierarchical",
                                "chunk_level": "parent",
                            },
                        ),
                    )
                    result.append(parent_doc)
                    children = self._child_splitter.split_documents([parent_doc])
                    for child in children:
                        result.append(
                            Document(
                                page_content=child.page_content,
                                metadata=_merge_metadata(
                                    child.metadata,
                                    {
                                        "chunk_strategy": "hierarchical",
                                        "chunk_level": "child",
                                        "parent_id": parent_id,
                                    },
                                ),
                            )
                        )
            except Exception as exc:
                _logger.warning(
                    "HierarchicalChunkStrategy 失败，单文档降级 recursive: %s", exc
                )
                result.extend(
                    RecursiveChunkStrategy(self._config).split_documents([doc])
                )
        return result


class SemanticChunkStrategy(BaseChunkStrategy):
    """
    语义分块：基于 LangChain SemanticChunker + 配置中的嵌入模型。

    依赖 `langchain_experimental`；不可用时自动降级 recursive。
    """

    def __init__(self, config: RAGConfig, recursive_fallback: RecursiveChunkStrategy) -> None:
        self._config = config
        self._recursive = recursive_fallback
        self._chunker = self._try_build_semantic_chunker(config)

    @staticmethod
    def _try_build_semantic_chunker(config: RAGConfig):
        try:
            from langchain_experimental.text_splitter import SemanticChunker
        except ImportError:
            _logger.info(
                "未安装 langchain_experimental，SemanticChunkStrategy 将使用 recursive 降级"
            )
            return None

        try:
            from backend.rag.embeddings_setup import EmbeddingFactory

            model_name = (config.SEMANTIC_EMBEDDING_MODEL or config.EMBEDDING_MODEL or "").strip()
            if not model_name:
                return None
            embed_config = config.model_copy(update={"EMBEDDING_MODEL": model_name})
            embeddings = EmbeddingFactory().create(embed_config)
            return SemanticChunker(embeddings)
        except Exception as exc:
            _logger.warning("构建 SemanticChunker 失败，将使用 recursive 降级: %s", exc)
            return None

    def split_documents(self, documents: list[Document]) -> list[Document]:
        if not documents:
            return []
        if self._chunker is None:
            return self._recursive.split_documents(documents)

        result: list[Document] = []
        for doc in documents:
            text = (doc.page_content or "").strip()
            if len(text) < self._config.SEMANTIC_MIN_DOC_LENGTH:
                result.extend(self._recursive.split_documents([doc]))
                continue
            doc_chunks: list[Document] = []
            try:
                chunks = self._chunker.split_documents([doc])
                for c in chunks:
                    if not (c.page_content or "").strip():
                        continue
                    doc_chunks.append(
                        Document(
                            page_content=c.page_content,
                            metadata=_merge_metadata(
                                c.metadata, {"chunk_strategy": "semantic"}
                            ),
                        )
                    )
                if not doc_chunks:
                    doc_chunks = self._recursive.split_documents([doc])
            except Exception as exc:
                _logger.warning(
                    "SemanticChunkStrategy 单文档失败，降级 recursive: %s", exc
                )
                doc_chunks = self._recursive.split_documents([doc])
            result.extend(doc_chunks)
        return result


class RuleBasedChunkRouter:
    """
    基于文档前段样本的规则路由（无 LLM）。

    优先级：hierarchical > semantic > recursive。
    """

    def __init__(self, config: RAGConfig) -> None:
        self._config = config
        self._recursive = RecursiveChunkStrategy(config)
        self._hierarchical = HierarchicalChunkStrategy(config)
        self._semantic = SemanticChunkStrategy(config, self._recursive)

    def route(self, document: Document) -> ChunkStrategyName:
        """返回策略名称；判断失败时返回 recursive。"""
        try:
            content = document.page_content or ""
            sample = content[:_ROUTER_SAMPLE_CHARS]
            if not sample.strip():
                return "recursive"
            if self._looks_hierarchical(sample):
                return "hierarchical"
            if self._looks_semantic(content):
                return "semantic"
            return "recursive"
        except Exception as exc:
            _logger.debug("RuleBasedChunkRouter 判断失败，使用 recursive: %s", exc)
            return "recursive"

    def _looks_hierarchical(self, sample: str) -> bool:
        """A：Markdown 标题 / 多级编号 / 连续短标题行。"""
        cfg = self._config
        if _RE_MD_HEADING.search(sample):
            return True
        if _RE_NUMBERED_HEADING.search(sample) or _RE_CHAPTER.search(sample):
            return True
        lines = [ln.strip() for ln in sample.splitlines() if ln.strip()]
        if len(lines) < 2:
            return False
        short_run = 0
        max_short = 0
        for ln in lines:
            if len(ln) <= cfg.CHUNK_ROUTER_HEADING_THRESHOLD:
                short_run += 1
                max_short = max(max_short, short_run)
            else:
                short_run = 0
        return max_short >= 2

    def _looks_semantic(self, full_text: str) -> bool:
        """
        B：长文、少换行、段落平均长度偏大（连续长段）。

        平均段落长度阈值复用 CHUNK_SIZE（已配置化，避免额外魔法数）。
        """
        cfg = self._config
        text = full_text.strip()
        if len(text) < cfg.SEMANTIC_MIN_DOC_LENGTH:
            return False

        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        if not paragraphs:
            return False

        avg_para_len = sum(len(p) for p in paragraphs) / len(paragraphs)
        if avg_para_len <= cfg.CHUNK_SIZE:
            return False

        newline_ratio = text.count("\n") / max(len(text), 1)
        few_line_breaks = newline_ratio < (1.0 / max(cfg.CHUNK_SIZE, 1))

        max_para = max(len(p) for p in paragraphs)
        long_continuous = max_para >= int(cfg.CHUNK_SIZE * 1.5)

        return few_line_breaks and long_continuous

    def strategy_for(self, name: ChunkStrategyName) -> BaseChunkStrategy:
        if name == "hierarchical":
            return self._hierarchical
        if name == "semantic":
            return self._semantic
        return self._recursive


class TextSplitterService:
    """
    自适应分块门面：对外仍暴露 `split_documents(documents)`。

    内部按文档逐条路由策略；单条失败不影响其他文档。
    """

    def __init__(self, config: RAGConfig) -> None:
        self._config = config
        self._router = RuleBasedChunkRouter(config)
        self._recursive = RecursiveChunkStrategy(config)

    def split_documents(self, documents: list[Document]) -> list[Document]:
        """
        将输入文档列表切分为更小的 `Document` 列表。

        参数
        ----
        documents:
            上游 `DocumentLoaderService` 的输出；允许为空列表。

        返回
        ----
        list[Document]
            分块后的文档；若输入为空则返回空列表。
        """
        documents = _non_empty_documents(documents)
        if not documents:
            return []

        result: list[Document] = []
        for doc in documents:
            try:
                strategy_name = self._router.route(doc)
                strategy = self._router.strategy_for(strategy_name)
                chunks = strategy.split_documents([doc])
                if chunks:
                    result.extend(chunks)
                else:
                    result.extend(self._recursive.split_documents([doc]))
            except Exception as exc:
                _logger.warning(
                    "分块路由/执行失败，文档降级 recursive: %s", exc, exc_info=False
                )
                result.extend(self._recursive.split_documents([doc]))
        return result


def split_documents(documents: list[Document], config: RAGConfig) -> list[Document]:
    """
    函数式薄封装：便于脚本或测试在不持有 `TextSplitterService` 实例时调用。

    生产代码中更推荐显式构造 `TextSplitterService(config)` 并复用实例。
    """
    return TextSplitterService(config).split_documents(documents)
