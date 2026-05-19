"""
XiaoDesk Agent 能力测评脚本

用法:
    python eval_agent.py                          # 全部用例
    python eval_agent.py --dataset eval_dataset.json
    python eval_agent.py --judge                  # LLM 评分模式 (更准但慢)
    python eval_agent.py --output report.json     # 导出 JSON 报告

评分模式:
    keyword (默认) — 检查 expected_keywords 是否在回答中出现
    judge          — 用 DeepSeek/OpenAI 给回答打分 (1-10)

输出:
    终端 ASCII 表格 + 可选 JSON 报告
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path

import requests

# ---------------------------------------------------------------------------
# config
# ---------------------------------------------------------------------------
BASE_URL = os.getenv("XIAODESK_API", "http://127.0.0.1:8000")
TIMEOUT = 30  # seconds per request


# ---------------------------------------------------------------------------
# data structures
# ---------------------------------------------------------------------------
@dataclass
class Case:
    question: str
    expected_keywords: list[str] = field(default_factory=list)
    route: str = "RAG"


@dataclass
class Result:
    case: Case
    answer: str
    latency_ms: float
    score: float
    score_detail: str


# ---------------------------------------------------------------------------
# load dataset
# ---------------------------------------------------------------------------
def load_dataset(path: str) -> list[Case]:
    raw = json.loads(Path(path).read_text(encoding="utf-8"))
    return [Case(**item) for item in raw]


# ---------------------------------------------------------------------------
# call API
# ---------------------------------------------------------------------------
def call_chat(question: str) -> tuple[str, float]:
    t0 = time.perf_counter()
    resp = requests.post(
        f"{BASE_URL}/chat",
        json={"message": question},
        timeout=TIMEOUT,
    )
    latency = (time.perf_counter() - t0) * 1000
    if resp.status_code != 200:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:200]}")
    return resp.json()["answer"], latency


# ---------------------------------------------------------------------------
# keyword scorer
# ---------------------------------------------------------------------------
def score_keyword(answer: str, keywords: list[str]) -> float:
    if not keywords:
        return 1.0  # no keywords to check = pass
    lower = answer.lower()
    hits = sum(1 for kw in keywords if kw.lower() in lower)
    return hits / len(keywords)


# ---------------------------------------------------------------------------
# LLM-as-judge scorer
# ---------------------------------------------------------------------------
JUDGE_PROMPT = """你是一个评测裁判。根据以下标准给回答打分 (1-10)：

评分标准:
- 10: 完全准确，全面覆盖问题，表达清晰
- 7-9: 基本正确，有少量遗漏或表达问题
- 4-6: 部分正确，有明显缺失或偏差
- 1-3: 严重错误或答非所问

问题: {question}
回答: {answer}

