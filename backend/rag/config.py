"""
RAG 全局配置：从项目根目录 `.env` 文件读取（不读系统/用户环境变量）。

说明：
- `OPENAI_API_KEY` / `LLM_MODEL` 等仅来自仓库根 `.env`，避免 Windows 全局环境变量覆盖；
- `extra="ignore"`：允许 `.env` 中存在无关键，避免启动失败。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict, PydanticBaseSettingsSource

from backend.core.env_loader import ensure_project_env, env_file_path

ensure_project_env()

_ENV_FILE = env_file_path()


class RAGConfig(BaseSettings):
    """
    RAG 管线运行时配置（仅读取项目根 `.env` 文件）。

    环境变量名与字段名一致（大写），例如：`OPENAI_API_KEY`、`CHROMA_DB_PATH`。
    """

    model_config = SettingsConfigDict(
        env_file=str(_ENV_FILE) if _ENV_FILE.is_file() else ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    OPENAI_API_KEY: str | None = Field(
        default=None,
        description="OpenAI 或兼容服务的 API Key；仅对话 LLM 需要，本地嵌入不依赖此项。",
    )

    @field_validator("OPENAI_API_KEY", mode="before")
    @classmethod
    def _strip_api_key(cls, v: Any) -> Any:
        if v is None:
            return None
        return str(v).strip().strip('"').strip("'")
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
        default="deepseek-chat",
        description="对话模型名（DeepSeek OpenAI 兼容 API）。",
    )
    LLM_MODEL_FAST: str | None = Field(
        default=None,
        description="Agent 工具决策轮次使用的快速模型（留空则复用 LLM_MODEL）。",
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
        # 只读 .env 文件，不读 os.environ / Windows 用户环境变量里的 OPENAI_API_KEY
        del env_settings, file_secret_settings
        return (init_settings, dotenv_settings)
