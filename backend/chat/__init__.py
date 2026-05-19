"""
模块职责：
    聊天领域：HTTP 契约、应用服务与 RAG 网关编排入口。

主要功能：
    - 对外导出常用符号，便于测试与类型检查。

TODO(Phase-2): 按需导出 `kb_ingest` 或会话管理符号，避免命名空间膨胀。
"""

from backend.chat.schemas import ChatRequest, ChatResponse

__all__ = [
    "ChatService",
    "get_chat_service",
    "ChatRequest",
    "ChatResponse",
]


def __getattr__(name: str):
    if name in ("ChatService", "get_chat_service"):
        from backend.chat.chat_service import ChatService, get_chat_service

        return get_chat_service if name == "get_chat_service" else ChatService
    raise AttributeError(name)
