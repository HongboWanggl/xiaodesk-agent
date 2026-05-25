# Agent Runtime Evaluation — MVP Architecture (Fixed)

> **目标**: 简历展示项目。为 AI Agent 提供运行时数据采集 + 离线指标计算。
> **原则**: 极简设计，JSON 文件持久化，一个脚本出报告。无异步管道，无 DAG，无版本化。
> **技术栈**: Python 3.11+, Pydantic v2, JSON
>
> **本版修复**: 已解决风险评审中 3 个 CRITICAL + 5 个 HIGH 风险，对齐现有代码库实际 API。

---

## 1. 项目概述

为一个支持路由、工具调用、知识检索、回答生成的 AI Agent，实现 **7 项核心质量指标**的自动采集与离线计算。

### 实现的 7 个指标

| # | 指标 | 含义 | 是否需要标注数据 |
|---|------|------|-----------------|
| 1 | `error_rate` | 请求失败比例 | 否 |
| 2 | `latency_p50` / `latency_p95` | 端到端延迟分位数 | 否 |
| 3 | `tool_success_rate` | 工具调用成功率 | 否 |
| 4 | `route_accuracy` | 路由决策准确率 | **是** (`routing_labels.json`) |
| 5 | `fallback_rate` | 兜底/降级触发比例 | 否 |
| 6 | `ttft_p50` | 首字延迟中位数 | 否（当前协议无 TTFT，固定为 N/A） |
| 7 | `degradation_rate` | 整体降级响应比例 | 否 |

### 技术栈

- **Python 3.11+** — 运行时采集 + 离线计算脚本
- **Pydantic v2** — `RuntimeTrace` 数据模型（所有字段内嵌，单文件序列化）
- **JSON** — trace 持久化（一个请求一个文件）+ 路由标注数据

---

## 2. 目录结构

仅列出需要**新建或修改**的文件：

```
backend/
├── trace/                              # ★ 新建: 数据模型 + 采集器
│   ├── __init__.py
│   ├── schema.py                       # RuntimeTrace 及所有 Stage 模型
│   └── collector.py                    # TraceCollector — 请求内构建 trace
│
├── chat/                               # ♻ 修改 2 处（非 3 处）
│   ├── chat_service.py                 # ask() 中创建 collector + 埋点
│   └── agent_tool_loop.py              # 函数签名追加 collector 可选参数
│   # query_router.py 不修改 —— 复用现有 QueryRoute 枚举
│
├── eval/                               # ♻ 扩展: 新增 trace→metrics 适配层
│   ├── compute_metrics.py              # ★ 新建: 读取 traces/ + routing_labels.json，打印报告
│   └── routing_labels.json             # ★ 新建: 路由标注（约 20–30 条）
│   # metrics.py 不修改 —— 复用现有 _percentile / compute_routing_metrics
│
└── traces/                             # ★ 新建: trace 文件存储目录
    └── {trace_id}.json                 # 每个请求一个文件
```

**不需要新建或修改的文件**: `mcp/`, `rag/`, `memory/`, `self_awareness/`, `skills/`, `api/`, `analytics/`, `regret/`, `eval/metrics.py`, `eval/runner.py`, `eval/client.py`（这些与 MVP 无关；metrics.py 仅被 import 复用）。

**变更说明**（对比原始 MVP 设计）:
- `query_router.py` 不再修改 — 直接复用现有 `QueryRoute` 枚举和 `QueryRouter.classify()` 方法。
- `eval/` 目录从 "新建" 变为 "扩展" — 复用现有 `metrics.py` 的核心算法函数。
- `chat/` 修改点从 3 处减为 2 处。

---

## 3. 数据模型

所有数据内嵌在一个 `RuntimeTrace` 中，单文件序列化。

### 关键设计决策（已修复）

