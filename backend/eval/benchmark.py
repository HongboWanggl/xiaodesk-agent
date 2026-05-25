"""
Agent Evaluation Harness 命令行入口。

用法（需先启动后端 ``uvicorn backend.main:app``）::

    python -m backend.eval.benchmark --routing
    python -m backend.eval.benchmark --full
    python -m backend.eval.benchmark --full --stability --base-url http://127.0.0.1:8000
"""

from __future__ import annotations

import argparse
import logging
import sys
import time

from backend.eval.client import AgentEvalClient
from backend.eval.metrics import ScoreBreakdown, compute_overall_score
from backend.eval.report import write_reports
from backend.eval.runner import (
    EvalRunResult,
    run_full_eval,
    run_latency_eval,
    run_mcp_eval,
    run_quality_eval,
    run_routing_eval,
    run_self_awareness_eval,
    run_stability_eval,
)

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
_logger = logging.getLogger(__name__)


def _print_banner(score: ScoreBreakdown, result: EvalRunResult) -> None:
    route_acc = result.routing.accuracy if result.routing else 0.0
    avg_lat = result.latency.avg_ms if result.latency and result.latency.count else 0.0
    self_sc = result.self_awareness.score if result.self_awareness else 0.0
    mcp_line = "N/A (skipped)"
    if result.mcp and not result.mcp.skipped:
        mcp_line = f"{result.mcp.success_rate:.0%}"
    pref_line = "N/A"
    if result.preferences and result.preferences.total:
        pref_line = f"P={result.preferences.precision:.0%} R={result.preferences.recall:.0%} F1={result.preferences.f1:.0%}"
    token_line = "N/A"
    if result.tokens and result.tokens.request_count:
        token_line = f"{result.tokens.total_tokens} tokens ({result.tokens.avg_tokens_per_request:.0f}/req)"

    print()
    print("=" * 55)
    print("XiaoDesk Agent Evaluation Report")
    print("=" * 55)
    print(f"Routing Accuracy:  {route_acc:.1%}")
    print(f"Avg Latency:       {avg_lat:.0f}ms")
    print(f"Self-awareness:    {self_sc:.0%}")
    print(f"MCP Success:       {mcp_line}")
    print(f"Preference Extract: {pref_line}")
    print(f"Token Usage:       {token_line}")
    print(f"Overall Score:     {score.overall:.1f} ({score.grade})")
    print("=" * 55)
    print()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="XiaoDesk Agent Evaluation Harness（对接 /chat、/api/self、/api/tools）",
    )
    parser.add_argument(
        "--base-url",
        default="http://127.0.0.1:8000",
        help="FastAPI 基地址",
    )
    parser.add_argument("--timeout", type=float, default=120.0, help="单次请求超时（秒）")
    parser.add_argument("--retries", type=int, default=2, help="失败重试次数")
    parser.add_argument("--routing", action="store_true", help="仅路由评测")
    parser.add_argument("--latency", action="store_true", help="仅延迟评测")
    parser.add_argument("--quality", action="store_true", help="仅回答质量评测")
    parser.add_argument("--self", dest="self_eval", action="store_true", help="仅自我认知评测")
    parser.add_argument("--mcp", action="store_true", help="仅 MCP 工具评测")
    parser.add_argument("--stability", action="store_true", help="稳定性压力测试")
    parser.add_argument("--full", action="store_true", help="运行全部维度（不含 stability 除非加 --stability）")
    parser.add_argument("--stability-direct", type=int, default=100)
    parser.add_argument("--stability-rag", type=int, default=50)
    parser.add_argument("--stability-tool", type=int, default=20)
    parser.add_argument("--no-report", action="store_true", help="不写入 results/ 报告文件")
    parser.add_argument("--tag", help="报告文件名标签（默认时间戳）")
    args = parser.parse_args(argv)

    any_suite = (
        args.routing
        or args.latency
        or args.quality
        or args.self_eval
        or args.mcp
        or args.stability
        or args.full
    )
    if not any_suite:
        args.full = True

    client = AgentEvalClient(
        args.base_url,
        timeout_sec=args.timeout,
        retries=args.retries,
    )

    if not client.health_check():
        print(
            f"错误：无法连接后端 {args.base_url}，请先启动：\n"
            "  uvicorn backend.main:app --reload",
            file=sys.stderr,
        )
        return 1

    t0 = time.perf_counter()
    result = EvalRunResult(meta={"base_url": client.base_url})

    if args.full:
        result = run_full_eval(
            client,
            include_stability=args.stability,
            stability_direct=args.stability_direct,
            stability_rag=args.stability_rag,
            stability_tool=args.stability_tool,
        )
    else:
        if args.routing:
            live, local = run_routing_eval(client)
            result.routing = live
            result.routing_local = local
        if args.quality:
            result.quality = run_quality_eval(client)
        if args.latency:
            result.latency = run_latency_eval(client)
        if args.self_eval:
            result.self_awareness = run_self_awareness_eval(client)
        if args.mcp:
            result.mcp = run_mcp_eval(client)
        if args.stability:
            result.stability = run_stability_eval(
                client,
                direct_count=args.stability_direct,
                rag_count=args.stability_rag,
                tool_count=args.stability_tool,
            )

    result.wall_time_ms = (time.perf_counter() - t0) * 1000
    mcp_skipped = bool(result.mcp and result.mcp.skipped)
    score = compute_overall_score(
        result.routing,
        result.quality,
        result.latency,
        result.self_awareness,
        result.mcp,
        mcp_skipped=mcp_skipped,
    )

    _print_banner(score, result)

    if not args.no_report:
        json_p, md_p = write_reports(result, tag=args.tag)
        print(f"报告已写入:\n  {json_p}\n  {md_p}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
