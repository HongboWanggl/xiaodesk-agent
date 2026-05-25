"""
评测报告生成：JSON + Markdown，写入 ``backend/eval/results/``。
"""

from __future__ import annotations

import json
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.eval.metrics import ScoreBreakdown, compute_overall_score, format_confusion_matrix
from backend.eval.runner import EvalRunResult

_RESULTS_DIR = Path(__file__).resolve().parent / "results"


def _serialize(obj: Any) -> Any:
    if is_dataclass(obj):
        return {k: _serialize(v) for k, v in asdict(obj).items()}
    if isinstance(obj, dict):
        return {k: _serialize(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_serialize(x) for x in obj]
    return obj


def build_report_payload(
    result: EvalRunResult,
    score: ScoreBreakdown,
) -> dict[str, Any]:
    """组装可序列化报告字典。"""
    mcp_skipped = bool(result.mcp and result.mcp.skipped)
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "meta": result.meta,
        "wall_time_ms": result.wall_time_ms,
        "summary": {
            "overall_score": round(score.overall, 1),
            "grade": score.grade,
            "route_accuracy": _pct(result.routing.accuracy if result.routing else None),
            "route_accuracy_local": _pct(
                result.routing_local.accuracy if result.routing_local else None
            ),
            "avg_latency_ms": round(result.latency.avg_ms, 1) if result.latency else None,
            "p95_latency_ms": round(result.latency.p95_ms, 1) if result.latency else None,
            "self_awareness_score": _pct(
                result.self_awareness.score if result.self_awareness else None
            ),
            "mcp_success_rate": _pct(result.mcp.success_rate if result.mcp and not mcp_skipped else None),
            "mcp_skipped": mcp_skipped,
            "preference_f1": round(result.preferences.f1, 3) if result.preferences and result.preferences.total else None,
            "avg_tokens_per_request": round(result.tokens.avg_tokens_per_request, 1) if result.tokens and result.tokens.request_count else None,
            "total_tokens": result.tokens.total_tokens if result.tokens else None,
        },
        "score_breakdown": _serialize(score),
        "routing": _serialize(result.routing),
        "routing_local": _serialize(result.routing_local),
        "quality": _serialize(result.quality),
        "latency": _serialize(result.latency),
        "self_awareness": _serialize(result.self_awareness),
        "mcp": _serialize(result.mcp),
        "preferences": _serialize(result.preferences),
        "tokens": _serialize(result.tokens),
        "stability": _serialize(result.stability),
    }


def write_reports(
    result: EvalRunResult,
    *,
    tag: str | None = None,
) -> tuple[Path, Path]:
    """
    写入 ``report_{TIMESTAMP}.json`` 与 ``.md``。

    Returns:
        (json_path, md_path)
    """
    _RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    ts = tag or datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    mcp_skipped = bool(result.mcp and result.mcp.skipped)
    score = compute_overall_score(
        result.routing,
        result.quality,
        result.latency,
        result.self_awareness,
        result.mcp,
        mcp_skipped=mcp_skipped,
    )
    payload = build_report_payload(result, score)

    json_path = _RESULTS_DIR / f"report_{ts}.json"
    md_path = _RESULTS_DIR / f"report_{ts}.md"

    json_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    md_path.write_text(_render_markdown(payload, result, score), encoding="utf-8")
    return json_path, md_path


def _pct(value: float | None) -> str | None:
    if value is None:
        return None
    return f"{value * 100:.1f}%"