- **复用现有 `QueryRoute` 枚举**，不创建新的 `RouteDecision`。`RouteStage.decision` 使用 `str` 类型存储 `QueryRoute.value`。
- **重命名 `ToolCallRecord` → `ToolCallTraceRecord`**，避免与 [response_contract.py](../backend/chat/response_contract.py#L28) 中现有的 `ToolCallRecord`（字段为 `tool_name`/`input`/`output`）冲突。

### 3.1 `RuntimeTrace`（顶层）

```python
# backend/trace/schema.py

from pydantic import BaseModel, Field
from uuid import uuid4
from datetime import datetime, timezone
from enum import StrEnum
from typing import Optional


class TraceStatus(StrEnum):
    SUCCESS = "success"
    DEGRADED = "degraded"
    ERROR = "error"


# ── Stage Models ──

class RouteStage(BaseModel):
    decision: str                              # QueryRoute.value，如 "rag" / "agent"
    confidence: float                          # 0.0–1.0
    fallback_triggered: bool = False


class ToolCallTraceRecord(BaseModel):
    """Trace 专用的工具调用记录（与 response_contract.ToolCallRecord 字段不同）。"""
    tool_name: str
    is_error: bool = False
    is_degraded: bool = False


class ToolExecutionStage(BaseModel):
    tool_calls: list[ToolCallTraceRecord] = []
    success_count: int = 0
    error_count: int = 0
    degraded_count: int = 0

    # 指标语义说明:
    # - tool_success_rate = success_count / (success + error + degraded)
    #   即：只有严格无降级、无错误的调用算成功。
    # - 若需将 degraded 算作成功，改为 (success + degraded) / total


class ResponseStage(BaseModel):
    answer: str = ""
    is_degraded: bool = False
    time_to_first_token_ms: float = 0.0       # 当前协议无 TTFT，MVP 阶段固定为 0
    tokens_per_second: float = 0.0
    input_tokens: int = 0
    output_tokens: int = 0


# ── Top-Level Trace ──

class RuntimeTrace(BaseModel):
    trace_id: str = Field(default_factory=lambda: str(uuid4()))
    session_id: str = ""
    query: str
    created_at: str = Field(
        default_factory=lambda: datetime.now(timezone.utc).isoformat()
    )

    # ── 内嵌 Stage 数据 ──
    route: Optional[RouteStage] = None
    tools: Optional[ToolExecutionStage] = None
    response: Optional[ResponseStage] = None

    # ── 端到端 ──
    total_latency_ms: float = 0.0
    final_status: TraceStatus = TraceStatus.SUCCESS
    error_message: str = ""
```

**设计决策**:

- `created_at` 用 ISO 8601 字符串而非 `datetime` 对象，确保 JSON 序列化无需额外配置。加载时通过防御性 `datetime.fromisoformat()` 解析。MVP 阶段改为 `datetime` + `model_dump_json()` 原生序列化成本极低，但当前保持极简。
- Stage 字段直接用 `Optional[StageModel]` 而非列表/字典：DIRECT 路由不会有 `tools`；简单查询不会有 `tools`。
- `ToolExecutionStage` 同时记录明细（`tool_calls[]`）和汇总（`success_count` 等），计算指标时直接用汇总字段。
- 只保留计算 7 个指标必需的字段，不加任何冗余。

---

## 4. 运行时采集流程

### 4.1 TraceCollector

```python
# backend/trace/collector.py

import asyncio
import json
import time
from pathlib import Path

from backend.chat.query_router import QueryRoute
from backend.trace.schema import (
    RuntimeTrace, RouteStage, ToolExecutionStage,
    ToolCallTraceRecord, ResponseStage, TraceStatus,
)

TRACES_DIR = Path(__file__).resolve().parent.parent / "traces"


class TraceCollector:
    """每个请求创建一个实例。收集阶段数据，最后保存为 JSON。"""

    def __init__(self, query: str, session_id: str = "") -> None:
        self.trace = RuntimeTrace(query=query, session_id=session_id)
        self._start = time.perf_counter()
        self._path = TRACES_DIR / f"{self.trace.trace_id}.json"
        self._write_pending()          # ★ R-MVP-06: 先占位，防崩溃丢数据

    def _write_pending(self) -> None:
        """写入 pending 状态占位文件，确保崩溃后仍可识别该请求发生过。"""
        TRACES_DIR.mkdir(parents=True, exist_ok=True)
        self.trace.final_status = TraceStatus.ERROR
        self.trace.error_message = "trace pending (collector crashed before finalize)"
        self._path.write_text(
            self.trace.model_dump_json(indent=2), encoding="utf-8"
        )

    # ── 各阶段记录方法 ──

    def record_route(self, decision: QueryRoute, confidence: float,
                     fallback: bool = False) -> None:
        """记录路由决策。

        Args:
            decision: QueryRoute 枚举值（复用现有 query_router.QueryRoute）
            confidence: 置信度，必须在 0.0–1.0 范围内
            fallback: 是否触发了兜底/降级路由

        Raises:
            ValueError: 若 confidence 不在 [0.0, 1.0] 范围
        """
        if not (0.0 <= confidence <= 1.0):
            raise ValueError(f"confidence must be 0.0-1.0, got {confidence}")
        self.trace.route = RouteStage(
            decision=decision.value,
            confidence=confidence,
            fallback_triggered=fallback,
        )

    def record_tool_call(self, tool_name: str, is_error: bool,
                         is_degraded: bool = False) -> None:
        if self.trace.tools is None:
            self.trace.tools = ToolExecutionStage()
        ts = self.trace.tools
        ts.tool_calls.append(ToolCallTraceRecord(
            tool_name=tool_name, is_error=is_error, is_degraded=is_degraded,
        ))
        if is_error:
            ts.error_count += 1
        elif is_degraded:
            ts.degraded_count += 1
        else:
            ts.success_count += 1

    def record_response(self, answer: str, ttft_ms: float, tps: float,
                        input_tokens: int, output_tokens: int,
                        is_degraded: bool = False) -> None:
        self.trace.response = ResponseStage(
            answer=answer,
            time_to_first_token_ms=ttft_ms,
            tokens_per_second=tps,
            input_tokens=input_tokens,
            output_tokens=output_tokens,
            is_degraded=is_degraded,
        )

    # ── 结束 & 保存 ──

    def finalize(self, status: TraceStatus,
                 error_message: str = "") -> RuntimeTrace:
        self.trace.total_latency_ms = (time.perf_counter() - self._start) * 1000
        self.trace.final_status = status
        self.trace.error_message = error_message
        return self.trace

    def save(self) -> Path:
        """同步保存 —— 原子写入覆盖 pending 文件。

        先写 .tmp 再 rename，保证写入过程中不会读到半截文件。
        """
        tmp_path = self._path.with_suffix(".tmp")
        tmp_path.write_text(
            self.trace.model_dump_json(indent=2), encoding="utf-8"
        )
        tmp_path.replace(self._path)        # 同分区内原子 rename
        return self._path

    async def async_save(self) -> Path:
        """异步保存 —— 将磁盘 I/O 放到线程池，避免阻塞 event loop。

        chat_service.py 的 async def ask() 中应使用此方法。
        """
        TRACES_DIR.mkdir(parents=True, exist_ok=True)
        content = self.trace.model_dump_json(indent=2)
        path = self._path
        tmp_path = path.with_suffix(".tmp")

        async def _write() -> None:
            tmp_path.write_text(content, encoding="utf-8")
            tmp_path.replace(path)

        await asyncio.to_thread(_write)
        return path
```

**修复要点**:

| 修复项 | 风险编号 | 说明 |
|--------|---------|------|
| `record_route` 接受 `QueryRoute` 枚举 | R-MVP-01, R-MVP-14 | 复用现有类型，入口校验 confidence 范围 |
| `__init__` 中 `_write_pending()` | R-MVP-06 | 崩溃后仍可识别 pending trace |
| `save()` 使用 `.tmp` + `rename` | R-MVP-11 | 原子写入，防半截文件 |
| `async_save()` 使用 `asyncio.to_thread` | R-MVP-05 | 不阻塞 event loop |
| `TRACES_DIR` 使用 `__file__` 解析 | R-MVP-08 | 从任意目录运行均正确 |

### 4.2 chat_service.py 埋点

埋点位置为 `ChatService.ask()` 方法（实际方法名，非原始设计中的 `send_message()`）。

```python
# backend/chat/chat_service.py (关键修改片段)

import asyncio
import logging

from backend.chat import rag_gateway
from backend.chat.query_router import QueryRoute, QueryRouter
from backend.chat.response_contract import build_fallback_response
from backend.constants import RAG_QUERY_FALLBACK_MESSAGE
from backend.trace.collector import TraceCollector
from backend.trace.schema import TraceStatus

_logger = logging.getLogger(__name__)


class ChatService:

    async def ask(self, message: str, session_id: str | None = None) -> ChatResult:
        text = (message or "").strip()
        sid = (session_id or DEFAULT_CHAT_SESSION_ID).strip()
        collector = TraceCollector(query=text, session_id=sid)

        if not text:
            resp = build_fallback_response(
                RAG_QUERY_FALLBACK_MESSAGE,
                route=QueryRoute.DIRECT.value,
            )
            collector.record_route(QueryRoute.DIRECT, confidence=1.0, fallback=True)
            collector.finalize(TraceStatus.DEGRADED, "empty query")
            await collector.async_save()
            return ChatResult(response=resp)

        try:
            # ── 1. ROUTING ──
            route = QueryRouter.classify(text)
            # 规则路由：匹配强度可粗略映射为 confidence
            # 无 fallback 概念（规则路由不会降级），固定 False
            collector.record_route(
                decision=route,          # QueryRoute 枚举
                confidence=1.0,          # 规则路由固定 1.0；未来加 LLM 路由时可改
                fallback=False,
            )

            # ── 2. 执行路由 ──
            # ... (hot_history, warm_facts, memory_ctx, self_awareness 等)
            gw = await asyncio.to_thread(
                rag_gateway.execute,
                text,
                route,
                self_awareness=self_awareness,
                memory=memory_ctx,
            )

            result = ChatResult(response=gw.response, rag_hit=gw.rag_hit)

            # ── 3. RESPONSE ──
            is_degraded = False
            if gw.response.metadata and gw.response.metadata.rag_hit is False:
                is_degraded = True  # 期望 RAG 但未命中 → 降级

            collector.record_response(
                answer=gw.response.answer,
                ttft_ms=0.0,                     # ★ 已知限制：当前协议无 TTFT
                tps=0.0,                         # ★ 已知限制：当前协议无 TPS
                input_tokens=0,
                output_tokens=0,
                is_degraded=is_degraded,
            )

            # ── 4. FINALIZE ──
            collector.finalize(
                TraceStatus.DEGRADED if is_degraded else TraceStatus.SUCCESS
            )
            await collector.async_save()

            # ... (原有 memory append / extract 逻辑不变)

            return result

        except Exception as exc:
            _logger.exception("ChatService.ask failed")
            collector.finalize(TraceStatus.ERROR, error_message=str(exc))
            await collector.async_save()
            raise
```

### 4.3 agent_tool_loop.py 埋点

`run_tool_loop()` 是独立函数（非类方法），通过新增可选参数 `collector` 注入。

```python
# backend/chat/agent_tool_loop.py (关键修改片段)

from __future__ import annotations

from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.trace.collector import TraceCollector


def run_tool_loop(
    llm_with_tools: BaseChatModel,
    messages: list[BaseMessage],
    tools: list[Any],
    *,
    max_rounds: int = 3,
    final_nudge: str = _FINAL_NUDGE,
    collector: TraceCollector | None = None,    # ★ 新增可选参数
) -> tuple[str, list[ToolCallRecord]]:
    """
    执行完整 tool use → observation → reasoning 闭环。

    Args:
        collector: 可选的 TraceCollector，用于记录每次工具调用的成败。
                   默认 None 保证不埋点时行为不变（向后兼容）。
    """
    # ... (原有逻辑)
```

在工具执行的内部辅助函数中记录：

```python
# 在 _run_tool_call_dict() 和 _execute_parsed() 的调用处，
# 通过闭包或参数传递 collector 进行记录：

def _run_tool_call_dict(
    tc: dict[str, Any], collector: TraceCollector | None = None
) -> ToolCallRecord:
    name = str(tc.get("name", "")).strip()
    args = tc.get("args") or {}
    if not isinstance(args, dict):
        args = {}
    try:
        output = execute_tool(name, args)
        if collector:
            collector.record_tool_call(tool_name=name, is_error=False)
        return ToolCallRecord(tool_name=name, input=args, output=output)
    except Exception:
        if collector:
            collector.record_tool_call(tool_name=name, is_error=True)
        raise
```

**埋点总结**: 只需在 **2 个文件** 添加少量代码：
1. `chat_service.py` — `ask()` 中创建 collector + 记录路由 + 记录响应 + finalize/async_save
2. `agent_tool_loop.py` — 函数签名追加 `collector` 可选参数 + 工具执行处 `record_tool_call()`

---

## 5. 指标计算脚本

### 5.1 输入

```
backend/traces/                   # 所有 trace JSON 文件
backend/eval/routing_labels.json  # 路由标注数据
```

### 5.2 routing_labels.json 格式

```json
[
  {
    "query": "帮我创建一个 git 分支",
    "expected_route": "mcp_tool"
  },
  {
    "query": "什么是 RAG",
    "expected_route": "rag"
  },
  {
    "query": "现在几点",
    "expected_route": "direct"
  },
  {
    "query": "帮我分析一下这个模块的性能瓶颈",
    "expected_route": "hybrid"
  }
]
```

### 5.3 输出

终端打印的文本报告（见第 6 章）。

### 5.4 compute_metrics.py 完整脚本

```python
# backend/eval/compute_metrics.py
"""离线指标计算脚本。读取 traces/ + routing_labels.json，打印报告。

用法:
    python -m backend.eval.compute_metrics

复用现有 backend/eval/metrics.py 的核心算法函数（_percentile, compute_routing_metrics），
避免两份不同的 percentile / 路由匹配实现。
"""

import json
import re
from datetime import datetime, timezone
from pathlib import Path
from collections import Counter

from backend.eval.metrics import compute_routing_metrics, _percentile

# ── 路径：基于脚本文件位置，避免 cwd 依赖 ──
_PROJECT_ROOT = Path(__file__).resolve().parent.parent   # eval/ → backend/
TRACES_DIR = _PROJECT_ROOT / "traces"
LABELS_PATH = Path(__file__).resolve().parent / "routing_labels.json"

MAX_TRACES = 5000  # MVP 硬上限，防 OOM


# ── 查询归一化 ──

def _normalize_query(q: str) -> str:
    """归一化查询文本，消除空格/标点/大小写差异。"""
    q = q.strip().lower()
    q = re.sub(r'\s+', ' ', q)               # 合并连续空白
    q = re.sub(r'[，。！？、；：""''「」【】《》（）—…]', '', q)  # 去除中文标点
    return q


# ── 加载 ──

def load_traces(since: str | None = None) -> list[dict]:
    """加载所有 trace JSON 文件，返回 dict 列表。

    Args:
        since: ISO 日期前缀过滤（如 "2026-05-20"），仅加载该日期及之后的 trace。
    """
    files = sorted(TRACES_DIR.glob("*.json"))
    if since:
        files = [f for f in files if f.stem >= since]
    traces = []
    for f in files[-MAX_TRACES:]:            # 只取最近 N 条
        try:
            traces.append(json.loads(f.read_text(encoding="utf-8")))
        except (json.JSONDecodeError, OSError):
            continue
    return traces


def load_labels() -> dict[str, str]:
    """加载路由标注，返回 {normalized_query: expected_route} 映射。"""
    labels = {}
    raw = json.loads(LABELS_PATH.read_text(encoding="utf-8"))
    for item in raw:
        key = _normalize_query(item["query"])
        labels[key] = item["expected_route"]
    return labels


def _parse_created_at(trace: dict) -> datetime:
    """防御性解析 created_at，避免非法值导致脚本崩溃。"""
    try:
        return datetime.fromisoformat(trace.get("created_at", ""))
    except (ValueError, TypeError):
        return datetime.min.replace(tzinfo=timezone.utc)


# ── 计算 ──

def compute(traces: list[dict], labels: dict[str, str]) -> dict:
    """计算全部 7 个指标，返回结果字典。"""
    n = len(traces)

    # ── 1. error_rate ──
    # pending 状态的 trace（崩溃丢失）不计入 error 分母，单独统计为 lost
    errors = [
        t for t in traces
        if t["final_status"] == "error"
        and not (t.get("error_message", "") or "").startswith("trace pending")
    ]
    lost = [
        t for t in traces
        if t["final_status"] == "error"
        and (t.get("error_message", "") or "").startswith("trace pending")
    ]
    error_rate = len(errors) / n if n > 0 else 0.0

    # ── 2. latency_p50 / latency_p95 ──
    latencies = sorted(
        t["total_latency_ms"] for t in traces
        if t.get("total_latency_ms", 0) > 0
    )
    latency_p50 = _percentile(latencies, 50) if latencies else None
    latency_p95 = _percentile(latencies, 95) if latencies else None

    # ── 3. tool_success_rate ──
    tool_traces = [t for t in traces if t.get("tools")]
    total_calls = sum(
        t["tools"]["success_count"] + t["tools"]["error_count"]
        + t["tools"]["degraded_count"]
        for t in tool_traces
    )
    success_calls = sum(t["tools"]["success_count"] for t in tool_traces)
    tool_success_rate = success_calls / total_calls if total_calls > 0 else None

    # ── 4. route_accuracy (复用现有 compute_routing_metrics) ──
    label_hits = 0       # 标注命中数
    route_cases: list[tuple[str, str, str]] = []
    for t in traces:
        if not t.get("route"):
            continue
        normalized = _normalize_query(t.get("query", ""))
        if normalized in labels:
            label_hits += 1
            route_cases.append((
                t.get("query", "")[:120],
                labels[normalized],
                t["route"]["decision"],
            ))
    total_labeled = len(labels)

    if route_cases:
        routing = compute_routing_metrics(route_cases)
        route_accuracy = routing.accuracy
    else:
        route_accuracy = None

    # ── 5. fallback_rate ──
    routed = [t for t in traces if t.get("route")]
    fallbacks = [t for t in routed if t["route"]["fallback_triggered"]]
    fallback_rate = len(fallbacks) / len(routed) if routed else None

    # ── 6. ttft_p50 ──
    ttfts = sorted(
        t["response"]["time_to_first_token_ms"]
        for t in traces
        if t.get("response") and t["response"].get("time_to_first_token_ms", 0) > 0
    )
    ttft_p50 = _percentile(ttfts, 50) if ttfts else None

    # ── 7. degradation_rate ──
    degraded = [t for t in traces if t["final_status"] == "degraded"]
    degradation_rate = len(degraded) / n if n > 0 else 0.0

    return {
        "total_traces": n,
        "lost_traces": len(lost),
        "error_rate": error_rate,
        "latency_p50_ms": latency_p50,
        "latency_p95_ms": latency_p95,
        "tool_success_rate": tool_success_rate,
        "route_accuracy": route_accuracy,
        "labeled_total": total_labeled,
        "labeled_matched": label_hits,
        "fallback_rate": fallback_rate,
        "ttft_p50_ms": ttft_p50,
        "degradation_rate": degradation_rate,
    }


# ── 报告 ──

def print_report(metrics: dict) -> None:
    """打印人类可读报告。"""
    print()
    print("=" * 62)
    print("  Agent Runtime Evaluation Report")
    print("=" * 62)
    print(f"  Total traces processed : {metrics['total_traces']}")
    if metrics["lost_traces"] > 0:
        print(f"  Lost (pending) traces  : {metrics['lost_traces']}")
    print()

    print(f"  {'Metric':<30} {'Value':>14}   {'Status':<8}")
    print(f"  {'-'*30} {'-'*14}   {'-'*8}")

    def row(name: str, value, fmt: str = ".2%", good=None, warn=None):
        if value is None:
            formatted = "N/A"
            status = "⚠ NO DATA"
        else:
            if good is not None and value >= good:
                status = "✓ OK"
            elif warn is not None and value >= warn:
                status = "⚠ WARN"
            else:
                status = ""
            formatted = f"{value:{fmt}}" if fmt else str(value)
        print(f"  {name:<30} {formatted:>14}   {status}")

    row("error_rate",               metrics["error_rate"],                good=0.02, warn=0.05)
    row("latency_p50_ms",           metrics["latency_p50_ms"],            fmt=".0f")
    row("latency_p95_ms",           metrics["latency_p95_ms"],            fmt=".0f")
    row("tool_success_rate",        metrics["tool_success_rate"],         good=0.95, warn=0.85)
    row("route_accuracy",           metrics["route_accuracy"],            good=0.90, warn=0.75)
    row("fallback_rate",            metrics["fallback_rate"],             good=0.05, warn=0.15)
    row("ttft_p50_ms",              metrics["ttft_p50_ms"],               fmt=".0f")
    row("degradation_rate",         metrics["degradation_rate"],          good=0.05, warn=0.10)

    print(f"  {'-'*30} {'-'*14}   {'-'*8}")
    print()
    print(f"  Annotation coverage: {metrics['labeled_total']} labels, "
          f"{metrics['labeled_matched']} matched "
          f"({metrics['labeled_matched'] / max(metrics['labeled_total'], 1) * 100:.1f}%)")
    print("=" * 62)
    print()


if __name__ == "__main__":
    traces = load_traces()
    labels = load_labels()
    metrics = compute(traces, labels)
    print_report(metrics)
```

**修复要点**:

| 修复项 | 风险编号 | 说明 |
|--------|---------|------|
| 复用 `_percentile` / `compute_routing_metrics` | R-MVP-03 | 与现有 eval 体系指标一致 |
| 归一化匹配 `_normalize_query()` | R-MVP-04 | 消除空格/标点/大小写差异 |
| 除零返回 `None` 而非 1.0 | R-MVP-07 | 报告中显示 "N/A" 而非虚高的 100% |
| `_PROJECT_ROOT` 基于 `__file__` | R-MVP-08 | 从任意目录运行均正确 |
| `_parse_created_at()` 防御性解析 | R-MVP-12 | 非法值不导致脚本崩溃 |
| pending trace 单独统计 `lost_traces` | R-MVP-06 | 区分"没请求"和"请求已发生但崩溃" |
| 标注命中率统计 | R-MVP-04 | 报告中显示 label hit/miss，数据质量可见 |
| `MAX_TRACES = 5000` | R-MVP-09 | MVP 硬上限，防 OOM（已知限制） |

**已知限制（MVP 不修复，面试时主动说明）**:

| 限制 | 风险编号 | 面试话术 |
|------|---------|---------|
| JSON 文件无限增长 | R-MVP-09 | 已加 `MAX_TRACES` 硬上限。生产化时切换 SQLite（项目已有 `sqlite_store.py` 可复用模式） |
| `created_at` 用字符串 | R-MVP-12 | 为了一行 `model_dump_json()` 完成序列化。加载时已加防御性解析。不影响 7 个核心指标 |
| 阈值硬编码 | R-MVP-13 | MVP 4 天交付取舍。生产化时移到配置文件（项目已有 config 加载模式可复用） |
| TTFT 固定为 0 | — | 当前 `AgentResponse` 协议不含 streaming TTFT，需 LLM provider 层改造 |

---

## 6. 示例报告输出

运行 `python -m backend.eval.compute_metrics` 后终端输出：

```
==============================================================
  Agent Runtime Evaluation Report
==============================================================
  Total traces processed : 200
  Lost (pending) traces  : 3

  Metric                             Value   Status
  ------------------------------    ------   --------
  error_rate                        1.50%   ✓ OK
  latency_p50_ms                     1240
  latency_p95_ms                     3820
  tool_success_rate                 96.30%   ✓ OK
  route_accuracy                    88.50%   ⚠ WARN
  fallback_rate                      3.00%   ✓ OK
  ttft_p50_ms                         N/A    ⚠ NO DATA
  degradation_rate                   2.00%   ✓ OK
  ------------------------------    ------   --------

  Annotation coverage: 25 labels, 20 matched (80.0%)
==============================================================
```

**阈值说明**:
- `✓ OK`: 指标在健康范围内
- `⚠ WARN`: 指标偏离，建议关注
- `⚠ NO DATA`: 无有效数据（如无工具调用、无标注命中、无 TTFT）
- 无标记: 纯数值指标（延迟等），由人工判断
- 阈值硬编码在 `row()` 调用中（MVP 取舍），一目了然

**标注命中率**: 底部一行显示标注覆盖率。上例中 25 条标注有 20 条匹配到 trace，命中率 80%——面试时可据此说明数据质量的置信度。

---

## 7. 实施方案（4 天）——已按风险评审调整

### Day 1 — 数据模型 + 采集器（含 API 对齐）

1. 通读现有代码关键文件：`chat_service.py`（`ask()` 方法）、`query_router.py`（`QueryRoute` / `QueryRouter.classify()`）、`response_contract.py`（`AgentResponse` / `ToolCallRecord`）、`agent_tool_loop.py`（`run_tool_loop()` 函数签名）
2. 创建 `backend/trace/__init__.py`
3. 创建 `backend/trace/schema.py` — 定义 `RuntimeTrace`、`RouteStage`、`ToolExecutionStage`、`ResponseStage`、`ToolCallTraceRecord`、`TraceStatus`
   - 复用 `backend.chat.query_router.QueryRoute`，不创建新枚举
   - 避免与 `response_contract.ToolCallRecord` 命名冲突
4. 创建 `backend/trace/collector.py` — 实现 `TraceCollector` 类
   - `__init__` 中立即 `_write_pending()`（R-MVP-06）
   - `record_route()` 接受 `QueryRoute` 枚举 + confidence 校验（R-MVP-01, R-MVP-14）
   - `save()` 原子写入：`.tmp` + `rename`（R-MVP-11）
   - `async_save()`：`asyncio.to_thread`（R-MVP-05）
   - `TRACES_DIR` 基于 `__file__`（R-MVP-08）
5. 创建 `backend/traces/` 目录（加 `.gitkeep`）
6. 写单元测试：创建 trace → 填充各阶段 → async_save → 验证 pending 和 final 两个状态

### Day 2 — 埋点 chat_service + agent_tool_loop

1. 修改 `backend/chat/chat_service.py`:
   - 在 `ask()` 方法（非 `send_message()`）开头创建 `TraceCollector`
   - `QueryRouter.classify()` 返回 `QueryRoute` 枚举，直接传入 `collector.record_route()`
   - `rag_gateway.execute()` 返回 `GatewayResult`，通过 `.response` 获取 `AgentResponse`
   - 响应记录后调用 `await collector.async_save()`
2. 修改 `backend/chat/agent_tool_loop.py`:
   - `run_tool_loop()` 函数签名追加 `collector: TraceCollector | None = None` 参数
   - 在 `_run_tool_call_dict()` / `_execute_parsed()` 中通过参数传递 collector 进行记录
   - 默认 `None` 保证不埋点时行为不变
3. 跑 10 条请求，验证 `backend/traces/` 目录下有 10 个 JSON 文件

### Day 3 — 路由标注 + 指标计算脚本

1. 创建 `backend/eval/routing_labels.json` — 手动标注 20–30 条查询的期望路由
2. 创建 `backend/eval/compute_metrics.py` — 实现 `load_traces()`, `load_labels()`, `compute()`, `print_report()`
   - 复用 `backend.eval.metrics._percentile` 和 `compute_routing_metrics`（R-MVP-03）
   - 归一化 query 匹配（R-MVP-04）
   - 除零返回 `None`（R-MVP-07）
   - 路径基于 `__file__`（R-MVP-08）
   - 防御性 `created_at` 解析（R-MVP-12）
3. 用 day 2 产生的 traces 跑一次脚本，确认所有指标计算正确
4. 手工验证：找 2–3 个 trace JSON，手动计算 error_rate / route_accuracy，对比脚本输出

### Day 4 — 生成示例报告 + README

1. 多跑几轮请求（不同路由、不同成功率），积累 50–100 个 trace 文件
2. 运行 `compute_metrics.py`，检查标注命中率和 `lost_traces` 统计
3. 写项目 README：
   - 一句话介绍
   - 目录结构
   - 如何运行埋点（正常启动后端即可，自动采集）
   - 如何运行指标计算（`python -m backend.eval.compute_metrics`）
   - 贴报告截图
   - 明确列出已知限制（JSON 文件增长、TTFT=0、阈值硬编码）
4. ~~可选：加一个 shell 脚本 `scripts/eval.sh`~~（MVP 不需要）


---

## 附录 A: 关键设计决策

| 决策 | 选择 | 理由 |
|------|------|------|
| Trace 存储格式 | 单个 JSON 文件 (`{trace_id}.json`) | 无需数据库；直接 `cat` 就能看；`git` 可版本化 |
| 所有字段内嵌 | 一个 Pydantic 模型，不分离 envelope | 200 个 trace 也就 2–5 MB，分离徒增复杂度 |
| 指标计算方式 | 一个独立 Python 脚本，复用现有 metrics 函数 | 不依赖服务运行；与现有 eval 体系指标一致 |
| 路由标注格式 | `[{query, expected_route}]` JSON + 归一化匹配 | 极简；人能直接编辑；消除空格/标点差异 |
| Collector 生命周期 | 请求内创建，async_save 落盘 | 请求结束 = trace 落盘；崩溃也能识别 pending |
| 路由类型复用 | 使用现有 `QueryRoute` 枚举 | 避免两套枚举并存，`record_route` 入口做类型校验 |
| 工具调用记录命名 | `ToolCallTraceRecord`（非 `ToolCallRecord`） | 避免与 `response_contract.ToolCallRecord` 冲突 |
| 同步/异步双保存 | `save()` 供测试，`async_save()` 供 async 上下文 | 不阻塞 event loop，同时保持测试便利性 |
| 原子写入 | `.tmp` + `rename` | UUID4 + 原子 rename 保证单机写安全 |
| 无异步管道 | 线程池异步写入 | 单个 JSON < 5KB，线程池延迟 < 2ms |

## 附录 B: 与现有系统的关系

```
                 ┌──────────────────────────┐
                 │   POST /chat (FastAPI)    │
                 └──────────┬───────────────┘
                            │
                 ┌──────────▼───────────┐
                 │   ChatService.ask()  │ ← TraceCollector 埋点在此
                 │   + TraceCollector   │
                 └──────────┬───────────┘
                            │
          ┌─────────────────┼─────────────────┐
          ▼                  ▼                  ▼
   AgentResponse      traces/*.json      eval runner
   (返回客户端)       (服务端视角)       (HTTP 客户端视角)
          │                  │                  │
          ▼                  ▼                  ▼
    终端用户响应      compute_metrics    existing eval
                    (离线计算 7 指标)   (benchmark 系统)
                            │                  │
                            └────────┬─────────┘
                                     ▼
                              两份结果对比
                              (client-observed vs server-internal)
```

核心思路：**Trace 采集补充了 HTTP 客户端 eval 看不到的服务端内部数据**（路由阶段耗时、单次工具调用成败、TTFT）。两者不是替代关系，是互补关系。

## 附录 C: 风险修复清单

| 风险编号 | 严重程度 | 修复内容 | 位置 |
|---------|---------|---------|------|
| R-MVP-01 | CRITICAL | 删除 `RouteDecision`，复用 `QueryRoute`；重命名 `ToolCallRecord` → `ToolCallTraceRecord` | schema.py |
| R-MVP-02 | CRITICAL | 埋点改为 `ask()` 方法；`run_tool_loop()` 函数签名追加 collector；对齐 `QueryRoute`/`ChatResult`/`rag_gateway.execute()` 实际 API | chat_service.py, agent_tool_loop.py |
| R-MVP-03 | CRITICAL | 复用 `_percentile` / `compute_routing_metrics`，保持指标一致性 | compute_metrics.py |
| R-MVP-04 | HIGH | 归一化匹配（`_normalize_query`）；报告显示标注命中率 | compute_metrics.py |
| R-MVP-05 | HIGH | `async_save()` 使用 `asyncio.to_thread` | collector.py |
| R-MVP-06 | HIGH | `__init__` 中 `_write_pending()`；pending trace 在报告中单独统计为 lost | collector.py, compute_metrics.py |
| R-MVP-07 | HIGH | 除零返回 `None`；报告显示 "N/A" 而非 100% | compute_metrics.py |
| R-MVP-08 | HIGH | 路径基于 `Path(__file__).resolve()` | collector.py, compute_metrics.py |
| R-MVP-09 | MEDIUM | `MAX_TRACES = 5000` 硬上限（已知限制，面试时说明） | compute_metrics.py |
| R-MVP-10 | MEDIUM | 注释说明 `success_count` 语义（已知限制） | schema.py |
| R-MVP-11 | MEDIUM | `save()` 原子写入：`.tmp` + `rename` | collector.py |
| R-MVP-12 | MEDIUM | `_parse_created_at()` 防御性解析（已知限制） | compute_metrics.py |
| R-MVP-13 | LOW | 不修复（MVP 取舍，面试时说明） | — |
| R-MVP-14 | LOW | `record_route()` 接受 `QueryRoute` 枚举 + confidence 范围校验 | collector.py |
