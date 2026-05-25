# Agent Runtime Evaluation MVP — Architecture Walkthrough

---

## 目录

1. [一个请求的完整生命周期](#1-一个请求的完整生命周期)
2. [核心数据结构：RuntimeTrace 的设计哲学](#2-核心数据结构runtimetrace-的设计哲学)
3. [Why 系列：每个设计决策的理由](#3-why-系列每个设计决策的理由)
4. [指标详解：从 trace 到 metrics](#4-指标详解从-trace-到-metrics)
5. [一条真实 trace → metrics 的推导过程](#5-一条真实-trace--metrics-的推导过程)
6. [与 LangSmith / Langfuse / OpenTelemetry 的关系](#6-与-langsmith--langfuse--opentelemetry-的关系)
7. [离线评测 vs 在线监控的分界线](#7-离线评测-vs-在线监控的分界线)
8. [面试官可能问的问题](#8-面试官可能问的问题)

---

## 1. 一个请求的完整生命周期

```
用户输入 "帮我总结一下知识库里的文档"
    │
    ▼
┌─────────────────────────────────────────────┐
│  POST /chat  →  ChatService.ask()           │
│                                               │
│  1. TraceCollector(query="...", sid="...")    │
│     └─ 立即落盘 .pending_{trace_id}.json      │
│                                               │
│  2. QueryRouter.classify(message)             │
│     └─ 规则匹配 → QueryRoute.RAG              │
│                                               │
│  3. collector.record_route("rag")             │
│     └─ status: pending → running              │
│     └─ 更新 .pending 文件                     │
│                                               │
│  4. await rag_gateway.execute(query, route)   │
│     ├─ RAG pipeline: 检索 → LLM 生成          │
│     └─ 若涉及 tool: run_tool_loop →            │
│         collector.record_tool_call(...) × N    │
│                                               │
│  5. collector.record_response(                │
│       answer="根据知识库...",                 │
│       mode="rag",                             │
│       latency_ms=423.7,                       │
│       rag_hit=True                            │
│     )                                         │
│                                               │
│  6. collector.finalize()   # → SUCCESS        │
│                                               │
│  7. await collector.async_save()               │
│     └─ .tmp 原子写入 → os.replace → .json     │
│     └─ 删除 .pending 文件                     │
│                                               │
│  8. 返回 ChatResult 给前端                    │
└─────────────────────────────────────────────┘
    │
    ▼
┌─────────────────────────────────────────────┐
│  离线阶段（开发者手动触发）                    │
│                                               │
│  python -m backend.eval.compute_metrics       │
│                                               │
│  1. 加载 traces/*.json（跳过 .pending）       │
│  2. 加载 routing_labels.json                  │
│  3. 逐条计算 8 个指标                         │
│  4. 打印终端报告                              │
└─────────────────────────────────────────────┘
```

关键点：**在线部分只负责"记录事实"，离线部分负责"评判对错"**。这是整个架构最重要的分界线。

---

## 2. 核心数据结构：RuntimeTrace 的设计哲学

### 2.1 为什么需要 RuntimeTrace

`RuntimeTrace` 是整个 eval pipeline 的**唯一真相源（single source of truth）**。

在 agent 系统中，一次用户请求可能触发：路由决策 → 0~N 次 tool 调用 → 最终回答。如果这些信息散落在日志、内存、不同模块的返回值里，评测时根本无法还原"当时发生了什么"。

`RuntimeTrace` 把**一次请求的所有 observable 行为**收敛到一个结构化 JSON 中：

```
RuntimeTrace
├── trace_id          # 唯一标识
├── created_at        # 请求到达时间
├── status            # pending → running → success/error
├── query / session_id
├── RouteStage        # 路由阶段
│   ├── decision      # "rag" / "agent" / ...
│   ├── confidence    # 规则置信度（当前恒为 1.0）
│   └── timestamp     # ISO 时间戳
├── ToolExecutionStage # 工具执行阶段
│   ├── calls[]       # 每次 tool 调用的 input/output
│   ├── total_rounds
│   ├── started_at
│   └── finished_at
└── ResponseStage     # 最终响应阶段
    ├── answer
    ├── mode          # 实际回答模式
    ├── latency_ms
    ├── rag_hit
    └── error         # 异常信息（nullable）
```

### 2.2 为什么分 Route / Tool / Response 三个阶段记录

这不是为了"好看"。这三个阶段对应 agent 系统的**三个独立故障域**：

| 阶段 | 故障模式 | 影响 |
|---|---|---|
| Route | 路由错误（该用 RAG 的走了 direct） | 回答质量差但不报错 |
| Tool | 工具调用失败、超时、格式错误 | 缺少关键信息源 |
| Response | LLM 输出为空、异常、格式损坏 | 用户看到错误 |

**路由错误≠工具错误≠响应错误**。如果不分阶段记录，一个 `status=error` 无法告诉你"哪里错了"。分开记录后：

- 路由错了但工具正常 → `route_accuracy` 下降，`tool_success_rate` 不变
- 工具失败了但 LLM 兜底回答 → `tool_success_rate` 下降，`fallback_rate` 上升
- 响应异常但前面都对 → 问题在 LLM generation 环节

这就是 **structured observability**：不是"成功/失败"的二元判断，而是按故障域拆分的多维信号。

### 2.3 RuntimeTrace 的特殊约束

- **Pydantic v2 BaseModel**：保证序列化/反序列化的类型安全，不会出现 `latency_ms: "fast"` 这种脏数据
- **model_dump_json()**：一行调用生成标准 JSON，下游工具可直接消费
- **created_at 用 ISO string 而非 Unix timestamp**：人类可读，方便 grep/jq 定位问题请求
- **decision 存 str 而非重新定义 Route enum**：避免和 `QueryRoute` 的耦合——trace 是纯数据层，不依赖业务枚举

---

## 3. Why 系列：每个设计决策的理由

### 3.1 为什么 degraded ≠ error

这是最容易混淆的概念，但它们在语义上有本质区别：

| | error | degraded |
|---|---|---|
| **定义** | 系统抛出异常，无法正常完成请求 | 系统完成了请求，但质量受损 |
| **例子** | LLM API 超时、tool 执行 crash | HYBRID 路由降级为 direct（没检索到相关内容）、空 query 返回兜底消息 |
| **用户感知** | 看到错误提示 | 看到回答但不完整/不够好 |
| **报警策略** | P1，需要立刻修 | P2-P3，需要优化但系统没挂 |
| **在 trace 里的表现** | `status = "error"`, `response.error` 非空 | `status = "success"`, 但 `mode` 与 `decision` 不一致 |

**工业界对应**：
- SRE 的 error budget 只算 error，不算 degradation
- 但产品经理关心 degradation——用户虽然没报错，但体验打了折扣
- 一个健康的系统应该 **error_rate < 1%，degradation_rate < 10%**

当前实现中，`degradation_rate` 统计了三种情况：
1. `response.error` 非空（但其实这也算 error——这里有个 subtlety：某些 error 被 gateway 吞掉了，返回的是 fallback 而非 exception）
2. answer 为空
3. HYBRID → direct 的降级

> **Tradeoff**：当前 MVP 的 degradation 判定偏保守。更完善的实现应该区分"主动降级"（设计内的 fallback）和"被动降级"（意外质量损失）。但在 MVP 阶段，先统一标记为 degradation 是正确的——先发现问题，再分类问题。

### 3.2 为什么要 pending trace

`_write_pending()` 在 `TraceCollector.__init__` 中**立即调用**，在请求还没开始真正处理前就落盘一个 `status=pending` 的文件。

**三个原因：**

1. **崩溃恢复**：如果进程在处理中途被 kill（OOM、SIGKILL、断电），`.pending` 文件留下了"这个请求没有完成"的证据。`compute_metrics` 明确跳过 `.pending` 文件——这些是不完整的数据，不能参与计算。

2. **实时可观测**：运维人员可以 `ls backend/traces/.pending_* | wc -l` 快速知道"当前有多少请求正在执行"——零成本的 inflight 计数器。

3. **调试信号**：如果 `.pending` 文件堆积，说明系统处理缓慢或卡死。`.pending` 文件的 `created_at` 可以告诉你这些请求等了多久。

> **Tradeoff**：每次请求多一次文件写入。在 MVP 阶段这是可接受的——trace 本身就是 I/O 密集型操作。生产化时可以考虑内存 buffer + 定时 flush，但 pending 的概念应该保留。

### 3.3 为什么 async_save

`ChatService.ask` 是 `async` 函数，但 `save()` 做的是文件 I/O（`write_text` + `os.replace`），这些都是同步阻塞操作。

如果在 async 上下文中直接调用 `save()`，会阻塞事件循环——这意味着在文件写入期间，其他请求无法被处理。

`async_save()` 通过 `asyncio.to_thread(self.save, target)` 把文件写入扔到线程池执行，**不阻塞事件循环**。

同时保留同步的 `save()` 方法是为了：
- 测试代码可以直接同步调用
- 离线脚本不需要 async 环境
- 灵活性：调用方决定是否需要 async 语义

### 3.4 为什么 route_accuracy 必须离线计算

**在线阶段不知道正确答案。**

`QueryRouter.classify()` 做的是"基于规则的实时判定"，它不知道自己的判定是否正确。route_accuracy 需要**人工标注的 ground truth**（即 `routing_labels.json`）才能判断。

这就是为什么数据流被分为两段：

```
在线（实时）:                 离线（批量）:
query → classify → trace     trace.json + label.json → compute_accuracy
       ↑ 只有规则，没有答案      ↑ 用标注验证规则
```

如果路由是用 LLM 做分类（而非规则），离线评测还可以用来：
- 发现哪些 query pattern 容易被分错
- 积累 hard case 用于 fine-tune 或 prompt 优化
- 比较"规则路由 vs LLM 路由"的 accuracy 差异（A/B test）

**当前 MVP 的路由是纯规则的**，所以 `route_accuracy` 实际上衡量的是"标注覆盖范围内的规则匹配度"。这仍然有价值：如果 accuracy 低，说明规则需要调整或补充。

### 3.5 为什么 tool_success_rate 要单独统计

不是所有请求都会触发 tool 调用。把它混在全局 error_rate 里会**稀释信号**：

```
100 个请求：
  - 80 个 direct（不需要 tool）     → 全部成功
  - 20 个 agent（触发 tool）        → 5 个 tool 失败
  - 全局 error_rate =  5 / 100 = 5%
  - tool_success_rate = 15 / 20 = 75%
```

如果只看全局 error_rate（5%），你会觉得系统很健康。但实际上 tool 执行有 **25% 的失败率**——这是一个严重的功能缺陷。

**分指标统计 = 按故障域拆分的可观测性**。这和微服务监控里"不为所有 endpoint 设同一个 p99 latency 阈值"是同一个道理。

---

## 4. 指标详解：从 trace 到 metrics

### 4.1 route_accuracy

| 维度 | 内容 |
|---|---|
| **含义** | 路由决策与人工标注的匹配率 |
| **计算** | `compute_routing_metrics(traces, labels)` — 逐条按 normalize(query) 匹配，复用 `backend.eval.metrics` |
| **为什么重要** | 路由是 agent 系统的"入口决策"——错了这一步，后续的 RAG 检索、tool 选择全部建立在错误的前提上 |
| **工业界对应** | 推荐系统的 precision@1、客服系统的意图识别准确率、API Gateway 的 routing rule 正确率 |
| **特殊处理** | hybrid → rag/direct 在 `_route_match` 中被视为命中（hybrid 本身就允许降级），mcp_tool → direct 不算命中 |

### 4.2 fallback_rate

| 维度 | 内容 |
|---|---|
| **含义** | 返回了非正常回答（空 answer 或带 error）的请求占比 |
| **计算** | `count(error or empty_answer) / total` |
| **为什么重要** | 衡量"用户实际得到了什么"——即使 status=succeed，answer 为空也是 bad UX |
| **工业界对应** | 客服系统的"转人工率"、搜索系统的"零结果率"、Chatbot 的"我不知道"率 |
| **注意** | fallback ≠ error。gateway 内部 catch 了很多异常并返回 fallback 文案，trace 的 status 是 success，但 answer 是兜底文案 |

### 4.3 degradation_rate

| 维度 | 内容 |
|---|---|
| **含义** | 请求没有正常完成或质量降级的比例 |
| **计算** | `error + empty_answer + (hybrid→direct 降级) / total` |
| **和 fallback_rate 的区别** | fallback 只看"有没有正常答案"，degradation 额外包含"有答案但质量降级的情况"（hybrid→direct） |
| **为什么重要** | 衡量系统的"鲁棒性损耗"——不是 crash，但在悄悄变差 |
| **工业界对应** | CDN 的"回源率"（没命中缓存但最终还是返回了内容）、微服务的 circuit breaker 触发率 |

### 4.4 tool_success_rate

| 维度 | 内容 |
|---|---|
| **含义** | 触发工具调用的请求中，所有 tool 都执行成功的比例 |
| **计算** | `count(no <error> in any call output) / count(traces with calls)` |
| **为什么重要** | 工具是 agent 的"手脚"——手脚不灵，脑子再好也没用 |
| **工业界对应** | API Gateway 的上游成功率、function calling 的执行成功率、RPA 的步骤通过率 |
| **当前实现细节** | 在 `_run_tool_call_dict` / `_execute_parsed` 中，异常被 re-raise（不吞），但 collector 记录了 `output="<error>"`。离线脚本通过检查 `<error>` 标记来判定 |

### 4.5 latency_p50 / latency_p95

| 维度 | 内容 |
|---|---|
| **含义** | 端到端响应延迟的中位数和第 95 百分位 |
| **计算** | `_percentile(sorted(latencies), 50/95)` — 来自 `backend.eval.metrics._percentile`，线性插值法 |
| **为什么 p50 + p95** | p50 代表"大多数用户的体验"；p95 代表"最差 5% 用户的体验"。p99 在 MVP 阶段样本量不够时不稳定 |
| **工业界对应** | 每个后端服务的 SLI（Service Level Indicator），通常 p50 < 200ms, p95 < 1s, p99 < 3s |

### 4.6 附加指标

| 指标 | 含义 |
|---|---|
| **error_rate** | `status == "error"` 的占比——系统真正炸了 |
| **ttft_p50** | Time To First Token 的近似——工具请求取 route→tool_started 的时间差，非工具请求取 latency/2。MVP 阶段没有流式数据，这是 best-effort 估算 |

---

## 5. 一条真实 trace → metrics 的推导过程

### 5.1 场景：用户问了需要 RAG 检索的问题

**请求**："根据知识库里的资料，这个接口怎么设计"

**Trace 记录**（`abc123.json`）：

```json
{
  "trace_id": "abc123",
  "created_at": "2026-05-23T10:30:00.123456+00:00",
  "status": "success",
  "query": "根据知识库里的资料，这个接口怎么设计",
  "session_id": "default",
  "route": {
    "decision": "rag",
    "confidence": 1.0,
    "timestamp": "2026-05-23T10:30:00.200000+00:00"
  },
  "tools": null,
  "response": {
    "answer": "根据知识库中的接口设计规范，建议采用 RESTful 风格...",
    "mode": "rag",
    "latency_ms": 423.7,
    "rag_hit": true,
    "error": null,
    "timestamp": "2026-05-23T10:30:00.623700+00:00"
  }
}
```

### 5.2 这条 trace 贡献到哪些指标

```
error_rate        ← status = "success"        → 不计入
latency_p50/p95   ← latency_ms = 423.7        → 加入延迟数组
tool_success_rate ← tools = null               → 跳过（没有 tool 调用）
route_accuracy    ← decision = "rag"           → 去 routing_labels.json 找
                     匹配到 label: query 归一化后 =
                     "根据知识库里的资料这个接口怎么设计"
                    → expected = "rag"         → 命中 ✓
fallback_rate     ← answer 非空, error = null  → 不计入
degradation_rate  ← decision = mode = "rag"    → 不计入
ttft_p50          ← 无 tool, latency/2 = 211.85ms → 加入 TTFT 数组
```

### 5.3 另一条 trace：agent 路由 + tool 失败

```json
{
  "trace_id": "def456",
  "status": "success",
  "query": "帮我搜索一下最新的 React 特性",
  "route": { "decision": "agent", "timestamp": "..." },
  "tools": {
    "calls": [
      { "tool_name": "search_web", "input": {"q": "React 19 new features"}, "output": "<error>" }
    ],
    "total_rounds": 1,
    "started_at": "...",
    "finished_at": "..."
  },
  "response": {
    "answer": "抱歉，搜索功能暂时不可用，我基于已有知识回答...",
    "mode": "agent",
    "latency_ms": 2500.0,
    "error": null
  }
}
```

这条 trace 的贡献：

```
error_rate        ← status = "success"              → 不计入
tool_success_rate ← calls 中有 "<error>"            → 计为失败 ✗
route_accuracy    ← decision = "agent"              → 查 label，假设匹配 → 命中 ✓
fallback_rate     ← answer 非空, error = null        → 不计入
degradation_rate  ← answer 非空, 无 error, 无降级     → 不计入
                     但 tool 失败导致回答质量下降——
                     这正是 "degradation 判定偏保守" 的例子
                     （MVP 没有捕获这种 case）
```

> **MVP 局限**：当前 degradation 只检查了 hybrid→direct 降级、空 answer 和 error。像"tool 失败但 LLM 兜底回答"这种情况没有被标记为 degradation。这是第二阶段可以改进的点——在 trace 中增加一个 `degradation_reason` 字段。

---

## 6. 与 LangSmith / Langfuse / OpenTelemetry 的关系

### 6.1 这个 MVP 是什么

一个 **~500 行代码的、自包含的、零外部依赖的 runtime evaluation 系统**。

它同时做了两件事：
- **Tracing**（在线记录请求生命周期）
- **Evaluation**（离线计算指标）

### 6.2 和外部工具的关系

| | 这个 MVP | LangSmith | Langfuse | OpenTelemetry |
|---|---|---|---|---|
| **定位** | 自建 eval pipeline | SaaS 平台 | 开源 tracing | 标准协议 |
| **trace 采集** | ✅ 文件系统 | ✅ SDK | ✅ SDK | ✅ SDK + Collector |
| **离线评测** | ✅ 8 个指标 | ✅ 丰富 | ✅ 丰富 | ❌（需配合其他工具） |
| **在线告警** | ❌（MVP 不包含） | ✅ | ✅ | ✅（配合 Prometheus） |
| **分布式追踪** | ❌（单进程） | ✅ | ✅ | ✅（原生支持） |
| **部署复杂度** | 零（3 个文件） | SaaS 注册 | 自建 + DB | 自建 Collector + DB |
| **适合场景** | 本地开发 + CI/CD | 生产团队 | 自建平台 | 企业级可观测 |

### 6.3 设计上的共同思想

这个 MVP 并非"替代" LangSmith/Langfuse，而是**在无外部依赖约束下实现了同一套可观测性模式**：

1. **Span-based tracing**：虽然没有显式的 span 概念，但 `RouteStage → ToolExecutionStage → ResponseStage` 就是三级 span 的时间线
2. **Structured payload**：Pydantic model → JSON，和 Langfuse 的 `observation.body` 是同一个思路
3. **离线评测**：`compute_metrics.py` 等价于 LangSmith 的 dataset + evaluator，只不过我们的 label 是静态 JSON，LangSmith 的是在线标注平台
4. **Atomic persistence**：`.tmp + os.replace` 对标数据库事务——要么完整写入，要么什么都没发生

### 6.4 如果要迁移到 OpenTelemetry

迁移路径是清晰的：

```
TraceCollector           →  OTel TracerProvider + SpanProcessor
RuntimeTrace             →  OTel Span (trace_id → traceId)
RouteStage               →  Span("route_decision", attributes={"decision": "rag"})
ToolExecutionStage       →  Span("tool_execution", child of route span)
  ToolCallTraceRecord    →  Span Event("tool_call", attributes={...})
ResponseStage            →  Span("response_generation")
.pending file            →  Span status = UNSET
async_save               →  SpanProcessor.force_flush()
compute_metrics.py       →  SpanExporter → Collector → metrics pipeline
```

不需要改业务逻辑（`record_route` / `record_tool_call` 的调用点不变），只需要替换 collector 的实现——这正是 instrumentation 层应该具备的**可替换性**。

---

## 7. 离线评测 vs 在线监控的分界线

这个 MVP 有一条清晰的红线：

```
┌── 在线（请求处理路径）──┐    ┌── 离线（评测路径）──────┐
│                           │    │                           │
│  ChatService.ask()        │    │  compute_metrics.py       │
│  agent_tool_loop           │    │  routing_labels.json      │
│  TraceCollector.record_*   │    │  metrics.*                │
│                           │    │                           │
│  职责：记录发生了什么       │    │  职责：评判做得好不好      │
│  触发：每个请求自动         │    │  触发：开发者手动          │
│  SLA：不能增加 >5ms 延迟    │    │  SLA：无实时性要求         │
│  数据：trace JSON           │    │  数据：metrics report     │
└───────────────────────────┘    └───────────────────────────┘
```

**为什么这条线很重要？**

如果在线阶段就开始"评判"（比如在 `ChatService.ask` 里直接计算 route_accuracy），你需要：
- 在请求路径上加载 label 数据（增加内存开销）
- 在请求路径上做 query normalization + 查找（增加延迟）
- 把"什么是正确答案"的知识耦合进请求处理（架构污染）

**分离之后**：
- 在线部分永远只是"忠实地记录"——不判断对错
- 离线部分永远只是"读取和计算"——不影响线上
- 两者通过 trace JSON 文件解耦——你可以修改 metrics 计算逻辑、增加新指标、调整 label 数据集，**完全不需要重新部署在线服务**

这是 observability 工程的第一原则：**instrumentation 只负责发射数据，不负责解释数据**。

---

## 8. 面试官可能问的问题

### Q1：为什么不直接在 ChatService 里算出 route_accuracy？

**推荐回答**：

> route_accuracy 需要 ground truth（人工标注的 expected route）才能计算。在线阶段只有规则判定结果，没有"正确答案"。把标注数据和请求处理耦合在一起会污染在线路径。离线计算还有一个好处：标注可以先积累、后修正，不影响线上。如果某天我们发现"某个 query pattern 的路由规则有问题"，只需要更新 labels 重新跑一次 `compute_metrics.py` 就能看到影响——不需要重新部署。

### Q2：pending trace 文件如果堆积了怎么办？

**推荐回答**：

> 堆积有两种可能。一是系统处理缓慢，inflight 请求增多——这说明需要扩资源或优化瓶颈。二是进程 crash 后残留的 `.pending` 文件——这说明需要定期清理。MVP 阶段 `.pending` 只是一个标记，不参与 metrics 计算（`_load_traces` 明确跳过）。生产化时可以加一个超时机制：`.pending` 文件的 mtime 超过 N 分钟自动标记为 orphan，计入 error_rate。

### Q3：trace 文件越来越多怎么办？

**推荐回答**：

> MVP 阶段文件数量不是问题——本地开发一天几百个请求，JSON 文件几百 KB。但如果要规模化，有几个方向：(1) 按天分目录，定期归档；(2) 文件模式改为 append-only JSONL（一个文件写一天）；(3) 最终迁移到 OTel Collector → 时序数据库。关键是在 MVP 阶段不要过度设计存储层——文件系统是最简单的、零依赖的、debug 最友好的方案。

### Q4：degradation_rate 和 fallback_rate 区别在哪？是不是重复了？

**推荐回答**：

> 不完全重复。fallback 是"有没有正常回答"——二元判断。degradation 还包括"有回答但质量受损"的情况，比如 hybrid 降级为 direct、tool 失败后 LLM 兜底。打个比方：去餐厅吃饭，fallback 是"厨房关门没吃到"，degradation 是"吃到了但是菜上错了或少了配料"。两个指标分别回答不同问题：fallback 问"系统能用吗"，degradation 问"系统好用吗"。当前 MVP 的 degradation 实现偏保守，这是有意为之——宁可漏判也不要误判（把正常请求标记为 degradation 会污染指标）。

### Q5：为什么 tool_success_rate 不直接看 status=error？

**推荐回答**：

> `status=error` 只代表"整个请求抛了未捕获异常"。但 agent 系统有大量的静默降级：tool 调用失败了，LLM 根据上下文编了一个回答，status 仍然是 success。如果只看 status，这些静默失败就永远发现不了。tool_success_rate 深入到每次 tool 调用的 output 里检查 `<error>` 标记，捕获的是"功能是否按预期工作"而不仅仅是"系统是否抛了异常"。

### Q6：这个方案和 LangSmith 比起来差在哪？

**推荐回答**：

> 差在三个地方：(1) 没有 UI——我们的报告是终端文本，LangSmith 有完整的 dashboard、trace 可视化、annotations；(2) 没有在线标注能力——labels 是静态 JSON，LangSmith 支持在线创建 dataset、标记、A/B 对比；(3) 没有分布式追踪——单进程文件写入，跨服务时需要手动传递 trace_id。但好处也很明显：零外部依赖、零部署成本、完全可控。对于 MVP 阶段或 CI/CD 集成来说，这几个 tradeoff 是值得的。

### Q7：如果要在生产环境上线这个系统，你会改什么？

**推荐回答**：

> 三件事按优先级：(1) 把文件写入改为 buffer + 异步 flush，避免每个请求两次 fsync（pending + save）；(2) trace 输出从文件改为 stdout JSONL，由外部 collector（Fluentd/Vector）采集，这样解决了持久化、轮转和跨服务问题；(3) 在线路径上增加 sampling——高频请求不需要 100% 采集，随机采样 10% 足够做 latency 统计。但是 **record_* 的调用点和 RuntimeTrace 的结构都不需要变**——这就是 instrumentation 层设计良好的标志。

---

## 附录：文件清单

| 文件 | 职责 | 阶段 |
|---|---|---|
| `backend/trace/schema.py` | 数据模型定义 | Phase 1 |
| `backend/trace/collector.py` | 在线 trace 采集器 | Phase 1 |
| `backend/trace/__init__.py` | 模块导出 | Phase 1 |
| `backend/traces/.gitkeep` | 输出目录占位 | Phase 1 |
| `backend/chat/chat_service.py` | instrumentation 点（入口） | Phase 2 |
| `backend/chat/agent_tool_loop.py` | instrumentation 点（tool 循环） | Phase 2 |
| `backend/eval/compute_metrics.py` | 离线指标计算 | Phase 3 |
| `backend/eval/routing_labels.json` | 路由标注数据 | Phase 3 |
