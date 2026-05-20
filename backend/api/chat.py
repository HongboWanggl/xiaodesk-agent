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
    message: str = Field(..., min_length=1, description="用户输入的纯文本问题")


@router.post("/chat", response_model=AgentResponse)
async def post_chat(body: ChatInbound) -> AgentResponse:
    """
    处理用户消息，返回 LLM Response Protocol v1。

    请求体不变：`{"message": "..."}`。
  """
    svc = get_chat_service()
    result = await svc.ask(body.message)
    return result.response
