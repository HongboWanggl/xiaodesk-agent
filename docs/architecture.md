# XiaoDesk 架构说明

---

## 1. 总体架构

```
┌─────────────────────────────────────────────────────────┐
│                    Tauri 2 桌面壳                        │
│  ┌──────────────────────────────────────────────────┐  │
│  │          React 18 + TypeScript + Vite 5           │  │
│  └──────────────────────────────────────────────────┘  │
│                        │ HTTP                            │
│  ┌──────────────────────────────────────────────────┐  │
│  │              FastAPI (backend/main.py)             │  │
│  │                                                    │  │
│  │  POST /chat  ──→  ChatService.ask()               │  │
│  │                      │                             │  │
│  │         ┌────────────┼────────────┐               │  │
│  │         ▼            ▼            ▼               │  │
│  │     Agent 模式    RAG 模式    Direct 模式          │  │
│  │   (Planner-     (Chroma     (纯 LLM)              │  │
│  │    Synthesizer)   检索)                            │  │
│  │         │            │            │               │  │
│  │         └────────────┴────────────┘               │  │
│  │                      │                             │  │
│  │         ┌────────────┼────────────┐               │  │
│  │         ▼            ▼            ▼               │  │
│  │       Memory      Trace      Self-Awareness       │  │
│  │      (SQLite+     (JSON       (架构快照)           │  │
│  │       Chroma)      落盘)                           │  │
│  └──────────────────────────────────────────────────┘  │
└─────────────────────────────────────────────────────────┘
```

---

## 2. 请求生命周期 (`POST /chat`)

```
POST /chat {"message": "...", "request_id": "xxx"}
  │
  ├─ 1. 重置 Token 累加器
  ├─ 2. 检测确认消息 → 绕过 LLM，直接执行 pending 操作
  ├─ 3. 空消息 → 直接返回 fallback
  │
  ├─ 4. 加载记忆
  │     ├─ 热记忆：SQLite chat_history（最近 6 轮）
  │     ├─ 温记忆：HybridMemoryStore 检索（向量相似度）
  │     └─ 组装为 MemoryContext
  │
  ├─ 5. 语义路由 classify_detailed(message)
  │     ├─ 3 条确定性规则（< 1ms）
  │     ├─ LLM 意图分类（XML 结构化 prompt）
  │     └─ 自省检测 → 刷新快照 + 注入 Architect 蓝图
  │
  ├─ 6. 按路由执行
  │     ├─ AGENT   → Planner-Synthesizer 工具链
  │     ├─ RAG     → Chroma 检索 + LLM 回答
  │     ├─ DIRECT  → 纯 LLM（自省/闲聊/通识）
  │     └─ HYBRID  → 检索相似度低于阈值则降级 DIRECT
  │
  ├─ 7. 后处理
  │     ├─ TraceCollector 记录 route / tool / response → 落盘 JSON
  │     ├─ 记忆写入（热记忆 append + 温记忆异步提取）
  │     └─ Agent 失败时后台触发 SkillEvolver
  │
  └─ 8. 返回 AgentResponse v1
```

---

## 3. 语义路由

`query_router.py` → `classify_detailed(message)` 返回 `(QueryRoute, is_self_aware)`。

### 3.1 三层决策

| 层级 | 机制 | 延迟 |
|------|------|------|
| 确定性规则 | 3 条正则/关键词匹配 | < 1ms |
| 自省检测 | 关键词匹配（你是谁/能做什么/架构等） | < 1ms |
| LLM 分类 | 结构化 XML prompt 多标签分类 | ~1s |

### 3.2 四种路由

| 路由 | 触发条件 | 执行路径 |
|------|---------|---------|
| `AGENT` | 需要工具调用（搜索、文件、系统、git） | Planner-Synthesizer 多轮 ReAct |
| `MCP_TOOL` | 明确需要 MCP 工具 | mcp_tool_runner |
| `RAG` | 知识库、文档内容查询 | Chroma 检索 + LLM |
| `DIRECT` | 问候、通识、自省 | 纯 LLM（自省时注入蓝图） |
| `HYBRID` | 不确定时 | 先检索，相似度低则降级 DIRECT |

