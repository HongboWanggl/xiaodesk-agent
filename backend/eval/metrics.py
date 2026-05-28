"""
评测指标：混淆矩阵、延迟分位、回答质量、自我认知匹配、综合百分制评分。
"""

from __future__ import annotations

import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from typing import Any, Iterable


@dataclass
class RoutingMetrics:
    """路由准确率与混淆矩阵。"""

    total: int = 0
    correct: int = 0
    accuracy: float = 0.0
    confusion: dict[str, dict[str, int]] = field(default_factory=dict)
    mismatches: list[dict[str, str]] = field(default_factory=list)


@dataclass
class QualityMetrics:
    """回答质量统计。"""

    total: int = 0
    empty_count: int = 0
    degraded_count: int = 0
    error_count: int = 0
    empty_rate: float = 0.0
    degraded_rate: float = 0.0
    avg_length: float = 0.0
    format_ok_rate: float = 0.0


@dataclass
class LatencyMetrics:
    """延迟分位（可按 route/mode 分组）。"""

    count: int = 0
    avg_ms: float = 0.0
    p50_ms: float = 0.0
    p95_ms: float = 0.0
    max_ms: float = 0.0
    by_mode: dict[str, "LatencyMetrics"] = field(default_factory=dict)


@dataclass
class SelfAwarenessMetrics:
    """自我认知问答得分。"""

    total: int = 0
    passed: int = 0
    score: float = 0.0
    details: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class McpMetrics:
    """MCP 工具能力评测。"""

    enabled: bool = False
    skipped: bool = False
    total: int = 0
    success: int = 0
    fallback_count: int = 0
    success_rate: float = 0.0
    avg_tool_latency_ms: float = 0.0
    details: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class PreferenceMetrics:
    """偏好提取评测。"""

    total: int = 0
    correct_keys: int = 0
    total_expected_keys: int = 0
    precision: float = 0.0
    recall: float = 0.0
    f1: float = 0.0
    details: list[dict[str, Any]] = field(default_factory=list)


@dataclass
class TokenMetrics:
    """Token 消耗统计。"""

    total_prompt_tokens: int = 0
    total_completion_tokens: int = 0
    total_tokens: int = 0
    avg_tokens_per_request: float = 0.0
    request_count: int = 0


@dataclass
class StabilityMetrics:
    """压力 / 稳定性测试。"""

    total: int = 0
    errors: int = 0
    timeouts: int = 0
    error_rate: float = 0.0
    timeout_rate: float = 0.0
    mean_latency_first_half_ms: float = 0.0
    mean_latency_second_half_ms: float = 0.0
    latency_drift_ms: float = 0.0


@dataclass
class ScoreBreakdown:
    """百分制评分明细。"""

    routing: float = 0.0
    quality: float = 0.0
    latency: float = 0.0
    self_awareness: float = 0.0
    mcp: float = 0.0
    overall: float = 0.0
    grade: str = "C"

    weights: dict[str, float] = field(
        default_factory=lambda: {
            "routing": 25.0,
            "quality": 20.0,
            "latency": 15.0,
            "self_awareness": 20.0,
            "mcp": 20.0,
        }
    )


def compute_routing_metrics(
    cases: Iterable[tuple[str, str, str]],
) -> RoutingMetrics:
    """
    计算路由指标。

    Args:
        cases: (query, expected_route, actual_route) 迭代器。
    """
    confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    correct = 0
    total = 0
    mismatches: list[dict[str, str]] = []

    for query, expected, actual in cases:
        total += 1
        expected_n = _normalize_route(expected)
        actual_n = _normalize_route(actual)
        confusion[expected_n][actual_n] += 1

        if _route_match(expected_n, actual_n):
            correct += 1
        else:
            mismatches.append(
                {
                    "query": query[:120],
                    "expected": expected_n,
                    "actual": actual_n,
                }
            )

    accuracy = correct / total if total else 0.0
    return RoutingMetrics(
        total=total,
        correct=correct,
        accuracy=accuracy,
        confusion={k: dict(v) for k, v in confusion.items()},
        mismatches=mismatches,
    )


