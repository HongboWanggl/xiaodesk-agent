"""
评测执行器：各维度 benchmark 的具体运行逻辑。

不修改 ChatService 主链路，仅通过 HTTP 或本地 QueryRouter（路由离线对照）调用。
"""

from __future__ import annotations

import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from backend.chat.query_router import classify as route_classify
from backend.eval.client import AgentEvalClient, ChatResponse
from backend.eval.metrics import (
    LatencyMetrics,
    McpMetrics,
    PreferenceMetrics,
    QualityMetrics,
    RoutingMetrics,
    SelfAwarenessMetrics,
    StabilityMetrics,
    TokenMetrics,
    compute_latency_metrics,
    compute_quality_metrics,
    compute_routing_metrics,
    is_format_ok,
    score_self_awareness_answer,
)

_logger = logging.getLogger(__name__)

_DATASETS_DIR = Path(__file__).resolve().parent / "datasets"


def _load_json_dataset(name: str) -> list[dict[str, Any]]:
    path = _DATASETS_DIR / name
    if not path.is_file():
        raise FileNotFoundError(f"数据集不存在: {path}")
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, list):
        raise ValueError(f"{path} 必须是 JSON 数组")
    return raw


@dataclass
class EvalRunResult:
    """单次完整评测运行的聚合结果。"""

    routing: RoutingMetrics | None = None
    routing_local: RoutingMetrics | None = None
    quality: QualityMetrics | None = None
    latency: LatencyMetrics | None = None
    self_awareness: SelfAwarenessMetrics | None = None
    mcp: McpMetrics | None = None
    preferences: PreferenceMetrics | None = None
    tokens: TokenMetrics | None = None
    stability: StabilityMetrics | None = None
    meta: dict[str, Any] = field(default_factory=dict)
    wall_time_ms: float = 0.0


def run_routing_eval(
    client: AgentEvalClient,
    *,
    use_local_classifier: bool = True,
    dataset: str = "routing.json",
) -> tuple[RoutingMetrics, RoutingMetrics | None]:
    """
    路由评测。

    - **live**：POST /chat，以响应 ``mode`` 作为实际路由（hybrid 允许 rag/direct）。
    - **local**（可选）：QueryRouter 规则分类，用于与历史 12/12 对照。
    """
    cases = _load_json_dataset(dataset)
    live_pairs: list[tuple[str, str, str]] = []

    for item in cases:
        query = str(item.get("query") or item.get("question", ""))
        expected = str(item.get("expected_route", "")).lower()
        resp = client.chat(query)
        actual = resp.mode if resp.ok else "error"
        live_pairs.append((query, expected, actual))

    live_metrics = compute_routing_metrics(live_pairs)

    local_metrics: RoutingMetrics | None = None
    if use_local_classifier:
        local_pairs: list[tuple[str, str, str]] = []
        for item in cases:
            query = str(item.get("query") or item.get("question", ""))
            expected = str(item.get("expected_route", "")).lower()
            predicted = route_classify(query).value
            local_pairs.append((query, expected, predicted))
        local_metrics = compute_routing_metrics(local_pairs)

    return live_metrics, local_metrics


def run_quality_eval(
    client: AgentEvalClient,
    dataset: str = "quality.json",
) -> QualityMetrics:
    """回答质量：非空、降级、格式、长度。"""
    cases = _load_json_dataset(dataset)
    rows: list[tuple[str, bool, bool, bool]] = []

    for item in cases:
        query = str(item.get("query") or item.get("question", ""))
        resp = client.chat(query)
        rows.append(
            (
                resp.answer if resp.ok else (resp.error or ""),
                not resp.ok,
                resp.degraded,
                is_format_ok(resp.answer) if resp.ok else False,
            )
        )

    return compute_quality_metrics(rows)


def run_latency_eval(
    client: AgentEvalClient,
    dataset: str = "latency.json",
) -> LatencyMetrics:
    """延迟基准：按 mode 统计 avg / p50 / p95 / max。"""
    cases = _load_json_dataset(dataset)
    samples: list[tuple[str, float]] = []

    for item in cases:
        query = str(item.get("query") or item.get("question", ""))
        expected_mode = str(item.get("expected_route") or item.get("mode", ""))
        resp = client.chat(query)
        mode = resp.mode if resp.ok else expected_mode or "error"
        samples.append((mode, resp.latency_ms if resp.ok else 0.0))

    return compute_latency_metrics(samples)


