# XiaoDesk

XiaoDesk 是运行在本地桌面的 AI 助手：**Tauri 2** 承载 **React + TypeScript** 前端，**FastAPI** 提供后端服务。核心能力包括语义路由、Chroma RAG、SQLite-Hybrid 双层记忆、Planner-Synthesizer Agent 工具链、SkillEvolver 自主进化、消息隔离、确认门、取消机制、Token 追踪、偏好提取，以及 7 维度 HTTP Agent 评测套件。

更细的模块边界与调用链见 **[docs/architecture.md](docs/architecture.md)**。

---

## 核心能力

| 能力 | 说明 | 主要路径 |
|------|------|----------|
| **语义路由** | LLM 意图分类 + 3 条确定性规则 + 自省检测，XML 结构化 prompt | `backend/chat/query_router.py` |
| **Planner-Synthesizer** | 快模型多轮工具决策 + 主模型干净上下文总结 | `agent_tool_loop.py`, `mcp_tool_runner.py` |
| **消息隔离** | Synthesizer 不接收 Planner 的 assistant 历史，解决 thinking/non-thinking 混用 400 | `agent_tool_loop.py:_build_synthesizer_context` |
| **确认门** | 全盘写/删/危险命令 → 确认 ID → 绕过 LLM 直接执行 | `backend/chat/confirmation.py` |
| **取消机制** | 前端 Stop → `POST /chat/cancel` → Agent 循环 10 个检查点检测 | `backend/chat/cancellation.py` |
| **SkillEvolver** | Meta-Agent 分析失败 trace → 生成 Skill YAML → Worker 测试 → 上线 | `backend/skills/evolver.py` |
| **全盘文件操作** | 读/列/搜/写/删任意路径，workspace 外需确认 | `backend/skills/desktop_skills.py` |
| **RAG 知识库** | 上传 `.txt` / `.pdf` → 分块嵌入 → Chroma；检索增强问答 | `backend/rag/pipeline.py` |
| **联网搜索** | 并发 failover：Tavily / Brave / DuckDuckGo，取最先返回 | `backend/skills/search_engine.py` |
| **MCP 工具** | stdio 连接 filesystem / shell / git Server | `backend/mcp/`, `mcp_tool_runner.py` |
| **Hybrid 记忆** | SQLite（元数据）+ Chroma（向量）+ 重要性衰减 + 过期清理 | `backend/memory/hybrid_store.py` |
| **偏好处理** | 自动提取 `pref:` 前缀键，强约束注入 system prompt | `backend/memory/preferences.py` |
| **Token 追踪** | 线程级累加器，每次请求写入 trace JSON | `backend/rag/llm_client.py`, `backend/trace/` |
| **评测** | 7 维度：路由/质量/延迟/自省/MCP/偏好/Token | `python -m backend.eval.benchmark` |

---

## 技术栈

| 层级 | 技术 |
|------|------|
| **前端** | React 18、TypeScript、Vite 5 |
| **桌面** | Tauri 2（Rust）、系统托盘、全局快捷键 |
| **后端** | FastAPI、Pydantic Settings |
| **LLM** | 直连 HTTP OpenAI 兼容 API（`LLMClient` + `StatelessChatModel`），默认 DeepSeek |
| **嵌入** | `BAAI/bge-small-zh-v1.5`（512 维，中英双语），`hf-mirror.com` 镜像 |
| **RAG** | LangChain LCEL、Chroma |
| **记忆** | SQLite + Chroma Hybrid Store |
| **MCP** | `mcp` Python SDK |
| **评测** | 自研 7 维度 benchmark |

---

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | `{"message":"...", "request_id":"..."}` → AgentResponse v1 |
| `POST` | `/chat/cancel` | `?request_id=xxx` → 取消正在执行的请求 |
| `POST` | `/upload` | multipart `file` → `{"status":"indexed"}` |
| `GET` | `/api/health` | 健康检查、模型信息 |
| `GET` | `/api/self` | 能力快照 |
| `GET` | `/api/tools` | MCP / 本地工具元数据 |
| `GET` | `/api/memory/status` | 热/温记忆状态 |
| `PUT` | `/api/memory/facts` | 更新温记忆 |
| `DELETE` | `/api/memory/facts/{key}` | 删除温记忆 |

---

## 快速启动

### 环境

- Python 3.10+
- Node.js 18+

### 后端

```bash
cd XiaoDesk
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload
```

### 前端

```bash
cd desktop && npm install && npm run dev
```

### 一键脚本

双击 `start.bat`（后端 + Tauri 桌面）。

---

## 配置说明

| 变量 | 作用 | 默认值 |
|------|------|--------|
| `OPENAI_API_KEY` | 对话 LLM（必需） | — |
| `LLM_MODEL` | 主模型（Synthesizer） | `deepseek-chat` |
| `LLM_MODEL_FAST` | 快模型（Planner + 路由） | — |
| `EMBEDDING_MODEL` | 本地嵌入模型 | `BAAI/bge-small-zh-v1.5` |
| `CHROMA_DB_PATH` | Chroma 目录 | `./chroma_db` |
| `TAVILY_API_KEY` | search_web 搜索源 | — |
| `MCP_ENABLED` | MCP 开关 | `false` |
| `MEMORY_MAX_TOKENS` | 记忆注入上限 | `800` |

---

## 路由一览

| 路由 | 触发 | 执行 |
|------|------|------|
| `rag` | 知识库、上传文档 | `RAGPipeline.query_with_chunks` |
| `hybrid` | 结合代码/文档分析 | `query_selective_hybrid`（相似度低降级 direct） |
| `agent` | 搜索/浏览器/系统/文件/git | `run_tool_loop`：Planner 多轮 + Synthesizer 总结 |
| `direct` | 问候、通识、自省 | 直接 LLM（自省时注入 Architect 蓝图） |

路由由语义路由器完成：3 条确定性规则 + LLM 分类（XML 结构化 prompt）。

---

## Evaluation

```bash
python -m backend.eval.benchmark --full --timeout 60
```

报告：`backend/eval/results/`。数据集：`backend/eval/datasets/`。

---

## 项目目录

```
XiaoDesk/
├── backend/
│   ├── main.py              # FastAPI 入口 + HF 镜像
│   ├── api/                 # chat, upload, health, memory, self, tools
│   ├── chat/                # ChatService, 语义路由, gateway, runners, 确认门, 取消
│   ├── rag/                 # pipeline, Chroma, LLMClient, prompts, config
│   ├── memory/              # hybrid_store, retriever, context_builder, sqlite_store
│   ├── mcp/                 # client, registry, router, servers
│   ├── self_awareness/      # scanner, extractor, snapshot
│   ├── skills/              # desktop_skills, search_engine, evolver, meta_agent
│   ├── trace/               # TraceCollector, schema
│   ├── eval/                # benchmark, datasets, results
│   └── core/                # startup, env_loader
├── desktop/                 # React + Vite + Tauri
├── workspace/               # Agent 工作区 + Skills 存储
├── docs/architecture.md
├── start.bat
└── README.md
```
