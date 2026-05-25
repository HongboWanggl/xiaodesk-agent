# XiaoDesk Runtime Deep Audit Report

> 基于全代码库扫描 + Runtime Trace 分析 + 评测结果诊断  
> 审计日期：2026-05-24

---

## 目录

1. [Runtime 执行链全景](#1-runtime-执行链全景)
2. [Latency 深度分析](#2-latency-深度分析)
3. [MCP Tool 系统分析](#3-mcp-tool-系统分析)
4. [Tool Parser 分析](#4-tool-parser-分析)
5. [Routing 系统分析](#5-routing-系统分析)
6. [Observability 分析](#6-observability-分析)
7. [Self-awareness 系统分析](#7-self-awareness-系统分析)
8. [工业级重构路线](#8-工业级重构路线)
9. [Top 5 线上事故风险](#9-top-5-线上事故风险)

---

## 1. Runtime 执行链全景

### 1.1 完整调用链（Mermaid）

```mermaid
sequenceDiagram
    participant User
    participant FastAPI as FastAPI (async)
    participant CS as ChatService.ask()
    participant QR as QueryRouter
    participant GW as rag_gateway.execute()
    participant AR as agent_runner
    participant ATL as agent_tool_loop
    participant LLM as LLMClient (requests)
    participant MCP as MCP Manager
    participant SQL as SQLiteMemoryStore
    participant Trace as TraceCollector

    User->>FastAPI: POST /chat {"message": "..."}
    FastAPI->>CS: await svc.ask(message)
    
    Note over CS: ⚠️ BLOCKING: _safe_get_history()<br/>SQLite read on event loop
    CS->>SQL: get_recent_history() [SYNC]
    SQL-->>CS: hot_history
    
    Note over CS: ⚠️ BLOCKING: _safe_get_facts()<br/>SQLite read on event loop
    CS->>SQL: get_all_facts() [SYNC]
    SQL-->>CS: warm_facts
    
    CS->>QR: classify(text)
    QR-->>CS: QueryRoute.AGENT
    
    Note over CS: asyncio.to_thread() — 正确做法
    CS->>GW: execute() [in thread pool]
    
    GW->>AR: run_agent()
    AR->>LLM: LLMFactory().create(config) | ⚠️ 每请求创建
    AR->>ATL: run_tool_loop(llm_with_tools, messages, tools)
    
    Note over ATL: ❌ collector=None<br/>Agent tool calls 不被 trace
    
    loop ReAct Loop (max 3 rounds)
        ATL->>LLM: invoke_llm() → requests.post() [SYNC]
        LLM-->>ATL: AIMessage (可能含 tool_calls)
        
        alt tool_calls 存在
            ATL->>MCP: execute_tool() [SYNC]
            MCP-->>ATL: tool output
            ATL->>ATL: ToolMessage 注入
        else 无 tool_calls
            ATL->>ATL: parse text for tool markers
        end
    end
    
    ATL-->>AR: (answer, tool_records)
    AR-->>GW: ToolRunResult
    GW-->>CS: GatewayResult
    
    Note over CS: ⚠️ BLOCKING: _safe_memory_append()<br/>SQLite write on event loop
    CS->>SQL: append_message() [SYNC]
    
    CS->>Trace: async_save() → asyncio.to_thread()
    CS-->>FastAPI: ChatResult
    FastAPI-->>User: AgentResponse JSON
```

### 1.2 同步/异步边界分析

| 层级 | 类型 | 事件循环安全 | 风险 |
|------|------|-------------|------|
| FastAPI endpoint | async | ✅ | — |
| `ChatService.ask()` | async | ⚠️ | L87-88 SQLite read on event loop |
| `_safe_get_history()` | sync | ❌ | 阻塞 I/O |
| `_safe_get_facts()` | sync | ❌ | 阻塞 I/O |
| `_safe_memory_append()` | sync | ❌ | 阻塞 I/O |
| `rag_gateway.execute()` | sync | ✅ | 通过 `asyncio.to_thread` 隔离 |
| `run_agent()` | sync | ✅ | 同上 |
| `run_tool_loop()` | sync | ✅ | 同上 |
| `llm_client.complete()` | sync (requests) | ✅ | 在线程池中 |
| `search_engine.perform_search()` | sync (requests) | ✅ | 在线程池中 |
| `execute_tool()` (MCP) | sync/async bridge | ❌ | `invoke_tool_sync` 跨线程 async → 可能死锁 |
| TraceCollector._write_pending() | sync (disk) | ✅ | 在 `async_save` 中通过 `to_thread` |
| `memory_extractor` | sync → `to_thread` | ✅ | fire-and-forget task |

### 1.3 可能导致 latency 爆炸的点

1. **SQLite on event loop** — [chat_service.py:87-88](backend/chat/chat_service.py#L87), [chat_service.py:132-133](backend/chat/chat_service.py#L132) — 每次请求阻塞 event loop
2. **search_engine failover chain** — [search_engine.py:69-106](backend/skills/search_engine.py#L69) — Tavily → Brave → DuckDuckGo 顺序超时累积
3. **LLMClient 每请求重建** — [agent_runner.py:157-159](backend/chat/agent_runner.py#L157) — 无连接复用
4. **RAGConfig() 每请求读 .env** — [rag_gateway.py:203](backend/chat/rag_gateway.py#L203) — 磁盘 I/O 每次请求
5. **MCP invoke_tool_sync 阻塞** — [manager.py:99-127](backend/mcp/manager.py#L99) — `future.result(timeout=30)` 阻塞线程池线程

### 1.4 Silent Failure 风险点

| 位置 | 风险 | 后果 |
|------|------|------|
| [search_engine.py:106](backend/skills/search_engine.py#L106) | 所有搜索后端失败返回空 | 用户看不到任何搜索结果，不知道是搜索失败 |
| [manager.py:147](backend/mcp/manager.py#L147) | MCP 降级返回中文错误字符串 | LLM 看到"请改用普通对话"但不知道原因 |
| [registry.py:199](backend/mcp/registry.py#L199) | Schema 转换失败 `return None` | 工具静默消失，无日志 |
| [memory_extractor.py:118](backend/chat/memory_extractor.py#L118) | 提取失败 `return {}` | 温记忆静默不更新 |
| [tool_parser.py:242-243](backend/chat/tool_parser.py#L242) | `known_tool_names` 为 None 时接受任何名称 | 可能执行不存在的工具 |

---

## 2. Latency 深度分析

### 2.1 评测数据

| 指标 | 旧数据集 (17条) | 新数据集预估 (114条) |
|------|----------------|---------------------|
| Avg Latency | 6.1s (单次报告) / 19.6s (含 agent) | 预计 10-25s |
| P95 Latency | 13.4s / 55s (含 agent) | 预计 30-60s |
| MCP P95 | — | 预计 50-90s |
| Agent 单次 | 2.5s ~ 28s | 波动极大 |

### 2.2 真实 Trace 分析

从 [trace 9f2258407a](backend/traces/9f2258407a9d40939a400b78525b94e1.json)：

```json
{
  "query": "最近发生了什么大事",
  "route": "agent",
  "latency_ms": 28108.2,
  "tools": null
}
```

**28 秒的 agent 请求**。`tools: null` 说明 trace 没有记录到 tool call（见 §6 observability 缺口），但 28 秒远超纯 LLM 调用（通常 3-8s），说明大概率执行了 search_web，耗时分布在：

- LLM Round 1: ~4-8s
- search_web (Tavily timeout → Brave → DDG): ~15-20s
- LLM Round 2: ~4-8s

### 2.3 Top 10 Latency 来源

| # | 来源 | 代码位置 | 原因 | 风险 | 修复 | 预估收益 |
|---|------|---------|------|------|------|---------|
| 1 | **search_engine 顺序 failover** | [search_engine.py:69-106](backend/skills/search_engine.py#L69) | Tavily 超时 25s → Brave 超时 25s → DDG 15s，最坏 65s | P0 | 并发请求 + 取最先返回 | 减少 40-60s |
| 2 | **MCP invoke_tool_sync 阻塞** | [manager.py:99-127](backend/mcp/manager.py#L99) | `future.result(timeout=30)` 阻塞线程池 | P0 | 用 `run_coroutine_threadsafe` + 回调 | 减少 20-30s |
| 3 | **SQLite on event loop** | [chat_service.py:87-88](backend/chat/chat_service.py#L87) | 所有请求都等 SQLite 返回后才开始路由 | P0 | `asyncio.to_thread` 包裹 SQLite 调用 | 减少 50-200ms/请求 |
| 4 | **LLMClient 每请求重建** | [agent_runner.py:157](backend/chat/agent_runner.py#L157) | 无 HTTP keep-alive/connection pool | P1 | 共享 LLMClient 实例 | 减少 200-500ms/请求 |
| 5 | **RAGConfig() 每请求读 .env** | [rag_gateway.py:203](backend/chat/rag_gateway.py#L203) | 每个请求读磁盘 | P1 | 单例 + 缓存 | 减少 10-50ms/请求 |
| 6 | **Chroma lock contention** | [pipeline.py:35](backend/rag/pipeline.py#L35) | `threading.RLock()` 下的所有操作串行 | P1 | Reader/Writer lock 或 connection pool | 并发下减少 2-10s |
| 7 | **LLM thinking 模式 latency** | [llm_client.py:75](backend/rag/llm_client.py#L75) | DeepSeek 在 thinking 模式下生成 reasoning_content 耗时 | P2 | 非必要场景用非 thinking 模型 | 减少 2-8s |
| 8 | **_ensure_vector 重复检查** | [pipeline.py:322](backend/rag/pipeline.py#L322) | 每次 query 都检查 Chroma 是否已加载 | P2 | 启动时一次性初始化 | 减少 50-100ms |
| 9 | **TraceCollector 频繁写盘** | [collector.py:50](backend/trace/collector.py#L50) | 每个 trace 阶段都写 pending 文件 | P2 | 内存积累 → 最终一次性写 | 减少 20-50ms/阶段 |
| 10 | **tool_parser 正则链** | [tool_parser.py:226-325](backend/chat/tool_parser.py#L226) | 11 个正则逐条尝试 | P3 | 结构化解析优先 | <10ms |

---

## 3. MCP Tool 系统分析

### 3.1 架构图

```
┌────────────────────────────────────────────┐
│              ChatService.ask()              │
│                   │                         │
│         ┌─────────┴──────────┐             │
│         │  rag_gateway       │             │
│         │  ├─ _run_agent     │             │
│         │  └─ _run_mcp_tool  │             │
│         └─────────┬──────────┘             │
│                   │                         │
│         ┌─────────┴──────────┐             │
│         │   execute_tool()   │             │
│         │   skills/base.py   │             │
│         └───┬───────────┬────┘             │
│             │           │                   │
│    ┌────────┴──┐  ┌─────┴──────────┐      │
│    │ Local Tool │  │ MCP Registry   │      │
│    │ invoke()   │  │ registry.has() │      │
│    └────────────┘  └─────┬──────────┘      │
│                          │                  │
│              ┌───────────┴──────────┐      │
│              │  MCP Manager         │      │
│              │  invoke_tool_sync()  │      │
│              │  ⚠️ cross-thread     │      │
│              │  async bridge        │      │
│              └───────────┬──────────┘      │
│                          │                  │
│              ┌───────────┴──────────┐      │
│              │  MCP Router          │      │
│              │  resolve() → invoke()│      │
│              └───────────┬──────────┘      │
│                          │                  │
│              ┌───────────┴──────────┐      │
│              │  MCP Client (stdio)  │      │
│              │  npx / python -m     │      │
│              └──────────────────────┘      │
└────────────────────────────────────────────┘
```

### 3.2 MCP Success 46.7% 的根因分析

**评测数据**：`MCP Success: 46.7%`（15 条 MCP 测试中约 7 条成功）

**根因 A — 子进程生命周期问题** [client.py:47-48](backend/mcp/client.py#L47)

```python
async def start(self) -> None:
    from mcp import ClientSession, StdioServerParameters  # ← 延迟 import
    self._server_params = StdioServerParameters(
        command=self._command[0],   # "npx" or "python"
        args=self._command[1:],     # 剩余参数
    )
```

MCP server 通过 stdio 子进程启动（`npx` / `python -m`）。每次评测请求是独立的 HTTP 请求，但 MCP server 是一次性启动后常驻的。如果 server 在评测中途崩溃或超时，后续请求全部失败。

**根因 B — `invoke_tool_sync` 跨线程死锁风险** [manager.py:99-127](backend/mcp/manager.py#L99)

```python
def invoke_tool_sync(self, tool_name: str, arguments: dict) -> str:
    loop = _app_loop  # 全局事件循环引用
    future = asyncio.run_coroutine_threadsafe(
        self.invoke_tool(tool_name, arguments), loop
    )
    return future.result(timeout=30)  # ← 阻塞线程池线程最多 30s
```

当评测工具（benchmark.py）通过 HTTP → thread pool → `invoke_tool_sync` 调用时，如果事件循环正忙于处理其他请求，`future.result()` 会阻塞。多请求并发时可能触达 30s 超时。

**根因 C — Schema 转换静默失败** [registry.py:175-199](backend/mcp/registry.py#L175)

```python
def _schema_to_pydantic(schema: dict) -> type[BaseModel] | None:
    try:
        # ... JSON Schema → Pydantic
    except Exception:
        return None  # ← 静默丢弃
```

如果 MCP server 声明的工具 schema 包含 `array`、`enum`、`$ref` 等类型，`_schema_to_pydantic` 返回 `None`，工具被静默丢弃。评测中涉及的工具数量多，部分工具的 schema 可能包含这些类型。

**根因 D — 工具名称冲突** [base.py:42](backend/skills/base.py#L42) + [mcp_tool_runner.py:94](backend/chat/mcp_tool_runner.py#L94)

```python
by_name = {t.name: t for t in tools}  # MCP 工具后插入，覆盖同名本地工具
for t in mcp_tools:
    by_name[t.name] = t  # ← 静默覆盖
```

### 3.3 MCP 工具执行生命周期

```
1. User Request → QueryRouter → MCP_TOOL/AGENT route
       │
2.     ├─ _run_mcp_tool() → run_mcp_tool() → _tools_for_mcp_mode()
       │   或
       └─ _run_agent() → run_agent() → get_all_tools()
       │
3.     LLM bind_tools(tools) → invoke → AIMessage.tool_calls
       │
4.     execute_tool(name, args)
       │
5.     ├─ get_tool_by_name(name) → local tool? → tool.invoke(args)
       │
6.     └─ registry.has(name) → MCP tool →
       │     mcp_invoke_for_langchain(name, args) →
       │       manager.invoke_tool_sync(name, args) →
       │         asyncio.run_coroutine_threadsafe(invoke_tool(...))
       │           → router.invoke(resolved_name, arguments)
       │             → client.call_tool(registry_name, arguments)
       │               → session.call_tool(registry_name, arguments)
       │
7.     Tool Result → ToolMessage → LLM → Final Answer
```

### 3.4 工业级 MCP 重构方案

```python
# === 当前 === 
# 每次 tool call 都走跨线程 async bridge
def invoke_tool_sync(self, tool_name, arguments):
    future = asyncio.run_coroutine_threadsafe(...)
    return future.result(timeout=30)

# === 建议 ===
# 方案 A: 将 run_agent 改为 async，直接 await MCP invoke
async def run_agent_async(question, ...):
    llm_result = await async_llm.invoke(messages)
    tool_output = await mcp_manager.invoke_tool(name, args)

# 方案 B: 为每个 MCP server 维护持久子进程 + 连接池
class MCPProcessPool:
    """管理 stdio 子进程池，避免每次调用创建/销毁进程"""
    async def call_tool(self, name, args, timeout=10):
        async with self._pool.acquire() as client:
            return await asyncio.wait_for(
                client.call_tool(name, args),
                timeout=timeout
            )
```

---

## 4. Tool Parser 分析

### 4.1 当前架构

[tool_parser.py](backend/chat/tool_parser.py) 使用 **11 个正则表达式** 的 fallback chain：

```
extract_tool_calls(message)
  ├─ 1. LangChain native tool_calls      ← OpenAI 标准
  ├─ 2. additional_kwargs.tool_calls     ← ChatOpenAI 兼容
  ├─ 3. additional_kwargs.function_call  ← 旧版 OpenAI
  └─ 4. _parse_text_tool_calls(text)     ← 文本兜底
       ├─ <tool_call>{JSON}</tool_call>
       ├─ {"name": "X", "arguments": {...}}  （JSON 对象）
       ├─ {"tool": "X", "arguments": {...}}  （变体）
       ├─ {"function": {"name": "X", ...}}   （OpenAI 嵌套）
       ├─ func_name({...})                   （函数调用式）
       ├─ <local>name</local>                （自定义标签）
       └─ <function_calls><invoke name="X">  （Anthropic XML — 已修复）
```

### 4.2 Bug 风险列表

| # | 风险 | 等级 | 说明 |
|---|------|------|------|
| 1 | **正则回溯** | P1 | `_JSON_TOOL_OBJECT` 使用 `.*?` 在长文本中可能回溯 |
| 2 | **sanitize 误伤正文** | P2 | `_STRIP_PATTERNS` 会删除回答中的合法 JSON |
| 3 | **`<search_web>` 标签未覆盖** | P1 | LLM 自创格式 `<search_web> <query>...</query> </search_web>` 未解析 |
| 4 | **tool name 验证缺失** | P1 | `known_tool_names=None` 时接受任何名字 → 幻觉工具 |
| 5 | **已知工具名 ≠ 注册工具名** | P2 | `known_tool_names_from_tools` 只能从 bind_tools 的工具列表获取，如果 agent 和 mcp_tool 路径的工具有差异则 miss |
| 6 | **`content_implies_tool_use` 漏检** | P2 | 仅检查 6 种 marker，新格式（`<search_web>`）不触发 |

### 4.3 工业界 Function Calling 最佳实践

**当前**: 正则链式 fallback

**建议**: **结构化解析器 + 有限正则兜底**

```python
class ToolCallParser:
    """优先级:
    1. Native tool_calls (OpenAI/DeepSeek 标准) — 零解析成本
    2. Anthropic XML (<function_calls><invoke>) — 结构化 XML parse
    3. JSON 块提取 — json.loads 严格解析
    4. 正则兜底 — 只覆盖已知 LLM 的已知非标准格式
    """
    
    def parse(self, message: AIMessage, known_tools: set[str]) -> list[ParsedToolCall]:
        # 1. Native (95%+ 的请求走这里)
        if native := self._parse_native(message):
            return self._validate(native, known_tools)
        
        text = _message_text(message)
        
        # 2. Structured XML
        if '<function_calls>' in text:
            return self._parse_anthropic_xml(text, known_tools)
        
        # 3. JSON extraction (严格 json.loads)
        if '{' in text:
            return self._parse_json_blocks(text, known_tools)
        
        # 4. Regex fallback (已知异常格式)
        return self._parse_regex_fallback(text, known_tools)
    
    def _validate(self, calls, known_tools):
        """过滤不在 known_tools 中的调用，记录 warning"""
        valid = [c for c in calls if c.name in known_tools]
        invalid = [c for c in calls if c.name not in known_tools]
        for c in invalid:
            _logger.warning("Rejected unknown tool: %s", c.name)
        return valid
```

**新增支持的格式**：`<search_web> <query>...</query> </search_web>` 和 `<tool_name> <param>value</param> </tool_name>`

---

## 5. Routing 系统分析

### 5.1 当前路由逻辑树

```
classify(text)
  ├─ RAG_PATTERNS (7 regex)       → RAG
  ├─ HYBRID_PATTERNS (9 regex)    → HYBRID
  ├─ _needs_web_search_agent()    → AGENT
  │   └─ _WEB_SEARCH_PATTERNS (9 regex)
  ├─ _AGENT_PATTERNS (6 regex)    → AGENT
  ├─ MCP_PATTERNS (7 regex)       → MCP_TOOL (if MCP enabled)
  ├─ _is_direct_intent()          → DIRECT
  │   ├─ _DIRECT_GREETING
  │   ├─ _DIRECT_META
  │   ├─ _DIRECT_MATH_OR_FACT
  │   └─ _DIRECT_GENERAL_TECH
  ├─ HYBRID_FUZZY_ENGINEERING     → HYBRID
  └─ default                      → DIRECT
```

**总计 ~40 个正则表达式，严格线性顺序匹配。**

### 5.2 已知路由误判

| 用户输入 | 期望 | 实际 | 原因 |
|---------|------|------|------|
| "今天发生的最大的事情是什么" | agent | **direct** | "发生的最大的事情" 不含 `发生了什么`/`新闻`/`消息` |
| "最近有哪些重要的事件" | agent | **direct** | 不含 `发生`/`新闻`/`动态` |
| "你现在是什么模型" | direct (自省) | **direct** | 恰好正确，但 `is_self_awareness_question` 未触发 → 无架构文档注入 |
| "有什么新的 AI 产品发布了" | agent | **direct** | 不含 `搜索`/`最新`/`新闻`，也不含 `今天`/`最近` |
| "What happened today" | agent | **direct** | 英文不在 `_WEB_SEARCH_PATTERNS` 中 |

### 5.3 路由冲突分析

- **agent vs mcp_tool**: `"打开这个文件"` 可以被 `_AGENT_PATTERNS`（打开...）匹配走 agent，也可以被 `_MCP_PATTERNS`（打开...文件）匹配走 mcp_tool。`_AGENT_PATTERNS` 先于 `_MCP_PATTERNS`，所以总是走 agent。
- **agent vs direct**: agent patterns 太窄，大量语义上需要搜索的问题落回 direct。
- **hybrid 不稳定**: `_HYBRID_PATTERNS` 只匹配明确的 engineering analysis 句式，很多"结合代码看看"的变体 miss。

### 5.4 升级方案：Two-Stage Router

```python
class TwoStageRouter:
    """Stage 1: 快速规则分类 (ms 级) → Stage 2: LLM 置信度判断 (仅边缘 case)"""
    
    def classify(self, text: str) -> tuple[QueryRoute, float]:
        # Stage 1: High-confidence keyword match
        route, confidence = self._rule_classify(text)
        if confidence >= 0.9:
            return route, confidence
        
        # Stage 2: LLM classifier (仅用于边缘 case)
        return self._llm_classify(text), 0.7
    
    def _rule_classify(self, text: str) -> tuple[QueryRoute, float]:
        """关键词 + 语义特征 → 路由 + 置信度"""
        # 不是简单的 regex 匹配，而是多特征打分
        scores = {
            QueryRoute.DIRECT: self._score_direct(text),
            QueryRoute.RAG: self._score_rag(text),
            QueryRoute.AGENT: self._score_agent(text),
            QueryRoute.MCP_TOOL: self._score_mcp(text),
            QueryRoute.HYBRID: self._score_hybrid(text),
        }
        best = max(scores, key=scores.get)
        return best, scores[best] / sum(scores.values())
```

**关键改进**：
- 打分替代 yes/no → 可得置信度
- 低置信度 (<0.9) → LLM classifier
- 英文 regex 与中文 regex 并行

---

## 6. Observability 分析

### 6.1 当前 Trace Schema 缺口

当前 [RuntimeTrace](backend/trace/schema.py) 记录：

```
✅ route decision + timestamp
✅ tool calls (name, input, output) — 但 agent 路径未连接！
✅ response (answer, mode, latency_ms, error)
❌ llm_start / llm_end
❌ token_usage (prompt_tokens, completion_tokens)
❌ retrieval_time
❌ embedding_time
❌ rerank_time
❌ tool_start / tool_end per tool
❌ retry_count
❌ timeout_reason
❌ degradation_reason
❌ reasoning_content_present
❌ parser_fallback_used
❌ mcp_server_status
```

### 6.2 致命缺口：Agent Tool Calls 不在 Trace 中

**证据**：[trace 9f2258407a](backend/traces/9f2258407a9d40939a400b78525b94e1.json)

```json
{
  "query": "最近发生了什么大事",
  "route": "agent",
  "tools": null,       // ← 始终为 null！
  "latency_ms": 28108  // 28 秒但不知道时间花在哪
}
```

**根因**：[agent_tool_loop.py:175](backend/chat/agent_tool_loop.py#L175)

```python
def run_tool_loop(llm_with_tools, messages, tools, *,
                  max_rounds=3, final_nudge=_FINAL_NUDGE,
                  collector: TraceCollector | None = None):  # ← 默认 None
```

[agent_runner.py:175](backend/chat/agent_runner.py#L175) 调用时不传 collector：

```python
answer, tool_records = run_tool_loop(
    llm_with_tools, messages, tools,
    max_rounds=rounds, final_nudge=_AGENT_FINAL_NUDGE,
    # ← collector 未传递！
)
```

同样，[mcp_tool_runner.py:64](backend/chat/mcp_tool_runner.py#L64) 也不连接 trace。

### 6.3 必须新增的 Trace 字段

```python
class EnhancedToolExecutionStage(BaseModel):
    started_at: str
    finished_at: str | None = None
    calls: list[EnhancedToolCallRecord] = []
    total_rounds: int = 0
    mcp_server_status: str | None = None  # "healthy" / "degraded" / "unavailable"

class EnhancedToolCallRecord(BaseModel):
    tool_name: str
    input: Any
    output: Any
    started_at: str    # ← 新增
    finished_at: str   # ← 新增
    duration_ms: float # ← 新增
    status: str        # ← "success" / "error" / "timeout"
    retry_count: int = 0  # ← 新增
    source: str        # ← "local" / "mcp"

class LLMInvocationRecord(BaseModel):
    started_at: str
    finished_at: str
    duration_ms: float
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    reasoning_tokens: int | None = None
    tool_calls_count: int = 0
    parser_fallback_used: bool = False
```

### 6.4 OpenTelemetry 兼容

```python
# 当前: 自研 TraceCollector
# 建议: 改为 OpenTelemetry Span，保留 TraceCollector 作为高层封装

from opentelemetry import trace
tracer = trace.get_tracer(__name__)

with tracer.start_as_current_span("agent.tool_loop") as span:
    span.set_attribute("max_rounds", max_rounds)
    span.set_attribute("tools_count", len(tools))
    
    with tracer.start_as_current_span("agent.llm.invoke") as llm_span:
        result = llm.invoke(messages)
        llm_span.set_attribute("tokens", result.usage.total_tokens)
```

导出到 Langfuse / Jaeger / Zipkin 任选。

---

## 7. Self-awareness 系统分析

### 7.1 数据来源图

```
SelfAwarenessService
  ├─ snapshot.json (磁盘缓存)
  │   └─ build_snapshot() ← scan() + RAGConfig() + MCP registry
  │       ├─ RAGConfig() — LLM_MODEL, LLM_TEMPERATURE, EMBEDDING_MODEL...
  │       ├─ MCP Registry — loaded_tools, mcp_enabled
  │       ├─ Skills metadata — local_skills
  │       ├─ Memory stats — SQLite count
  │       └─ File scanner — modules list, env_keys, repo_root
  │
  ├─ is_self_awareness_question() — regex trigger (仅中文)
  └─ format_architect_system_block() — 生成 Markdown 注入 system prompt
```

### 7.2 Self-awareness 61% 根因

**问题 1：触发词仅覆盖中文**

[service.py:233-240](backend/self_awareness/service.py#L233) 中 `is_self_awareness_question` 的 4 组 regex 全部是中文模式：

```python
triggers = (
    r"你是谁|你能做什么|你的.*策略|你的.*知识库|你的.*记忆",
    r"有什么\s*skill|哪些工具|能操作哪些|mcp\s*工具",
    r"搜索策略|如何处理上下文|知识库结构|记忆机制",
    r"self.?aware|架构|怎么实现的",
)
```

英文问题 "What embedding model are you using" 不触发。但评测用的 4 个问题全是中文 → 所以不是主因。

**问题 2：`"你现在是什么模型"` 不触发**

评测中 `"你有哪些工具"` (FAIL, score=0.0) — 应该触发 `r"哪些工具"` 但 score 为 0。说明回答中没包含快照字段。可能原因：
- 路由走了 DIRECT 但没注入 architect document（`is_self_awareness_question` 返回 False）
- 或者回答了但没有包含 `available_skills` 等关键词

**问题 3：architecture document 注入后 LLM 不一定使用**

即使 `format_architect_system_block()` 正确注入了 ~100 行的系统拓扑信息，LLM 可能忽略或只采纳部分。没有强制约束 "必须从快照中引用数据"。

**问题 4：快照数据不完整**

- `memory_stats` 只在 `refresh_snapshot()` 时更新一次（启动时），后续对话中的记忆变化不反映
- 没有实时工具执行状态（哪些工具最近成功/失败过）

### 7.3 改进方案：RuntimeState + CapabilityRegistry

```python
@dataclass
class RuntimeState:
    """单一真实来源 — 所有组件向它注册"""
    llm: LLMState          # model, provider, temperature, token_usage
    embedding: EmbedState  # model, device, dims
    memory: MemoryState    # type, hot_count, warm_count
    tools: ToolRegistry    # local + MCP, health status
    routes: RouteState     # active modes, recent decisions
    vector_store: VSState  # type, path, collection, doc_count
    
    def snapshot(self) -> dict: ...
    def health_report(self) -> dict: ...

class CapabilityRegistry:
    """管理 agent 能力声明 + 自我描述"""
    def describe(self, capability: str) -> str: ...
    def inject_into_prompt(self, question: str) -> str: ...
```

---

## 8. 工业级重构路线

### Phase 1 — 必须修（P0，1-2 周）

| # | 修改 | 文件 | 风险 | 工作量 | 收益 |
|---|------|------|------|--------|------|
| 1.1 | **SQLite 调用移出 event loop** | [chat_service.py:87-88](backend/chat/chat_service.py#L87) [chat_service.py:132-133](backend/chat/chat_service.py#L132) | 低 | 2h | 消除请求排队 |
| 1.2 | **search_engine 并发 failover** | [search_engine.py:69-106](backend/skills/search_engine.py#L69) | 中 | 4h | 减少 40-60s 最坏延迟 |
| 1.3 | **Agent tool calls 接入 TraceCollector** | [agent_runner.py:175](backend/chat/agent_runner.py#L175) [agent_tool_loop.py:175](backend/chat/agent_tool_loop.py#L175) | 低 | 2h | 可观测 agent 内部 |
| 1.4 | **路由扩展：覆盖"的事情/的事件/出什么事"** | [query_router.py:62-80](backend/chat/query_router.py#L62) | 低 | 1h | 修复已知路由 miss |
| 1.5 | **`<search_web>` 标签 parser 支持** | [tool_parser.py:304](backend/chat/tool_parser.py#L304) | 低 | 1h | 修复 LLM 自创格式 |
| 1.6 | **MCP schema 转换失败日志** | [registry.py:199](backend/mcp/registry.py#L199) | 低 | 30min | 可发现静默丢失的工具 |

### Phase 2 — 架构升级（P1，2-4 周）

| # | 修改 | 文件 | 风险 | 工作量 | 收益 |
|---|------|------|------|--------|------|
| 2.1 | **LLMClient 单例化 + 连接池** | [llm_client.py](backend/rag/llm_client.py) + 所有调用方 | 中 | 4h | 减少 200-500ms/请求 |
| 2.2 | **MCP invoke 改为全异步** | [manager.py](backend/mcp/manager.py) + [agent_tool_loop.py](backend/chat/agent_tool_loop.py) | 高 | 1-2d | 消除跨线程 async bridge |
| 2.3 | **Two-Stage Router** | [query_router.py](backend/chat/query_router.py) | 中 | 2d | 路由准确率 86%→95%+ |
| 2.4 | **tool_parser 结构化重构** | [tool_parser.py](backend/chat/tool_parser.py) | 中 | 1d | 消除正则脆弱性 |
| 2.5 | **RAGConfig 单例缓存** | [config.py](backend/rag/config.py) | 低 | 1h | 减少读盘 |
| 2.6 | **Self-awareness 触发词扩展（英文 + 模型身份）** | [service.py:233](backend/self_awareness/service.py#L233) | 低 | 30min | self-awareness 61%→80%+ |

### Phase 3 — 工业级 Runtime（P2，4-8 周）

| # | 修改 | 涉及 | 风险 | 工作量 | 收益 |
|---|------|------|------|--------|------|
| 3.1 | **OpenTelemetry 集成** | trace 系统全量替换 | 高 | 1w | 可导出到 Langfuse/Jaeger |
| 3.2 | **RuntimeState + 依赖注入** | 全局单例替换为 DI 容器 | 高 | 2w | 可测试、可配置 |
| 3.3 | **MCP Process Pool** | [client.py](backend/mcp/client.py) + [manager.py](backend/mcp/manager.py) | 高 | 1w | MCP 稳定性 |
| 3.4 | **LLM 结果缓存** | [llm_client.py](backend/rag/llm_client.py) | 中 | 3d | 相同问题秒回 |
| 3.5 | **Chroma connection pool** | [vector_store.py](backend/rag/vector_store.py) | 中 | 2d | 并发检索 |
| 3.6 | **Token usage tracking** | 全链路 | 中 | 3d | 成本可见 |

---

## 9. Top 5 线上事故风险

### 🥇 #1: search_engine 顺序超时导致请求堆积

**位置**: [search_engine.py:69-106](backend/skills/search_engine.py#L69)  
**场景**: Tavily API 宕机 → 超时 25s → Brave 也慢 → 超时 25s → DDG parse 失败 → 65s 后才返回  
**后果**: 用户发起 10 个搜索类请求 → 线程池耗尽 → 所有请求排队 → 服务不可用  
**修复**: 并发请求 + `asyncio.wait_for` + 取最先返回

### 🥈 #2: `invoke_tool_sync` 死锁

**位置**: [manager.py:99-127](backend/mcp/manager.py#L99)  
**场景**: MCP tool 调用在 thread pool 中执行 `future.result(timeout=30)`，如果事件循环正忙于另一个 MCP 调用，形成死锁  
**后果**: 线程池线程全部阻塞在 `future.result()` → 无可用线程 → 服务假死  
**修复**: 改为全异步 tool execution

### 🥉 #3: SQLite on event loop → event loop 阻塞

**位置**: [chat_service.py:87-88](backend/chat/chat_service.py#L87) [chat_service.py:132-133](backend/chat/chat_service.py#L132)  
**场景**: 高并发下 SQLite 写锁竞争 → `_safe_memory_append` 阻塞 200ms+ → event loop 暂停  
**后果**: 所有请求（包括 health check）延迟上升、超时  
**修复**: `asyncio.to_thread` 包裹所有 SQLite 调用

### 4️⃣ #4: tool_parser 误伤 → 工具静默不执行

**位置**: [tool_parser.py:226-325](backend/chat/tool_parser.py#L226)  
**场景**: LLM 输出新格式 tool call（如 `<search_web> <query>...</query> </search_web>`）→ parser 不识别 → 工具不执行 → XML 泄漏给用户  
**后果**: 用户看到未执行的 tool call 标签，系统失去功能性  
**修复**: 结构化 parser + 未知格式日志告警

### 5️⃣ #5: MCP schema 静默丢弃 → 工具不可见

**位置**: [registry.py:199](backend/mcp/registry.py#L199)  
**场景**: MCP server 升级后发布新 schema（含 `enum`/`$ref` 类型）→ `_schema_to_pydantic` 返回 `None` → 工具从注册表中消失  
**后果**: 用户依赖的 MCP 工具突然不可用，无告警  
**修复**: 失败时记录 ERROR 日志 + 降级为 `{"type": "object", "properties": {}}` 而非丢弃

---

## 附录 A：代码修改速查表

| 优先级 | 文件:行号 | 问题 | 修改 |
|--------|----------|------|------|
| P0 | [chat_service.py:87-88](backend/chat/chat_service.py#L87) | SQLite on event loop | `await asyncio.to_thread(self._memory.get_recent_history, ...)` |
| P0 | [chat_service.py:132-133](backend/chat/chat_service.py#L132) | SQLite on event loop | `await asyncio.to_thread(self._memory.append_message, ...)` |
| P0 | [search_engine.py:69-106](backend/skills/search_engine.py#L69) | 顺序超时 | `asyncio.gather` + `FIRST_COMPLETED` |
| P0 | [agent_runner.py:175](backend/chat/agent_runner.py#L175) | trace 断连 | 传递 `collector` 参数 |
| P0 | [agent_tool_loop.py:175](backend/chat/agent_tool_loop.py#L175) | collector=None | 接收并传递 collector |
| P1 | [query_router.py:62-80](backend/chat/query_router.py#L62) | 路由 miss | 新增 `的事情\|的事件\|出什么事\|有什么大事` |
| P1 | [tool_parser.py:304](backend/chat/tool_parser.py#L304) | parser gap | 新增 `<tool_name> <param>...</param> </tool_name>` 格式 |
| P1 | [registry.py:199](backend/mcp/registry.py#L199) | 静默丢弃 | 添加 `_logger.error` + 降级 schema |
| P1 | [manager.py:99-127](backend/mcp/manager.py#L99) | 跨线程阻塞 | 改为 async def |
| P2 | [llm_client.py:75](backend/rag/llm_client.py#L75) | 无连接复用 | 单例 + `requests.Session` 复用 |
| P2 | [config.py:96](backend/rag/config.py#L96) | 过度创建 | 单例缓存 |
| P2 | [service.py:233](backend/self_awareness/service.py#L233) | 仅中文 | 新增英文触发词 + "是什么模型" |

## 附录 B：评测数据集扩展对照

| 维度 | 旧条数 | 新条数 | 新增覆盖 |
|------|--------|--------|---------|
| routing.json | 17 | 55 | 英文提问、口语变体、边界 case |
| self_awareness.json | 4 | 15 | 模型身份、记忆机制、路由/分块/MCP |
| quality.json | 5 | 15 | 英文回答、代码生成、系统设计 |
| latency.json | 5 | 14 | 5 种 route 全覆盖 |
| mcp.json | 4 | 15 | 文件搜索、递归列出、写入测试 |
| routing_labels.json | 37 | 53 | 与 routing 对齐 |