---

## 4. Agent 工具链（Planner-Synthesizer）

```
Planner (快速模型 LLM_MODEL_FAST)
  │
  ├─ Round 1 → LLM 决策 → tool_call → 执行 → observation
  ├─ Round 2 → LLM 推理 → tool_call → 执行 → observation
  ├─ Round 3 → LLM 推理 → 文本回答 或 继续 tool_call
  │
  └─ 工具执行完毕
       │
       ▼
Synthesizer (主模型 LLM_MODEL)
  干净上下文 = [System, Human(原始问题), Human(工具结果)]
  → 生成最终中文回答（Summary / Evidence / Final Answer）
```

**关键设计：消息隔离**。Synthesizer 不接收 Planner 的 assistant 消息历史，避免 thinking/non-thinking 模型混用导致 API 400 错误。

**工具列表**：`get_all_tools()` 合并本地 10 个 `@tool` + MCP ToolRegistry 中所有已连接服务器的工具。

**失败检测**：LLM 输出 `[TASK_FAILED]` 标记 → `run.failed = True` → 后台触发 Skill 进化。

### 4.1 确认门

高危操作（workspace 外写/删/危险命令）走二阶段确认：

```
delete_file("C:\...\file.pdf")
  → needs_confirm() → True
  → request_confirm() → 生成确认 ID
  → LLM 告知用户需确认
  → 用户回复"确认"
  → _is_confirmation() → True
  → 绕过 LLM → execute_pending(id) → 执行 + 文件系统验证
```

### 4.2 取消机制

```
前端 Stop 按钮 → POST /chat/cancel?request_id=xxx
  → cancellation.cancel(id) 写入内存标记
  → Agent 循环 10+ 检查点调用 is_cancelled(id)
  → 检测到 → 立即返回 "已取消" + TraceStatus.CANCELLED
```

---

## 5. MCP 子系统

### 5.1 架构

```
MCPConfig (.env)
  │
  ▼
MCPManager (startup/shutdown)
  │
  ├─ MCPClient (filesystem)  ── stdio ── npx @modelcontextprotocol/server-filesystem
  ├─ MCPClient (shell)       ── stdio ── python -m backend.mcp.servers.shell_server
  ├─ MCPClient (git)         ── stdio ── python -m backend.mcp.servers.git_server
  └─ MCPClient (meta_agent)  ── stdio ── python -m backend.mcp.servers.meta_agent_server
       │
       └─ 每个 Client 收集 ToolSpec → ToolRegistry → ToolRouter
```

### 5.2 调用路径

```
LangChain bind_tools(tools)
  │
  ▼
StructuredTool.invoke()
  → mcp_invoke_for_langchain(name, args)
  → MCPManager.invoke_tool_sync(name, args)
  → asyncio.run_coroutine_threadsafe(loop, invoke_tool)
  → ToolRouter.resolve(name) → MCPClient.call_tool()
  → ToolResult
```

### 5.3 Meta-Agent MCP Server

暴露 5 个工具：`generate_skill`、`refine_skill`、`evolve`、`audit_skill`、`refine_from_trace`。Chat Agent 在对话中可直接调用，实现在线 Skill 进化。

---

## 6. Skill 系统 & 自进化

### 6.1 三层技能架构

| 层级 | 存储 | 注入方式 |
|------|------|---------|
| 本地 `@tool` | 代码硬编码 10 个函数 | `bind_tools()` 绑定为 function call |
| MCP 工具 | ToolRegistry 动态注册 | `bind_tools()` 绑定为 function call |
| Skill Prose | `workspace/skills/{name}/skill.yaml` | embedding 检索 → system prompt `active-skills` 块 |

### 6.2 自进化闭环

```
Agent 回答含 [TASK_FAILED]
  │ (异步后台)
  ▼
_should_evolve(trace) → ≥60% 工具调用失败？
  │ YES
  ▼
Meta-Agent 分析轨迹 → 生成 Skill YAML
  │
  ▼
Worker Agent 沙箱测试（受限工具集，最多 3 轮）
  │ 任一 test_case 失败 → 修缮重试（最多 3 次）
  │ 全部通过
  ▼
Overfit 审计（独立 LLM 盲测：只看 name+description）
  │ 任何测试返回空/短答案 → 审计失败 → 废弃
  │ 全部通过
  ▼
pool.promote(STATUS_ACTIVE) → rebuild_embeddings → 下次检索可命中
```

