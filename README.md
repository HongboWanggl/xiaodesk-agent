# XiaoDesk

XiaoDesk 是运行在本地桌面的 AI 助手：**Tauri 2** 承载 **React + TypeScript** 前端，**FastAPI** 提供后端服务。核心能力包括语义路由、Chroma 知识库 RAG、SQLite 双层记忆、Agent 工具链（含联网搜索）、可选 MCP 工具链、启动时自我认知快照、Token 用量追踪与偏好提取，以及 HTTP Agent 评测套件。

更细的模块边界与调用链见 **[docs/architecture.md](docs/architecture.md)**。

---

## 核心能力

| 能力 | 说明 | 主要路径 |
|------|------|----------|
| **语义路由** | LLM 意图分类 + 3 条确定性规则，输出 `direct` / `rag` / `hybrid` / `agent` / `mcp_tool` | `backend/chat/query_router.py` |
| **双模型架构** | `LLM_MODEL_FAST` 负责工具决策，`LLM_MODEL` 负责最终回答 | `agent_runner.py`, `mcp_tool_runner.py` |
| **RAG 知识库** | 上传 `.txt` / `.pdf` → 分块嵌入 → Chroma；检索增强问答 | `backend/rag/pipeline.py`, `POST /upload` |
| **选择性 HYBRID** | 先检索，top1 相关度低于阈值则降级 `direct` | `RAGPipeline.query_selective_hybrid` |
| **Agent 工具链** | 多轮 ReAct：`search_web`、打开浏览器、本机状态 | `backend/chat/agent_tool_loop.py`, `backend/skills/` |
| **联网搜索** | 并发 failover：Tavily / Brave / DuckDuckGo，取最先返回 | `backend/skills/search_engine.py` |
| **MCP 工具** | `MCP_ENABLED=true` 时 stdio 连接 Server，LLM tool call → 二次生成 | `backend/mcp/`, `backend/chat/mcp_tool_runner.py` |
| **自我认知** | 语义路由自动检测自省问题，注入 Architect 蓝图 + 运行时快照 | `backend/self_awareness/`, `query_router.py:classify_detailed` |
| **双层记忆** | 热记忆（会话历史）+ 温记忆（SQLite `warm_facts`，含 `pref:` 偏好） | `backend/memory/sqlite_store.py` |
| **偏好处理** | 自动提取用户偏好（`pref:` 前缀），注入 system prompt 强约束块 | `backend/memory/preferences.py`, `memory_extractor.py` |
| **统一响应协议** | `POST /chat` 返回 `AgentResponse` v1（`mode` / `answer` / `metadata`） | `backend/chat/response_contract.py` |
| **Token 追踪** | 每次请求累计 token 消耗，写入 trace JSON | `backend/rag/llm_client.py`, `backend/trace/` |
| **评测** | 7 维度：路由、质量、延迟、自我认知、MCP、偏好提取、Token 用量 | `python -m backend.eval.benchmark` |

---

## 技术栈

| 层级 | 技术 |
|------|------|
| **前端** | React 18、TypeScript、Vite 5、`react-markdown` |
| **桌面** | Tauri 2（Rust）、系统托盘、`tauri-plugin-global-shortcut` |
| **后端** | FastAPI、Pydantic Settings |
| **RAG** | LangChain LCEL、Chroma、`langchain-huggingface` 本地嵌入 |
| **对话 LLM** | 直连 HTTP OpenAI 兼容 API（`LLMClient` + `StatelessChatModel`），默认 DeepSeek |
| **路由 LLM** | `LLM_MODEL_FAST`（默认 `deepseek-chat`）做意图分类 + 自省检测 |
| **记忆** | SQLite（`chroma_db/xiaodesk_memory.db`） |
| **MCP** | `mcp` Python SDK；内置 shell / git stdio Server + 可选 npx filesystem |
| **配置** | 项目根 `.env`（`RAGConfig` **仅读该文件**，不读系统环境变量覆盖） |

---

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | 请求 `{"message":"..."}` → **AgentResponse v1** |
| `POST` | `/upload` | multipart `file`（`.txt` / `.pdf`）→ `{"status":"indexed"}` |
| `GET` | `/api/health` | 健康检查、`llm_configured` |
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
LLM_MODEL_FAST=deepseek-chat

# 联网搜索（至少一项，推荐 Tavily）
# TAVILY_API_KEY=tvly-...
# BRAVE_API_KEY=BSA...

