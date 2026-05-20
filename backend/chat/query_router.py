"""
选择性 RAG 查询路由：规则分类 direct / rag / hybrid / agent / mcp_tool（无 LLM 分类器）。

- DIRECT：问候、通用知识、编程概念；
- RAG：明确指向文档/知识库/上传内容；
- HYBRID：模糊工程分析（先检索再按相关度决定是否走 RAG）；
- AGENT：本地操控 + Web Search（打开网页、联网检索、本机状态等）；
- MCP_TOOL：文件 / Shell / Git 等，走 MCP 工具调用（需 MCP_ENABLED）。
"""

from __future__ import annotations

import re
from enum import Enum


class QueryRoute(str, Enum):
    """用户问题初始路由（HYBRID 可能在执行期降级为 direct）。"""

    DIRECT = "direct"
    RAG = "rag"
    HYBRID = "hybrid"
    AGENT = "agent"
    MCP_TOOL = "mcp_tool"


# --- RAG：明确文档 / 知识库 / 上传 ------------------------------------------
_RAG_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"上传的|我上传|已上传|上传了"),
    re.compile(r"知识库|向量库|索引里|索引中"),
    re.compile(r"(总结|概括|归纳|提取).{0,12}(文档|资料|文件|内容)"),
    re.compile(r"(文档|资料|文件).{0,8}(里|中|内).{0,8}(写|说|提到|内容)"),
    re.compile(r"根据.{0,16}(文档|资料|知识库|上传)"),
    re.compile(r"(检索|查询|查找).{0,8}(知识库|文档|资料)"),
    re.compile(r"my\s+upload|knowledge\s*base|uploaded\s+(file|document)", re.I),
    re.compile(r"summarize.{0,20}(document|upload|file)", re.I),
)

# --- HYBRID：模糊工程分析（选择性检索）----------------------------------------
_HYBRID_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"结合.{0,24}(知识库|文档|资料|上传|文件|代码)"),
    re.compile(r"(参考|依据|基于).{0,16}(文档|知识库|资料|代码).{0,16}(分析|优化|改进|建议)"),
    re.compile(r"(分析|评估|review).{0,16}(代码|模块|系统|架构|方案).{0,16}(建议|优化|改进)?"),
    re.compile(r"结合.{0,12}代码.{0,16}(优化|建议|改进)"),
    re.compile(r"(代码|模块|接口|架构).{0,20}(优化|改进|重构|性能|建议)"),
    re.compile(r"(优化|改进|重构).{0,20}(代码|模块|性能|架构)"),
    re.compile(r"这段.{0,8}(代码|逻辑|实现).{0,12}(怎么|如何|有没有)"),
    re.compile(r"combine.{0,20}(document|knowledge|code).{0,20}(suggest|optim|analy)", re.I),
)

# --- MCP_TOOL：文件 / Shell / Git（MCP Server）------------------------------
_MCP_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(读|写|打开|列出|查看|删除|创建).{0,12}(文件|目录|文件夹|路径)", re.I),
    re.compile(r"(list|read|write|create|delete).{0,12}(file|directory|folder|path)", re.I),
    re.compile(r"(执行|运行).{0,8}(命令|脚本|shell|终端|cmd|powershell)", re.I),
    re.compile(r"run.{0,12}(command|shell|script)", re.I),
    re.compile(r"git\s+(status|log|diff|branch)|仓库.{0,8}(状态|提交|日志)", re.I),
    re.compile(r"(查看|显示).{0,8}git", re.I),
)

# --- AGENT（Web Search）：时事 / 外部事实 / 对比推荐 -----------------------------
_WEB_SEARCH_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(新闻|头条|热搜|快讯|资讯)"),
    re.compile(r"(搜索|搜一下|搜下|查一下|查查|帮我查|帮我搜|查询一下|lookup)", re.I),
    re.compile(r"(最新|最近).{0,24}(发生|动态|进展|发布|消息|新闻)"),
    re.compile(r"(今天|昨日|本周|本月).{0,20}(新闻|消息|有什么|发生了什么|发生什么)"),
    re.compile(r"(最近|近来).{0,12}(发生|新闻|消息)"),
    re.compile(r"(行业|市场).{0,12}(发生|动态|新闻)"),
    re.compile(r"(价格|股价|汇率|行情|市值).{0,16}(多少|现在|今日|当前)?"),
    re.compile(r"(比特币|btc|以太坊|eth).{0,16}(价格|行情)?", re.I),
    re.compile(r"(对比|比较|哪个好|哪家好|推荐).{0,40}(还是|和|vs|VS|或)", re.I),
    re.compile(
        r"(openai|gpt-?\d*|claude|anthropic|react\s*\d+|vue\s*\d+).{0,24}"
        r"(新特性|新功能|发布|上线|新闻|对比|怎么样)",
        re.I,
    ),
    re.compile(r"(什么是|是什么|介绍一下).{0,20}(公司|产品|平台|模型).{0,12}(最新)?", re.I),
    re.compile(r"latest\s+(news|update|price)", re.I),
    re.compile(r"what\s+happened", re.I),
)

