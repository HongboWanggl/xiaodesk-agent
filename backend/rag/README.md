# XiaoDesk RAG 子系统

本目录实现 **可替换 Provider** 的 RAG 管线：文档加载 → **自适应分块** → **本地嵌入** → **Chroma 持久化** → **选择性检索增强** → 大模型生成。

对外稳定入口：`RAGPipeline`（`pipeline.py`）与 `get_rag_pipeline()`；`rag_chain.py` 仅为向后兼容 re-export。

---

## 1. 模块一览

| 模块 | 职责 |
|------|------|
| `config.py` | `RAGConfig`：`.env` / 环境变量（模型、分块、检索、hybrid 阈值） |
| `exceptions.py` | `RAGInitializationError`、`DocumentLoadError`、`VectorStoreError` |
| `document_loader.py` | `.txt` / `.pdf` 单文件；目录递归 `.txt` |
| `text_splitter.py` | `RuleBasedChunkRouter` + recursive / hierarchical / semantic |
| `embeddings_setup.py` | `EmbeddingFactory` → `HuggingFaceEmbeddings`（本地） |
| `llm_setup.py` | `LLMFactory` → `ChatOpenAI`（OpenAI 兼容协议） |
| `vector_store.py` | `VectorStoreService`：Chroma 持久化、带分数检索 |
| `retriever.py` | `RetrieverService`：相似度搜索与 LangChain Retriever |
| `prompt.py` | `build_rag_prompt` / `build_direct_prompt`；支持 `self_awareness` 附录 |
| `pipeline.py` | **`RAGPipeline`**：`ingest`、`query`、`query_selective_hybrid` |
| `rag_chain.py` | 兼容导出（勿新增逻辑） |

**依赖方向（无循环）**

```
exceptions → config → Factory/Service → retriever → pipeline
```

HTTP 层通过 `backend/chat/rag_gateway.py` 调用，不直接 import 本目录外的业务模块。

---

## 2. 数据流

```mermaid
flowchart TB
  subgraph ingest [入库 ingest]
    F[磁盘 txt/pdf] --> L[DocumentLoaderService]
    L --> S[TextSplitterService + ChunkRouter]
    S --> E[EmbeddingFactory HF]
    E --> V[VectorStoreService Chroma]
  end

  subgraph query [问答 query]
    Q[用户问题] --> R[RetrieverService]
    R --> V
    R --> C[format_docs → context]
    C --> P[ChatPromptTemplate]
    P --> M[LLMFactory ChatOpenAI]
    M --> O[StrOutputParser]
    O --> A[回答文本]
  end
```

---

## 3. ingest 流程

1. `RAGPipeline.ingest(path)`：判断文件或目录。
2. `DocumentLoaderService.load_file` / `load_directory` → `list[Document]`。
3. `TextSplitterService.split_documents`：
   - 采样文档前 ~1000 字；
   - `RuleBasedChunkRouter` 选择 **recursive** / **hierarchical** / **semantic**；
   - 单策略失败时降级 recursive，不中断整批入库。
4. `VectorStoreService.add_documents`：Chroma + 嵌入写入。
5. 返回 `{ document_count, chunk_count, ids_count }`。
6. `_invalidate_query_chain()`：使下次 query 重建 LCEL 链。

**支持格式**

- 单文件：`.txt`、`.pdf`
- 目录：递归 `.txt`

---

## 4. query 流程

### 4.1 标准 RAG（`query` / `query_with_chunks`）

1. `_ensure_vector()` 懒加载 Chroma。
2. `_get_cached_query_chain(temperature, streaming, top_k, self_awareness)`。
3. LCEL：

   ```
   assign(context = question | retriever | format_docs)
   | prompt | llm | StrOutputParser
   ```

4. `invoke({"question": ...})` → 字符串答案。

`query_with_chunks` 额外返回检索分块预览（含 `[score]` 前缀）。

### 4.2 选择性 Hybrid（`query_selective_hybrid`）

用于 `rag_gateway` 在路由为 `hybrid` 时调用：

1. `similarity_search_with_relevance_scores` 取 top-k。
2. 若 **无结果** 或 **top1 相关度 < `HYBRID_RELEVANCE_THRESHOLD`**（默认 0.35）→ `_query_direct_locked`。
3. 否则走标准 RAG 链（`effective_mode=rag`，`rag_hit=True`）。

