# XiaoDesk

XiaoDesk 是运行在本地桌面的 AI 助手：**Tauri 2** 承载 **React + TypeScript** 前端，**FastAPI** 提供后端服务。核心能力包括多路由对话、Chroma 知识库 RAG、SQLite 双层记忆、规则型 Query 路由、本地 Agent 工具（含联网搜索）、可选 MCP 工具链、启动时自我认知快照，以及 HTTP Agent 评测套件。

前端通过 `fetch` 调用后端；Tauri 负责系统托盘、全局快捷键，并可在端口未占用时自动拉起 `uvicorn`（默认 `http://127.0.0.1:8000`）。

更细的模块边界与调用链见 **[docs/architecture.md](docs/architecture.md)**；RAG 子系统专篇见 **[backend/rag/README.md](backend/rag/README.md)**。

---

## 核心能力

| 能力 | 说明 | 主要路径 |
|------|------|----------|
| **多路由对话** | 规则型 `QueryRouter`：`direct` / `rag` / `hybrid` / `agent` / `mcp_tool` | `backend/chat/query_router.py` |
| **RAG 知识库** | 上传 `.txt` / `.pdf` → 分块嵌入 → Chroma；检索增强问答 | `backend/rag/pipeline.py`, `POST /upload` |
| **选择性 HYBRID** | 先检索，top1 相关度低于阈值则降级 `direct` | `RAGPipeline.query_selective_hybrid` |
| **Agent 工具链** | 多轮 ReAct：`search_web`、打开浏览器、本机状态 | `backend/chat/agent_tool_loop.py`, `backend/skills/` |
| **联网搜索** | Tavily → Brave → DuckDuckGo；失败返回明确错误（非模拟降级） | `backend/skills/search_engine.py` |
| **MCP 工具** | `MCP_ENABLED=true` 时 stdio 连接 Server，LLM tool call → 二次生成 | `backend/mcp/`, `backend/chat/mcp_tool_runner.py` |
| **自我认知** | 启动扫描 `snapshot.json`；自省问句走 `DIRECT` + Architect 蓝图注入 | `backend/self_awareness/` |
| **双层记忆** | 热记忆（会话历史）+ 温记忆（SQLite `warm_facts`） | `backend/memory/sqlite_store.py` |
| **统一响应协议** | `POST /chat` 返回 `AgentResponse` v1（`mode` / `answer` / `metadata` / `sections`） | `backend/chat/response_contract.py` |
| **评测** | 路由、质量、延迟、自我认知、MCP 等维度 | `python -m backend.eval.benchmark` |

**实验性 / 未接线**

- `backend/llm/ollama_provider.py`：Provider 骨架，未接入主链路
- `backend/memory/vector_memory.py`：向量长期记忆占位
- 根目录 `eval_agent.py`：早期 HTTP 关键词评测（与 `backend/eval/benchmark.py` 并存）

---

## 技术栈

| 层级 | 技术 |
|------|------|
| **前端** | React 18、TypeScript、Vite 5、`react-markdown` |
| **桌面** | Tauri 2（Rust）、系统托盘、`tauri-plugin-global-shortcut` |
| **后端** | FastAPI、Pydantic Settings |
| **RAG** | LangChain LCEL、Chroma、`langchain-huggingface` 本地嵌入 |
| **对话 LLM** | 直连 HTTP OpenAI 兼容 API（`LLMClient` + `StatelessChatModel`），默认 DeepSeek |
| **记忆** | SQLite（`chroma_db/xiaodesk_memory.db`） |
| **MCP** | `mcp` Python SDK；内置 shell / git stdio Server + 可选 npx filesystem |
| **配置** | 项目根 `.env`（`RAGConfig` **仅读该文件**，不读系统环境变量覆盖） |

---

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | 请求 `{"message":"..."}` → **AgentResponse v1**（见下） |
| `POST` | `/upload` | multipart `file`（`.txt` / `.pdf`）→ `{"status":"indexed"}` |
| `GET` | `/api/health` | 健康检查、`llm_configured`、`config_source`、`api_key_suffix` |
| `GET` | `/api/self` | 能力快照；可选 `?question=` 结构化解释 |
| `POST` | `/api/self/refresh` | 手动刷新快照 |
| `GET` | `/api/tools` | MCP / 本地工具元数据 |
| `GET` | `/api/memory/status` | 热 / 温记忆状态 |
| `PUT` | `/api/memory/facts` | 更新温记忆 |
| `DELETE` | `/api/memory/facts/{key}` | 删除温记忆 |

