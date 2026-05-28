# XiaoDesk 架构说明

本文档依据仓库**当前实现**编写。

---

## 1. 总体架构

```mermaid
flowchart TB
  User[User]
  Frontend[React + Tauri]
  FastAPI[FastAPI backend.main]
  CS[ChatService]
  SR[语义路由器\nLLM 分类 + 3 条规则 + 自省]
  GW[rag_gateway]
  Agent[Planner-Synthesizer\n快模型决策 → 主模型总结]
  Direct[Direct LLM]
  RAG[RAGPipeline]
  Resp[AgentResponse v1]

  User --> Frontend --> FastAPI --> CS --> SR --> GW
  GW --> Agent & Direct & RAG
  Agent & Direct & RAG --> Resp
```

**横切能力**

| 能力 | 机制 |
|------|------|
| 语义路由 | LLM 意图分类 + 3 条确定性规则 + 自省检测，XML 结构化 prompt |
| Planner-Synthesizer | 快模型工具决策 + 主模型干净上下文总结 |
| 消息隔离 | Synthesizer 不接收 Planner 的 assistant 历史 |
| 确认门 | 全盘写/删/命令 → pending ID → 用户确认 → 绕过 LLM 直接执行 |
| 取消机制 | Agent 循环 10 个检查点 + `POST /chat/cancel` |
| 温记忆 | Hybrid Store（SQLite 元数据 + Chroma 向量）→ 相关性检索 + Token 控制 |
| Token 追踪 | 线程级累加器，写入 trace JSON |
| 偏好处理 | `pref:` 前缀自动提取 + prompt 强约束注入 |

---

## 2. 后端主流程

### 2.1 `POST /chat` 生命周期

```
POST /chat {"message":"...", "request_id":"xxx"}
  ↓
ChatService.ask()
  ├─ 重置 token 累加器
  ├─ 检测确认消息 → 直接执行 pending（绕过 LLM）
  ├─ 检测取消 → skip
  ├─ 读热记忆 + 检索温记忆
  ├─ classify_detailed → route + is_self_aware
  ├─ 自省 → 刷新快照 + 注入 Architect 蓝图
  ├─ execute_async(route) → Planner-Synthesizer / RAG / Direct
  ├─ trace 记录 → 落盘
  ├─ 记忆写入
  ├─ 后台: 温记忆提取 + Skill 进化
  └─ AgentResponse → 前端
```

### 2.2 路由

`classify_detailed()` → 3 条确定性规则（<1ms）+ LLM 语义分类（~1s）。

路由 prompt 使用 XML 结构化分区（`<json_schema>` / `<routes>` / `<boundary_rules>` / `<confidence_scoring>`）。

### 2.3 Agent 工具链

```
Planner (LLM_MODEL_FAST)
  Round 1 → tool_call → 执行 → observation
  Round 2 → tool_call → 执行 → observation
  Round 3 → text answer

Synthesizer (LLM_MODEL)
  干净上下文 = [System, Human(原始问题), Human(工具结果)]
  → 生成最终回答
```

消息隔离：Synthesizer 不接收 Planner 的 assistant 消息——避免 thinking/non-thinking 模型混用导致 400。

### 2.4 确认门

```
delete_file("C:\...\file.pdf")
  → workspace 外 → needs_confirm → [CONFIRM_REQUIRED id=xxx]
  → LLM 请求确认
  → 用户"确认"
  → _is_confirmation → 绕过 LLM → _execute_all_pending → 执行 + 文件系统验证
```

### 2.5 SkillEvolver

```
Agent 失败（answer 含"抱歉"）
  ↓ 后台
Meta-Agent（thinking 模型）→ 分析 trace → 生成 Skill YAML
  ↓
Worker Agent（隔离测试）→ 验证 test_cases
  ↓
通过 → promote(active) → skill_index 注册 → 下次对话 prose 注入
失败 → Meta-Agent 修缮（最多 3 轮）
```

### 2.6 Hybrid 记忆