请只输出一个 JSON: {{"score": <int 1-10>, "reason": "<一句话理由>"}}"""


def score_judge(question: str, answer: str) -> tuple[float, str]:
    """用 LLM 打分 (更准，取决于 API key 配置)"""
    # 复用 XiaoDesk 自己的 API 来做 judge —— 但为了避免循环，直接用 raw requests
    prompt = JUDGE_PROMPT.format(question=question, answer=answer)

    api_key = os.getenv("DEEPSEEK_API_KEY", "")
    if not api_key:
        api_key = os.getenv("OPENAI_API_KEY", "")
        base = "https://api.openai.com/v1/chat/completions"
        model = os.getenv("JUDGE_MODEL", "gpt-3.5-turbo")
    else:
        base = "https://api.deepseek.com/v1/chat/completions"
        model = os.getenv("JUDGE_MODEL", "deepseek-chat")

    if not api_key:
        raise RuntimeError("LLM judge 模式需要 DEEPSEEK_API_KEY 或 OPENAI_API_KEY")

    resp = requests.post(
        base,
        headers={"Authorization": f"Bearer {api_key}"},
        json={
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": 0,
        },
        timeout=30,
    )
    content = resp.json()["choices"][0]["message"]["content"]
    try:
        parsed = json.loads(content)
        return float(parsed["score"]) / 10, parsed.get("reason", "")
    except (json.JSONDecodeError, KeyError):
        return 0.5, f"parse failed: {content[:80]}"


# ---------------------------------------------------------------------------
# run evaluation
# ---------------------------------------------------------------------------
def run(cases: list[Case], use_judge: bool = False) -> list[Result]:
    results: list[Result] = []
    total = len(cases)

    for i, case in enumerate(cases, 1):
        q_preview = case.question[:50]
        print(f"[{i}/{total}] {q_preview}...", end=" ", flush=True)

        try:
            answer, latency = call_chat(case.question)

            if use_judge:
                score, detail = score_judge(case.question, answer)
            else:
                score = score_keyword(answer, case.expected_keywords)
                detail = f"keywords: {case.expected_keywords}"

            results.append(Result(
                case=case, answer=answer, latency_ms=latency,
                score=score, score_detail=detail,
            ))
            bar = score_bar(score)
            print(f"{bar} {score:.0%} ({latency:.0f}ms)")

        except Exception as exc:
            results.append(Result(
                case=case, answer=str(exc), latency_ms=0,
                score=0.0, score_detail=f"ERROR: {exc}",
            ))
            print(f"\u2718 ERROR: {exc}")

    return results


# ---------------------------------------------------------------------------
# report
# ---------------------------------------------------------------------------
def score_bar(score: float) -> str:
    n = round(score * 10)
    filled = "\u2588" * n
    empty = "\u2591" * (10 - n)
    return f"{filled}{empty}"


def print_table(results: list[Result]) -> None:
    print()
    print("=" * 75)
    print("XIAODESK AGENT EVALUATION RESULTS")
    print("=" * 75)

    for r in results:
        bar = score_bar(r.score)
        print(f"\n  Q: {r.case.question}")
        print(f"  A: {r.answer[:120]}{'...' if len(r.answer) > 120 else ''}")
        print(f"  Score: {bar} {r.score:.0%}  |  Latency: {r.latency_ms:.0f}ms")
        print(f"  Detail: {r.score_detail}")

    # summary
    scores = [r.score for r in results]
    latencies = [r.latency_ms for r in results if r.latency_ms > 0]
    passed = sum(1 for s in scores if s >= 0.5)

    print()
    print("-" * 75)
    print(f"  Total:      {len(results)}")
    print(f"  Passed:     {passed}/{len(results)}  (>50%)")
    print(f"  Avg Score:  {sum(scores)/len(scores):.0%}")
    print(f"  Avg Latency:{sum(latencies)/len(latencies):.0f}ms" if latencies else "  Avg Latency: N/A")
    print(f"  Min Latency:{min(latencies):.0f}ms" if latencies else "")
    print(f"  Max Latency:{max(latencies):.0f}ms" if latencies else "")
    print("-" * 75)


def save_json(results: list[Result], path: str) -> None:
    data = [
        {
            "question": r.case.question,
            "expected_route": r.case.route,
            "answer": r.answer[:500],
            "score": r.score,
            "latency_ms": r.latency_ms,
            "detail": r.score_detail,
        }
        for r in results
    ]
    Path(path).write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\n  Report saved to: {path}")


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------
def main():
    parser = argparse.ArgumentParser(description="XiaoDesk Agent Evaluation")
    parser.add_argument("--dataset", default="eval_dataset.json", help="测试集路径")
    parser.add_argument("--judge", action="store_true", help="使用 LLM-as-judge 打分")
    parser.add_argument("--output", help="导出 JSON 报告路径")
    args = parser.parse_args()

    if not Path(args.dataset).exists():
        print(f"Dataset not found: {args.dataset}")
        print("Create one with format: [{\"question\": \"...\", \"expected_keywords\": [...], \"route\": \"RAG\"}]")
        sys.exit(1)

    cases = load_dataset(args.dataset)
    print(f"Loaded {len(cases)} test cases from {args.dataset}")
    print(f"Target: {BASE_URL}")
    print()

    results = run(cases, use_judge=args.judge)
    print_table(results)

    if args.output:
        save_json(results, args.output)


if __name__ == "__main__":
    main()
