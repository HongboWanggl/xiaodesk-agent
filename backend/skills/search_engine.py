"""
联网搜索引擎：Tavily → Brave → DuckDuckGo（无结果或全部失败时返回明确错误，不返回模拟数据）。

环境变量（项目根 `.env`）：
- TAVILY_API_KEY — 优先 Tavily Search API
- BRAVE_API_KEY — Brave Web Search API
- WEB_SEARCH_MAX_RESULTS — 默认 5
- WEB_SEARCH_MOCK=true — 仅本地联调时允许模拟（默认关闭）
"""

from __future__ import annotations

import json
import logging
import re
from dataclasses import asdict, dataclass
from typing import Any
from urllib.parse import quote_plus

import requests

from backend.core.env_loader import get_dotenv_value
from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait
_logger = logging.getLogger(__name__)

_DEFAULT_UA = "Mozilla/5.0 (compatible; XiaoDesk/1.0)"
_BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
_TAVILY_SEARCH_URL = "https://api.tavily.com/search"
_DDG_INSTANT_URL = "https://api.duckduckgo.com/"


@dataclass
class SearchResult:
    """单条搜索结果。"""

    title: str
    url: str
    snippet: str

    def to_dict(self) -> dict[str, str]:
        return asdict(self)


class SearchEngineError(Exception):
    """所有搜索后端均不可用或无结果。"""

    def __init__(self, message: str, *, attempts: list[str] | None = None) -> None:
        super().__init__(message)
        self.attempts = attempts or []


def perform_search(query: str, *, max_results: int | None = None) -> list[SearchResult]:
    """
    执行联网搜索。成功返回结构化列表；失败抛出 SearchEngineError。
    """
    q = (query or "").strip()
    if not q:
        raise SearchEngineError("搜索关键词不能为空。")

    limit = max_results or int(get_dotenv_value("WEB_SEARCH_MAX_RESULTS", "5") or "5")
    limit = max(1, min(limit, 10))

    if _env_truthy("WEB_SEARCH_MOCK"):
        _logger.info("[search_web] MOCK mode query=%r", q[:80])
        return _mock_results(q, limit)

   # --- 并发 failover: 谁先返回用谁 ---
    tavily_key = get_dotenv_value("TAVILY_API_KEY")
    brave_key = get_dotenv_value("BRAVE_API_KEY")

    futures_map: dict = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        if tavily_key:
            futures_map[pool.submit(_search_tavily, q, tavily_key, limit)] = "Tavily"
        if brave_key:
            futures_map[pool.submit(_search_brave, q, brave_key, limit)] = "Brave Search"
        # DuckDuckGo always as last resort
        ddg_future = pool.submit(_search_duckduckgo, q, limit)
        futures_map[ddg_future] = "DuckDuckGo"

        attempts: list[str] = []
        pending = set(futures_map.keys())

        while pending:
            done, pending = wait(pending, timeout=10.0, return_when=FIRST_COMPLETED)
            if not done and pending:
                continue  # timeout but some still running
            for future in done:
                backend_name = futures_map[future]
                try:
                    results = future.result(timeout=0)
                    if results:
                        _logger.info("[search_web] %s ok query=%r count=%d", backend_name, q[:60], len(results))
                        # Cancel remaining futures
                        for f in pending:
                            f.cancel()
                        return results
                    attempts.append(f"{backend_name}：未返回任何结果")
                except Exception as exc:
                    attempts.append(f"{backend_name}：{exc}")
                    _logger.warning("[search_web] %s failed: %s", backend_name, exc)

    hint = (
        "请在项目根 `.env` 配置至少一项：`TAVILY_API_KEY`（推荐）或 `BRAVE_API_KEY`。"
    )
    detail = "；".join(attempts) if attempts else "无可用搜索后端"
    raise SearchEngineError(f"联网搜索失败：{detail}。{hint}", attempts=attempts)

def format_results_for_llm(results: list[SearchResult]) -> str:
    """格式化为 Agent observation。"""
    lines = [f"共 {len(results)} 条结果："]
    for i, r in enumerate(results, 1):
        lines.append(f"\n[{i}] 标题: {r.title}")
        lines.append(f"URL: {r.url}")
        lines.append(f"摘要: {r.snippet}")
    return "\n".join(lines)


def run_search_web(query: str) -> str:
    """供 @tool 调用：成功返回格式化文本，失败返回明确错误（非模拟数据）。"""
    q = (query or "").strip()
    if not q:
        return "错误：搜索关键词不能为空。"
    try:
        results = perform_search(q)
        return format_results_for_llm(results)
    except SearchEngineError as exc:
        return f"错误：{exc}"
    except requests.RequestException as exc:
        return f"错误：搜索请求网络异常 — {exc}"
    except Exception as exc:
        _logger.exception("[search_web] unexpected error")
        return f"错误：搜索执行异常 — {exc}"


def _env_truthy(name: str) -> bool:
    return get_dotenv_value(name).lower() in ("1", "true", "yes", "on")


