"""
语义查询路由：确定性规则 + LLM 意图分类 → QueryRoute。

架构：
- 3 条确定性规则（零歧义场景，<1ms）
- LLM 语义分类（其余场景，使用 LLM_MODEL_FAST）
- 分类失败 → fallback agent（安全默认值）
"""

from __future__ import annotations

import json
import logging
import re
from enum import Enum

_logger = logging.getLogger(__name__)


class QueryRoute(str, Enum):
    DIRECT = "direct"
    RAG = "rag"
    HYBRID = "hybrid"
    AGENT = "agent"
    MCP_TOOL = "mcp_tool"


# ---------------------------------------------------------------------------
# 确定性规则（仅 3 条，零歧义场景）
# ---------------------------------------------------------------------------

_DIRECT_GREETING = re.compile(
    r"^(你好|您好|嗨|hi|hello|hey|早上好|下午好|晚上好|谢谢|多谢|再见|拜拜|在吗)"
    r"[!！。?？\s\d]*$",
    re.I,
)

_SYSTEM_TIME = re.compile(
    r"(现在|当前).{0,4}(几点|时间|日期)",
    re.I,
)

_GIT_COMMAND = re.compile(
    r"^git\s+(status|log|diff|branch)\s*$",
    re.I,
)


# ---------------------------------------------------------------------------
# LLM 路由分类 prompt
# ---------------------------------------------------------------------------

_ROUTER_SYSTEM = (
    "You are a query router. Classify the user message into exactly one route.\n"
    "Output ONLY a JSON object with fields: route, is_self_awareness, confidence, reason.\n"
    "No other text.\n\n"
    "Routes:\n"
    '- direct: chit-chat, greetings, general knowledge, programming concepts. '
    "No tools or external info needed.\n"
    '- rag: user explicitly references "uploaded documents", "knowledge base", '
    '"my files", "检索文档", "上传资料".\n'
    '- hybrid: engineering analysis that combines uploaded docs/knowledge base '
    "with code review, architecture optimization, or refactoring advice.\n"
    '- agent: needs web search for news/current events/prices/real-time data, '
    "open browser, check system time/status. News, trends, comparisons, "
    '"what happened today", "latest updates", stock/crypto prices.\n'
    '- mcp_tool: file operations, shell commands, git operations. '
    '"list files", "create directory", "run command", "git status".\n\n'
    "is_self_awareness: true ONLY if the user asks about YOUR OWN architecture, "
    "capabilities, model, provider, memory system, tools, embedding, retrieval "
    "strategy, routing, chunking, internal implementation, or how YOU work. "
    'Examples: "你是什么模型", "what model are you", "你的检索策略", '
    '"how does your memory work", "你有哪些工具", "你的 embedding 是什么". '
    "Otherwise false.\n\n"
    "Confidence: 0.85-1.0 for clear cases, 0.6-0.85 for ambiguous.\n"
)


def _build_router_prompt(query: str) -> str:
    return f"{_ROUTER_SYSTEM}\nUser Query: {query}"


# ---------------------------------------------------------------------------
# LLM response 解析
# ---------------------------------------------------------------------------

def _parse_route_response(raw: str, query: str) -> tuple[str, bool, float, str]:
    """从 LLM 文本响应中提取 route / is_self_awareness / confidence / reason。"""
    text = (raw or "").strip()

    def _extract(data: dict) -> tuple[str, bool, float, str]:
        route = str(data.get("route", "")).strip().lower()
        is_sa = bool(data.get("is_self_awareness")) if "is_self_awareness" in data else False
        confidence = float(data.get("confidence", 0.5))
        reason = str(data.get("reason", ""))
        return route, is_sa, confidence, reason

    # 尝试直接解析 JSON
    try:
        data = json.loads(text)
        if isinstance(data, dict):
            return _extract(data)
    except (json.JSONDecodeError, ValueError, TypeError):
        pass
    # 尝试提取 JSON 块
    m = re.search(r"\{[^{}]*\}", text)
    if m:
        try:
            data = json.loads(m.group(0))
            if isinstance(data, dict):
                return _extract(data)
        except (json.JSONDecodeError, ValueError, TypeError):
            pass
    _logger.warning("[semantic_router] failed to parse LLM response: %r", text[:200])
    return "", False, 0.0, f"parse_failed query={query[:60]}"


