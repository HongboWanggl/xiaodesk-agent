# XiaoDesk

XiaoDesk 是运行在本地桌面的 AI 助手：**Tauri 2** 承载 **React + TypeScript** 前端，**FastAPI** 提供后端服务。核心能力包括语义路由、Chroma 知识库 RAG、SQLite 双层记忆、Planner-Synthesizer Agent 工具链（含联网搜索）、可选 MCP 工具链、消息隔离机制、Token 追踪、偏好提取，以及 HTTP Agent 评测套件。

更细的模块边界与调用链见 **[docs/architecture.md](docs/architecture.md)**。

---

## 核心能力

| 能力 | 说明 | 主要路径 |
|------|------|----------|
| **语义路由** | LLM 意图分类 + 3 条确定性规则，输出 5 种路由 + 自省检测 | `backend/chat/query_router.py` |
| **Planner-Synthesizer** | 快模型负责多轮工具决策，主模型基于干净上下文生成最终回答 | `agent_tool_loop.py`, `mcp_tool_runner.py` |
| **消息隔离** | Synthesizer 不接收 Planner 的 assistant 历史，避免 thinking/non-thinking 模型混用 400 | `agent_tool_loop.py:_build_synthesizer_context` |
| **RAG 知识库** | 上传 `.txt` / `.pdf` → 分块嵌入 → Chroma；检索增强问答 | `backend/rag/pipeline.py`, `POST /upload` |
| **选择性 HYBRID** | 先检索，top1 相关度低于阈值则降级 `direct` | `RAGPipeline.query_selective_hybrid` |
| **联网搜索** | 并发 failover：Tavily / Brave / DuckDuckGo，取最先返回 | `backend/skills/search_engine.py` |
| **MCP 工具** | `MCP_ENABLED=true` 时 stdio 连接 Server | `backend/mcp/`, `backend/chat/mcp_tool_runner.py` |
| **自我认知** | 语义路由自动检测自省问题，注入 Architect 蓝图 | `backend/self_awareness/`, `query_router.py:classify_detailed` |
| **双层记忆** | 热记忆（会话历史）+ 温记忆（SQLite `warm_facts`，含 `pref:` 偏好） | `backend/memory/sqlite_store.py` |
| **偏好处理** | 自动提取用户偏好（`pref:` 前缀），注入 system prompt 强约束块 | `backend/memory/preferences.py`, `memory_extractor.py` |
| **Token 追踪** | 线程级累加器，每次请求累计 token 消耗，写入 trace JSON | `backend/rag/llm_client.py`, `backend/trace/` |
| **评测** | 7 维度：路由、质量、延迟、自我认知、MCP、偏好提取、Token 用量 | `python -m backend.eval.benchmark` |

---

## 技术栈

| 层级 | 技术 |
|------|------|
| **前端** | React 18、TypeScript、Vite 5、`react-markdown` |
| **桌面** | Tauri 2（Rust）、系统托盘、全局快捷键 |
| **后端** | FastAPI、Pydantic Settings |
| **RAG** | LangChain LCEL、Chroma、HuggingFace 本地嵌入 |
| **嵌入模型** | `BAAI/bge-small-zh-v1.5`（512 维，中英双语） |
| **对话 LLM** | 直连 HTTP OpenAI 兼容 API（`LLMClient` + `StatelessChatModel`），默认 DeepSeek |
| **路由 LLM** | `LLM_MODEL_FAST`（默认 `deepseek-chat`）做意图分类 + 自省检测 |
| **记忆** | SQLite（`chroma_db/xiaodesk_memory.db`） |
| **MCP** | `mcp` Python SDK；内置 shell / git stdio Server |
| **配置** | 项目根 `.env`（`RAGConfig` 仅读该文件） |

---

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | `{"message":"..."}` → **AgentResponse v1** |
| `POST` | `/upload` | multipart `file`（`.txt` / `.pdf`）→ `{"status":"indexed"}` |
| `GET` | `/api/health` | 健康检查、模型信息 |
| `GET` | `/api/self` | 能力快照；可选 `?question=` |
| `POST` | `/api/self/refresh` | 手动刷新快照 |
| `GET` | `/api/tools` | MCP / 本地工具元数据 |
| `GET` | `/api/memory/status` | 热 / 温记忆状态 |
| `PUT` | `/api/memory/facts` | 更新温记忆 |
| `DELETE` | `/api/memory/facts/{key}` | 删除温记忆 |

---

## 快速启动

### 环境要求

- Python 3.10+
- Node.js 18+（含 npm）
- （可选 MCP）Node.js + `npx`
- （Tauri 桌面）Rust toolchain

### 后端

```bash
cd XiaoDesk
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
```

`.env` 配置：

```env
OPENAI_API_KEY=sk-your-deepseek-key
OPENAI_API_BASE=https://api.deepseek.com/v1
LLM_MODEL=deepseek-v4-pro
LLM_MODEL_FAST=deepseek-chat
EMBEDDING_MODEL=BAAI/bge-small-zh-v1.5
```

启动：

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

### 前端

```bash
cd desktop && npm install && npm run dev
```

---

## 配置说明

| 变量 | 作用 | 默认值 |
|------|------|--------|
| `OPENAI_API_KEY` | 对话 LLM（必需） | — |
| `OPENAI_API_BASE` | OpenAI 兼容网关 | `https://api.deepseek.com/v1` |
| `LLM_MODEL` | 主模型（Synthesizer 最终回答） | `deepseek-chat` |
| `LLM_MODEL_FAST` | 快模型（Planner 工具决策 + 路由分类） | — |
| `LLM_TEMPERATURE` | 生成温度 | `0.2` |
| `EMBEDDING_MODEL` | 本地嵌入模型 | `BAAI/bge-small-zh-v1.5` |
| `EMBEDDING_DEVICE` | `cpu` / `cuda` / `mps` | `cpu` |
| `CHROMA_DB_PATH` | Chroma 目录 | `./chroma_db` |
| `RETRIEVER_TOP_K` | 检索条数 | `4` |
| `HYBRID_RELEVANCE_THRESHOLD` | HYBRID 降级阈值 | `0.35` |
| `TAVILY_API_KEY` | `search_web` 优先搜索源 | — |
| `MCP_ENABLED` | 是否启动 MCP | `false` |

---

## 路由一览

| 路由 | 典型触发 | 执行 |
|------|----------|------|
| `rag` | 知识库、上传文档 | `RAGPipeline.query_with_chunks` |
| `hybrid` | 结合代码/文档分析 | `query_selective_hybrid`（相关度低则降级 `direct`） |
| `agent` | 新闻/搜索/实时信息/打开网页/系统状态 | `run_tool_loop`：Planner 多轮工具 + Synthesizer 总结 |
| `mcp_tool` | 列目录、执行命令、git | `run_mcp_tool`：Planner 决策 + Synthesizer 总结 |
| `direct` | 问候、通识、自省问题 | 直接 LLM（自省时注入 Architect 蓝图） |

路由由语义路由器完成：3 条确定性规则（<1ms）+ LLM 意图分类（~1s）。路由 prompt 使用 XML 结构化分区（json_schema / routes / boundary_rules / confidence_scoring）。

---

## Evaluation

```bash
# 全面评测（7 维度）
python -m backend.eval.benchmark --full

# 单维度
python -m backend.eval.benchmark --routing
python -m backend.eval.benchmark --quality --self --mcp

# 离线指标
python -m backend.eval.compute_metrics
```

报告：`backend/eval/results/report_<timestamp>.json` 与 `.md`。
数据集：`backend/eval/datasets/`（routing / quality / latency / self_awareness / mcp / preferences）。