# MCP（可选）
# MCP_ENABLED=true
```

启动：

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

### 3. 桌面端（Tauri）

```bash
cd desktop
npm install
npm run tauri dev
```

---

## 配置说明

配置由项目根 **`.env` 文件**加载（`RAGConfig` 不读取系统环境变量中的 `OPENAI_API_KEY`）。

| 变量 | 作用 | 默认值 |
|------|------|--------|
| `OPENAI_API_KEY` | 对话 LLM、温记忆提取（必需） | — |
| `OPENAI_API_BASE` | OpenAI 兼容网关 | `https://api.deepseek.com/v1` |
| `LLM_MODEL` | 主模型（用于最终回答） | `deepseek-chat` |
| `LLM_MODEL_FAST` | 快模型（工具决策 + 路由分类），留空则复用 `LLM_MODEL` | — |
| `LLM_TEMPERATURE` | 生成温度 | `0.2` |
| `EMBEDDING_MODEL` | 本地嵌入模型 | `sentence-transformers/all-MiniLM-L6-v2` |
| `EMBEDDING_DEVICE` | `cpu` / `cuda` / `mps` | `cpu` |
| `CHROMA_DB_PATH` | Chroma 目录 | `./chroma_db` |
| `RETRIEVER_TOP_K` | 检索条数 | `4` |
| `HYBRID_RELEVANCE_THRESHOLD` | HYBRID 降级阈值 | `0.35` |
| `TAVILY_API_KEY` | `search_web` 优先搜索源 | — |
| `BRAVE_API_KEY` | `search_web` 备选搜索源 | — |
| `WEB_SEARCH_MAX_RESULTS` | 搜索条数上限 | `5` |
| `MCP_ENABLED` | 是否启动 MCP | `false` |

---

## 项目目录

```
XiaoDesk/
├── backend/
│   ├── main.py
│   ├── api/            # chat, upload, health, memory, self, tools
│   ├── chat/           # ChatService, 语义路由, rag_gateway, agent/MCP runners
│   ├── rag/            # pipeline, Chroma, LLMClient, prompts
│   ├── memory/         # sqlite_store, preferences, conversation 协议
│   ├── mcp/            # client, registry, router, servers/
│   ├── self_awareness/ # scanner, extractor, snapshot.json
│   ├── skills/         # search_web, desktop_skills, search_engine
│   ├── trace/          # TraceCollector, schema
│   ├── eval/           # benchmark, datasets/, results/
│   ├── core/           # startup lifespan, env_loader
│   └── requirements.txt
├── desktop/
│   ├── src/            # ChatPage, MarkdownMessage, api.ts
│   └── src-tauri/      # 托盘、快捷键
├── docs/architecture.md
├── .env.example
└── README.md
```

---

## 路由一览

| 路由 | 典型触发 | 执行 |
|------|----------|------|
| `rag` | 知识库、上传文档、总结资料 | `RAGPipeline.query_with_chunks` |
| `hybrid` | 结合代码/文档分析优化 | `query_selective_hybrid`（可能降为 `direct`） |
| `agent` | 新闻/搜索/实时信息/打开网页/系统状态 | `agent_runner` + 多轮 tool + 快模型决策/主模型回答 |
| `mcp_tool` | 列目录、执行命令、git | `mcp_tool_runner`（失败可降级 `direct`） |
| `direct` | 问候、通识技术题、自省问题 | 直接 LLM（自省时注入 Architect 蓝图） |

路由由**语义路由器**完成：3 条确定性规则（`<1ms`）+ LLM 意图分类（`LLM_MODEL_FAST`，~1s），同时检测自省问题并注入运行时快照。

---

## Evaluation

评测前需启动后端。

### 全面评测

```bash
python -m backend.eval.benchmark --full
python -m backend.eval.benchmark --full --stability
```

### 单维度

```bash
python -m backend.eval.benchmark --routing
python -m backend.eval.benchmark --quality
python -m backend.eval.benchmark --latency
python -m backend.eval.benchmark --self
python -m backend.eval.benchmark --mcp
```

### 离线指标

```bash
python -m backend.eval.compute_metrics
```

报告：`backend/eval/results/report_<timestamp>.json` 与 `.md`。  
数据集：`backend/eval/datasets/`（`routing.json`、`self_awareness.json`、`mcp.json`、`quality.json`、`latency.json`、`preferences.json`）。

---

## License

见仓库根目录。
