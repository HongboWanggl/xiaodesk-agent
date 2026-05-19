# XiaoDesk 架构说明

本文描述 **系统模块**、**请求流**、**选择性 RAG**、**Self-Awareness** 与 **前后端边界**，与当前代码目录一致。

---

## 1. 逻辑模块图

```
                    ┌─────────────────┐
                    │  Tauri (Rust)   │
                    │ tray · hotkey   │
                    │ backend_process │
                    └────────┬────────┘
                             │ WebView / events
┌──────────────┐    ┌────────▼────────┐    ┌─────────────────┐
│ services/api │◄───│ hooks/useChat   │◄───│ pages/ChatPage  │
└──────┬───────┘    └─────────────────┘    └─────────────────┘
       │ HTTP
       ▼
┌──────────────────────────────────────────────────────────────┐
│ FastAPI  backend/main.py                                      │
│  POST /chat · POST /upload                                    │
│  GET  /api/health · /api/memory · /api/self                   │
│  POST /api/self/refresh                                       │
└───────┬──────────────────────────────┬───────────────────────┘
        │                              │
        ▼                              ▼
┌───────────────────┐         ┌────────────────────────┐
│ ChatService       │         │ SelfAwarenessService │
│ QueryRouter       │         │ scanner / extractor  │
│ rag_gateway       │         │ snapshot.json        │
└─────────┬─────────┘         └────────────────────────┘
          │
          ▼
┌───────────────────┐         ┌────────────────────────┐
│ MemoryStore       │         │ RAGPipeline (pipeline) │
│ NullMemoryStore   │         │ Chroma · LCEL · LLM    │
└───────────────────┘         └────────────────────────┘
```

**依赖原则**

- HTTP 层（`backend/api`）只编排，不含 RAG 细节。
- `rag_gateway` 是聊天与 `RAGPipeline` 的唯一编排入口（上传走 `api/upload` 直接调 pipeline）。
- `get_rag_pipeline()` 单例：上传与问答共享同一 Chroma 集合与链缓存。

---

## 2. 聊天请求流（POST `/chat`）

```mermaid
sequenceDiagram
  participant UI as ChatPage
  participant API as FastAPI
  participant CS as ChatService
  participant QR as QueryRouter
  participant SA as SelfAwareness
  participant GW as rag_gateway
  participant RP as RAGPipeline

  UI->>API: POST /chat {message}
  API->>CS: ask(message)
  CS->>SA: format_for_system_prompt()
  CS->>QR: classify(message)
  CS->>GW: execute(message, route, self_awareness)
  alt direct
    GW->>GW: build_direct_prompt + LLM
  else rag
    GW->>RP: query_with_chunks
  else hybrid
    GW->>RP: query_selective_hybrid
    Note over RP: top1 相关度 < 阈值 → direct<br/>否则 RAG 链
  end
  GW-->>CS: answer, mode, chunks, latency
  CS-->>API: ChatResult
  API-->>UI: JSON
```

**步骤说明**

1. `ChatService.ask` 将自我认知摘要写入 `self_awareness` 字符串，追加到各模式 **system prompt**。
2. `QueryRouter.classify` 得到初始路由：`direct` | `rag` | `hybrid`。
3. 若识别为「询问自身能力」类问题，强制 `direct`，便于依据快照准确自述。
4. `asyncio.to_thread(rag_gateway.execute, ...)` 避免同步 LLM/Chroma 阻塞事件循环。
5. 响应除 `answer` 外包含：`mode`（实际执行路径）、`latency_ms`、`retrieved_chunks`（带相关度前缀的预览）。

**失败降级**

- `RAGInitializationError` 或未知异常 → 统一文案 `RAG_QUERY_FALLBACK_MESSAGE`（见 `backend/constants.py`）。

---

## 3. 查询路由（Selective RAG Routing）

| 路由 | 触发场景（规则） | 执行 |
|------|------------------|------|
| `direct` | 问候、通用事实、编程概念问句 | 不检索，直接 LLM |
| `rag` | 明确提及上传文档 / 知识库 / 检索 | 完整 RAG 链 + top_k 检索 |
| `hybrid` | 工程分析、代码优化等模糊场景 | 先 `similarity_search`，top1 归一化相关度 ≥ `HYBRID_RELEVANCE_THRESHOLD` 则走 RAG，否则降级 `direct` |

实现位置：

- 分类：`backend/chat/query_router.py`
- 执行：`backend/chat/rag_gateway.py` → `backend/rag/pipeline.py`

相关度分数：Chroma 距离经 `1/(1+distance)` 映射为 0~1（见 `vector_store._distance_to_relevance`）。

---

## 4. RAG 管线（入库与查询）

### 4.1 入库

**路径 A：HTTP 上传**

1. `POST /upload` multipart `file` → 临时文件。
2. `get_rag_pipeline().ingest(path)`。

**路径 B：程序化**

- `backend/chat/kb_ingest.py` 等同调用 `ingest`。

