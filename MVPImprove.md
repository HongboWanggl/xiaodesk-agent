# XiaoDesk 48-Hour MVP++ Runtime Optimization Plan

> 目标：eval 分数 63 → 80+，不做大型架构重构，只做低风险高收益小改动

---

## 改动总览

| # | 优先级 | 改动 | 涉及文件 | 预估工作量 | eval 收益 |
|---|--------|------|---------|-----------|----------|
| 1 | P0 | Agent tool trace 断链修复 | 4 文件 | 1h | MCP Success 46%→可测量 |
| 2 | P0 | SQLite 异步化 | 1 文件 | 1h | Latency P95 - 200ms |
| 3 | P0 | search_engine 并发 failover | 1 文件 | 2h | Agent P95 - 30~50s |
| 4 | P1 | Tool parser 扩展 | 1 文件 | 1.5h | Routing + 稳定性 |
| 5 | P1 | 路由 regex 扩展 | 1 文件 | 1h | Routing 86%→94%+ |
| 6 | P1 | Self-awareness 触发器扩展 | 1 文件 | 1h | Self-awareness 61%→80%+ |

---

## Patch 1：Agent Tool Trace 断链修复 [P0]

### 问题

`run_tool_loop()` 已支持 `collector` 参数并正确调用 `record_tool_call()`，但 `run_agent()` → `_run_agent()` → `rag_gateway.execute()` 整个调用链都没有传递 `collector`。结果：agent 路径的所有工具调用在 trace 中永远是 `"tools": null`。

### 涉及文件（4 个）

