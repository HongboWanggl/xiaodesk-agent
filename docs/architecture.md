# XiaoDesk 架构说明

本文档依据仓库**当前实现**编写，描述模块边界、数据流与扩展点。

---

## 1. 总体架构

```mermaid
flowchart TB
  User[User]
  Tauri[Tauri 2\n托盘 + 全局快捷键]
  React[React + Vite\ndesktop/src]
  API[api.ts]
  FastAPI[FastAPI backend.main]
  CS[ChatService]
  SR[语义路由器\nclassify_detailed\nLLM 意图分类 + 3 条规则]
  GW[rag_gateway.execute]
  Direct[Direct LLM]
  RAG[RAGPipeline]
  Hybrid[selective_hybrid]
  Agent[agent_runner\n快模型决策 → 主模型回答]
  MCP[mcp_tool_runner\n快模型决策 → 主模型回答]
  Resp[AgentResponse v1]

  User --> Tauri --> React --> API --> FastAPI --> CS
  CS --> SR --> GW
  GW --> Direct & RAG & Hybrid & Agent & MCP
  Direct & RAG & Hybrid & Agent & MCP --> Resp
```

**横切能力（每条对话路径均可能注入）**

| 能力 | 机制 | 路径 |
|------|------|------|
| 语义路由 | LLM 意图分类 + 3 条确定性规则，同时检测自省问题 | `query_router.py:classify_detailed` |
| 双模型分工 | `LLM_MODEL_FAST` 工具决策，`LLM_MODEL` 最终回答 | `agent_runner.py`, `agent_tool_loop.py` |
| 自我认知 | 语义路由自动检测自省问题 → `DIRECT` + 注入 Architect 蓝图 | `query_router.py`, `self_awareness/` |
| 温记忆 | `warm_facts` → `<user-preferences>`（强约束）+ `<memory-context>`（弱参考） | `memory_context.py` |
| 偏好处理 | `pref:` 前缀键自动提取，注入 system prompt 顶部强约束块 | `memory/preferences.py`, `memory_extractor.py` |
| 热记忆 | `chat_history` → `history_to_messages` | `sqlite_store.py`, `conversation_invoke.py` |
| Token 追踪 | 线程级累加器，每次请求结束写入 trace | `llm_client.py`, `trace/` |
| MCP 生命周期 | `lifespan` → `mcp_startup` / `mcp_shutdown` | `core/startup.py` |
| 配置加载 | 仅项目根 `.env` | `core/env_loader.py`, `rag/config.py` |

---

## 2. 后端主流程

### 2.1 `POST /chat` 生命周期

```mermaid
sequenceDiagram
  participant FE as React api.ts
  participant API as POST /chat
  participant CS as ChatService.ask
  participant SR as classify_detailed
  participant MEM as SQLiteMemoryStore
  participant GW as rag_gateway
  participant LLM as StatelessChatModel

  FE->>API: {"message"}
  API->>CS: ask(message)
  CS->>MEM: get_recent_history / get_all_facts (asyncio.to_thread)
  CS->>SR: classify_detailed(message) → (route, is_self_aware)
  alt is_self_aware
    CS->>CS: route := DIRECT + 注入 Architect 蓝图
  end
  CS->>GW: execute(route, self_awareness, memory, collector)
  GW->>LLM: 按路由 invoke / tool loop
  GW-->>CS: GatewayResult(AgentResponse)
  CS->>MEM: append user + assistant (asyncio.to_thread)
  CS-->>API: ChatResult
  API-->>FE: AgentResponse v1
  Note over CS: asyncio.create_task memory_extractor
```

| 步骤 | 文件 | 说明 |
|------|------|------|
| HTTP | `backend/api/chat.py` | 入参 `ChatInbound`；出参 `AgentResponse` |
| 编排 | `backend/chat/chat_service.py` | `asyncio.to_thread` 隔离同步操作 |
| 路由 + 自省 | `backend/chat/query_router.py` | LLM 语义分类 + 3 条确定性规则 + 自省检测，一次调用完成 |
| 执行 | `backend/chat/rag_gateway.py` | 分支 + `build_*_response` |
| 出站协议 | `backend/chat/response_contract.py` | v1 统一 JSON |
| 温记忆提取 | `backend/chat/memory_extractor.py` | 每轮结束后异步 LLM 提取（含 `pref:` 偏好） |

