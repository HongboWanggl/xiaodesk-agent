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
  SR[语义路由器\nclassify_detailed\nLLM 分类 + 3 条规则 + 自省]
  GW[rag_gateway.execute]
  Direct[Direct LLM]
  RAG[RAGPipeline]
  Hybrid[selective_hybrid]
  Agent[agent_runner\nPlanner: 快模型多轮工具\nSynthesizer: 主模型总结]
  MCP[mcp_tool_runner\nPlanner: 快模型决策\nSynthesizer: 主模型总结]
  Resp[AgentResponse v1]

  User --> Tauri --> React --> API --> FastAPI --> CS
  CS --> SR --> GW
  GW --> Direct & RAG & Hybrid & Agent & MCP
  Direct & RAG & Hybrid & Agent & MCP --> Resp
```

**横切能力**

| 能力 | 机制 | 路径 |
|------|------|------|
| 语义路由 | LLM 分类 + 3 条确定性规则 + 自省检测，XML 结构化 prompt | `query_router.py:classify_detailed` |
| Planner-Synthesizer | 快模型工具决策，主模型干净上下文总结。消息隔离防止 thinking/non-thinking 混用 | `agent_tool_loop.py`, `mcp_tool_runner.py` |
| 消息隔离 | Synthesizer 只收 system + 原始问题 + 工具结果，不收 Planner 的 assistant 历史 | `agent_tool_loop.py:_build_synthesizer_context` |
| 自我认知 | 语义路由自动检测自省问题 → `DIRECT` + Architect 蓝图 | `query_router.py`, `self_awareness/` |
| 温记忆 | `warm_facts` → `<user-preferences>`（强约束）+ `<memory-context>`（弱参考） | `memory_context.py` |
| 偏好处理 | `pref:` 前缀键自动提取，注入 system prompt 顶部 | `memory/preferences.py`, `memory_extractor.py` |
| 热记忆 | `chat_history` → `history_to_messages` | `sqlite_store.py` |
| Token 追踪 | 线程级累加器，每次请求结束写入 trace | `llm_client.py`, `trace/` |
| 嵌入模型 | `BAAI/bge-small-zh-v1.5`（512 维，中英双语） | `rag/config.py` |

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
  CS->>CS: reset_token_accumulator
  CS->>MEM: get_recent_history / get_all_facts (asyncio.to_thread)
  CS->>SR: classify_detailed(message) → (route, is_self_aware)
  alt is_self_aware
    CS->>CS: route := DIRECT + 注入 Architect 蓝图
  end
  CS->>GW: execute(route, self_awareness, memory, collector)
  GW->>LLM: 按路由 invoke / tool loop
  GW-->>CS: GatewayResult(AgentResponse)
  CS->>CS: get_cumulative_tokens → collector.record_response
  CS->>MEM: append user + assistant (asyncio.to_thread)
  CS-->>API: ChatResult
  API-->>FE: AgentResponse v1
  Note over CS: asyncio.create_task memory_extractor
```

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

路由 prompt 使用 XML 结构化分区（`<json_schema>` / `<routes>` / `<boundary_rules>` / `<confidence_scoring>`），显式禁止 markdown 代码块包裹。与旧版 40 条正则相比，LLM 意图理解覆盖中英文，自省检测在同一调用中完成。

---

### 2.3 Agent 工具链（Planner-Synthesizer）

```mermaid
flowchart TD
  AR[run_agent] --> BIND[llm.bind_tools + llm_fast.bind_tools]
  BIND --> LOOP[run_tool_loop max 3 rounds]
  LOOP --> INV_PLAN[Planner: LLM_MODEL_FAST\n多轮工具决策]
  INV_PLAN --> PARSE[extract_tool_calls]
  PARSE -->|有工具| EXEC[execute_tool / ToolMessage]
  EXEC --> INV_PLAN
  PARSE -->|无工具| CHECK{tool_records 非空\n且 llm_fast 非空?}
  CHECK -->|是| CTX[_build_synthesizer_context\nSystem + 原始问题 + 工具结果]
  CTX --> INV_SYNTH[Synthesizer: LLM_MODEL\n最终回答]
  CHECK -->|否| OUT[sanitize → answer]
  INV_SYNTH --> OUT
```

**消息隔离机制**：

- **Planner**（快模型）：多轮工具调用，拥有完整对话历史。每轮产出 assistant 消息和工具结果，用于下一轮决策
- **Synthesizer**（主模型）：新建干净上下文，只含 `[SystemMessage, HumanMessage(原始问题), HumanMessage(格式化工具结果)]`。不接收 Planner 的任何 assistant 消息
- **为什么需要**：thinking 模型（如 `deepseek-v4-pro`）要求所有 assistant 消息携带 `reasoning_content`。非 thinking 模型（如 `deepseek-chat`）不产生此字段。消息隔离从根源消除混用冲突

| 组件 | 路径 | 职责 |
|------|------|------|
| Planner | `agent_tool_loop.py:run_tool_loop` | 多轮 LLM 工具决策 |
| Synthesizer 上下文 | `agent_tool_loop.py:_build_synthesizer_context` | 构建干净上下文 |
| 本地工具 | `skills/desktop_skills.py` | `search_web`, `open_url_in_browser`, `get_system_status` |
| 搜索实现 | `skills/search_engine.py` | 并发 failover：Tavily / Brave / DuckDuckGo |
| 解析 | `chat/tool_parser.py` | 兼容 `<tool_call>`、`<function_calls>`、`<search_web>` |
| reasoning 回传 | `chat/message_preservation.py` | Planner 内部 preservation 链路 |

