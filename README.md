# XiaoDesk

XiaoDesk 是一个 **桌面端 AI 助手** 工程：**Tauri 2** 承载 **React + TypeScript** 前端，**FastAPI** 提供本地后端，内置 **选择性 RAG**（检索增强生成）、**查询路由** 与 **Agent 自我认知（Self-Awareness）**。

适合作为面试 / 课程展示项目：前后端解耦、RAG 可替换、文档与目录边界清晰。

---

## 技术栈

| 层级 | 技术 |
|------|------|
| 桌面壳 | Tauri 2（Rust）、系统托盘、全局快捷键 |
| 前端 | React、Vite、TypeScript |
| 后端 | FastAPI、Pydantic Settings |
| RAG | LangChain LCEL、Chroma、HuggingFace 本地嵌入、OpenAI 兼容 Chat |
| 评测 | `backend/eval/run_eval.py`、根目录 `eval_agent.py` |

---

## 架构概览

```
┌──────────────────────────────────────────────────────────────┐
│  Tauri (desktop/src-tauri)                                    │
│  托盘 · Ctrl+Shift+Space · 可选自动拉起 uvicorn (8000)        │
└────────────────────────────┬─────────────────────────────────┘
                             │ WebView
                             ▼
┌──────────────────────────────────────────────────────────────┐
│  React  desktop/src                                           │
│  ChatPage → useChatPage → services/api.ts                     │
└────────────────────────────┬─────────────────────────────────┘
                      HTTP JSON / multipart
                             ▼
┌──────────────────────────────────────────────────────────────┐
│  FastAPI  backend/main.py                                     │
│  /chat · /upload · /api/health · /api/memory · /api/self      │
└────────────────────────────┬─────────────────────────────────┘
                             │
         ┌───────────────────┼───────────────────┐
         ▼                   ▼                   ▼
  chat/ (路由+网关)    self_awareness/      rag/ (pipeline)
  QueryRouter          快照+注入 prompt     ingest/query
```

更细的模块图与请求流见 **[docs/architecture.md](docs/architecture.md)**；RAG 子系统见 **[backend/rag/README.md](backend/rag/README.md)**。

---

## 项目结构

| 路径 | 说明 |
|------|------|
| `backend/main.py` | FastAPI 入口、CORS、路由注册 |
| `backend/api/` | HTTP：`chat`、`upload`、`health`、`memory`、`self` |
| `backend/chat/` | `ChatService`、`QueryRouter`、`rag_gateway` |
| `backend/rag/` | RAG 管线（`pipeline.py`）、配置、分块、向量库 |
| `backend/self_awareness/` | 能力扫描、快照、`snapshot.json` |
| `backend/memory/` | `MemoryStore` 协议与 `NullMemoryStore` |
| `backend/eval/` | 路由准确率 / RAG 命中率评测 |
| `backend/core/` | 应用配置、`lifespan`（启动时刷新自我认知） |
| `desktop/src/` | 前端页面、hooks、API 封装 |
| `desktop/src-tauri/` | Rust 托盘、快捷键、后端进程管理 |
| `scripts/dev-start.js` | `npm run dev:full` 一键启动脚本 |
| `eval_agent.py` | 基于 HTTP 的问答质量评测（可选 LLM judge） |
| `docs/architecture.md` | 架构与数据流详解 |

---

## 快速开始

### 1. 环境准备

```bash
cd XiaoDesk
python -m venv .venv
# Windows: .venv\Scripts\activate
# macOS/Linux: source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env   # 填写 OPENAI_API_KEY（聊天 LLM 必填）
```

- **嵌入**：默认本地 `sentence-transformers/all-MiniLM-L6-v2`，**无需** OpenAI Key。
- **对话**：需要 `OPENAI_API_KEY`（或 DeepSeek 等兼容网关，见 `.env` 中 `OPENAI_API_BASE`）。

### 2. 启动后端