- [chat_service.py:107-113](backend/chat/chat_service.py#L107)
- [rag_gateway.py:66-95](backend/chat/rag_gateway.py#L66)
- [agent_runner.py:125-137](backend/chat/agent_runner.py#L125)
- [agent_tool_loop.py:175](backend/chat/agent_tool_loop.py#L175) (已正确实现，无需改)

### 修改方案

**文件 1: [chat_service.py](backend/chat/chat_service.py)**

```diff
-            gw = await asyncio.to_thread(
-                rag_gateway.execute,
-                text,
-                route,
-                self_awareness=self_awareness,
-                memory=memory_ctx,
-            )
+            gw = await asyncio.to_thread(
+                rag_gateway.execute,
+                text,
+                route,
+                self_awareness=self_awareness,
+                memory=memory_ctx,
+                collector=collector,
+            )
```

**文件 2: [rag_gateway.py](backend/chat/rag_gateway.py)**

在 `execute()` 签名中增加 `collector` 参数：

```diff
 def execute(
     query: str,
     route: QueryRoute,
     *,
     self_awareness: str = "",
     memory: MemoryContext | None = None,
+    collector: TraceCollector | None = None,
 ) -> GatewayResult:
```

在 `_run_agent` 和 `_run_mcp_tool` 调用处传递 collector：

```diff
         if route is QueryRoute.AGENT:
-            result = _run_agent(q, self_awareness=self_awareness, memory=mem, latency_ms=_elapsed())
+            result = _run_agent(q, self_awareness=self_awareness, memory=mem, latency_ms=_elapsed(), collector=collector)
         elif route is QueryRoute.MCP_TOOL:
-            result = _run_mcp_tool(q, self_awareness=self_awareness, memory=mem, latency_ms=_elapsed())
+            result = _run_mcp_tool(q, self_awareness=self_awareness, memory=mem, latency_ms=_elapsed(), collector=collector)
```

需要在文件顶部增加 import：

```diff
+from backend.trace.collector import TraceCollector
```

并更新 `_run_agent` 签名：

```diff
 def _run_agent(
     q: str,
     *,
     self_awareness: str,
     memory: MemoryContext,
     latency_ms: float,
+    collector: TraceCollector | None = None,
 ) -> GatewayResult:
-    run = run_agent(q, self_awareness=self_awareness, memory=memory)
+    run = run_agent(q, self_awareness=self_awareness, memory=memory, collector=collector)
```

同样更新 `_run_mcp_tool` 签名：

```diff
 def _run_mcp_tool(
     q: str,
     *,
     self_awareness: str,
     memory: MemoryContext,
     latency_ms: float,
+    collector: TraceCollector | None = None,
 ) -> GatewayResult:
```

**文件 3: [agent_runner.py](backend/chat/agent_runner.py)**

```diff
+from backend.trace.collector import TraceCollector

 def run_agent(
     question: str,
     *,
     self_awareness: str = "",
     memory: MemoryContext | None = None,
     max_tool_rounds: int = MAX_AGENT_TOOL_ROUNDS,
+    collector: TraceCollector | None = None,
 ) -> ToolRunResult:
```

在调用 `run_tool_loop` 处传递：

```diff
         answer, tool_records = run_tool_loop(
             llm_with_tools,
             messages,
             tools,
             max_rounds=rounds,
             final_nudge=_AGENT_FINAL_NUDGE,
+            collector=collector,
         )
```

### 验证方法

```bash
# 1. 启动后端
uvicorn backend.main:app --reload

# 2. 发送一条 agent 路由的请求
curl -s -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"现在几点"}' | python -m json.tool

# 3. 检查最新 trace 文件中的 tools 字段
ls -lt backend/traces/*.json | head -1 | awk '{print $NF}' | xargs cat | python -m json.tool | grep -A 5 '"tools"'
# 预期: "tools" 不再是 null，至少包含一个 tool call 记录
```

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| Trace tools 有数据 | 0% (agent 始终 null) | 100% |
| MCP Success 可测量 | ❌ (数据缺失) | ✅ |
| 可定位 tool 延迟 | ❌ | ✅ |

---

## Patch 2：SQLite 异步化 [P0]

### 问题

`ChatService.ask()` 在 async 上下文中直接调用 SQLite 同步方法，阻塞 FastAPI event loop。每次请求在 start 阶段等待 SQLite 返回后才进入路由。

### 涉及文件（1 个）

- [chat_service.py:87-88](backend/chat/chat_service.py#L87) — `_safe_get_history` + `_safe_get_facts`
- [chat_service.py:132-133](backend/chat/chat_service.py#L132) — `_safe_memory_append`

### 修改方案

**文件: [chat_service.py](backend/chat/chat_service.py)**

```diff
-        hot_history = self._safe_get_history(sid, limit=HOT_MEMORY_LIMIT)
-        warm_facts = self._safe_get_facts()
+        hot_history = await asyncio.to_thread(self._safe_get_history, sid, HOT_MEMORY_LIMIT)
+        warm_facts = await asyncio.to_thread(self._safe_get_facts)
```

```diff
-        self._safe_memory_append(sid, "user", text)
-        self._safe_memory_append(sid, "assistant", result.response.memory_text())
+        await asyncio.to_thread(self._safe_memory_append, sid, "user", text)
+        await asyncio.to_thread(self._safe_memory_append, sid, "assistant", result.response.memory_text())
```

### 验证方法

```bash
# 启动后端，发送 5 个并发请求测延迟
for i in 1 2 3 4 5; do
  curl -s -o /dev/null -w "req $i: %{time_total}s\n" \
    -X POST http://127.0.0.1:8000/chat \
    -H "Content-Type: application/json" \
    -d '{"message":"你好"}' &
done
wait
# 预期：5 个请求的总耗时接近最慢的单次耗时，而非串行累加
```

### 风险分析

- **风险**: 低。`safe_*` 方法内部已有 try/except 包裹，线程安全由 `SQLiteMemoryStore` 的 `threading.RLock()` 保证。
- 如果 `asyncio.to_thread` 中的 SQLite 异常，会被 `_safe_*` 内部 catch 并返回空值/silent pass，不会 propagate。

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| Event loop 阻塞 | 每次请求阻塞 50-200ms | 0ms |
| 并发请求排队 | 5 并发 ~1000ms | ~200ms |

---

## Patch 3：search_engine 并发 Failover [P0]

### 问题

当前搜索引擎的 failover 是**顺序**的：Tavily(超时 25s) → Brave(超时 25s) → DuckDuckGo(15s)。最坏情况 65 秒。实际 trace 中 agent 请求延迟达 28 秒。

### 涉及文件（1 个）

- [search_engine.py:67-107](backend/skills/search_engine.py#L67)

### 修改方案

使用 `concurrent.futures.ThreadPoolExecutor` 并发发起搜索，`FIRST_COMPLETED` 取最先返回的结果，其余 cancel。

**文件: [search_engine.py](backend/skills/search_engine.py)**

在文件顶部增加 import：

```diff
+from concurrent.futures import ThreadPoolExecutor, FIRST_COMPLETED, wait
```

替换 L67-107 的顺序 failover 逻辑：

```python
    # --- 并发 failover: 谁先返回用谁 ---
    tavily_key = get_dotenv_value("TAVILY_API_KEY")
    brave_key = get_dotenv_value("BRAVE_API_KEY")

    futures_map: dict = {}
    with ThreadPoolExecutor(max_workers=3) as pool:
        if tavily_key:
            futures_map[pool.submit(_search_tavily, q, tavily_key, limit)] = "Tavily"
        if brave_key:
            futures_map[pool.submit(_search_brave, q, brave_key, limit)] = "Brave Search"
        # DuckDuckGo always as last resort
        ddg_future = pool.submit(_search_duckduckgo, q, limit)
        futures_map[ddg_future] = "DuckDuckGo"

        attempts: list[str] = []
        pending = set(futures_map.keys())

        while pending:
            done, pending = wait(pending, timeout=10.0, return_when=FIRST_COMPLETED)
            if not done and pending:
                continue  # timeout but some still running
            for future in done:
                backend_name = futures_map[future]
                try:
                    results = future.result(timeout=0)
                    if results:
                        _logger.info("[search_web] %s ok query=%r count=%d", backend_name, q[:60], len(results))
                        # Cancel remaining futures
                        for f in pending:
                            f.cancel()
                        return results
                    attempts.append(f"{backend_name}：未返回任何结果")
                except Exception as exc:
                    attempts.append(f"{backend_name}：{exc}")
                    _logger.warning("[search_web] %s failed: %s", backend_name, exc)

    hint = (
        "请在项目根 `.env` 配置至少一项：`TAVILY_API_KEY`（推荐）或 `BRAVE_API_KEY`。"
    )
    detail = "；".join(attempts) if attempts else "无可用搜索后端"
    raise SearchEngineError(f"联网搜索失败：{detail}。{hint}", attempts=attempts)
```

### 验证方法

```bash
# 1. 不带 API key 测试（只走 DuckDuckGo）
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d '{"message":"搜索Python最新版本"}' | python -m json.tool | grep -o '"answer":"[^"]*"'

# 2. 带 TAVILY_API_KEY 测试并发
# 在 .env 中配置 TAVILY_API_KEY 后重复
# 预期：延迟显著降低（取最快返回的引擎）
```

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| Agent 单次搜索最坏延迟 | 65s (Tavily 25s + Brave 25s + DDG 15s) | ~15s (取最快) |
| Agent Avg Latency | ~19.6s | ~8-12s |
| Agent P95 Latency | ~55s | ~20-30s |

---

## Patch 4：Tool Parser 鲁棒性增强 [P1]

### 问题

1. LLM 有时自创 `<search_web> <query>...</query> </search_web>` 格式
2. `known_tool_names` 为 None 时接受任何名称 → 可能执行幻觉工具
3. 解析失败时无 warning 日志 → 不知道哪种格式被 miss 了

### 涉及文件（1 个）

- [tool_parser.py](backend/chat/tool_parser.py)

### 修改方案

**A. 新增 `<tool_name> <param>...</param> </tool_name>` 格式支持**

在 [tool_parser.py](backend/chat/tool_parser.py) 中，`_LOCAL_TAG` regex 之后新增：

```python
# 通用 <tool_name> <param>value</param> </tool_name> 格式（LLM 自创 schema）
_TOOL_TAG_BLOCK = re.compile(
    r"<(\w+)\s*>\s*(.*?)\s*</\1>",
    re.IGNORECASE | re.DOTALL,
)
_PARAM_TAG = re.compile(
    r"<(\w+)>\s*(.*?)\s*</\1>",
    re.IGNORECASE | re.DOTALL,
)
```

在 `_parse_text_tool_calls()` 末尾（`return out` 之前）增加解析块：

```python
    # <search_web> <query>...</query> </search_web> 等 LLM 自创标签格式
    for m in _TOOL_TAG_BLOCK.finditer(t):
        name = m.group(1).strip()
        if not name or name in ("function_calls", "invoke", "parameter", "tool_call", "local"):
            continue  # 跳过已知的结构标签
        body = m.group(2).strip()
        args: dict[str, Any] = {}
        if body:
            # 尝试 JSON
            try:
                parsed = json.loads(body)
                if isinstance(parsed, dict):
                    args = parsed
            except json.JSONDecodeError:
                pass
            # 尝试 <param>value</param> 子标签
            if not args:
                for pm in _PARAM_TAG.finditer(body):
                    key = pm.group(1).strip()
                    val = pm.group(2).strip()
                    args[key] = val
            # 兜底：整个 body 作为 query
            if not args and "search" in name.lower():
                args = {"query": body}
        _add(name, args)
```

**B. known_tool_names 缺失时增加 warning**

在 `_add()` 内部函数中 [tool_parser.py:238-244](backend/chat/tool_parser.py#L238)：

```python
    def _add(name: str, args: dict[str, Any]) -> None:
        name = name.strip()
        if not name:
            return
        if known_tool_names and name not in known_tool_names:
            _logger.warning(
                "[tool_parser] skipping tool '%s' — not in known_tool_names list (%d tools)",
                name, len(known_tool_names),
            )
            return
        if known_tool_names is None:
            _logger.warning(
                "[tool_parser] known_tool_names is None — accepting any tool name '%s'. "
                "This may allow hallucinated tool calls.",
                name,
            )
        key = (name, json.dumps(args, sort_keys=True, ensure_ascii=False))
        if key in seen:
            return
        seen.add(key)
        out.append(ParsedToolCall(id=new_tool_call_id(), name=name, args=args))
```

**C. 新增 fallback 日志**

在 `_parse_text_tool_calls()` 的 `return out` 之前：

```python
    if not out and t:
        # 文本非空但没有任何 parser 匹配 → 可能存在未知格式
        _logger.debug(
            "[tool_parser] no tool calls parsed from text len=%d preview=%r",
            len(t), t[:200],
        )
```

### 验证方法

```bash
# 模拟 LLM 输出 <search_web> 标签
python -c "
from backend.chat.tool_parser import _parse_text_tool_calls
text = '<search_web>\n<query>今天重大新闻</query>\n</search_web>'
calls = _parse_text_tool_calls(text)
assert len(calls) == 1, f'Expected 1 call, got {len(calls)}'
assert calls[0].name == 'search_web'
assert calls[0].args == {'query': '今天重大新闻'}
print('PASS')
"
```

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| LLM 自创格式识别 | 0 种格式 | 3+ 种格式 |
| 幻觉工具告警 | 无 | 有 warning |
| parser 调试可见性 | 无 | debug 日志 |

---

## Patch 5：路由 Regex 扩展 [P1]

### 问题

评测中有多条例句路由 miss：
- "今天发生的最大的事情是什么" → direct (应 agent)
- "最近有哪些重要的事件" → direct (应 agent)
- "What happened today" → direct (应 agent)

### 涉及文件（1 个）

- [query_router.py:62-80](backend/chat/query_router.py#L62)

### 修改方案

在 `_WEB_SEARCH_PATTERNS` 中新增 3 条 pattern，在 `_AGENT_PATTERNS` 中扩展英文：

**文件: [query_router.py](backend/chat/query_router.py)**

在 `_WEB_SEARCH_PATTERNS` 的现有 pattern 4 (L62) 附近，将原来的一条拆分为更全面的覆盖：

```diff
     _WEB_SEARCH_PATTERNS: tuple[re.Pattern[str], ...] = (
         re.compile(r"(新闻|头条|热搜|快讯|资讯)"),
         re.compile(r"(搜索|搜一下|搜下|查一下|查查|帮我查|帮我搜|查询一下|lookup)", re.I),
         re.compile(r"(最新|最近).{0,24}(发生|动态|进展|发布|消息|新闻)"),
-        re.compile(r"(今天|昨日|本周|本月).{0,20}(新闻|消息|有什么|发生了什么|发生什么)"),
+        re.compile(r"(今天|昨日|本周|本月|近日|近期).{0,24}(新闻|消息|有什么|发生了什么|发生什么|的事|的事件|大事|出什么事|热点|动态)"),
         re.compile(r"(行业|市场).{0,12}(发生|动态|新闻)"),
+        re.compile(r"(最近|近日|近期|最近几天|这一周).{0,30}(发生了|出了|有什么|有哪些).{0,20}(大事|事情|事件|新闻|热点)"),
         re.compile(r"(价格|股价|汇率|行情|市值).{0,16}(多少|现在|今日|当前)?"),
         re.compile(r"(比特币|btc|以太坊|eth).{0,16}(价格|行情)?", re.I),
         re.compile(r"(对比|比较|哪个好|哪家好|推荐).{0,40}(还是|和|vs|VS|或)", re.I),
         re.compile(
             r"(openai|gpt-?\d*|claude|anthropic|react\s*\d+|vue\s*\d+).{0,24}"
             r"(新特性|新功能|发布|上线|新闻|对比|怎么样)",
             re.I,
         ),
         re.compile(r"(什么是|是什么|介绍一下).{0,20}(公司|产品|平台|模型).{0,12}(最新)?", re.I),
         re.compile(r"latest\s+(news|update|price)", re.I),
         re.compile(r"what\s+happened", re.I),
+        re.compile(r"(current|breaking|trending|today).{0,12}(news|events|headlines)", re.I),
     )
```

在 `_AGENT_PATTERNS` 中新增英文 support：

```diff
     _AGENT_PATTERNS: tuple[re.Pattern[str], ...] = (
         re.compile(r"(打开|访问|浏览|跳转|去).{0,12}(http|https|www\.|\.com|\.cn|百度|谷歌|google|bilibili|github)", re.I),
         re.compile(r"(帮我|请).{0,6}(打开|访问).{0,20}(网页|网站|链接|url)", re.I),
         re.compile(r"open.{0,12}(url|website|browser|http)", re.I),
         re.compile(r"(现在|当前).{0,6}(几点|时间|日期|什么时候)", re.I),
         re.compile(r"(查|看|告诉我).{0,8}(系统状态|本机状态|操作系统)", re.I),
         re.compile(r"what\s+time|system\s+status|open\s+.+\s+in\s+browser", re.I),
+        re.compile(r"(check|show|tell me).{0,12}(system status|current time|os version)", re.I),
     )
```

### 验证方法

```bash
# 用 run_eval 直接测本地路由（不需要后端）
python -m backend.eval.run_eval

# 或者 Python 单测
python -c "
from backend.chat.query_router import QueryRouter
tests = [
    ('今天发生的最大的事情是什么', 'agent'),
    ('最近有哪些重要的事件', 'agent'),
    ('What happened today', 'agent'),
    ('latest AI news', 'agent'),
    ('今天有什么大事', 'agent'),
    ('近日出了什么事', 'agent'),
]
for q, expected in tests:
    actual = QueryRouter.classify(q).value
    status = 'PASS' if actual == expected else f'FAIL (got {actual})'
    print(f'[{status}] {q[:50]}')
"
```

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| Routing Accuracy | 86.4% (~47/55) | 94%+ (~52/55) |
| 英文搜索类路由 | 0% | 60%+ |
| 口语化变体覆盖 | 20% | 80%+ |

---

## Patch 6：Self-Awareness 触发器扩展 [P1]

### 问题

1. `is_self_awareness_question()` 仅覆盖中文，英文问题全部 miss
2. 缺少"是什么模型"/"what model"等常见身份问句
3. LLM 即使收到了 architecture document，也可能忽略它而凭训练记忆回答

### 涉及文件（1 个）

- [service.py:230-241](backend/self_awareness/service.py#L230)

### 修改方案

**A. 扩展触发器 regex**

```diff
     def is_self_awareness_question(self, message: str) -> bool:
         text = (message or "").strip()
         if not text:
             return False
         triggers = (
-            r"你是谁|你能做什么|你的.*策略|你的.*知识库|你的.*记忆",
-            r"有什么\s*skill|哪些工具|能操作哪些|mcp\s*工具",
-            r"搜索策略|如何处理上下文|知识库结构|记忆机制",
-            r"self.?aware|架构|怎么实现的",
+            r"你是谁|你能做什么|你的.*策略|你的.*知识库|你的.*记忆|你是什么模型|你用的什么模型|你现在是什么|你基于什么|你的底层",
+            r"有什么\s*skill|哪些工具|能操作哪些|mcp\s*工具|能调用哪些|tool.*available|list.*tool",
+            r"搜索策略|如何处理上下文|知识库结构|记忆机制|怎么检索|retrieval.*strategy|上下文.*怎么",
+            r"self.?aware|架构|怎么实现的|how.*(work|implement|build|architect)",
+            r"what\s+(model|llm|provider|embedding|vector|database|memory).{0,20}(are you|do you|using|running)",
+            r"how\s+(do you|are you).{0,20}(search|retriev|chunk|embed|rout)",
         )
         return any(re.search(p, text, re.I) for p in triggers)
```

**B. 强制 snapshot 引用 constraint**

在 `format_architect_system_block()` 的返回字符串中，将第一句约束从：

```
"你必须严格依据下列实时代码拓扑、激活配置与工具清单作答；"
"不得编造未列出的模块、路径、参数、工具或服务。"
```

改为更强的指令：

```diff
     return (
         "【XiaoDesk Architect 蓝图 — 自省模式】\n"
-        "你必须严格依据下列实时代码拓扑、激活配置与工具清单作答；"
-        "不得编造未列出的模块、路径、参数、工具或服务。\n"
-        "若问题超出文档范围，应说明「当前运行时快照未包含该信息」，禁止猜测。\n\n"
+        "你正在回答关于自身架构/能力/配置的问题。这是一道「闭卷考试」。\n"
+        "你必须严格依据下列实时代码拓扑、激活配置与工具清单作答；\n"
+        "不得编造未列出的模块、路径、参数、工具或服务。\n"
+        "若问题超出文档范围，应说明「当前运行时快照未包含该信息」，禁止猜测。\n"
+        "对于模型身份问题，必须引用下面 LLM 模型字段的确切值。\n"
+        "对于工具/能力问题，必须逐一列出下面工具箱清单中的条目。\n\n"
         f"{doc}"
     )
```

### 验证方法

```bash
python -c "
from backend.self_awareness.service import get_self_awareness_service
svc = get_self_awareness_service()
tests = [
    ('你现在是什么模型', True),
    ('What model are you running on', True),
    ('你的检索策略是怎么实现的', True),
    ('How does your chunking work', True),
    ('What embedding model do you use', True),
    ('今天天气怎么样', False),
    ('帮我写段代码', False),
]
for q, expected in tests:
    result = svc.is_self_awareness_question(q)
    status = 'PASS' if result == expected else f'FAIL (got {result})'
    print(f'[{status}] {q}')
"
```

### 预估收益

| 指标 | Before | After |
|------|--------|-------|
| Self-awareness Score | 61% | 80%+ |
| 英文自省问题 | 0% | 80%+ |
| 模型身份问题 | 未触发 | 触发 + 引用快照 |

---

## Top 5 ROI 排序（48 小时内）

| 排序 | Patch | 工作量 | eval 影响 | 风险 | 为什么排这里 |
|------|-------|--------|----------|------|-------------|
| **1** | Patch 3: search_engine 并发 | 2h | **Latency P95 -30~50s** | 低 | 单文件改，收益绝对值最大 |
| **2** | Patch 5: 路由 regex | 1h | **Routing 86%→94%** | 极低 | 纯加 pattern，不删不改 |
| **3** | Patch 1: Trace 断链 | 1h | **可测量 MCP** | 低 | 不改业务逻辑，只传参 |
| **4** | Patch 6: Self-awareness | 1h | **Self 61%→80%** | 极低 | 纯加 regex + prompt 微调 |
| **5** | Patch 2: SQLite 异步 | 1h | **P95 -200ms** | 低 | 改动小，并发场景差异明显 |

**建议执行顺序**：先做 2、5（并行，不同文件无冲突），再做 1、3（有依赖关系），最后 4、6（独立文件）。

### 总体预估

| 指标 | Before | After (全部 6 个 patch) |
|------|--------|------------------------|
| Overall Score | ~63 | **80-85** |
| Routing Accuracy | 86.4% | 94%+ |
| Avg Latency | 19.6s | 8-12s |
| P95 Latency | 55s | 20-30s |
| Self-awareness | 61% | 80%+ |
| MCP Success (可测量) | 不可知 | 可追踪 |
