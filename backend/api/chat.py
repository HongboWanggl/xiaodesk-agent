"""
模块职责：
    暴露 HTTP 聊天接口，将 JSON 请求转交给领域服务。

主要功能：
    - `POST /chat`：入站 `{"message": "..."}`；
    - 出站含 `answer` 及路由元数据（`mode`、`latency_ms`、`retrieved_chunks`）。
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from backend.chat.chat_service import get_chat_service

router = APIRouter(tags=["chat"])


class ChatInbound(BaseModel):
    message: str = Field(..., min_length=1, description="用户输入的纯文本问题")


class ChatOutbound(BaseModel):
    answer: str = Field(..., description="模型或降级策略返回的完整回答文本")
    mode: str = Field(..., description="实际执行模式：direct | rag")
    latency_ms: float = Field(..., ge=0, description="端到端耗时（毫秒）")
    retrieved_chunks: list[str] = Field(
        default_factory=list,
        description="检索到的分块预览（含相关度前缀）",
    )


@router.post("/chat", response_model=ChatOutbound)
async def post_chat(body: ChatInbound) -> ChatOutbound:
    svc = get_chat_service()
    result = await svc.ask(body.message)
    return ChatOutbound(
        answer=result.answer,
        mode=result.mode,
        latency_ms=result.latency_ms,
        retrieved_chunks=result.retrieved_chunks,
    )
