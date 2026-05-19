"""
模块职责：
    定义聊天领域 Pydantic 模型（供扩展 API 或内部编排复用）。

主要功能：
    - `ChatRequest` / `ChatResponse`：多轮与检索参数占位。

上下游依赖：
    - 可选被未来 WebSocket / 会话 API 引用；当前 `/chat` 使用 `api.chat` 内联模型。

TODO(Phase-2): 增加 user_id、多模态附件、citations、token 用量、trace_id 等字段。
"""

from __future__ import annotations

from pydantic import BaseModel, Field


class ChatRequest(BaseModel):
    """扩展用聊天请求模型。"""

    message: str = Field(..., min_length=1, description="用户问题")
    session_id: str | None = Field(
        default=None,
        description="会话 ID；预留与 memory 层关联",
    )
    retrieve_k: int = Field(default=4, ge=1, le=32, description="传给 Retriever 的 k")
    temperature: float = Field(default=0.2, ge=0.0, le=2.0, description="LLM 温度")


class ChatResponse(BaseModel):
    """扩展用聊天响应模型。"""

    reply: str
    session_id: str | None = None
