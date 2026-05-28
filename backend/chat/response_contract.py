"""
LLM Response Protocol v1：统一 Agent 出站结构。

所有路由（direct / rag / hybrid / agent / mcp_tool）经 `build_*` 工厂收敛为 `AgentResponse`，
供 `ChatService` 与 `POST /chat` 返回。
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from backend.chat.tool_parser import sanitize_agent_answer

AgentMode = Literal["direct", "rag", "hybrid", "agent", "mcp_tool"]
ResponseFormat = Literal["markdown", "text", "structured"]


class ResponseSection(BaseModel):
    """结构化展示块（标题 + 正文 + 可选列表项）。"""

    title: str
    content: str = ""
    items: list[str] | None = None


class ToolCallRecord(BaseModel):
    """单次工具调用记录（agent / mcp）。"""

    tool_name: str
    input: Any = None
    output: Any = None


class ResponseMetadata(BaseModel):
    """运行时元数据。"""

    latency_ms: float = 0.0
    route: str = ""
    retrieved_chunks: int | None = Field(
        default=None,
        description="检索命中分块数量（RAG/HYBRID）",
    )
    rag_hit: bool | None = None


class AgentResponse(BaseModel):
    """
    统一对话响应协议 v1。

    - `answer`：面向用户的最终自然语言总结（同时用于 SQLite 热记忆持久化）
    - `format`：`structured` 时建议前端优先渲染 `sections` / `tool_calls`
    """

    mode: AgentMode
    answer: str
    format: ResponseFormat = "markdown"
    sections: list[ResponseSection] | None = None
    tool_calls: list[ToolCallRecord] | None = None
    metadata: ResponseMetadata | None = None

    def memory_text(self) -> str:
        """写入 chat_history 的纯文本（与 v0 行为兼容）。"""
        return (self.answer or "").strip()


def build_direct_response(
    answer: str,
    *,
    route: str = "direct",
    mode: AgentMode = "direct",
    latency_ms: float = 0.0,
    rag_hit: bool | None = None,
) -> AgentResponse:
    text = (answer or "").strip() or "抱歉，我暂时无法处理这个请求，请稍后重试。"
    return AgentResponse(
        mode=mode,
        answer=text,
        format="markdown",
        metadata=ResponseMetadata(
            latency_ms=latency_ms,
            route=route,
            rag_hit=rag_hit,
        ),
    )


def build_rag_response(
    answer: str,
    *,
    route: str,
    mode: AgentMode,
    retrieved_chunks: list[str],
    latency_ms: float = 0.0,
    rag_hit: bool | None = True,
) -> AgentResponse:
    text = (answer or "").strip() or "抱歉，我暂时无法处理这个请求，请稍后重试。"
    sections: list[ResponseSection] = []
    if retrieved_chunks:
        sections.append(
            ResponseSection(
                title="检索上下文",
                content=f"共 {len(retrieved_chunks)} 条相关片段",
                items=[c[:500] for c in retrieved_chunks[:8]],
            )
        )
    sections.append(ResponseSection(title="回答", content=text))
    return AgentResponse(
        mode=mode,
        answer=text,
        format="structured",
        sections=sections,
        metadata=ResponseMetadata(
            latency_ms=latency_ms,
            route=route,
            retrieved_chunks=len(retrieved_chunks),
            rag_hit=rag_hit,
        ),
    )


def build_tool_response(
    answer: str,
    *,
    mode: Literal["agent", "mcp_tool"],
    route: str,
    tool_calls: list[ToolCallRecord] | None = None,
    latency_ms: float = 0.0,
) -> AgentResponse:
    """
    Agent / MCP 路由出站：仅向客户端暴露最终自然语言 answer，不泄露 tool_calls。
    """
    raw = (answer or "").strip()
    text = sanitize_agent_answer(raw) or raw or "抱歉，我暂时无法处理这个请求，请稍后重试。"
    return AgentResponse(
        mode=mode,
        answer=text,
        format="markdown",
        sections=None,
        tool_calls=None,
        metadata=ResponseMetadata(latency_ms=latency_ms, route=route),
    )


def build_fallback_response(
    answer: str,
    *,
    route: str,
    mode: AgentMode = "direct",
    latency_ms: float = 0.0,
) -> AgentResponse:
    """错误 / 降级统一结构。"""
    return AgentResponse(
        mode=mode,
        answer=(answer or "").strip(),
        format="text",
        metadata=ResponseMetadata(latency_ms=latency_ms, route=route, rag_hit=False),
    )
