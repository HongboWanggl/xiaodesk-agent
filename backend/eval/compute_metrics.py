from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any

from backend.eval.metrics import _percentile, compute_routing_metrics

TRACES_DIR = Path(__file__).resolve().parent.parent / "traces"
LABELS_PATH = Path(__file__).resolve().parent / "routing_labels.json"


# ---------------------------------------------------------------------------
# load helpers
# ---------------------------------------------------------------------------

def _load_json(path: Path) -> Any:
    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    try:
        return json.loads(raw)
    except (json.JSONDecodeError, TypeError, ValueError):
        return None


def _load_traces(traces_dir: Path) -> list[dict[str, Any]]:
    if not traces_dir.is_dir():
        return []
    traces: list[dict[str, Any]] = []
    for p in sorted(traces_dir.glob("*.json")):
        if p.name.startswith(".pending") or p.name.startswith("."):
            continue
        data = _load_json(p)
        if isinstance(data, dict):
            traces.append(data)
    return traces


def _load_labels(labels_path: Path) -> list[dict[str, Any]]:
    data = _load_json(labels_path)
    if isinstance(data, list):
        return [it for it in data if isinstance(it, dict)]
    if isinstance(data, dict):
        items = data.get("labels") or data.get("items") or []
        if isinstance(items, list):
            return [it for it in items if isinstance(it, dict)]
    return []


# ---------------------------------------------------------------------------
# query normalisation
# ---------------------------------------------------------------------------

_NORM_RE = re.compile(
    r"[　-〿"     # CJK punctuation
    r"＀-￯"       # fullwidth forms
    r",\.!\?;:\"'\(\)\[\]<>]"  # ASCII punctuation
)


def _normalize_query(q: str) -> str:
    s = (q or "").strip()
    s = re.sub(r"\s+", " ", s)
    s = s.lower()
    s = _NORM_RE.sub("", s)
    return s.strip()


# ---------------------------------------------------------------------------
# timestamp helpers
# ---------------------------------------------------------------------------

def _parse_iso_to_ts(s: str) -> float | None:
    if not s or not isinstance(s, str):
        return None
    try:
        from datetime import datetime, timezone

        normalized = s.replace("Z", "+00:00")
        dt = datetime.fromisoformat(normalized)
        return dt.timestamp()
    except (ValueError, TypeError, OverflowError):
        return None


# ---------------------------------------------------------------------------
# internal collectors
# ---------------------------------------------------------------------------

def _safe_float(v: Any) -> float | None:
    if v is None:
        return None
    try:
        f = float(v)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


def _collect_latencies(traces: list[dict[str, Any]]) -> list[float]:
    result: list[float] = []
    for t in traces:
        resp = t.get("response") or {}
        v = _safe_float(resp.get("latency_ms"))
        if v is not None and v > 0:
            result.append(v)
    return result


# ---------------------------------------------------------------------------
# metric: error_rate
# ---------------------------------------------------------------------------

def compute_error_rate(traces: list[dict[str, Any]]) -> float | None:
    if not traces:
        return None
    n = sum(1 for t in traces if t.get("status") == "error")
    return n / len(traces)


# ---------------------------------------------------------------------------
# metric: latency_p50 / latency_p95
# ---------------------------------------------------------------------------

def compute_latency_p50(traces: list[dict[str, Any]]) -> float | None:
    vals = _collect_latencies(traces)
    if not vals:
        return None
    return _percentile(sorted(vals), 50)


def compute_latency_p95(traces: list[dict[str, Any]]) -> float | None:
    vals = _collect_latencies(traces)
    if not vals:
        return None
    return _percentile(sorted(vals), 95)


# ---------------------------------------------------------------------------
# metric: tool_success_rate
# ---------------------------------------------------------------------------

def compute_tool_success_rate(traces: list[dict[str, Any]]) -> float | None:
    total = 0
    ok = 0
    for t in traces:
        tools = t.get("tools") or {}
        calls = tools.get("calls") or []
        if not calls:
            continue
        total += 1
        failed = any(
            isinstance(c, dict)
            and (c.get("output") == "<error>" or "<error>" in str(c.get("output", "")))
            for c in calls
        )
        if not failed:
            ok += 1
    if not total:
        return None
    return ok / total


# ---------------------------------------------------------------------------
# metric: route_accuracy  (reuses compute_routing_metrics)
# ---------------------------------------------------------------------------

def compute_route_accuracy(
    traces: list[dict[str, Any]],
    labels: list[dict[str, Any]],
) -> dict[str, Any]:
    label_map: dict[str, str] = {}
    for item in labels:
        q = _normalize_query(str(item.get("query", "")))
        er = str(item.get("expected_route", "")).strip().lower()
        if q and er:
            label_map[q] = er

    cases: list[tuple[str, str, str]] = []
    for t in traces:
        q_raw = str(t.get("query", ""))
        q_norm = _normalize_query(q_raw)
        expected = label_map.get(q_norm, "")
        route = t.get("route") or {}
        actual = str(route.get("decision", "")).strip().lower()
        if expected:
            cases.append((q_raw, expected, actual))

    metrics = compute_routing_metrics(cases)
    return {
        "total": metrics.total,
        "correct": metrics.correct,
        "accuracy": metrics.accuracy,
        "confusion": metrics.confusion,
        "mismatches": metrics.mismatches,
    }


# ---------------------------------------------------------------------------
# metric: fallback_rate
# ---------------------------------------------------------------------------