### 6.3 Skill 生命周期

```
draft → testing → active → deprecated
  ↑        │         ↓
  └─ refine ─┘   (fail_count 过高)
```

---

## 7. Hybrid 记忆系统

### 7.1 双层结构

| 层级 | 存储 | 用途 |
|------|------|------|
| 热记忆 | SQLite `chat_history` 表 | 最近 6 轮对话 |
| 温记忆 | SQLite `warm_memories` + Chroma 向量 | 持久化偏好/事实/规则 |

### 7.2 温记忆检索流水线

```
用户 query
  │
  ├─ 1. SQL 预过滤（过期 + 分类）
  ├─ 2. Chroma 向量相似度搜索
  ├─ 3. 加权 Rerank：0.5×sim + 0.3×importance + 0.2×recency
  └─ 4. Token 预算截断（中文 2 字符 ≈ 1 token）
       │
       ▼
  格式化注入 system prompt
  ├─ user-preferences   （强约束，importence=9）
  ├─ user-profile       （用户画像）
  └─ memory-context     （弱引用事实）
```

### 7.3 异步提取

每次对话后，LLM 分析 user + assistant 消息，提取结构化记忆：
- 分类：preference / fact / user / project / rule
- 重要性：1-10
- 过期时间：null（永久）/ 90d / 30d / 7d
- 标签冲突检测：基于 tag 合并而非重复插入

---

## 8. 自我认知

### 8.1 快照构建

```
SelfAwarenessService.refresh_snapshot()
  │
  ├─ scanner.scan()      — 扫描源码结构（文件、类、常量、配置键）
  ├─ extractor.build_snapshot() — 合并运行时配置
  └─ 持久化 snapshot.json
```

### 8.2 自省触发

用户问"你是谁""你能做什么"等 → `is_self_awareness_question()` 命中 → 刷新快照 → 生成完整 Markdown 蓝图 → 注入 system prompt → DIRECT 模式回答。

---

## 9. 追踪系统

每个请求生成 `backend/traces/{date}__{trace_id}.json`：

```
RuntimeTrace
  ├─ trace_id, query, session_id, status
  ├─ RouteStage     — route, confidence, reason
  ├─ ToolExecutionStage — calls[], total_rounds
  └─ ResponseStage  — answer, mode, latency, error, tokens
```

`TraceCollector` 在请求生命周期的关键节点记录数据，`finalize()` 时落盘。

---

## 10. 模块索引

### `backend/chat/` — 对话编排

| 文件 | 职责 |
|------|------|
| `chat_service.py` | 主编排器：路由、记忆、确认门、trace、进化触发 |
| `query_router.py` | 语义路由：LLM 分类 + 确定性规则 + 自省检测 |
| `rag_gateway.py` | 路由分发 → Agent / RAG / Direct / Hybrid |
| `agent_runner.py` | Agent system prompt + 双模型创建 + 失败标记检测 |
| `agent_tool_loop.py` | Planner-Synthesizer 多轮 ReAct + 消息隔离 |
| `mcp_tool_runner.py` | MCP 工具模式执行器 |
| `tool_parser.py` | 多格式工具调用解析（native tool_calls、XML、JSON） |
| `message_preservation.py` | reasoning_content 保留 + LLM 调用代理 |
| `response_contract.py` | AgentResponse v1 统一协议 |
| `memory_context.py` | 热/温记忆数据类 + 格式化 |
| `memory_extractor.py` | 对话后异步提取温记忆事实 |
| `confirmation.py` | 确认门：pending 存储 + 执行 + 文件系统验证 |
| `cancellation.py` | 请求级取消注册表 |
| `conversation_invoke.py` | 历史消息转换 + 带记忆 LLM 调用 |

### `backend/rag/` — 知识库检索