# 排除：仅需本机时间/系统状态（走下方 _AGENT_PATTERNS）
_WEB_SEARCH_EXCLUDE = re.compile(
    r"(几点|什么时间|什么时候|几号|星期几|系统状态|本机状态|操作系统是什么)",
    re.I,
)

# --- AGENT：本地工具 / 操控类 -----------------------------------------------
_AGENT_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"(打开|访问|浏览|跳转|去).{0,12}(http|https|www\.|\.com|\.cn|百度|谷歌|google|bilibili|github)", re.I),
    re.compile(r"(帮我|请).{0,6}(打开|访问).{0,20}(网页|网站|链接|url)", re.I),
    re.compile(r"open.{0,12}(url|website|browser|http)", re.I),
    re.compile(r"(现在|当前).{0,6}(几点|时间|日期|什么时候)", re.I),
    re.compile(r"(查|看|告诉我).{0,8}(系统状态|本机状态|操作系统)", re.I),
    re.compile(r"what\s+time|system\s+status|open\s+.+\s+in\s+browser", re.I),
)

_HYBRID_FUZZY_ENGINEERING = re.compile(
    r"(工程|技术|实现|设计).{0,16}(分析|评估|建议|方案)"
    r"|(帮我|请).{0,8}(看看|分析).{0,12}(代码|架构|方案)",
    re.I,
)

_DIRECT_GREETING = re.compile(
    r"^(你好|您好|嗨|hi|hello|hey|早上好|下午好|晚上好|谢谢|多谢|再见|拜拜|在吗)"
    r"[!！。?？\s\d]*$",
    re.I,
)
_DIRECT_META = re.compile(
    r"(你是谁|你叫什么|你能做什么|你会什么|介绍一下你自己|who\s+are\s+you)",
    re.I,
)
_DIRECT_GENERAL_TECH = re.compile(
    r"(什么是|是什么|怎么用|如何使用|怎么写|如何实现|解释一?下|介绍一下)"
    r".{0,40}(python|java|javascript|react|vue|fastapi|sql|算法|正则|api)",
    re.I,
)
_DIRECT_MATH_OR_FACT = re.compile(
    r"^(\d+[\+\-\*\/]\d+|今天天气|星期几)",
    re.I,
)
_KB_HINT = re.compile(
    r"文档|资料|知识库|上传|索引|文件内容|刚才的文件",
    re.I,
)


class QueryRouter:
    """规则型查询路由器。"""

    @staticmethod
    def classify(message: str) -> QueryRoute:
        return classify(message)


def classify(message: str) -> QueryRoute:
    """
    对用户消息做规则路由。

    顺序：RAG → HYBRID → WebSearch→AGENT → 本地 AGENT → MCP_TOOL → DIRECT → 默认 DIRECT。
    """
    text = (message or "").strip()
    if not text:
        return QueryRoute.DIRECT

    lowered = text.lower()

    if _matches_any(_RAG_PATTERNS, text, lowered):
        return QueryRoute.RAG

    if _matches_any(_HYBRID_PATTERNS, text, lowered):
        return QueryRoute.HYBRID

    if _needs_web_search_agent(text, lowered):
        return QueryRoute.AGENT

    if _matches_any(_AGENT_PATTERNS, text, lowered):
        return QueryRoute.AGENT

    if _mcp_enabled() and _matches_any(_MCP_PATTERNS, text, lowered):
        return QueryRoute.MCP_TOOL

    if _is_direct_intent(text, lowered):
        return QueryRoute.DIRECT

    if _HYBRID_FUZZY_ENGINEERING.search(text) and not _KB_HINT.search(text):
        return QueryRoute.HYBRID

    return QueryRoute.DIRECT


def _matches_any(patterns: tuple[re.Pattern[str], ...], text: str, lowered: str) -> bool:
    return any(p.search(text) or p.search(lowered) for p in patterns)


def _needs_web_search_agent(text: str, lowered: str) -> bool:
    """需要联网检索的外部事实类问题 → AGENT（含 search_web）。"""
    if _WEB_SEARCH_EXCLUDE.search(text) or _WEB_SEARCH_EXCLUDE.search(lowered):
        return False
    return _matches_any(_WEB_SEARCH_PATTERNS, text, lowered)


def _mcp_enabled() -> bool:
    try:
        from backend.mcp.config import MCPConfig

        return bool(MCPConfig().MCP_ENABLED)
    except Exception:
        return False


def _is_direct_intent(text: str, lowered: str) -> bool:
    if _DIRECT_GREETING.match(text.strip()):
        return True
    if _DIRECT_META.search(text) or _DIRECT_META.search(lowered):
        return True
    if _DIRECT_MATH_OR_FACT.search(text):
        return True
    if _KB_HINT.search(text):
        return False
    if _DIRECT_GENERAL_TECH.search(text) or _DIRECT_GENERAL_TECH.search(lowered):
        return True
    return False