### `POST /chat` 响应（AgentResponse v1）

```json
{
  "mode": "rag",
  "answer": "……",
  "format": "markdown",
  "sections": [{ "title": "检索上下文", "content": "…", "items": ["…"] }],
  "metadata": {
    "latency_ms": 1234.5,
    "route": "rag",
    "retrieved_chunks": 4,
    "rag_hit": true
  }
}
```

- `mode`：实际执行模式（`hybrid` 路由后可能为 `rag` 或 `direct`）
- Agent / MCP 路由的 `tool_calls` **不暴露给前端**（仅 `answer` 为终稿）
- 前端类型：`desktop/src/types/agent-response.ts`，渲染：`MarkdownMessage`

---

## 快速启动

### 环境要求

- Python 3.10+
- Node.js 18+（含 npm）
- （可选 MCP filesystem）Node.js + `npx`
- （Tauri 桌面）Rust toolchain

### 1. 后端

```bash
cd XiaoDesk
python -m venv .venv
# Windows
.\.venv\Scripts\Activate.ps1
# macOS / Linux
# source .venv/bin/activate

pip install -r backend/requirements.txt
```

复制并编辑项目根目录 `.env`（可参考 `.env.example`）：

```env
OPENAI_API_KEY=sk-your-deepseek-key
OPENAI_API_BASE=https://api.deepseek.com/v1
LLM_MODEL=deepseek-v4-pro

# 联网搜索（至少一项，推荐 Tavily）
# TAVILY_API_KEY=tvly-...
# BRAVE_API_KEY=BSA...

# MCP（可选）
# MCP_ENABLED=true
```

启动（建议在**仓库根目录**执行，以便正确加载 `.env`）：

```bash
uvicorn backend.main:app --host 127.0.0.1 --port 8000 --reload
```

验证：`GET http://127.0.0.1:8000/api/health`

### 2. 前端（仅 Web）

```bash
cd desktop
npm install
npm run dev
```

API 默认 `http://127.0.0.1:8000`；可在 `desktop/.env` 设置 `VITE_API_BASE`。

### 3. 桌面端（Tauri）

```bash
cd desktop
npm install
npm run tauri dev
```

Tauri 在 `setup` 时检测 `8000`；若未监听则用项目根 `.venv` 启动 `uvicorn`（`desktop/src-tauri/src/backend_process.rs`）。

### 4. 一键开发（Backend → Health → Tauri）

```bash
cd desktop
npm install
npm run dev:full
```

脚本：`scripts/dev-start.js`（轮询 `/api/health`，最长 20s，再启动 `tauri dev`）。

---

## 配置说明

配置由项目根 **`.env` 文件** 加载（`backend/rag/config.py` 的 `RAGConfig` **不读取** Windows 用户环境变量中的 `OPENAI_API_KEY`，避免与 `.env` 冲突）。启动时 `backend/main.py` 会调用 `ensure_project_env()` 定位该文件。

| 变量 | 作用 |
|------|------|
| `OPENAI_API_KEY` | 对话 LLM、温记忆提取（必需） |
| `OPENAI_API_BASE` | OpenAI 兼容网关，默认 DeepSeek |
| `LLM_MODEL` | 对话模型，默认 `deepseek-v4-pro` |
| `LLM_TEMPERATURE` | 生成温度，默认 `0.2` |
| `EMBEDDING_MODEL` | 本地嵌入，默认 `sentence-transformers/all-MiniLM-L6-v2` |
| `EMBEDDING_DEVICE` | `cpu` / `cuda` / `mps` |
| `CHROMA_DB_PATH` | Chroma 目录；SQLite 记忆库为同目录下 `xiaodesk_memory.db` |
| `CHROMA_COLLECTION_NAME` | 默认 `xiaodesk_kb` |
| `RETRIEVER_TOP_K` | 检索条数，默认 `4` |
| `HYBRID_RELEVANCE_THRESHOLD` | HYBRID 降级阈值，默认 `0.35` |
| `CHUNK_SIZE` / `CHUNK_OVERLAP` | 分块参数 |
| `TAVILY_API_KEY` | `search_web` 优先搜索源 |
| `BRAVE_API_KEY` | `search_web` 备选搜索源 |
| `WEB_SEARCH_MAX_RESULTS` | 搜索条数上限，默认 `5` |
| `WEB_SEARCH_MOCK` | `true` 时仅开发联调用模拟数据 |
| `MCP_ENABLED` | 是否启动 MCP，默认 `false` |
| `MCP_SERVERS` | JSON 数组；空则内置 filesystem + shell + git |
| `MCP_WORKSPACE` | filesystem Server 工作目录 |
| `MCP_TOOL_TIMEOUT_SEC` | MCP 调用超时 |

