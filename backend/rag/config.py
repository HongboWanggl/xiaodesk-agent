"""
RAG 全局配置：集中从环境变量 / `.env` 读取，供各 Factory 与 Service 注入。

说明：
- 使用 `pydantic-settings` 的 `BaseSettings`，与 FastAPI / 其他服务共享同一套 `.env` 文件习惯；
- `extra="ignore"`：允许 `.env` 中存在与本模块无关的键（如数据库 URL），避免启动失败；
- 路径类字段以字符串形式存储，由 `VectorStoreService` 等在使用时解析为 `Path`，
  避免在 import 阶段因当前工作目录变化导致意外解析。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict, PydanticBaseSettingsSource


class RAGConfig(BaseSettings):
    """
    RAG 管线运行时配置（全部可通过环境变量覆盖）。

    环境变量名与字段名一致（大写），例如：`OPENAI_API_KEY`、`CHROMA_DB_PATH`。
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    OPENAI_API_KEY: str | None = Field(
        default=None,
        description="OpenAI 或兼容服务的 API Key；仅对话 LLM 需要，本地嵌入不依赖此项。",
    )
    OPENAI_API_BASE: str | None = Field(
        default=None,
        description="OpenAI 兼容网关 Base URL（如 Azure/OpenRouter/自建 vLLM）；留空则走官方默认。",
    )
    EMBEDDING_MODEL: str = Field(
        default="sentence-transformers/all-MiniLM-L6-v2",
        description="HuggingFace 嵌入模型 ID；更换模型时请同步评估向量维度与已有 Chroma 集合兼容性。",
    )
    EMBEDDING_DEVICE: str = Field(
        default="cpu",
        description="嵌入推理设备，例如 cpu / cuda / mps。",
    )
    LLM_MODEL: str = Field(
        default="gpt-4o-mini",
        description="对话模型名；与 ChatOpenAI 对齐。",
    )
    CHROMA_DB_PATH: str = Field(
        default="./chroma_db",
        description="Chroma 持久化根目录（相对路径相对进程 cwd）。",
    )
    CHROMA_COLLECTION_NAME: str = Field(
        default="xiaodesk_kb",
        description="Chroma collection 名称；reset 或切换集合时修改此项可隔离多知识库。",
    )
    CHUNK_SIZE: int = Field(default=1000, ge=64, le=32000, description="文本分块目标字符长度。")
    CHUNK_OVERLAP: int = Field(default=200, ge=0, le=8000, description="相邻分块重叠，保留跨块语义。")
    HIERARCHICAL_PARENT_MULTIPLIER: int = Field(
        default=3,
        ge=2,
        le=8,
        description="层级分块时父块相对 CHUNK_SIZE 的倍数。",
    )
    SEMANTIC_MIN_DOC_LENGTH: int = Field(
        default=500,
        ge=0,
        description="低于该字符数的文档不走语义分块，直接递归分块。",
    )
    SEMANTIC_EMBEDDING_MODEL: str | None = Field(
        default=None,
        description="语义分块专用嵌入模型；为空则复用 EMBEDDING_MODEL。",
    )
    CHUNK_ROUTER_HEADING_THRESHOLD: int = Field(
        default=80,
        ge=16,
        le=512,
        description="路由判断「短标题行」的最大行宽（字符数）。",
    )
    RETRIEVER_TOP_K: int = Field(default=4, ge=1, le=64, description="相似度检索返回文档条数上限。")
    HYBRID_RELEVANCE_THRESHOLD: float = Field(
        default=0.35,
        ge=0.0,
        le=1.0,
        description="HYBRID 选择性路由：top1 相关度低于此值则降级为 direct。",
    )
    LLM_TEMPERATURE: float = Field(
        default=0.2,
        ge=0.0,
        le=2.0,
        description="默认生成温度；`RAGPipeline.query` 可覆盖传入值。",
    )

    @field_validator("CHROMA_DB_PATH", mode="before")
    @classmethod
    def _normalize_chroma_path(cls, v: Any) -> str:
        """统一为字符串；去掉末尾多余分隔符，减少 Chroma 路径差异。"""
        s = str(v).strip()
        return s.rstrip("/\\") or "./chroma_db"

    def chroma_persist_path(self) -> Path:
        """返回已 resolve 的持久化目录（不存在则可在业务层 mkdir）。"""
        p = Path(self.CHROMA_DB_PATH)
        if not p.is_absolute():
            p = Path.cwd() / p
        return p.resolve()
    
    @classmethod
    def settings_customise_sources(
        cls,
        settings_cls,
        init_settings,
        env_settings,
        dotenv_settings,
        file_secret_settings,
    ):
        return (
            dotenv_settings,
            init_settings,
        )
