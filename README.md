# XiaoDesk

本地桌面 AI 助手。**Tauri 2** 桌面壳 + **React 18** 前端 + **FastAPI** 后端。核心能力：语义路由、Chroma RAG、SQLite+Chroma Hybrid 双层记忆、Planner-Synthesizer Agent 工具链、SkillEvolver 自进化、确认门、取消机制、Token 追踪、自我认知、7 维度评测。

更详细的架构说明见 **[docs/architecture.md](docs/architecture.md)**。

---

## 核心能力

| 能力 | 说明 |
|------|------|
| **语义路由** | LLM 意图分类 + 3 条确定性规则 + 自省检测，Agent / RAG / Direct / Hybrid 四路分发 |
| **Planner-Synthesizer** | 快模型多轮工具决策 + 主模型干净上下文总结，消息隔离避免模型混用 |
| **MCP 工具** | stdio 连接 filesystem / shell / git / meta_agent 四个 MCP Server |
| **全盘文件操作** | 读/列/搜/写/删任意路径，workspace 外需确认 |
| **确认门** | 高危操作 → pending ID → 用户确认 → 绕过 LLM 直接执行 + 文件系统验证 |
| **取消机制** | 前端 Stop → `POST /chat/cancel` → Agent 循环 10+ 检查点检测 |
| **RAG 知识库** | 上传 .txt / .pdf → Chroma 分块嵌入 → 检索增强问答 |
| **联网搜索** | Tavily / Brave / DuckDuckGo 并发 failover，取最先返回 |
| **Hybrid 记忆** | SQLite 热记忆（对话历史）+ SQLite+Chroma 温记忆（偏好/事实/规则） |
| **SkillEvolver** | Agent 失败 → Meta-Agent 分析轨迹 → 生成 Skill → Worker 测试 → 审计 → 上线 |
| **自我认知** | 源码扫描 + 运行时配置 → 快照 → 自省时注入架构蓝图 |
| **Token 追踪** | 线程级累加器，每请求写入 trace JSON |
| **评测** | 7 维度：路由/质量/延迟/自省/MCP/偏好/Token |

---

## 技术栈

| 层级 | 技术 |
|------|------|
| 桌面 | Tauri 2（Rust）、系统托盘、全局快捷键 |
| 前端 | React 18、TypeScript、Vite 5 |
| 后端 | FastAPI、Pydantic Settings |
| LLM | 自研 LLMClient（直连 HTTP OpenAI 兼容 API），默认 DeepSeek |
| 嵌入 | BAAI/bge-small-zh-v1.5（512 维，中英双语） |
| 向量库 | Chroma |
| 记忆 | SQLite + Chroma Hybrid Store |
| MCP | mcp Python SDK（stdio 传输） |
| 评测 | 自研 7 维度 benchmark |

---

## 快速启动

### 环境要求

- Python 3.10+
- Node.js 18+

### 后端

```bash
# 创建虚拟环境
python -m venv .venv
.\.venv\Scripts\Activate.ps1   # Windows
source .venv/bin/activate       # macOS/Linux

# 安装依赖
pip install -r backend/requirements.txt

# 启动
uvicorn backend.main:app --reload
```

### 前端

```bash
cd desktop
npm install

# 纯 Web 模式（开发）
npm run dev

# 完整桌面模式（Tauri 窗口，自动启动后端）
npm run dev:full
```

### 配置

在项目根目录创建 `.env`：

```env
# 必需
OPENAI_API_KEY=sk-xxx

# 模型
LLM_MODEL=deepseek-chat
LLM_MODEL_FAST=deepseek-chat

# 搜索（至少配一个）
TAVILY_API_KEY=tvly-xxx

# MCP（可选）
MCP_ENABLED=true
```

完整配置项见下文。

---

## HTTP API

| 方法 | 路径 | 说明 |
|------|------|------|
| `POST` | `/chat` | 对话：`{"message":"...", "request_id":"..."}` → `AgentResponse` |
| `POST` | `/chat/cancel` | 取消请求：`?request_id=xxx` |
| `POST` | `/upload` | 上传文件到知识库（.txt / .pdf） |
| `GET` | `/api/health` | 健康检查、模型信息 |
| `GET` | `/api/self` | 自我认知快照 |
| `POST` | `/api/self/refresh` | 刷新快照 |
| `GET` | `/api/tools` | MCP / 本地工具元数据 |
| `GET` | `/api/memory/status` | 记忆状态 |
| `PUT` | `/api/memory/facts` | 更新温记忆 |
| `DELETE` | `/api/memory/facts/{key}` | 删除温记忆 |

---

## 配置项

| 变量 | 作用 | 默认值 |
|------|------|--------|
| `OPENAI_API_KEY` | LLM API 密钥（必需） | — |
| `OPENAI_API_BASE` | API 地址 | `https://api.deepseek.com/v1` |
| `LLM_MODEL` | 主模型（Synthesizer） | `deepseek-chat` |
| `LLM_MODEL_FAST` | 快模型（Planner + 路由） | — |
| `LLM_TEMPERATURE` | 生成温度 | `0.2` |
| `EMBEDDING_MODEL` | 嵌入模型 | `BAAI/bge-small-zh-v1.5` |
| `CHROMA_DB_PATH` | Chroma 持久化路径 | `./chroma_db` |
| `CHUNK_SIZE` | 分块大小 | `1000` |
| `CHUNK_OVERLAP` | 分块重叠 | `200` |
| `RETRIEVER_TOP_K` | 检索返回数 | `4` |
| `TAVILY_API_KEY` | Tavily 搜索 API 密钥 | — |
| `BRAVE_API_KEY` | Brave 搜索 API 密钥（备选） | — |
| `MCP_ENABLED` | MCP 开关 | `false` |
| `MCP_WORKSPACE` | 文件系统沙箱路径 | `./workspace` |
| `MCP_TOOL_TIMEOUT_SEC` | 单次工具超时（秒） | `90` |
| `MEMORY_MAX_TOKENS` | 温记忆注入上限（token） | `800` |
| `WEB_SEARCH_MOCK` | 搜索 mock 模式 | `false` |