def compute_fallback_rate(traces: list[dict[str, Any]]) -> float | None:
    if not traces:
        return None
    n = 0
    for t in traces:
        resp = t.get("response") or {}
        if resp.get("error") is not None:
            n += 1
            continue
        if not (resp.get("answer") or "").strip():
            n += 1
    return n / len(traces)


# ---------------------------------------------------------------------------
# metric: ttft_p50
# ---------------------------------------------------------------------------

def compute_ttft_p50(traces: list[dict[str, Any]]) -> float | None:
    vals: list[float] = []
    for t in traces:
        ttft = _estimate_ttft(t)
        if ttft is not None and ttft > 0:
            vals.append(ttft)
    if not vals:
        return None
    return _percentile(sorted(vals), 50)


def _estimate_ttft(trace: dict[str, Any]) -> float | None:
    route = trace.get("route") or {}
    route_ts = _parse_iso_to_ts(str(route.get("timestamp", "")))
    if route_ts is None:
        return None

    tools = trace.get("tools") or {}
    tools_started = _parse_iso_to_ts(str(tools.get("started_at", "")))
    if tools_started is not None:
        return (tools_started - route_ts) * 1000.0

    resp = trace.get("response") or {}
    latency = _safe_float(resp.get("latency_ms"))
    if latency is not None and latency > 0:
        return latency * 0.5

    return None


# ---------------------------------------------------------------------------
# metric: degradation_rate
# ---------------------------------------------------------------------------

def compute_degradation_rate(traces: list[dict[str, Any]]) -> float | None:
    if not traces:
        return None
    n = 0
    for t in traces:
        resp = t.get("response") or {}
        if resp.get("error") is not None:
            n += 1
            continue
        if not (resp.get("answer") or "").strip():
            n += 1
            continue
        route = t.get("route") or {}
        decision = str(route.get("decision", "")).strip().lower()
        mode = str(resp.get("mode", "")).strip().lower()
        if decision == "hybrid" and mode == "direct":
            n += 1
    return n / len(traces)


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------

def print_report(metrics: dict[str, Any]) -> None:
    print()
    print("=" * 64)
    print("  Agent Runtime Evaluation Report")
    print("=" * 64)
    print()
    print(f"  Traces loaded : {metrics.get('trace_count', 0)}")
    print(f"  Labels loaded : {metrics.get('label_count', 0)}")
    print()
    print("-" * 50)
    print(f"  {'Metric':<28} {'Value':>18}")
    print("-" * 50)

    _row("error_rate", metrics.get("error_rate"))
    _row("latency_p50_ms", metrics.get("latency_p50_ms"))
    _row("latency_p95_ms", metrics.get("latency_p95_ms"))
    _row("tool_success_rate", metrics.get("tool_success_rate"))
    _row("route_accuracy", metrics.get("route_accuracy"))
    _row("fallback_rate", metrics.get("fallback_rate"))
    _row("ttft_p50_ms", metrics.get("ttft_p50_ms"))
    _row("degradation_rate", metrics.get("degradation_rate"))

    print("-" * 50)
    print()

    detail = metrics.get("route_accuracy_detail")
    if detail and detail.get("total"):
        print("  --- Route Accuracy Detail ---")
        print(f"    Labeled traces  : {detail['total']}")
        print(f"    Correct         : {detail['correct']}")
        print(f"    Accuracy        : {detail['accuracy']:.2%}")
        mismatches = detail.get("mismatches") or []
        if mismatches:
            print(f"    Mismatches      : {len(mismatches)}")
            for m in mismatches[:10]:
                print(
                    f"      q={m['query'][:50]}  "
                    f"expected={m['expected']}  actual={m['actual']}"
                )
        print()
        confusion = detail.get("confusion") or {}
        if confusion:
            print("  --- Confusion Matrix ---")
            print(_render_confusion(confusion))
            print()

    print("=" * 64)


def _row(label: str, value: Any) -> None:
    if value is None:
        s = "N/A"
    elif isinstance(value, float):
        s = f"{value:.4f}"
    else:
        s = str(value)
    print(f"  {label:<28} {s:>18}")


def _render_confusion(confusion: dict[str, dict[str, int]]) -> str:
    if not confusion:
        return "  (empty)"
    labels = sorted(
        set(confusion) | {a for row in confusion.values() for a in row}
    )
    header = "    expected \\ actual | " + " | ".join(f"{l:>10}" for l in labels)
    sep = "    " + "-" * (len(header) - 4)
    lines = [header, sep]
    for exp in labels:
        row = confusion.get(exp, {})
        cells = [str(row.get(act, 0)).rjust(10) for act in labels]
        lines.append(f"    {exp:>16} | " + " | ".join(cells))
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# entrypoint
# ---------------------------------------------------------------------------

def main() -> None:
    traces = _load_traces(TRACES_DIR)
    labels = _load_labels(LABELS_PATH)

    route_detail = compute_route_accuracy(traces, labels)

    metrics: dict[str, Any] = {
        "trace_count": len(traces),
        "label_count": len(labels),
        "error_rate": compute_error_rate(traces),
        "latency_p50_ms": compute_latency_p50(traces),
        "latency_p95_ms": compute_latency_p95(traces),
        "tool_success_rate": compute_tool_success_rate(traces),
        "route_accuracy": route_detail.get("accuracy"),
        "route_accuracy_detail": route_detail,
        "fallback_rate": compute_fallback_rate(traces),
        "ttft_p50_ms": compute_ttft_p50(traces),
        "degradation_rate": compute_degradation_rate(traces),
    }

    print_report(metrics)


if __name__ == "__main__":
    main()