---

### 2.4 MCP 执行

```mermaid
flowchart TD
  LIFE[lifespan mcp_startup] --> MGR[MCPManager]
  MGR --> REG[ToolRegistry]
  ROUTE[mcp_tool] --> RUN[run_mcp_tool]
  RUN --> TC_FAST[Planner: LLM_MODEL_FAST → tool_calls]
  TC_FAST --> EXEC[_run_single_tool_call\n→ collector.record_tool_call]
  EXEC --> SYNTH[Synthesizer: LLM_MODEL\n_build_mcp_synthesizer_context]
  FAIL[未就绪] --> FB[rag_gateway → direct]
```

MCP 路径同样使用消息隔离——Synthesizer 接收干净上下文，不含 Planner assistant 历史。

---

### 2.5 对话 LLM 层

| 组件 | 路径 | 说明 |
|------|------|------|
| HTTP 客户端 | `rag/llm_client.py` | `POST {base}/chat/completions`，线程级 token 累加 |
| LangChain 适配 | `rag/stateless_chat_model.py` | `StatelessChatModel(BaseChatModel)`，`bind_tools` |
| 工厂 | `rag/llm_setup.py` | `LLMFactory.create(model=...)` |
| thinking 拦截 | `rag/llm_client.py:normalize_chat_model` | 已知 thinking 模型名自动替换为安全默认值 |

---

### 2.6 记忆系统

```
SQLiteMemoryStore
├── chat_history (热记忆)
│   └── 每轮消息存一行 → 下次取最近 6 条 → 注入消息列表
│
└── warm_facts (温记忆)
    ├── 后台 LLM 从对话提取 → upsert(key, value)
    ├── pref:* 键 = 偏好（强约束 <user-preferences> 注入）
    ├── 其他键 = 事实（弱参考 <memory-context> 注入）
    └── format_warm_memory_block() 自动分离两类
```

### 2.7 评测

| 维度 | 数据集 | 说明 |
|------|--------|------|
| Routing | `routing.json` (55 条) | HTTP + 本地语义路由对照 |
| Quality | `quality.json` | 空答 / 降级率 |
| Latency | `latency.json` | 分位延迟，by_mode |
| Self-awareness | `self_awareness.json` | 回答 vs 快照字段命中 |
| MCP | `mcp.json` | 成功率 / fallback |
| Preferences | `preferences.json` | `pref:` 键提取 precision/recall/F1 |
| Token Usage | trace 文件 | 总 token / 平均每请求，since 时间窗过滤 |
| Stability | `--stability` | 压力测试与延迟漂移 |

---

## 3. 模块职责索引

### `backend/chat/`

| 文件 | 职责 |
|------|------|
| `chat_service.py` | 编排、记忆、路由调用、trace、token |
| `query_router.py` | 语义路由：LLM 意图分类 + 3 条规则 + 自省检测，XML 结构化 prompt |
| `rag_gateway.py` | 路由分发 + 降级 |
| `agent_runner.py` | Agent system prompt + 双模型创建 |
| `agent_tool_loop.py` | Planner-Synthesizer 多轮 ReAct + `_build_synthesizer_context` |
| `mcp_tool_runner.py` | MCP Planner-Synthesizer + `_build_mcp_synthesizer_context` |
| `tool_parser.py` | 多格式工具调用解析 |
| `message_preservation.py` | reasoning_content 回传 + as-is 追加 |
| `response_contract.py` | AgentResponse v1 |
| `memory_context.py` | 热/温记忆格式化（偏好分离） |
| `memory_extractor.py` | 异步温记忆 LLM 提取 |

### `backend/rag/`

| 文件 | 职责 |
|------|------|
| `pipeline.py` | ingest / query / selective hybrid |
| `config.py` | `.env` 配置（`LLM_MODEL_FAST` / `EMBEDDING_MODEL`） |
| `llm_client.py` | HTTP 客户端 + token 累加 + thinking 拦截 |
| `stateless_chat_model.py` | LangChain 适配 + reasoning 回传 |

### `backend/memory/`

| 文件 | 职责 |
|------|------|
| `sqlite_store.py` | `chat_history` + `warm_facts` |
| `preferences.py` | 偏好读写 API |
| `conversation.py` | `MemoryStore` 协议 |

---

## 4. 性能与瓶颈

| 瓶颈 | 原因 | 位置 |
|------|------|------|
| 语义路由 LLM 调用 | 每次请求 ~1s | `query_router.py:_classify_via_llm` |
| Agent 多轮 LLM | Planner N 轮 + Synthesizer 1 轮 | `agent_tool_loop.py` |
| 搜索并发 failover | ThreadPoolExecutor + FIRST_COMPLETED | `search_engine.py` |
| SQLite 已异步化 | `asyncio.to_thread` | `chat_service.py` |
| MCP stdio | 子进程 + 跨线程 bridge | `mcp/manager.py` |

---

## 5. 扩展点

| 扩展 | 做法 |
|------|------|
| 新工具 | `skills/desktop_skills.py` `@tool` |
| 新搜索源 | `search_engine.py` 并发池 |
| Embedding 路由 | `query_router.py` 替换 LLM 分类为语义相似度 |
| 流式输出 | HTTP SSE + `llm_client` 流式解析 |
| 语义记忆检索 | 向量化 `warm_facts` → Chroma 相似度过滤 |