---

## 项目目录

```
XiaoDesk/
├── backend/
│   ├── main.py                  # FastAPI 入口 + HF 镜像
│   ├── constants.py             # 全局常量
│   ├── core/
│   │   ├── config.py            # Settings 加载
│   │   ├── env_loader.py        # .env 定位与加载
│   │   └── startup.py           # lifespan：MCP、快照、记忆、Skill 引导
│   ├── api/                     # HTTP 路由层
│   │   ├── chat.py              # POST /chat, /chat/cancel
│   │   ├── health.py            # GET /api/health
│   │   ├── memory.py            # 记忆 CRUD
│   │   ├── self.py              # 自我认知
│   │   ├── tools.py             # 工具列表
│   │   └── upload.py            # 文件上传
│   ├── chat/                    # 对话编排层
│   │   ├── chat_service.py      # 主编排器
│   │   ├── query_router.py      # 语义路由
│   │   ├── rag_gateway.py       # 路由分发
│   │   ├── agent_runner.py      # Agent prompt + 模型创建
│   │   ├── agent_tool_loop.py   # Planner-Synthesizer 循环
│   │   ├── mcp_tool_runner.py   # MCP 工具执行
│   │   ├── tool_parser.py       # 多格式工具调用解析
│   │   ├── response_contract.py # AgentResponse v1
│   │   ├── confirmation.py      # 确认门
│   │   ├── cancellation.py      # 取消注册表
│   │   ├── memory_context.py    # 记忆数据类
│   │   ├── memory_extractor.py  # 温记忆提取
│   │   ├── message_preservation.py # reasoning 回传
│   │   └── conversation_invoke.py  # 历史消息转换
│   ├── rag/                     # RAG 子系统
│   │   ├── pipeline.py          # 主流程
│   │   ├── config.py            # .env 配置
│   │   ├── llm_client.py        # HTTP LLM 客户端
│   │   ├── llm_setup.py         # LLMFactory
│   │   ├── stateless_chat_model.py # LangChain 适配
│   │   ├── vector_store.py      # Chroma 封装
│   │   └── prompt.py            # Prompt 模板
│   ├── memory/                  # 双层记忆
│   │   ├── hybrid_store.py      # SQLite+Chroma 温记忆
│   │   ├── retriever.py         # 四阶段检索
│   │   ├── context_builder.py   # 格式化注入
│   │   ├── schema.py            # DDL + 常量
│   │   ├── sqlite_store.py      # 热记忆
│   │   ├── async_extractor.py   # 异步提取
│   │   └── preferences.py       # 偏好 CRUD
│   ├── skills/                  # 技能系统
│   │   ├── base.py              # 工具注册 + 执行
│   │   ├── desktop_skills.py    # 10 个本地 @tool
│   │   ├── search_engine.py     # 多引擎搜索
│   │   ├── evolver.py           # Evolution Loop
│   │   ├── meta_agent.py        # Meta-Agent prompt
│   │   ├── worker_agent.py      # 隔离测试 Worker
│   │   ├── skill_pool.py        # Skill CRUD + 索引
│   │   ├── skill_retriever.py   # embedding 检索
│   │   └── auditor.py           # Overfit 审计
│   ├── mcp/                     # MCP 协议层
│   │   ├── manager.py           # MCPManager
│   │   ├── client.py            # MCPClient（stdio）
│   │   ├── router.py            # ToolRouter
│   │   ├── registry.py          # ToolRegistry
│   │   ├── config.py            # MCPConfig
│   │   ├── models.py            # ToolSpec, ToolResult
│   │   ├── lifecycle.py         # 启动/关闭桥接
│   │   └── servers/             # 内置 MCP Server
│   │       ├── shell_server.py
│   │       ├── git_server.py
│   │       └── meta_agent_server.py
│   ├── self_awareness/          # 自我认知
│   │   ├── service.py           # 快照管理 + 自省检测
│   │   ├── scanner.py           # 源码扫描
│   │   └── extractor.py         # 运行时合并 + 蓝图生成
│   ├── trace/                   # 追踪
│   │   ├── collector.py         # TraceCollector
│   │   └── schema.py            # RuntimeTrace
│   └── eval/                    # 评测
│       ├── benchmark.py
│       ├── datasets/
│       └── results/
├── desktop/                     # React + Vite + Tauri
│   ├── src/                     # React 源码
│   └── src-tauri/               # Rust 桌面壳
├── meta_agent/                  # 独立 MCP 插件（可单独发布）
│   ├── server.py                # MCP Server 入口
│   ├── agent.py                 # Skill YAML 生成
│   ├── evolver.py               # 进化编排
│   ├── worker.py                # 隔离测试
│   ├── auditor.py               # Overfit 审计
│   └── pyproject.toml           # 独立包配置
├── workspace/                   # Agent 工作区 + Skills 存储
├── docs/architecture.md
└── README.md
```