| 文件 | 职责 |
|------|------|
| `pipeline.py` | RAG 主流程：ingest / query / hybrid |
| `config.py` | 从 .env 加载配置（Pydantic Settings） |
| `llm_client.py` | 无状态 HTTP OpenAI 兼容客户端 + token 累加 |
| `llm_setup.py` | LLMFactory：创建 BaseChatModel 实例 |
| `stateless_chat_model.py` | LangChain BaseChatModel 适配器 |
| `vector_store.py` | Chroma 单例 + CRUD + 相似度搜索 |
| `prompt.py` | RAG / Direct 模式 prompt 模板 |

### `backend/memory/` — 双层记忆

| 文件 | 职责 |
|------|------|
| `hybrid_store.py` | SQLite + Chroma 双写温记忆存储 |
| `retriever.py` | 四阶段检索：SQL → 向量 → Rerank → Token 截断 |
| `context_builder.py` | 格式化温记忆为 system prompt 块 |
| `schema.py` | DDL + 分类常量 + 迁移 SQL |
| `sqlite_store.py` | chat_history 热记忆 + 旧版 warm_facts |
| `async_extractor.py` | 异步 LLM 提取 + 重要性评分 + 合并检测 |
| `preferences.py` | pref: 前缀偏好 CRUD + 格式化 |

### `backend/skills/` — 技能系统

| 文件 | 职责 |
|------|------|
| `base.py` | 工具注册 + 本地/MCP 合并 + 同步/异步执行 |
| `desktop_skills.py` | 10 个 @tool：文件操作、搜索、浏览器、系统状态 |
| `search_engine.py` | 多引擎并发搜索（Tavily / Brave / DuckDuckGo） |
| `evolver.py` | Evolution Loop 编排：生成 → 测试 → 审计 → 上线 |
| `meta_agent.py` | Meta-Agent prompt + Skill YAML 生成 |
| `worker_agent.py` | 隔离 Worker + 受限工具集 + 测试评估 |
| `skill_pool.py` | Skill CRUD + 版本管理 + embedding 索引 + 引导 |
| `skill_retriever.py` | Top-K prose 检索 + prompt 注入 |
| `auditor.py` | Overfit 审计：独立 LLM 盲测 Skill |

### `backend/mcp/` — MCP 协议层

| 文件 | 职责 |
|------|------|
| `manager.py` | MCPManager：启动/关闭所有 Server + 调用入口 |
| `client.py` | MCPClient：stdio 连接单个 Server |
| `router.py` | ToolRouter：按 tool_name 分发到对应 Client |
| `registry.py` | ToolRegistry：汇总 ToolSpec + 生成 LangChain Tool |
| `config.py` | MCPConfig：.env 配置 + 4 个默认 Server |
| `models.py` | ToolSpec / ToolInvocation / ToolResult |
| `lifecycle.py` | FastAPI lifespan 桥接 |
| `servers/shell_server.py` | 内置 MCP Server：shell 命令 |
| `servers/git_server.py` | 内置 MCP Server：git status / log |
| `servers/meta_agent_server.py` | 内置 MCP Server：5 个 Skill 进化工具 |

### `backend/self_awareness/` — 自我认知

| 文件 | 职责 |
|------|------|
| `service.py` | 快照管理 + 自省检测 + 蓝图格式化 |
| `scanner.py` | 扫描源码结构（文件、类、配置键、快捷键） |
| `extractor.py` | 合并扫描结果与运行时配置 → 快照 + 蓝图 |

### `backend/trace/` — 追踪

| 文件 | 职责 |
|------|------|
| `collector.py` | TraceCollector：逐阶段记录 + 最终落盘 |
| `schema.py` | RuntimeTrace + RouteStage + ToolExecutionStage + ResponseStage |

### `backend/api/` — HTTP 路由

| 文件 | 端点 |
|------|------|
| `chat.py` | `POST /chat`, `POST /chat/cancel` |
| `upload.py` | `POST /upload` |
| `health.py` | `GET /api/health` |
| `memory.py` | `GET /api/memory/status`, `PUT /api/memory/facts`, `DELETE /api/memory/facts/{key}` |
| `self.py` | `GET /api/self`, `POST /api/self/refresh` |
| `tools.py` | `GET /api/tools` |