---

### 2.2 查询路由

`classify_detailed()` 流程（`backend/chat/query_router.py`）：

```
输入 message
  ├─ 空 → (direct, False)
  ├─ 3 条确定性规则（<1ms）
  │   ├─ 纯问候 → direct
  │   ├─ 系统时间 → agent
  │   └─ git 命令 → mcp_tool
  │
  └─ LLM 语义分类（LLM_MODEL_FAST，~1s）
      → JSON {"route": "...", "is_self_awareness": true/false, "confidence": 0.95, "reason": "…"}
      ├─ confidence ≥ 0.6 + 路由有效 → 采用
      └─ 否则 → fallback agent
```

与旧版的区别：
- **旧**：40 条正则表达式，线性优先级匹配，keyword 覆盖率不足
- **新**：LLM 意图理解，中英文统一处理，自省检测在同一调用中完成

| 路由 | 执行模块 | HTTP `mode` 典型值 |
|------|----------|-------------------|
| `rag` | `RAGPipeline.query_with_chunks` | `rag` |
| `hybrid` | `query_selective_hybrid` | `rag` 或 `direct` |
| `agent` | `run_agent` → `run_tool_loop`（快模型决策 + 主模型回答） | `agent` |
| `mcp_tool` | `run_mcp_tool`（快模型决策 + 主模型回答） | `mcp_tool` |
| `direct` | `build_direct_prompt` / `invoke_with_memory` | `direct` |

---

### 2.3 RAG 入库与问答

```mermaid
flowchart LR
  UP[POST /upload] --> TMP[tempfile]
  TMP --> ING[RAGPipeline.ingest]
  ING --> LD[DocumentLoaderService]
  LD --> SP[TextSplitterService]
  SP --> VS[VectorStoreService Chroma]
```

| 阶段 | 模块 |
|------|------|
| 上传 | `backend/api/upload.py` |
| 单例 | `get_rag_pipeline()`（`threading.Lock`） |
| 嵌入 | `EmbeddingFactory` → HuggingFace |
| 问答链 | LCEL：`retriever → format_docs → build_rag_prompt → LLM` |

---

### 2.4 Agent 工具链（多轮 ReAct）

```mermaid
flowchart TD
  AR[run_agent] --> BIND[llm.bind_tools + llm_fast.bind_tools]
  BIND --> LOOP[run_tool_loop max 3 rounds]
  LOOP --> INV_FAST[LLM_MODEL_FAST.invoke\n工具决策]
  INV_FAST --> PARSE[extract_tool_calls]
  PARSE -->|有工具| EXEC[execute_tool / ToolMessage]
  EXEC --> INV_FAST
  PARSE -->|无工具| CHECK{tool_records 非空\n且 llm_fast 非空?}
  CHECK -->|是| INV_MAIN[LLM_MODEL.invoke\n最终回答]
  CHECK -->|否| OUT[sanitize → answer]
  INV_MAIN --> OUT
```

**双模型分工**：
- `LLM_MODEL_FAST`（默认 `deepseek-chat`）：工具决策轮次，不产生 reasoning_content
- `LLM_MODEL`（默认 `deepseek-chat`，可配 `deepseek-v4-pro`）：最终回答生成
- thinking 模型的 `reasoning_content` 在 7 层 preservation 链路中完整回传

| 组件 | 路径 | 职责 |
|------|------|------|
| 本地工具 | `skills/desktop_skills.py` | `search_web`, `open_url_in_browser`, `get_system_status` |
| 搜索实现 | `skills/search_engine.py` | 并发 failover：Tavily / Brave / DuckDuckGo，取最先返回 |
| 注册 | `skills/base.py` | `get_all_tools()` 合并 MCP LangChain tools |
| 解析 | `chat/tool_parser.py` | 兼容 `<tool_call>`、`<function_calls>`、`<search_web>` 等格式 |
| 消息保留 | `chat/message_preservation.py` | reasoning_content 原样回传 + as-is 追加 |
| 出站 | `build_tool_response` | **不向前端暴露** `tool_calls` |

