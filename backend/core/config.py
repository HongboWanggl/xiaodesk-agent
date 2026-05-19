"""
模块职责：
    应用级非 RAG 配置（FastAPI 元数据等）。

主要功能：
    - `Settings`：轻量配置对象；`get_settings()` 单例访问。

上下游依赖：
    - 被 `backend.main` 引用；与 `backend.rag.config.RAGConfig` 解耦。

TODO(Phase-2): 从环境变量加载 API 标题、CORS 白名单、日志级别等。
"""

from __future__ import annotations


class Settings:
    """FastAPI 应用级展示配置。"""

    api_title: str = "XiaoDesk Assistant API"


def get_settings() -> Settings:
    """返回进程内 `Settings` 单例（当前每次构造新实例，体量可忽略）。"""
    return Settings()