def _route_match(expected: str, actual: str) -> bool:
    """hybrid 期望时，实际 mode 为 rag 或 direct 均视为命中。"""
    if expected == actual:
        return True
    if expected == "hybrid" and actual in ("rag", "direct", "hybrid"):
        return True
    if expected == "mcp_tool" and actual in ("mcp_tool", "agent", "direct"):
        # mcp_tool 已合并到 agent 路径；direct 降级仍记录 mismatch
        return actual in ("mcp_tool", "agent")
    return False


def _normalize_route(route: str) -> str:
    r = (route or "").strip().lower()
    aliases = {
        "mcp": "mcp_tool",
        "tool": "mcp_tool",
        "tools": "mcp_tool",
    }
    return aliases.get(r, r)


def compute_quality_metrics(
    answers: Iterable[tuple[str, bool, bool, bool]],
) -> QualityMetrics:
    """
    Args:
        answers: (text, is_error, is_degraded, format_ok) 元组。
    """
    total = 0
    empty_count = 0
    degraded_count = 0
    error_count = 0
    lengths: list[int] = []
    format_ok = 0

    for text, is_error, is_degraded, fmt_ok in answers:
        total += 1
        if is_error:
            error_count += 1
        if is_degraded:
            degraded_count += 1
        stripped = (text or "").strip()
        if not stripped:
            empty_count += 1
        else:
            lengths.append(len(stripped))
        if fmt_ok:
            format_ok += 1

    empty_rate = empty_count / total if total else 0.0
    degraded_rate = degraded_count / total if total else 0.0
    avg_len = sum(lengths) / len(lengths) if lengths else 0.0
    format_ok_rate = format_ok / total if total else 0.0

    return QualityMetrics(
        total=total,
        empty_count=empty_count,
        degraded_count=degraded_count,
        error_count=error_count,
        empty_rate=empty_rate,
        degraded_rate=degraded_rate,
        avg_length=avg_len,
        format_ok_rate=format_ok_rate,
    )


def compute_latency_metrics(
    samples: Iterable[tuple[str, float]],
) -> LatencyMetrics:
    """samples: (mode, latency_ms)"""
    by_mode: dict[str, list[float]] = defaultdict(list)
    all_ms: list[float] = []

    for mode, ms in samples:
        if ms <= 0:
            continue
        all_ms.append(ms)
        by_mode[_normalize_route(mode) or "unknown"].append(ms)

    overall = _latency_from_list(all_ms)
    overall.by_mode = {
        m: _latency_from_list(vals) for m, vals in by_mode.items()
    }
    return overall


def _latency_from_list(values: list[float]) -> LatencyMetrics:
    if not values:
        return LatencyMetrics()
    sorted_v = sorted(values)
    n = len(sorted_v)
    return LatencyMetrics(
        count=n,
        avg_ms=sum(sorted_v) / n,
        p50_ms=_percentile(sorted_v, 50),
        p95_ms=_percentile(sorted_v, 95),
        max_ms=sorted_v[-1],
    )


def _percentile(sorted_values: list[float], p: float) -> float:
    if not sorted_values:
        return 0.0
    k = (len(sorted_values) - 1) * (p / 100.0)
    f = math.floor(k)
    c = math.ceil(k)
    if f == c:
        return sorted_values[int(k)]
    return sorted_values[f] * (c - k) + sorted_values[c] * (k - f)


def score_self_awareness_answer(
    answer: str,
    snapshot: dict[str, Any],
    required_keys: list[str],
) -> tuple[float, list[str]]:
    """
    检查回答是否包含快照关键字段（模糊子串匹配）。

    Returns:
        (0~1 得分, 未命中字段列表)
    """
    if not answer.strip():
        return 0.0, required_keys

    text = answer.lower()
    missing: list[str] = []
    hits = 0

    for key in required_keys:
        val = snapshot.get(key)
        if val is None:
            continue
        tokens = _snapshot_tokens(key, val)
        if any(t in text for t in tokens if t):
            hits += 1
        else:
            missing.append(key)

    denom = max(len(required_keys), 1)
    return hits / denom, missing