---

### 2.5 MCP 执行

> 仅 `MCP_ENABLED=true` 时激活。

```mermaid
flowchart TD
  LIFE[lifespan mcp_startup] --> MGR[MCPManager]
  MGR --> REG[ToolRegistry]
  ROUTE[mcp_tool] --> RUN[mcp_tool_runner]
  RUN --> TC_FAST[LLM_MODEL_FAST → tool_calls]
  TC_FAST --> EXEC[_run_single_tool_call\n→ collector.record_tool_call]
  EXEC --> FIN[LLM_MODEL → 最终回答]
  FAIL[未就绪] --> FB[rag_gateway → direct]
```

MCP 工具调用完整记录到 trace（与 agent 路径对称）。

---

### 2.6 对话 LLM 层

主链路**不使用** `langchain_openai.ChatOpenAI`：

| 组件 | 路径 | 说明 |
|------|------|------|
| HTTP 客户端 | `rag/llm_client.py` | `POST {base}/chat/completions`，无状态，线程级 token 累加 |
| LangChain 适配 | `rag/stateless_chat_model.py` | `StatelessChatModel(BaseChatModel)`，`bind_tools` |
| 工厂 | `rag/llm_setup.py` | `LLMFactory.create(model=...)` |

**thinking 模型处理**：`reasoning_content` 在 7 层 preservation 链路中完整回传。`normalize_chat_model` 拦截已知 thinking 模型名（`reasoner`/`r1`/`thinking`），替换为安全默认值。

---

### 2.7 Self-awareness 与偏好

```mermaid
flowchart TD
  ROUTE[classify_detailed] -->|is_self_aware=true| DIRECT[route=DIRECT\n注入 Architect 蓝图]
  DIRECT --> LLM[LLM 基于快照回答]
  
  CHAT[对话结束] --> EXT[extract_warm_facts_sync]
  EXT --> PREF{含偏好?}
  PREF -->|是| PREF_STORE[upsert_fact pref:xxx]
  PREF -->|否| FACT_STORE[upsert_fact 普通键]
  PREF_STORE --> NEXT[下次对话]
  FACT_STORE --> NEXT
  NEXT --> INJECT[format_warm_memory_block\n分离偏好与事实]
  INJECT --> SYS[system prompt: <user-preferences> + <memory-context>]
```

- **自省检测**：语义路由器在一次 LLM 调用中同时完成路由分类和自省判断（`is_self_awareness` 字段）
- **偏好提取**：`memory_extractor` 自动提取用户偏好，键名以 `pref:` 前缀标记
- **偏好注入**：`format_warm_memory_block` 分离 `<user-preferences>`（强约束）和 `<memory-context>`（弱参考）
- **快照**：`refresh_snapshot()` 启动时刷新，写入 `snapshot.json`

---

### 2.8 Evaluation

```mermaid
flowchart LR
  BENCH[benchmark.py] --> CLIENT[AgentEvalClient]
  CLIENT --> CHAT & SELF & TOOLS
  RUNNER[runner.py] --> METRICS --> REPORT[JSON+MD]
  OFFLINE[compute_metrics.py] --> TRACES[backend/traces/]
```

| 维度 | 数据集 | 说明 |
|------|--------|------|
| Routing | `routing.json` (55 条) | HTTP + 本地语义路由对照 |
| Quality | `quality.json` | 空答 / 降级率 |
| Latency | `latency.json` | 分位延迟，by_mode |
| Self-awareness | `self_awareness.json` | 回答 vs 快照字段命中 |
| MCP | `mcp.json` | 成功率 / fallback |
| Preferences | `preferences.json` | `pref:` 键提取 precision/recall/F1 |
| Token Usage | trace 文件 | 总 token / 平均每请求，时间窗过滤 |
| Stability | `--stability` | 压力测试与延迟漂移 |

---

## 3. AgentResponse v1（出站协议）

定义：`backend/chat/response_contract.py`。

