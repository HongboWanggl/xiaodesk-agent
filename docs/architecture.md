# XiaoDesk 架构说明

本文档依据仓库**当前实现**编写，描述模块边界、数据流与扩展点。主要入口：`backend/main.py`、`backend/chat/`、`backend/rag/`、`desktop/src-tauri/`。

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
  QR[QueryRouter]
  GW[rag_gateway.execute]
  Direct[Direct LLM]
  RAG[RAGPipeline]
  Hybrid[selective_hybrid]
  Agent[agent_runner\nagent_tool_loop]
  MCP[mcp_tool_runner]
  Resp[AgentResponse v1]

  User --> Tauri --> React --> API --> FastAPI --> CS
  CS --> QR --> GW
  GW --> Direct & RAG & Hybrid & Agent & MCP
  Direct & RAG & Hybrid & Agent & MCP --> Resp
```

**横切能力（每条对话路径均可能注入）**

| 能力 | 机制 | 路径 |
|------|------|------|
| 自我认知 | 启动/刷新快照；自省问句 → `DIRECT` + `format_architect_system_block()` | `backend/self_awareness/` |
| 温记忆 | `warm_facts` → XML `<memory-context>` | `memory_context.py`, `prompt.py` |
| 热记忆 | `chat_history` → `history_to_messages` | `sqlite_store.py`, `conversation_invoke.py` |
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
  participant SA as SelfAwarenessService
  participant MEM as SQLiteMemoryStore
  participant QR as QueryRouter
  participant GW as rag_gateway
  participant LLM as StatelessChatModel

  FE->>API: {"message"}
  API->>CS: ask(message)
  CS->>MEM: get_recent_history / get_all_facts
  CS->>SA: format_for_system_prompt()
  CS->>QR: classify(message)
  alt is_self_awareness_question
    CS->>CS: route := RAG
  end
  CS->>GW: execute(route, self_awareness, memory)
  GW->>LLM: 按路由 invoke / tool loop
  GW-->>CS: GatewayResult(AgentResponse)
  CS->>MEM: append user + assistant
  CS-->>API: ChatResult
  API-->>FE: AgentResponse v1
  Note over CS: asyncio.create_task memory_extractor
```

| 步骤 | 文件 | 说明 |
|------|------|------|
| HTTP | `backend/api/chat.py` | 入参 `ChatInbound`；出参 `AgentResponse` |
| 编排 | `backend/chat/chat_service.py` | `asyncio.to_thread(rag_gateway.execute)` |
| 路由 | `backend/chat/query_router.py` | 纯规则，无 LLM 分类器 |
| 执行 | `backend/chat/rag_gateway.py` | 分支 + `build_*_response` |
| 出站协议 | `backend/chat/response_contract.py` | v1 统一 JSON |
| 温记忆提取 | `backend/chat/memory_extractor.py` | 每轮结束后异步 LLM 提取 |

**自我认知问句覆盖**：`is_self_awareness_question()` 为真时，`ChatService` 将 `route` **强制设为 `DIRECT`**，并注入 `generate_architect_document` 生成的 Architect 蓝图（不触发 Chroma 检索）；普通对话不注入该文档。

---

### 2.2 查询路由决策树

`classify()` 顺序（`backend/chat/query_router.py`）：

```
输入 message
  ├─ 空 → direct
  ├─ 匹配 _RAG_PATTERNS → rag
  ├─ 匹配 _HYBRID_PATTERNS → hybrid
  ├─ _needs_web_search_agent() → agent   # 新闻、搜索、查一下、价格、对比等
  ├─ 匹配 _AGENT_PATTERNS → agent        # 打开 URL、几点、系统状态
  ├─ MCP_ENABLED 且 _MCP_PATTERNS → mcp_tool
  ├─ _is_direct_intent → direct
  ├─ _HYBRID_FUZZY_ENGINEERING 且无 _KB_HINT → hybrid
  └─ 默认 → direct
```

| 路由 | 执行模块 | HTTP `mode` 典型值 |
|------|----------|-------------------|
| `rag` | `RAGPipeline.query_with_chunks` | `rag` |
| `hybrid` | `query_selective_hybrid` | `rag` 或 `direct` |
| `agent` | `run_agent` → `run_tool_loop` | `agent` |
| `mcp_tool` | `run_mcp_tool` | `mcp_tool`（MCP 未就绪 → direct 降级） |
| `direct` | `build_direct_prompt` / `invoke_with_memory` | `direct` |