```bash
# 在仓库根目录
uvicorn backend.main:app --reload --host 127.0.0.1 --port 8000
```

开发态使用 `--reload` 时，代码变更会重启进程，并自动重新执行自我认知快照刷新。

### 3. 启动前端（浏览器）

```bash
cd desktop
npm install
npm run dev
```

默认 API：`http://127.0.0.1:8000`（可通过 `VITE_API_BASE` 覆盖）。

### 4. 推荐：一键开发（后端就绪后再开 Tauri）

```bash
cd desktop
npm run dev:full
```

顺序：检测/启动 uvicorn → 轮询 `GET /api/health` → `tauri dev`。

### 5. 仅 Tauri 桌面壳

```bash
cd desktop
npm run tauri dev
```

需先手动启动后端，或依赖 Tauri `setup` 中在 8000 空闲时自动拉起 Python 进程。

---

## HTTP API 摘要

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | 问答；返回 `answer`、`mode`、`latency_ms`、`retrieved_chunks` |
| `POST` | `/upload` | 上传 `.txt` / `.pdf` 入库 |
| `GET` | `/api/health` | 健康检查 |
| `GET` | `/api/memory/` | 记忆占位接口 |
| `GET` | `/api/self` | Agent 能力快照；`?question=` 可获结构化解释 |
| `POST` | `/api/self/refresh` | 手动刷新能力快照 |

**聊天示例**

```bash
curl -X POST http://127.0.0.1:8000/chat \
  -H "Content-Type: application/json" \
  -d "{\"message\":\"你好\"}"
```

**刷新自我认知**

```bash
curl -X POST http://127.0.0.1:8000/api/self/refresh
```

---

## 核心能力

| 能力 | 说明 |
|------|------|
| **选择性 RAG 路由** | `direct` / `rag` / `hybrid`；hybrid 先检索，top1 相关度低于阈值则降级 direct |
| **自适应分块** | `RuleBasedChunkRouter`：recursive / hierarchical / semantic |
| **本地嵌入 + Chroma** | HuggingFace 嵌入持久化到 `./chroma_db` |
| **Self-Awareness** | 启动时 `refresh_snapshot()`；对话 system 注入能力摘要 |
| **记忆** | `NullMemoryStore`（写入不持久化，未注入 RAG 上下文） |
| **桌面交互** | 托盘、`Ctrl+Shift+Space` 显隐窗口 |

---

## 配置说明

主要环境变量见 **`.env.example`**：

| 变量 | 用途 |
|------|------|
| `OPENAI_API_KEY` | 对话 LLM（必填才能真实回答） |
| `OPENAI_API_BASE` | 兼容网关（如 DeepSeek） |
| `LLM_MODEL` | 对话模型名 |
| `EMBEDDING_MODEL` | 本地嵌入模型 ID |
| `CHROMA_DB_PATH` | 向量库目录 |
| `RETRIEVER_TOP_K` | 检索条数 |
| `HYBRID_RELEVANCE_THRESHOLD` | hybrid 选择性路由阈值（默认 0.35） |
| `VITE_API_BASE` | 前端 API 根地址 |

更换嵌入模型后请删除 `chroma_db` 或修改 `CHROMA_COLLECTION_NAME`，避免维度不一致。

---

## 评测

**路由与选择性 RAG（进程内，无需 LLM）**

```bash
python -m backend.eval.run_eval
python -m backend.eval.run_eval --live   # 抽样测端到端延迟
```

**问答质量（HTTP，需后端已启动）**

```bash
python eval_agent.py
python eval_agent.py --dataset eval_dataset.json --output report.json
```

---

## Phase-2 规划

- 会话 Memory 持久化（SQLite）并注入多轮上下文
- 流式输出（SSE）与 citations 回传前端
- `OllamaProvider`、FAISS 等可插拔向量库
- 快捷键与后端端口配置化

---

## 许可证

未指定；展示用途请自行补充 `LICENSE`。