| 字段 | 含义 |
|------|------|
| `mode` | `direct` \| `rag` \| `hybrid` \| `agent` \| `mcp_tool` |
| `answer` | 面向用户的 Markdown 正文 |
| `format` | `markdown` / `text` / `structured` |
| `sections` | RAG 时含「检索上下文」 |
| `tool_calls` | 协议保留；agent/mcp **当前实现为 null**（不泄露工具过程） |
| `metadata` | `latency_ms`, `route`, `retrieved_chunks`, `rag_hit` |

---

## 4. 模块职责索引

### `backend/chat/`

| 文件 | 职责 |
|------|------|
| `chat_service.py` | 编排、记忆、语义路由调用、trace、token |
| `query_router.py` | 语义路由：LLM 意图分类 + 3 条确定性规则 + 自省检测 |
| `rag_gateway.py` | 统一执行与降级 |
| `agent_runner.py` | Agent system prompt + 双模型创建 |
| `agent_tool_loop.py` | 多轮 tool ReAct + 主模型最终回答 |
| `mcp_tool_runner.py` | MCP 单轮 tool + 双模型分工 |
| `tool_parser.py` | 工具调用正文解析（多格式兼容） |
| `message_preservation.py` | reasoning_content 回传 + as-is 追加 |
| `response_contract.py` | AgentResponse v1 |
| `memory_context.py` | 热/温记忆格式化（偏好分离） |
| `memory_extractor.py` | 异步温记忆 LLM 提取（含 `pref:` 偏好） |
| `conversation_invoke.py` | 多轮 messages 调用 |

### `backend/rag/`

| 文件 | 职责 |
|------|------|
| `pipeline.py` | ingest / query / selective hybrid 单例 |
| `config.py` | `.env` 只读配置（含 `LLM_MODEL_FAST`） |
| `llm_client.py` | HTTP 客户端 + token 累加 + thinking 模型拦截 |
| `stateless_chat_model.py` | LangChain 适配 + reasoning_content 回传 |
| `llm_setup.py` | `LLMFactory`（支持 `model` 覆盖参数） |

### `backend/memory/`

| 文件 | 职责 |
|------|------|
| `sqlite_store.py` | `chat_history` + `warm_facts` |
| `preferences.py` | 偏好读写 API（`get_preferences` / `set_preference`） |
| `conversation.py` | `MemoryStore` 协议 |

### `backend/trace/`

| 文件 | 职责 |
|------|------|
| `collector.py` | `TraceCollector`：route / tool / response / token |
| `schema.py` | `RuntimeTrace`：含 `token_usage` 字段 |

---

## 5. 性能与瓶颈

| 瓶颈 | 原因 | 位置 |
|------|------|------|
| 语义路由 LLM 调用 | 每次请求 ~1s 额外延迟 | `query_router.py:_classify_via_llm` |
| Agent 多轮 LLM | 最多 3 轮 + 最终回答（快模型 + 主模型） | `agent_tool_loop.py` |
| 搜索并发 failover | ThreadPoolExecutor + FIRST_COMPLETED | `search_engine.py` |
| SQLite 已异步化 | `asyncio.to_thread` 包裹 | `chat_service.py` |
| Pipeline 锁 | `RAGPipeline` `RLock` 串行 | `pipeline.py` |
| MCP stdio | 子进程 + 跨线程 async bridge | `mcp/manager.py` |
| Token 累加 | 线程级，零开销 | `llm_client.py` |

---

## 6. 扩展点

| 扩展 | 做法 |
|------|------|
| 新 MCP Server | `.env` `MCP_SERVERS` 或 `mcp/servers/*` |
| 新本地技能 | `skills/desktop_skills.py` `@tool` + `base._load_tools` |
| 新搜索源 | 扩展 `search_engine.py` 并发池 |
| 流式输出 | HTTP SSE + `llm_client` 流式解析 |
| 偏好 API | `preferences.py` 已提供 `get/set/delete`，可接 `/api/preferences` |
| 新评测集 | `eval/datasets/*.json` + `runner.py` 新增 `run_*_eval` |

---

## 7. 相关文档

- [README.md](../README.md) — 快速启动、配置、评测
- [backend/rag/README.md](../backend/rag/README.md) — RAG 管线细节