Web Search 相关规则（`_WEB_SEARCH_PATTERNS`）示例：新闻、最新/最近、搜索/查一下、价格、产品对比等；排除纯「几点/系统状态」类（走 `_AGENT_PATTERNS`）。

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

**选择性 HYBRID**（`query_selective_hybrid`）：

1. `similarity_search_with_relevance_scores`，top1 分数 `1/(1+distance)`
2. 若 `< HYBRID_RELEVANCE_THRESHOLD` → `_query_direct_locked`（`rag_hit=false`）
3. 否则完整 RAG → `effective_mode=rag`

**「总结我上传的文档」失败常见原因**：未命中 RAG 规则、Chroma 无数据、ingest 0 chunks、HYBRID 降级、嵌入模型与既有集合不兼容、或 LLM 在空 context 下仍通用发挥（prompt 允许弱相关补充）。

---

### 2.4 Agent 工具链（多轮 ReAct）

```mermaid
flowchart TD
  AR[run_agent] --> BIND[llm.bind_tools get_all_tools]
  BIND --> LOOP[run_tool_loop max 3 rounds]
  LOOP --> INV[StatelessChatModel.invoke]
  INV --> PARSE[extract_tool_calls\ntool_parser + native tool_calls]
  PARSE -->|有工具| EXEC[execute_tool / ToolMessage]
  EXEC --> INV
  PARSE -->|无工具| OUT[sanitize_agent_answer → answer]
```

| 组件 | 路径 | 职责 |
|------|------|------|
| 本地工具 | `skills/desktop_skills.py` | `search_web`, `open_url_in_browser`, `get_system_status` |
| 搜索实现 | `skills/search_engine.py` | Tavily / Brave / DuckDuckGo |
| 注册 | `skills/base.py` | `get_all_tools()` 合并 MCP LangChain tools |
| 解析 | `chat/tool_parser.py` | 兼容正文中的 `<tool_call>` 等伪格式 |
| 消息保留 | `chat/message_preservation.py` | thinking 模式 `reasoning_content` 原样回传 |
| 出站 | `build_tool_response` | **不向前端暴露** `tool_calls` |

---

### 2.5 MCP 执行

> 仅 `MCP_ENABLED=true` 时激活（`backend/mcp/config.py`）。

```mermaid
flowchart TD
  LIFE[lifespan mcp_startup] --> MGR[MCPManager]
  MGR --> REG[ToolRegistry]
  ROUTE[mcp_tool] --> RUN[mcp_tool_runner]
  RUN --> TC[tool_calls → execute_tool]
  TC --> FIN[二次 invoke]
  FAIL[未就绪] --> FB[rag_gateway → direct]
```

同步调用从工作线程委托到 asyncio 循环：`asyncio.run_coroutine_threadsafe`（`manager.py`）。  
发现接口：`GET /api/tools`。

---

### 2.6 对话 LLM 层

主链路**不使用** `langchain_openai.ChatOpenAI`：

| 组件 | 路径 | 说明 |
|------|------|------|
| HTTP 客户端 | `rag/llm_client.py` | `POST {base}/chat/completions`，无状态 |
| LangChain 适配 | `rag/stateless_chat_model.py` | `StatelessChatModel(BaseChatModel)`，`bind_tools` |
| 工厂 | `rag/llm_setup.py` | `LLMFactory.create()` |

出站消息剥离 `reasoning_content`；`reasoner` 类模型名会规范为 `deepseek-v4-pro`（避免 thinking 模式 400）。

---

### 2.7 Self-awareness 刷新

```mermaid
flowchart TD
  START[lifespan / POST /api/self/refresh] --> REF[refresh_snapshot]
  REF --> SCAN[scanner.scan]
  SCAN --> EXT[extractor.build_snapshot]
  EXT --> JSON[snapshot.json + 内存 _snapshot]
  CHAT[自省 /chat] --> FMT[format_architect_system_block → DIRECT only]
  API[GET /api/self?question=] --> EXPLAIN[explain_capability 规则匹配]
```

- **非请求级运行时**：快照在刷新时固定；本轮 `route` / `rag_hit` **不**写回自我认知块
- **配置源**：`build_snapshot` 读 `RAGConfig`、MCP `ToolRegistry`、`get_skills_metadata()`、SQLite 统计
- **扫描**：`backend/rag|chat|memory|skills` 文件列表、`.env` 键名、Tauri 快捷键等