def run_self_awareness_eval(client: AgentEvalClient) -> SelfAwarenessMetrics:
    """自我认知：对比 /api/self 快照与 /chat 回答中的关键字段。"""
    cases = _load_json_dataset("self_awareness.json")
    snap_resp = client.self_info()
    snapshot = snap_resp.snapshot if snap_resp.ok else {}

    metrics = SelfAwarenessMetrics(total=len(cases))
    scores: list[float] = []

    for item in cases:
        question = str(item.get("question", ""))
        required = list(item.get("required_snapshot_keys") or [])
        resp = client.chat(question)
        score, missing = score_self_awareness_answer(
            resp.answer if resp.ok else "",
            snapshot,
            required,
        )
        passed = score >= float(item.get("pass_threshold", 0.5))
        if passed:
            metrics.passed += 1
        scores.append(score)
        metrics.details.append(
            {
                "question": question,
                "score": round(score, 3),
                "passed": passed,
                "missing_keys": missing,
                "degraded": resp.degraded,
                "latency_ms": resp.latency_ms,
            }
        )

    metrics.score = sum(scores) / len(scores) if scores else 0.0
    return metrics


def run_mcp_eval(client: AgentEvalClient) -> McpMetrics:
    """MCP 工具能力（需 MCP_ENABLED=true 且后端已加载工具）。"""
    tools_resp = client.tools()
    metrics = McpMetrics(
        enabled=tools_resp.enabled,
        skipped=not tools_resp.enabled,
    )

    if not tools_resp.ok:
        metrics.skipped = True
        metrics.details.append({"error": tools_resp.error})
        return metrics

    if not tools_resp.enabled:
        _logger.info("MCP 未启用，跳过 MCP 评测")
        return metrics

    metrics.skipped = False
    cases = _load_json_dataset("mcp.json")
    latencies: list[float] = []

    for item in cases:
        query = str(item.get("query", ""))
        expect_tool = bool(item.get("expect_tool_success", True))
        t0 = time.perf_counter()
        resp = client.chat(query)
        elapsed = (time.perf_counter() - t0) * 1000
        latencies.append(resp.latency_ms or elapsed)

        success = (
            resp.ok
            and not resp.empty
            and resp.mode in ("mcp_tool", "agent")
            and not resp.degraded
        )
        if resp.degraded:
            metrics.fallback_count += 1

        metrics.total += 1
        if success and expect_tool:
            metrics.success += 1
        elif not expect_tool and resp.ok:
            metrics.success += 1

        metrics.details.append(
            {
                "query": query,
                "success": success,
                "mode": resp.mode,
                "degraded": resp.degraded,
                "latency_ms": resp.latency_ms,
                "answer_preview": (resp.answer or "")[:200],
            }
        )

    metrics.success_rate = metrics.success / metrics.total if metrics.total else 0.0
    metrics.avg_tool_latency_ms = sum(latencies) / len(latencies) if latencies else 0.0
    return metrics


def run_preference_eval(client: AgentEvalClient) -> PreferenceMetrics:
    """偏好提取评测：调用 memory_extractor 验证偏好的 pref: 键提取正确性。"""
    try:
        from backend.chat.memory_extractor import extract_warm_facts_sync
        from backend.memory.sqlite_store import get_sqlite_memory_store
    except Exception:
        return PreferenceMetrics()

    cases = _load_json_dataset("preferences.json")
    store = get_sqlite_memory_store()
    metrics = PreferenceMetrics(total=len(cases))
    total_correct = 0
    total_expected = 0

    for item in cases:
        conversation = item.get("conversation") or []
        expected = item.get("expected_prefs") or {}
        if len(conversation) < 2:
            continue
        user_msg = str(conversation[0].get("content", ""))
        assistant_msg = str(conversation[1].get("content", ""))
        facts = extract_warm_facts_sync(user_msg, assistant_msg, store=store)
        pref_facts = {k: v for k, v in facts.items() if k.startswith("pref:")}

        correct = sum(1 for k in expected if k in pref_facts)
        total_correct += correct
        total_expected += len(expected)

        metrics.details.append({
            "user": user_msg[:80],
            "extracted": list(pref_facts.keys()),
            "expected": list(expected.keys()),
            "hits": correct,
            "total_expected": len(expected),
        })

    metrics.correct_keys = total_correct
    metrics.total_expected_keys = total_expected
    metrics.precision = total_correct / len(cases) if cases else 0.0
    metrics.recall = total_correct / total_expected if total_expected else 0.0
    metrics.f1 = (
        2 * metrics.precision * metrics.recall / (metrics.precision + metrics.recall)
        if (metrics.precision + metrics.recall) > 0
        else 0.0
    )
    return metrics