def _mock_results(query: str, limit: int) -> list[SearchResult]:
    """仅 WEB_SEARCH_MOCK=true 时启用。"""
    return [
        SearchResult(
            title=f"[MOCK] {query}",
            url="https://example.com/mock",
            snippet="模拟数据，仅用于 WEB_SEARCH_MOCK 联调。",
        )
    ][:limit]


def _search_tavily(query: str, api_key: str, limit: int) -> list[SearchResult]:
    resp = requests.post(
        _TAVILY_SEARCH_URL,
        json={
            "api_key": api_key,
            "query": query,
            "max_results": limit,
            "search_depth": "basic",
            "include_answer": False,
        },
        timeout=25,
    )
    if resp.status_code >= 400:
        raise RuntimeError(_http_error_detail(resp))
    data = resp.json()
    out: list[SearchResult] = []
    for item in data.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        if not url:
            continue
        out.append(
            SearchResult(
                title=str(item.get("title", "")).strip() or "无标题",
                url=url,
                snippet=str(item.get("content", item.get("snippet", ""))).strip()[:800],
            )
        )
    return out[:limit]


def _search_brave(query: str, api_key: str, limit: int) -> list[SearchResult]:
    """Brave Web Search API：https://api.search.brave.com/app/documentation/web-search/get-started"""
    resp = requests.get(
        _BRAVE_SEARCH_URL,
        params={"q": query, "count": limit},
        headers={
            "Accept": "application/json",
            "X-Subscription-Token": api_key,
        },
        timeout=25,
    )
    if resp.status_code >= 400:
        raise RuntimeError(_http_error_detail(resp))
    data = resp.json()
    web = data.get("web") or {}
    out: list[SearchResult] = []
    for item in web.get("results") or []:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url", "")).strip()
        if not url:
            continue
        out.append(
            SearchResult(
                title=str(item.get("title", "")).strip() or "无标题",
                url=url,
                snippet=str(item.get("description", item.get("snippet", ""))).strip()[:800],
            )
        )
    return out[:limit]


def _search_duckduckgo(query: str, limit: int) -> list[SearchResult]:
    out: list[SearchResult] = []
    resp = requests.get(
        _DDG_INSTANT_URL,
        params={"q": query, "format": "json", "no_redirect": 1, "skip_disambig": 1},
        headers={"User-Agent": _DEFAULT_UA},
        timeout=15,
    )
    if resp.status_code >= 400:
        raise RuntimeError(_http_error_detail(resp))
    data = resp.json()

    if data.get("AbstractText") and data.get("AbstractURL"):
        out.append(
            SearchResult(
                title=str(data.get("Heading") or query),
                url=str(data["AbstractURL"]),
                snippet=str(data["AbstractText"])[:800],
            )
        )

    def _walk(topics: Any) -> None:
        if len(out) >= limit:
            return
        if isinstance(topics, list):
            for item in topics:
                _walk(item)
        elif isinstance(topics, dict):
            if topics.get("Topics"):
                _walk(topics["Topics"])
            elif topics.get("FirstURL") and topics.get("Text"):
                out.append(
                    SearchResult(
                        title=_strip_html(str(topics["Text"]))[:200],
                        url=str(topics["FirstURL"]),
                        snippet=_strip_html(str(topics["Text"]))[:800],
                    )
                )

    _walk(data.get("RelatedTopics", []))

    if len(out) < limit:
        out.extend(_search_duckduckgo_html(query, limit - len(out)))

    return out[:limit]


def _search_duckduckgo_html(query: str, limit: int) -> list[SearchResult]:
    url = f"https://html.duckduckgo.com/html/?q={quote_plus(query)}"
    resp = requests.get(url, headers={"User-Agent": _DEFAULT_UA}, timeout=15)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code}")
    html = resp.text
    out: list[SearchResult] = []
    link_pat = re.compile(
        r'class="result__a"[^>]*href="([^"]+)"[^>]*>([^<]+)</a>',
        re.I,
    )
    snip_pat = re.compile(r'class="result__snippet"[^>]*>([^<]+)</', re.I)
    links = link_pat.findall(html)
    snippets = snip_pat.findall(html)
    for i, (href, title) in enumerate(links[:limit]):
        snippet = snippets[i] if i < len(snippets) else ""
        if href.startswith("//"):
            href = "https:" + href
        out.append(
            SearchResult(
                title=_strip_html(title),
                url=href,
                snippet=_strip_html(snippet) or _strip_html(title),
            )
        )
    return out


def _http_error_detail(resp: requests.Response) -> str:
    try:
        body = resp.json()
        err = body.get("error") if isinstance(body, dict) else body
        if isinstance(err, dict):
            return str(err.get("message", err))[:300]
        return str(err)[:300]
    except Exception:
        return (resp.text or "")[:300] or f"HTTP {resp.status_code}"


def _strip_html(text: str) -> str:
    return re.sub(r"<[^>]+>", "", text).strip()