`explain_capability()` 仅用于 `GET /api/self?question=`，不注入 `/chat` 主路径。

---

### 2.8 Evaluation

```mermaid
flowchart LR
  BENCH[benchmark.py] --> CLIENT[AgentEvalClient]
  CLIENT --> CHAT & SELF & TOOLS
  RUNNER[runner.py] --> METRICS --> REPORT[JSON+MD]
  OFFLINE[run_eval.py] --> QR[仅 QueryRouter]
```

| 套件 | 数据集 | 说明 |
|------|--------|------|
| Routing | `eval/datasets/routing.json` | HTTP + 本地规则对照 |
| Quality | `quality.json` | 空答 / 降级率 |
| Latency | `latency.json` | 分位延迟 |
| Self-awareness | `self_awareness.json` | 回答 vs 快照字段 |
| MCP | `mcp.json` | 成功率 / fallback |
| Stability | CLI `--stability` | 压力与漂移 |

---

## 3. AgentResponse v1（出站协议）

定义：`backend/chat/response_contract.py`；前端：`desktop/src/types/agent-response.ts`。

| 字段 | 含义 |
|------|------|
| `mode` | `direct` \| `rag` \| `hybrid` \| `agent` \| `mcp_tool` |
| `answer` | 面向用户的 Markdown 正文（记忆持久化也用此字段） |
| `format` | `markdown` / `text` / `structured` |
| `sections` | RAG 时含「检索上下文」；direct 通常无 |
| `tool_calls` | 协议保留；agent/mcp **当前实现为 null**（不泄露工具过程） |
| `metadata` | `latency_ms`, `route`, `retrieved_chunks`, `rag_hit` |

工厂函数：`build_direct_response` / `build_rag_response` / `build_tool_response` / `build_fallback_response`。

---

## 4. 模块职责索引

### `backend/api/`

| 文件 | 职责 |
|------|------|
| `chat.py` | `POST /chat` → `AgentResponse` |
| `upload.py` | `POST /upload` → ingest |
| `health.py` | 健康检查 + LLM 配置摘要 |
| `memory.py` | 温记忆 CRUD、`/api/memory/status` |
| `self.py` | 快照与 `explain_capability` |
| `tools.py` | MCP / 本地工具列表 |

### `backend/chat/`

| 文件 | 职责 |
|------|------|
| `chat_service.py` | 编排、记忆、自我认知、网关 |
| `query_router.py` | 五类路由 + Web Search 规则 |
| `rag_gateway.py` | 统一执行与降级 |
| `agent_runner.py` | Agent system + `run_tool_loop` |
| `agent_tool_loop.py` | 多轮 tool ReAct |
| `mcp_tool_runner.py` | MCP 单轮 tool + 终稿 |
| `tool_parser.py` | 工具调用正文解析 |
| `message_preservation.py` | LLM 消息完整性与 debug 日志 |
| `response_contract.py` | AgentResponse v1 |
| `memory_context.py` | 热/温记忆格式化 |
| `memory_extractor.py` | 异步温记忆 LLM 提取 |
| `conversation_invoke.py` | 多轮 messages 调用 |

### `backend/rag/`

| 文件 | 职责 |
|------|------|
| `pipeline.py` | ingest / query / selective hybrid 单例 |
| `config.py` | `.env` 只读配置 |
| `llm_client.py` | DeepSeek/OpenAI 兼容 HTTP |
| `stateless_chat_model.py` | LangChain 适配 + `bind_tools` |
| `llm_setup.py` | `LLMFactory` |
| `vector_store.py` | Chroma + 相关度分数 |
| `retriever.py` | top-k 检索 |
| `text_splitter.py` | 递归 / 层级 / 语义分块 |
| `prompt.py` | RAG / direct 模板 + 自我认知/温记忆追加 |
| `embeddings_setup.py` | HuggingFace 嵌入 |

### `backend/memory/`

| 文件 | 职责 |
|------|------|
| `sqlite_store.py` | `chat_history` + `warm_facts` |
| `conversation.py` | `MemoryStore` 协议 |
| `vector_memory.py` | 占位 |

### `backend/mcp/`

| 文件 | 职责 |
|------|------|
| `manager.py` | 生命周期、同步 invoke |
| `client.py` | stdio MCP |
| `registry.py` | 工具注册、LangChain 适配、`summary_for_self_awareness` |
| `router.py` | tool → server |
| `servers/shell_server.py`, `git_server.py` | 内置 Server |

