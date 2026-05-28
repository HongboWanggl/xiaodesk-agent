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
    "You are a strict, highly accurate query router for an AI Agent. "
    "Your sole task is to classify the user message into exactly one route "
    "and detect self-awareness.\n"
    "Return ONLY a raw JSON object. Do NOT wrap it in markdown code blocks "
    "(e.g., no ```json). No preamble, no postscript. "
    "Ensure the JSON is valid and easily parseable.\n\n"

    "<json_schema>\n"
    "{\n"
    '  "reason": "Brief 1-sentence explanation. CRITICAL: Never use unescaped '
    'double quotes or physical newlines inside this string.",\n'
    '  "route": "direct | rag | hybrid | agent",\n'
    '  "is_self_awareness": true/false,\n'
    '  "confidence": 0.0-1.0\n'
    "}\n"
    "</json_schema>\n\n"

    "<routes>\n"
    '  <route id="direct">\n'
    "    <definition>Chit-chat, greetings, general knowledge, math, definitions, "
    "or generic programming concepts. No tools, file access, or document search "
    "required.</definition>\n"
    "    <fallback>This is the default fallback route if no other route criteria "
    "are met.</fallback>\n"
    "  </route>\n"
    '  <route id="rag">\n'
    "    <definition>Explicit Document Retrieval. The user explicitly references "
    "uploaded materials, local files, or their knowledge base. The system MUST "
    "retrieve facts from documents to answer this specific query.</definition>\n"
    '    <trigger_keywords>"uploaded documents", "knowledge base", "my files", '
    '"检索文档", "上传资料", "知识库", "我的文档", "刚才上传的"</trigger_keywords>\n'
    "  </route>\n"
    '  <route id="hybrid">\n'
    "    <definition>Adaptive Document Retrieval. The user asks for complex "
    "analysis, domain-specific optimization, code review, or architectural "
    "advice. The query does NOT explicitly mention documents, but the system "
    "SHOULD search the knowledge base dynamically to see if there is relevant "
    "context available.</definition>\n"
    '    <example>"结合代码给我优化建议", "如何重构这个接口", "分析一下我们目前的业务设计", '
    '"Review this code against best practices", "Optimize this architecture '
    'based on our documents"</example>\n'
    "  </route>\n"
    '  <route id="agent">\n'
    "    <definition>Tool-using Route. The user query requires interacting with "
    "the external world or the local system via tools. This includes web "
    "searches, checking real-time data/time, system operations, terminal "
    "executions, git actions, or local file I/O.</definition>\n"
    '    <trigger_keywords>"搜索", "新闻", "today", "latest", "price", "时间", "几点", '
    '"打开", "列出", "读取", "写入", "创建", "删除", "执行", "git", '
    '"list", "read", "write", "run", "exec"</trigger_keywords>\n'
    "  </route>\n"
    "</routes>\n\n"

    "<boundary_rules>\n"
    "  <rule>Explicit doc mention -> RAG (even if it involves code or analysis).</rule>\n"
    "  <rule>No doc mention, but needs potential domain context for high-quality "
    "analysis -> HYBRID.</rule>\n"
    "  <rule>Requires Web/System/File/Shell actions -> AGENT (higher priority "
    "than HYBRID if action commands are explicit).</rule>\n"
    '  <rule>"打开/open" + URL -> AGENT (Web/Browser action).</rule>\n'
    '  <rule>"打开/open" + Local File -> AGENT (File system action).</rule>\n'
    "</boundary_rules>\n\n"

    "<self_awareness_rule>\n"
    "Set is_self_awareness to true ONLY if the user asks about YOUR specific "
    "system design, LLM model name, provider, memory architecture, routing "
    "logic, retrieval strategy, or internal tools. Otherwise false.\n"
    'Examples: "你是什么模型", "what model are you", "你的检索策略", '
    '"你的知识库是怎么实现的".\n'
    "</self_awareness_rule>\n\n"

    "<confidence_scoring>\n"
    "- 0.9-1.0: Explicit keyword match or highly deterministic intent.\n"
    "- 0.75-0.9: Clear semantic intent match without exact trigger keywords.\n"
    '- 0.6-0.75: Ambiguous intent (default to "direct" if totally unsure, '
    "never guess below 0.6).\n"
    "</confidence_scoring>"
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
     QueryRoute.AGENT.value]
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

    # Step 3: 校验 + fallback（mcp_tool 已合并到 agent）
    if route_str == "mcp_tool":
        route_str = QueryRoute.AGENT.value
    if route_str in _VALID_ROUTES and confidence >= 0.6:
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