def _snapshot_tokens(key: str, value: Any) -> list[str]:
    """从快照字段生成可匹配 token。"""
    tokens: list[str] = []
    if isinstance(value, (list, tuple)):
        for item in value[:8]:
            tokens.extend(_snapshot_tokens(key, item))
    elif isinstance(value, dict):
        for k, v in list(value.items())[:6]:
            tokens.extend(_snapshot_tokens(str(k), v))
    else:
        s = str(value).strip().lower()
        if len(s) >= 2:
            tokens.append(s)
        # 提取英文/数字片段
        for part in re.findall(r"[a-z0-9_\-\.]+", s):
            if len(part) >= 3:
                tokens.append(part)
    if key == "routing_modes" and isinstance(value, list):
        for m in value:
            tokens.append(str(m).lower())
    if key == "available_skills":
        tokens.append("skill")
        tokens.append("工具")
        tokens.append("mcp")
    return tokens


def is_format_ok(answer: str) -> bool:
    """粗粒度格式检查：非空、无异常控制字符、长度合理。"""
    if not answer or not answer.strip():
        return False
    if len(answer) > 50_000:
        return False
    if "\x00" in answer:
        return False
    return True


def compute_overall_score(
    routing: RoutingMetrics | None,
    quality: QualityMetrics | None,
    latency: LatencyMetrics | None,
    self_m: SelfAwarenessMetrics | None,
    mcp_m: McpMetrics | None,
    *,
    mcp_skipped: bool = False,
) -> ScoreBreakdown:
    """按权重合成 100 分制与等级。"""
    bd = ScoreBreakdown()

    if routing and routing.total:
        bd.routing = routing.accuracy * bd.weights["routing"]
    elif routing is None:
        bd.routing = 0.0

    if quality and quality.total:
        penalty = quality.empty_rate + quality.degraded_rate * 0.5
        penalty += (quality.error_count / quality.total) * 0.3
        q_ratio = max(0.0, 1.0 - min(1.0, penalty))
        bd.quality = q_ratio * bd.weights["quality"]
    elif quality is None:
        bd.quality = 0.0

    if latency and latency.count:
        # p95 < 3s 满分；> 15s 趋近 0
        p95 = latency.p95_ms
        if p95 <= 3000:
            lat_ratio = 1.0
        elif p95 >= 15000:
            lat_ratio = 0.0
        else:
            lat_ratio = 1.0 - (p95 - 3000) / 12000
        bd.latency = lat_ratio * bd.weights["latency"]
    elif latency is None:
        bd.latency = 0.0

    if self_m and self_m.total:
        bd.self_awareness = self_m.score * bd.weights["self_awareness"]
    elif self_m is None:
        bd.self_awareness = 0.0

    if mcp_skipped:
        # MCP 未启用：该权重按比例并入其他项（保持满分可达 100）
        redistribute = bd.weights["mcp"]
        bd.mcp = redistribute  # 视为满分赠送
    elif mcp_m and mcp_m.total:
        bd.mcp = mcp_m.success_rate * bd.weights["mcp"]
    elif mcp_m is None:
        bd.mcp = 0.0

    bd.overall = bd.routing + bd.quality + bd.latency + bd.self_awareness + bd.mcp
    bd.grade = _grade_from_score(bd.overall)
    return bd


def _grade_from_score(score: float) -> str:
    if score >= 95:
        return "A+"
    if score >= 85:
        return "A"
    if score >= 70:
        return "B"
    return "C"


def format_confusion_matrix(confusion: dict[str, dict[str, int]]) -> str:
    """ASCII 混淆矩阵。"""
    if not confusion:
        return "(empty)"
    labels = sorted(set(confusion) | {a for row in confusion.values() for a in row})
    lines = ["expected \\ actual | " + " | ".join(f"{l:>10}" for l in labels)]
    lines.append("-" * (len(lines[0]) + 5))
    for exp in labels:
        row = confusion.get(exp, {})
        cells = [str(row.get(act, 0)).rjust(10) for act in labels]
        lines.append(f"{exp:>16} | " + " | ".join(cells))
    return "\n".join(lines)