前端：`VITE_API_BASE`（`desktop/src/services/api.ts`）。

---

## 项目目录

```
XiaoDesk/
├── backend/
│   ├── main.py                 # FastAPI；启动时加载根目录 .env
│   ├── api/                    # chat, upload, health, memory, self, tools
│   ├── chat/                   # ChatService, 路由, rag_gateway, agent/MCP runners
│   ├── rag/                    # pipeline, Chroma, LLMClient, prompts
│   ├── memory/                 # sqlite_store, conversation 协议
│   ├── mcp/                    # client, registry, router, servers/
│   ├── self_awareness/         # scanner, extractor, snapshot.json
│   ├── skills/                 # search_web, desktop_skills, search_engine
│   ├── eval/                   # benchmark, datasets/, results/
│   ├── core/                   # startup lifespan, env_loader
│   └── requirements.txt
├── desktop/
│   ├── src/                    # ChatPage, MarkdownMessage, api.ts, MemoryPanel
│   └── src-tauri/              # 托盘、快捷键、backend_process
├── scripts/dev-start.js
├── docs/architecture.md
├── .env.example
├── eval_agent.py
└── README.md
```

---

## 路由一览（规则摘要）

| 路由 | 典型触发 | 执行 |
|------|----------|------|
| `rag` | 知识库、上传文档、总结资料 | `RAGPipeline.query_with_chunks` |
| `hybrid` | 结合代码/文档分析优化 | `query_selective_hybrid`（可能降为 `direct`） |
| `agent` | 打开网页、本机时间、**新闻/搜索/查一下** | `agent_runner` + 多轮 `search_web` 等 |
| `mcp_tool` | 列目录、执行命令、git | `mcp_tool_runner`（失败可降级 `direct`） |
| `direct` | 问候、通识技术题等 | 直接 LLM |

**ChatService 特例**：`is_self_awareness_question()` 命中时**强制 `direct`**，并注入 `generate_architect_document` 生成的 Architect 蓝图（不触发 Chroma 检索）。

分类顺序见 `docs/architecture.md` §3。

---

## Evaluation

评测前需启动后端（仓库根、已激活 `.venv`）。

### 离线路由（不经过 HTTP）

```bash
python -m backend.eval.run_eval
python -m backend.eval.run_eval --live
```

数据集：`backend/eval/routing_dataset.json`（12 条）。

### HTTP 全量评测

```bash
python -m backend.eval.benchmark --routing
python -m backend.eval.benchmark --latency
python -m backend.eval.benchmark --self
python -m backend.eval.benchmark --mcp
python -m backend.eval.benchmark --full
python -m backend.eval.benchmark --full --stability
```

报告：`backend/eval/results/report_<timestamp>.json` 与 `.md`。  
数据集：`backend/eval/datasets/`（`routing.json` 等，含联网搜索用例）。

### 根目录简易脚本

```bash
python eval_agent.py --dataset eval_dataset.json
```

---

## 参考指标

来自 `backend/eval/results/report_20260520_180011.json`（本机环境，仅供参考）：

| 指标 | 结果 |
|------|------|
| Routing accuracy (live) | **94.1%** |
| Routing accuracy (local rules) | **100.0%** |
| Avg latency | **~3,035 ms** |
| P95 latency | **~5,441 ms** |
| Self-awareness score | **66.7%** |
| Overall score | **88.8**（等级 **A**） |

更早全量报告（含 MCP 100%）：`report_20260519_134129.json`。请以自有硬件复测。

---

## Roadmap（由代码缺口推导）

| 方向 | 状态 |
|------|------|
| **流式回复** | LLM 层未实现 SSE；`/chat` 仍为同步 |
| **统一 RuntimeState** | 无请求级「配置 vs 本轮执行」自省 |
| **引用 UI** | RAG `sections` 已有检索块，前端未做引用展示 |
| **自省运行时状态** | 可将本轮 `route` / `rag_hit` 合并进 Architect 文档（见 architecture.md §8） |
| **Ollama / 多 Provider** | `backend/llm/` 占位 |
| **向量长期记忆** | `vector_memory.py` 占位 |
| **可配置全局快捷键** | 当前 `ctrl+shift+space`（`lib.rs`） |

---

## License

见仓库根目录（若未单独声明，以项目作者约定为准）。