**ingest 内部**

1. `DocumentLoaderService`：单文件 `.txt` / `.pdf`；目录递归 `.txt`。
2. `TextSplitterService` + `RuleBasedChunkRouter`：按文档结构选择 recursive / hierarchical / semantic。
3. `EmbeddingFactory`（HuggingFace）+ `VectorStoreService`（Chroma）写入。
4. `_invalidate_query_chain()` 使查询链缓存失效。

### 4.2 查询

- **RAG 链（LCEL）**：`assign(context = question | retriever | format_docs) | prompt | llm | StrOutputParser`
- **提示词**：优先参考检索上下文；弱相关或为空时可结合通用知识（`backend/rag/prompt.py`）。
- **链缓存**：按 `(temperature, streaming, top_k, self_awareness_hash)` 缓存 Runnable。

详见 **[backend/rag/README.md](../backend/rag/README.md)**。

---

## 5. Self-Awareness（自我认知）

**目标**：Agent 能准确回答自身检索策略、上下文处理、知识库结构、记忆机制等。

| 组件 | 职责 |
|------|------|
| `scanner.py` | 扫描 `backend/rag|chat|memory`、`.env`、`desktop/src`、Tauri 快捷键/端口 |
| `extractor.py` | 合并扫描结果 + `RAGConfig` 运行时值 |
| `service.py` | `get_snapshot` / `refresh_snapshot` / `explain_capability` |
| `snapshot.json` | 持久化快照（启动与手动刷新时更新） |

**刷新策略（轻量）**

- **启动**：`lifespan` 内执行一次 `refresh_snapshot()`。
- **开发**：配合 `uvicorn --reload`，重启即重新扫描。
- **手动**：`POST /api/self/refresh`。
- **不**使用文件系统 watchdog，避免重复监听开销。

**对话注入**

- 每次 `ChatService.ask` 调用 `format_for_system_prompt()`，经 `rag_gateway` 传入 `build_*_prompt(self_awareness=...)`。

**结构化解释 API**

```http
GET /api/self?question=你的搜索策略是什么
```

返回 `explain` 字段：

```json
{
  "capability": "search_strategy",
  "implementation_source": "backend/rag/pipeline.py, ...",
  "current_runtime_value": 4
}
```

---

## 6. Memory 流（当前与规划）

**当前**

- `MemoryStore` 为 `Protocol`；默认 `NullMemoryStore`。
- `ChatService` 在问答前后 `append`；失败仅 debug，不阻断主路径。
- **未**将历史消息注入 RAG prompt（单轮检索问答为主）。
- `GET /api/memory/` 返回占位 JSON。

**Phase-2**

- `SqliteMemoryStore` + 会话 ID；检索前拼接近期对话摘要。

---

## 7. 前后端交互

```
[ChatPage] Send
    → useChatPage.handleSend
    → api.sendMessage
    → POST /chat
    ← { answer, mode, latency_ms, retrieved_chunks }

[ChatPage] Upload
    → api.uploadFile (multipart)
    → POST /upload
    ← { status: "indexed" }
```

环境变量 `VITE_API_BASE` 默认 `http://127.0.0.1:8000`；与 Tauri `BACKEND_PORT=8000` 对齐。

---

## 8. 评测子系统

| 入口 | 作用 |
|------|------|
| `python -m backend.eval.run_eval` | 路由准确率、hybrid RAG 命中率、可选 `--live` 延迟 |
| `eval_agent.py` | 对 `POST /chat` 做关键词或 LLM-as-judge 评分 |

数据集：`backend/eval/routing_dataset.json`、`eval_dataset.json`（根目录）。

---

## 9. 设计决策（答辩参考）

| 决策 | 原因 |
|------|------|
| `get_rag_pipeline()` 单例 | 上传与聊天共享 Chroma，避免双写同一目录 |
| `asyncio.to_thread` | 同步向量检索 + HTTP LLM 不阻塞 asyncio |
| 规则路由 + hybrid 阈值 | 无额外 LLM 分类成本；开放问题默认不走强制 RAG |
| 本地 HuggingFace 嵌入 | 入库与检索可不依赖 OpenAI；仅对话需 API Key |
| 启动时刷新 Self-Awareness | 简单可靠；`--reload` 覆盖开发态「热更新」 |
| `/chat`、`/upload` 在根路径 | 与前端 `VITE_API_BASE` 拼接简单 |
| `backend/constants.py` | 降级文案、上传后缀等集中管理 |

---

## 10. 目录索引（backend）

```
backend/
├── main.py              # FastAPI app
├── api/                 # HTTP 路由
├── chat/                # ChatService, QueryRouter, rag_gateway
├── rag/                 # RAGPipeline, 配置, 向量库
├── self_awareness/      # 能力快照
├── memory/              # MemoryStore 协议
├── eval/                # 路由评测
├── core/                # Settings, lifespan
└── constants.py
```