def _render_markdown(
    payload: dict[str, Any],
    result: EvalRunResult,
    score: ScoreBreakdown,
) -> str:
    s = payload["summary"]
    lines = [
        "# XiaoDesk Agent Evaluation Report",
        "",
        f"- Generated: `{payload['generated_at']}`",
        f"- Base URL: `{result.meta.get('base_url', '')}`",
        f"- Wall time: {result.wall_time_ms:.0f} ms",
        "",
        "## Summary",
        "",
        f"| Metric | Value |",
        f"|--------|-------|",
        f"| **Overall Score** | **{s['overall_score']}** ({s['grade']}) |",
        f"| Routing Accuracy (live) | {s['route_accuracy'] or 'N/A'} |",
        f"| Routing Accuracy (local rules) | {s['route_accuracy_local'] or 'N/A'} |",
        f"| Avg Latency | {s['avg_latency_ms'] or 'N/A'} ms |",
        f"| P95 Latency | {s['p95_latency_ms'] or 'N/A'} ms |",
        f"| Self-awareness | {s['self_awareness_score'] or 'N/A'} |",
        f"| MCP Success | {s['mcp_success_rate'] or ('skipped' if s['mcp_skipped'] else 'N/A')} |",
        f"| Preference F1 | {s.get('preference_f1') or 'N/A'} |",
        f"| Avg Tokens/Req | {s.get('avg_tokens_per_request') or 'N/A'} |",
        f"| Total Tokens | {s.get('total_tokens') or 'N/A'} |",
        "",
        "### Score Breakdown (100 pts)",
        "",
        f"- Routing: {score.routing:.1f} / {score.weights['routing']:.0f}",
        f"- Response Quality: {score.quality:.1f} / {score.weights['quality']:.0f}",
        f"- Latency: {score.latency:.1f} / {score.weights['latency']:.0f}",
        f"- Self-awareness: {score.self_awareness:.1f} / {score.weights['self_awareness']:.0f}",
        f"- MCP: {score.mcp:.1f} / {score.weights['mcp']:.0f}",
        "",
        "## Per Capability",
        "",
    ]

    lines.extend(_section_direct_rag_hybrid(result))
    lines.extend(_section_self(result))
    lines.extend(_section_mcp(result))
    lines.extend(_section_stability(result))

    if result.routing and result.routing.confusion:
        lines.extend(
            [
                "## Routing Confusion Matrix (live)",
                "",
                "```",
                format_confusion_matrix(result.routing.confusion),
                "```",
                "",
            ]
        )

    if result.routing and result.routing.mismatches:
        lines.append("### Routing Mismatches (sample)")
        lines.append("")
        for m in result.routing.mismatches[:15]:
            lines.append(f"- `{m['expected']}` → `{m['actual']}`: {m['query']}")
        lines.append("")

    return "\n".join(lines)


def _section_direct_rag_hybrid(result: EvalRunResult) -> list[str]:
    lines = ["### direct / rag / hybrid / agent / mcp_tool", ""]
    if result.latency and result.latency.by_mode:
        lines.append("| mode | count | avg_ms | p50 | p95 | max |")
        lines.append("|------|-------|--------|-----|-----|-----|")
        for mode, lm in sorted(result.latency.by_mode.items()):
            lines.append(
                f"| {mode} | {lm.count} | {lm.avg_ms:.0f} | {lm.p50_ms:.0f} | "
                f"{lm.p95_ms:.0f} | {lm.max_ms:.0f} |"
            )
        lines.append("")
    if result.quality:
        lines.append(
            f"- Quality: empty_rate={result.quality.empty_rate:.1%}, "
            f"degraded_rate={result.quality.degraded_rate:.1%}, "
            f"avg_length={result.quality.avg_length:.0f}"
        )
        lines.append("")
    return lines


def _section_self(result: EvalRunResult) -> list[str]:
    if not result.self_awareness:
        return []
    sa = result.self_awareness
    lines = [
        "### self-awareness",
        "",
        f"- Score: **{sa.score:.1%}** ({sa.passed}/{sa.total} passed)",
        "",
    ]
    for d in sa.details[:8]:
        status = "PASS" if d.get("passed") else "FAIL"
        lines.append(f"- [{status}] {d.get('question', '')[:60]} (score={d.get('score')})")
    lines.append("")
    return lines


def _section_mcp(result: EvalRunResult) -> list[str]:
    if not result.mcp:
        return []
    m = result.mcp
    if m.skipped:
        return ["### mcp", "", "- MCP 未启用，已跳过", ""]
    lines = [
        "### mcp",
        "",
        f"- Success rate: **{m.success_rate:.1%}** ({m.success}/{m.total})",
        f"- Fallback count: {m.fallback_count}",
        f"- Avg latency: {m.avg_tool_latency_ms:.0f} ms",
        "",
    ]
    return lines


def _section_stability(result: EvalRunResult) -> list[str]:
    if not result.stability:
        return []
    st = result.stability
    return [
        "### stability",
        "",
        f"- Total requests: {st.total}",
        f"- Error rate: {st.error_rate:.2%}",
        f"- Timeout rate: {st.timeout_rate:.2%}",
        f"- Latency drift (2nd half - 1st): {st.latency_drift_ms:.0f} ms",
        "",
    ]