# ---------------------------------------------------------------------------
# 语义路由核心
# ---------------------------------------------------------------------------

_VALID_ROUTES = frozenset(
    [QueryRoute.DIRECT.value, QueryRoute.RAG.value, QueryRoute.HYBRID.value,
     QueryRoute.AGENT.value, QueryRoute.MCP_TOOL.value]
)


def classify(message: str, *, semantic: bool = True) -> QueryRoute:
    """
    语义路由分类（向后兼容接口）。

    semantic=True  → 确定性规则 + LLM 语义分类（生产）
    semantic=False → 仅确定性规则 + 默认 agent（调试/评测离线对照）
    """
    route, _is_sa = classify_detailed(message, semantic=semantic)
    return route


def classify_detailed(
    message: str, *, semantic: bool = True
) -> tuple[QueryRoute, bool]:
    """
    语义路由分类 + 自省检测。

    返回 (QueryRoute, is_self_awareness)。

    semantic=True  → 确定性规则 + LLM 语义分类（生产）
    semantic=False → 仅确定性规则 + 默认 agent（调试/评测离线对照）
    """
    text = (message or "").strip()
    if not text:
        return QueryRoute.DIRECT, False

    # Step 1: 确定性规则（3 条，零歧义）
    if _DIRECT_GREETING.match(text):
        return QueryRoute.DIRECT, False
    if _SYSTEM_TIME.search(text):
        return QueryRoute.AGENT, False
    if _GIT_COMMAND.match(text):
        return QueryRoute.MCP_TOOL, False

    if not semantic:
        return QueryRoute.AGENT, False

    # Step 2: LLM 语义分类
    route_str, is_self_aware, confidence, reason = _classify_via_llm(text)

    # Step 3: 校验 + fallback
    if route_str in _VALID_ROUTES and confidence >= 0.6:
        if route_str == QueryRoute.MCP_TOOL.value and not _mcp_enabled():
            _logger.info(
                "[semantic_router] LLM chose mcp_tool but MCP disabled → fallback agent "
                "confidence=%.2f query=%r", confidence, text[:80],
            )
            return QueryRoute.AGENT, is_self_aware
        _logger.info(
            "[semantic_router] route=%s self_aware=%s confidence=%.2f reason=%s query=%r",
            route_str, is_self_aware, confidence, reason, text[:80],
        )
        return QueryRoute(route_str), is_self_aware

    _logger.warning(
        "[semantic_router] fallback to agent route=%r confidence=%.2f reason=%s query=%r",
        route_str, confidence, reason, text[:80],
    )
    return QueryRoute.AGENT, is_self_aware


def _classify_via_llm(query: str) -> tuple[str, bool, float, str]:
    """调用轻量 LLM 做语义分类 + 自省检测。"""
    try:
        from backend.rag.config import RAGConfig
        from backend.rag.llm_client import LLMClient

        config = RAGConfig()
        model = config.LLM_MODEL_FAST or config.LLM_MODEL
        client = LLMClient(
            api_key=config.OPENAI_API_KEY or "",
            model=model,
            base_url=config.OPENAI_API_BASE or "https://api.deepseek.com/v1",
            temperature=0.0,
            timeout=15.0,
        )
        messages = [
            {"role": "user", "content": _build_router_prompt(query)},
        ]
        raw = client.invoke(messages)
        return _parse_route_response(raw, query)
    except Exception as exc:
        _logger.warning("[semantic_router] LLM call failed: %s", exc)
        return "", False, 0.0, f"llm_error: {exc}"


# ---------------------------------------------------------------------------
# 向后兼容
# ---------------------------------------------------------------------------

class QueryRouter:
    @staticmethod
    def classify(message: str) -> QueryRoute:
        return classify(message)


def _mcp_enabled() -> bool:
    try:
        from backend.mcp.config import MCPConfig
        return bool(MCPConfig().MCP_ENABLED)
    except Exception:
        return False
