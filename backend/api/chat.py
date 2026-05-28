"""
模块职责：
    暴露 HTTP 聊天接口，返回 AgentResponse v1 统一 JSON。
"""

from __future__ import annotations

from fastapi import APIRouter
from pydantic import BaseModel, Field

from backend.chat.chat_service import get_chat_service
from backend.chat.response_contract import AgentResponse

router = APIRouter(tags=["chat"])


class ChatInbound(BaseModel):
    message: str = Field(..., min_length=1, description="用户输入")
    request_id: str = Field(default="", description="前端生成的请求 ID，用于取消")


@router.post("/chat", response_model=AgentResponse)
async def post_chat(body: ChatInbound) -> AgentResponse:
    """处理用户消息，返回 AgentResponse v1。"""
    svc = get_chat_service()
    result = await svc.ask(body.message, request_id=body.request_id or "")
    return result.response


@router.post("/chat/cancel")
async def cancel_chat(request_id: str) -> dict:
    """取消正在执行的请求。"""
    from backend.chat.cancellation import cancel
    cancel(request_id)
    return {"cancelled": True}
