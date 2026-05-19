"""
选择性 RAG 路由评测。

用法（仓库根目录）:
    python -m backend.eval.run_eval
    python -m backend.eval.run_eval --dataset backend/eval/routing_dataset.json
    python -m backend.eval.run_eval --live   # 含端到端延迟（需 LLM / 向量库）

输出:
    - routing accuracy：规则路由与期望一致比例
    - avg latency：--live 时 ChatService 端到端平均耗时
    - rag hit rate：HYBRID 用例中 top1 >= 阈值且走 RAG 的比例
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path

from backend.chat.query_router import QueryRouter
from backend.rag.config import RAGConfig
from backend.rag.pipeline import get_rag_pipeline


@dataclass
class RoutingCase:
    question: str
    expected_route: str


@dataclass
class EvalMetrics:
    routing_accuracy: float
    avg_latency_ms: float | None
    rag_hit_rate: float | None
    total: int
    routing_correct: int
    hybrid_total: int
    hybrid_rag_hits: int


def load_dataset(path: Path) -> list[RoutingCase]:
    raw = json.loads(path.read_text(encoding="utf-8"))
    return [
        RoutingCase(
            question=item["question"],
            expected_route=str(item["expected_route"]).lower(),
        )
        for item in raw
    ]


def eval_routing(cases: list[RoutingCase]) -> tuple[int, list[tuple[RoutingCase, str]]]:
    correct = 0
    rows: list[tuple[RoutingCase, str]] = []
    for case in cases:
        predicted = QueryRouter.classify(case.question).value
        rows.append((case, predicted))
        if predicted == case.expected_route:
            correct += 1
    return correct, rows


def eval_hybrid_rag_hit(cases: list[RoutingCase]) -> tuple[int, int]:
    """对期望 hybrid 的用例，测量选择性检索是否命中 RAG。"""
    hybrid_cases = [c for c in cases if c.expected_route == "hybrid"]
    if not hybrid_cases:
        return 0, 0

    try:
        pipeline = get_rag_pipeline()
    except Exception:
        return 0, len(hybrid_cases)

    hits = 0
    for case in hybrid_cases:
        try:
            result = pipeline.query_selective_hybrid(case.question)
            if result.rag_hit:
                hits += 1
        except Exception:
            pass
    return hits, len(hybrid_cases)


async def eval_live_latency(cases: list[RoutingCase]) -> float | None:
    from backend.chat.chat_service import get_chat_service

    svc = get_chat_service()
    latencies: list[float] = []
    for case in cases[:3]:
        try:
            result = await svc.ask(case.question)
            latencies.append(result.latency_ms)
        except Exception:
            pass
    if not latencies:
        return None
    return sum(latencies) / len(latencies)


def run_eval(
    dataset_path: Path,
    *,
    live: bool = False,
    live_sample: int = 3,
) -> EvalMetrics:
    cases = load_dataset(dataset_path)
    routing_correct, _rows = eval_routing(cases)
    routing_accuracy = routing_correct / len(cases) if cases else 0.0

    hybrid_hits, hybrid_total = eval_hybrid_rag_hit(cases)
    rag_hit_rate = hybrid_hits / hybrid_total if hybrid_total else None

    avg_latency: float | None = None
    if live and cases:
        sample = cases[:live_sample]

        async def _run() -> float | None:
            from backend.chat.chat_service import get_chat_service

            svc = get_chat_service()
            latencies: list[float] = []
            for case in sample:
                try:
                    result = await svc.ask(case.question)
                    latencies.append(result.latency_ms)
                except Exception:
                    pass
            return sum(latencies) / len(latencies) if latencies else None

        avg_latency = asyncio.run(_run())

    return EvalMetrics(
        routing_accuracy=routing_accuracy,
        avg_latency_ms=avg_latency,
        rag_hit_rate=rag_hit_rate,
        total=len(cases),
        routing_correct=routing_correct,
        hybrid_total=hybrid_total,
        hybrid_rag_hits=hybrid_hits,
    )


def print_report(metrics: EvalMetrics, config: RAGConfig) -> None:
    print()
    print("=" * 60)
    print("XiaoDesk Selective RAG Eval")
    print("=" * 60)
    print(f"  routing accuracy : {metrics.routing_accuracy:.1%} "
          f"({metrics.routing_correct}/{metrics.total})")
    if metrics.rag_hit_rate is not None:
        print(
            f"  rag hit rate     : {metrics.rag_hit_rate:.1%} "
            f"({metrics.hybrid_rag_hits}/{metrics.hybrid_total} hybrid, "
            f"threshold={config.HYBRID_RELEVANCE_THRESHOLD})"
        )
    else:
        print("  rag hit rate     : N/A (no hybrid cases)")
    if metrics.avg_latency_ms is not None:
        print(f"  avg latency      : {metrics.avg_latency_ms:.0f} ms (--live sample)")
    else:
        print("  avg latency      : N/A (use --live)")
    print("=" * 60)


def main() -> None:
    parser = argparse.ArgumentParser(description="XiaoDesk selective RAG evaluation")
    parser.add_argument(
        "--dataset",
        default=str(Path(__file__).with_name("routing_dataset.json")),
        help="路由评测集 JSON",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="抽样调用 ChatService 测量端到端延迟",
    )
    args = parser.parse_args()

    dataset_path = Path(args.dataset)
    if not dataset_path.is_file():
        print(f"Dataset not found: {dataset_path}", file=sys.stderr)
        sys.exit(1)

    t0 = time.perf_counter()
    metrics = run_eval(dataset_path, live=args.live)
    elapsed = (time.perf_counter() - t0) * 1000

    print_report(metrics, RAGConfig())
    print(f"  eval wall time   : {elapsed:.0f} ms")


if __name__ == "__main__":
    main()