相关度：`score = 1 / (1 + distance)`（见 `vector_store._distance_to_relevance`）。

### 4.3 提示词策略

- **RAG**：优先参考 `{context}`；上下文弱相关或为空时可适度使用通用知识，并区分来源。
- **Direct**：不注入检索上下文；可附带 Self-Awareness 附录。
- **Self-Awareness 注入**：`append_self_awareness(system_template, block)`，由 `ChatService` 经 gateway 传入。

---

## 5. 自适应分块（text_splitter）

| 策略 | 适用场景 |
|------|----------|
| `recursive` | 默认；纯文本、无结构 |
| `hierarchical` | 检测到标题 / 章节结构（Markdown、编号标题等） |
| `semantic` | 长文档（≥ `SEMANTIC_MIN_DOC_LENGTH`）；需 `langchain-experimental` |

路由配置项：`CHUNK_SIZE`、`CHUNK_OVERLAP`、`CHUNK_ROUTER_HEADING_THRESHOLD`、`HIERARCHICAL_PARENT_MULTIPLIER`、`SEMANTIC_EMBEDDING_MODEL` 等（见 `RAGConfig`）。

---

## 6. 并发与单例

- `get_rag_pipeline()`：进程内单例，与 `kb_ingest`、上传接口共享。
- `threading.RLock`：串行化 `ingest` / `query` / `query_selective_hybrid`，降低 Chroma 竞态风险。
- 查询链按参数缓存；**ingest 或 reset 后** 调用 `_invalidate_query_chain()`。

---

## 7. 环境变量

见项目根目录 **`.env.example`**。

| 类别 | 变量 | 说明 |
|------|------|------|
| LLM | `OPENAI_API_KEY` | 对话必填（真实生成） |
| | `OPENAI_API_BASE` | 兼容网关（DeepSeek 等） |
| | `LLM_MODEL` | 模型名 |
| | `LLM_TEMPERATURE` | 默认温度 |
| 嵌入 | `EMBEDDING_MODEL` | HuggingFace 模型 ID |
| | `EMBEDDING_DEVICE` | `cpu` / `cuda` / `mps` |
| 向量库 | `CHROMA_DB_PATH` | 默认 `./chroma_db` |
| | `CHROMA_COLLECTION_NAME` | 集合名 |
| 分块 | `CHUNK_SIZE` / `CHUNK_OVERLAP` | 递归分块参数 |
| 检索 | `RETRIEVER_TOP_K` | 默认 4 |
| 路由 | `HYBRID_RELEVANCE_THRESHOLD` | hybrid 降级阈值 |

**注意**：更换 `EMBEDDING_MODEL` 后向量维度可能变化，需 `reset_store()` 或换新 `CHROMA_COLLECTION_NAME`。

---

## 8. 与上层集成

```
POST /upload          → get_rag_pipeline().ingest(tmp_path)
POST /chat            → ChatService → rag_gateway.execute
                        ├─ direct  → build_direct_prompt + LLM
                        ├─ rag     → pipeline.query_with_chunks
                        └─ hybrid  → pipeline.query_selective_hybrid
kb_ingest.py          → ingest / reset_store
backend/eval          → 路由与 hybrid 命中率评测
```

聊天路径 **不** 强制所有问题走 RAG；由 `backend/chat/query_router.py` 决定初始路由。

---

## 9. 扩展指南

### 9.1 切换到 FAISS

1. 新增 `vector_store_faiss.py`，实现与 `VectorStoreService` 同构接口。
2. 在 `RAGPipeline._ensure_vector` 中按 `VECTOR_STORE_PROVIDER` 选择实现。
3. 保持 LCEL 组装顺序不变。

### 9.2 Ollama 嵌入 / 对话

1. `EmbeddingFactory` / `LLMFactory` 增加 `ollama` 分支（见 `backend/llm/ollama_provider.py` 占位）。
2. 更换嵌入后务必重建向量集合。

### 9.3 流式输出

- `LLMFactory.create(..., streaming=True)` 已支持；HTTP 层需改为 `astream` 事件推送（Phase-2）。

---

## 10. 相关文档

- 系统架构：[docs/architecture.md](../../docs/architecture.md)
- 快速开始：[README.md](../../README.md)
- 自我认知：`backend/self_awareness/`