### `backend/self_awareness/`

| 文件 | 职责 |
|------|------|
| `scanner.py` | 仓库静态扫描 |
| `extractor.py` | `build_snapshot` |
| `service.py` | 缓存、prompt 格式化、问句识别 |
| `snapshot.json` | 持久化快照 |

### `backend/skills/`

| 文件 | 职责 |
|------|------|
| `desktop_skills.py` | `@tool` 定义（含 `search_web`） |
| `search_engine.py` | 联网搜索实现 |
| `base.py` | 加载、执行、与 MCP 合并 |
| `web_search.py` | `web_search` 别名（兼容） |

### `backend/core/`

| 文件 | 职责 |
|------|------|
| `env_loader.py` | 定位根目录 `.env`；`get_dotenv_value` |
| `startup.py` | `lifespan`：MCP + `refresh_snapshot` |
| `config.py` | `Settings.api_title` |

### `desktop/`

| 路径 | 职责 |
|------|------|
| `src/pages/ChatPage.tsx` | 主聊天 UI |
| `src/hooks/useChatPage.ts` | 发送消息、上传；使用 `response.answer` |
| `src/components/MarkdownMessage.tsx` | Markdown 渲染 |
| `src/components/MemoryPanel.tsx` | 温记忆 |
| `src/services/api.ts` | HTTP 封装 |
| `src-tauri/src/lib.rs` | 托盘、`Ctrl+Shift+Space` |
| `src-tauri/src/backend_process.rs` | 自动 uvicorn |

---

## 5. 运行时生命周期

### 5.1 FastAPI 启动

1. `backend/main.py` → `ensure_project_env()`
2. `lifespan`：`mcp_startup`（可选）→ `refresh_snapshot()`
3. 监听 `8000`

### 5.2 Tauri 启动

1. `BackendProcessManager::ensure_running`
2. 托盘 + 全局快捷键
3. WebView 加载前端

### 5.3 关闭

- `mcp_shutdown()` 结束 MCP 子进程
- Tauri Exit：仅终止本应用拉起的 uvicorn

---

## 6. 性能与瓶颈

| 瓶颈 | 原因 | 位置 |
|------|------|------|
| 同步 LLM | 每请求完整 `invoke`，无 SSE | `llm_client`, `chat_service` |
| 嵌入冷启动 | 首次加载 sentence-transformers | `embeddings_setup.py` |
| Pipeline 锁 | `RAGPipeline` `RLock` 串行 ingest/query | `pipeline.py` |
| Agent 多轮 | 最多 3 轮 tool + 终稿 | `agent_tool_loop.py` |
| MCP stdio | 子进程 + 线程桥接 | `mcp/manager.py` |
| 温记忆提取 | 每轮额外 LLM（异步） | `memory_extractor.py` |

---

## 7. 扩展点

| 扩展 | 做法 |
|------|------|
| 新 MCP Server | `.env` `MCP_SERVERS` 或 `mcp/servers/*` |
| 新本地技能 | `skills/desktop_skills.py` `@tool` + `base._load_tools` |
| 新搜索源 | 扩展 `search_engine.py` |
| 新向量库 | 替换 `VectorStoreService` |
| 流式输出 | HTTP SSE + `llm_client` 流式解析 |
| 统一 RuntimeState | 见下文「演进方向」 |
| 新评测集 | `eval/datasets/*.json` + `runner.py` |

---

## 8. 架构演进方向（Self-awareness / 可观测性）

当前自我认知是**静态快照 + system 附录**，与**本轮** `route` / `rag_hit` / 实际 `tool_calls` 可能不一致。工业级演进可参考：

```
backend/runtime/
  state.py              # RuntimeState（route, rag_hit, tools, …）
  awareness_builder.py  # 配置快照 + 本轮执行合并
  route_explainer.py    # classify 命中规则说明
```

目标能力：

- **Route explainability**：`metadata.route_reason`
- **Retrieval explainability**：chunk score、来源（部分已在 `sections`）
- **Tool introspection**：刷新快照 vs `GET /api/tools` 实时列表
- **配置 vs 本轮**：避免 LLM 仅宣读过时 `snapshot.json`

---

## 9. 相关文档

- [README.md](../README.md) — 快速启动、配置、评测
- [backend/rag/README.md](../backend/rag/README.md) — RAG 管线细节