def compute_token_metrics(
    client: AgentEvalClient, *, since: str | None = None
) -> TokenMetrics:
    """从 trace 文件统计 token 消耗。since 为 ISO 时间戳时仅统计该时间之后的 trace。"""
    traces_dir = Path(__file__).resolve().parent.parent / "traces"
    metrics = TokenMetrics()
    if not traces_dir.is_dir():
        return metrics
    for p in sorted(traces_dir.glob("*.json")):
        if p.name.startswith("."):
            continue
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            continue
        if since and str(data.get("created_at", "")).replace("Z", "+00:00") < since:
            continue
        resp = data.get("response") or {}
        usage = resp.get("token_usage") or {}
        if usage:
            metrics.total_prompt_tokens += usage.get("prompt_tokens", 0)
            metrics.total_completion_tokens += usage.get("completion_tokens", 0)
            metrics.total_tokens += usage.get("total_tokens", 0)
            metrics.request_count += 1
    if metrics.request_count:
        metrics.avg_tokens_per_request = metrics.total_tokens / metrics.request_count
    return metrics


def run_stability_eval(
    client: AgentEvalClient,
    *,
    direct_count: int = 100,
    rag_count: int = 50,
    tool_count: int = 20,
) -> StabilityMetrics:
    """压力测试：连续发送大量请求，统计错误率与延迟漂移。"""
    prompts = _stability_prompts(direct_count, rag_count, tool_count)
    metrics = StabilityMetrics(total=len(prompts))
    latencies: list[float] = []
    errors = 0
    timeouts = 0

    for query, _kind in prompts:
        resp = client.chat(query)
        if not resp.ok:
            errors += 1
            if resp.error and "timeout" in (resp.error or "").lower():
                timeouts += 1
        elif resp.latency_ms > 0:
            latencies.append(resp.latency_ms)

    metrics.errors = errors
    metrics.timeouts = timeouts
    metrics.error_rate = errors / metrics.total if metrics.total else 0.0
    metrics.timeout_rate = timeouts / metrics.total if metrics.total else 0.0

    if latencies:
        mid = len(latencies) // 2
        first = latencies[:mid] if mid else latencies
        second = latencies[mid:] if mid else latencies
        metrics.mean_latency_first_half_ms = sum(first) / len(first)
        metrics.mean_latency_second_half_ms = sum(second) / len(second) if second else 0.0
        metrics.latency_drift_ms = (
            metrics.mean_latency_second_half_ms - metrics.mean_latency_first_half_ms
        )

    return metrics


def _stability_prompts(
    direct_n: int,
    rag_n: int,
    tool_n: int,
) -> list[tuple[str, str]]:
    """生成稳定性测试用提示（循环使用短模板）。"""
    direct_tpl = [
        "你好",
        "什么是 Python",
        "1+1等于几",
        "谢谢",
    ]
    rag_tpl = [
        "总结我上传的文档",
        "知识库里有什么",
        "根据上传资料概括",
    ]
    tool_tpl = [
        "列出 workspace 目录",
        "执行命令 echo hello",
        "查看 git status",
    ]

    out: list[tuple[str, str]] = []
    for i in range(direct_n):
        out.append((direct_tpl[i % len(direct_tpl)], "direct"))
    for i in range(rag_n):
        out.append((rag_tpl[i % len(rag_tpl)], "rag"))
    for i in range(tool_n):
        out.append((tool_tpl[i % len(tool_tpl)], "tool"))
    return out


def run_full_eval(
    client: AgentEvalClient,
    *,
    include_stability: bool = False,
    stability_direct: int = 100,
    stability_rag: int = 50,
    stability_tool: int = 20,
) -> EvalRunResult:
    """运行全部评测维度并聚合。"""
    t0 = time.perf_counter()
    from datetime import datetime, timezone

    run_started = datetime.now(timezone.utc).isoformat()
    result = EvalRunResult(meta={"base_url": client.base_url})

    _logger.info("开始路由评测 …")
    live_r, local_r = run_routing_eval(client)
    result.routing = live_r
    result.routing_local = local_r

    _logger.info("开始回答质量评测 …")
    result.quality = run_quality_eval(client)

    _logger.info("开始延迟评测 …")
    result.latency = run_latency_eval(client)

    _logger.info("开始自我认知评测 …")
    result.self_awareness = run_self_awareness_eval(client)

    _logger.info("开始 MCP 评测 …")
    result.mcp = run_mcp_eval(client)

    _logger.info("开始偏好提取评测 …")
    result.preferences = run_preference_eval(client)

    _logger.info("统计 Token 消耗 …")
    result.tokens = compute_token_metrics(client, since=run_started)

    if include_stability:
        _logger.info("开始稳定性压力测试 …")
        result.stability = run_stability_eval(
            client,
            direct_count=stability_direct,
            rag_count=stability_rag,
            tool_count=stability_tool,
        )

    result.wall_time_ms = (time.perf_counter() - t0) * 1000
    return result