```
SQLite warm_memories (category/importance/tags/expires_at)
Chroma xiaodesk_warm_memories (embedding)

检索: SQL 过期过滤 → embedding 相似度 → Rerank(0.5×sim + 0.3×imp + 0.2×recency) → Token 截断
更新: LLM 提取 + 重要性 1-10 + expires_days → upsert
清理: 启动时 purge_expired + 30 天未访问衰减
```

### 2.7 评测

| 维度 | 数据集 | 说明 |
|------|--------|------|
| Routing | routing.json (55 条) | HTTP + 本地语义路由对照 |
| Quality | quality.json | 空答/降级率 |
| Latency | latency.json | 分位延迟，by_mode |
| Self-awareness | self_awareness.json | 回答 vs 快照字段命中 |
| MCP | mcp.json | 成功率/fallback |
| Preferences | preferences.json | pref: 键提取 precision/recall/F1 |
| Token | trace 文件 | 总 token/平均每请求 |

---

## 3. 模块索引

### `backend/chat/`

| 文件 | 职责 |
|------|------|
| `chat_service.py` | 编排、记忆、路由、确认门、trace、token |
| `query_router.py` | 语义路由：LLM 分类 + 3 条规则 + 自省检测 |
| `rag_gateway.py` | 路由分发 + 降级 |
| `agent_runner.py` | Agent system prompt + 双模型创建 |
| `agent_tool_loop.py` | Planner-Synthesizer 多轮 ReAct + 消息隔离 |
| `mcp_tool_runner.py` | MCP Planner-Synthesizer |
| `tool_parser.py` | 多格式工具调用解析 |
| `message_preservation.py` | reasoning_content 回传 |
| `response_contract.py` | AgentResponse v1 |
| `memory_context.py` | 热/温记忆格式化 |
| `memory_extractor.py` | 异步温记忆 LLM 提取 |
| `confirmation.py` | 确认门：pending 存储 + 执行 + 文件系统验证 |
| `cancellation.py` | 取消注册表 |

### `backend/rag/`

| 文件 | 职责 |
|------|------|
| `pipeline.py` | ingest / query / selective hybrid |
| `config.py` | `.env` 配置 |
| `llm_client.py` | HTTP 客户端 + token 累加 + thinking 拦截 |
| `stateless_chat_model.py` | LangChain 适配 + reasoning 回传 |
| `llm_setup.py` | LLMFactory |
| `vector_store.py` | Chroma 单例客户端 + CRUD |

### `backend/memory/`

| 文件 | 职责 |
|------|------|
| `hybrid_store.py` | SQLite + Chroma 双存储温记忆 |
| `retriever.py` | Hybrid 检索：SQL + 向量 + Rerank + Token 截断 |
| `context_builder.py` | 动态注入 + Token 预算 |
| `async_extractor.py` | 异步提取 + 重要性 1-10 + 过期预估 + 合并检测 |
| `schema.py` | DDL + 分类常量 + 迁移 SQL |
| `sqlite_store.py` | chat_history 热记忆 |
| `preferences.py` | 偏好读写 API |

### `backend/skills/`

| 文件 | 职责 |
|------|------|
| `desktop_skills.py` | read_file, list_directory, search_files, delete_file, write_file_anywhere, confirm_action, run_command, system/url/search |
| `search_engine.py` | Tavily/Brave/DuckDuckGo 并发 failover |
| `base.py` | 工具注册、执行 |
| `evolver.py` | Evolution Loop 编排 |
| `meta_agent.py` | Meta-Agent prompt + Skill YAML 生成 |
| `worker_agent.py` | 隔离 Worker + 测试评估 |
| `skill_pool.py` | Skill CRUD + 版本管理 + embedding 索引 |
| `skill_retriever.py` | Top-K prose 检索 + prompt 注入 |

### `backend/trace/`

| 文件 | 职责 |
|------|------|
| `collector.py` | TraceCollector：route / tool / response / token |
| `schema.py` | RuntimeTrace + CANCELLED 状态 |
