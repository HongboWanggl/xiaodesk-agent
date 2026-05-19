"""
项目级常量（跨 chat / rag 共享）。

说明：
- 仅放「无业务分支的纯字符串 / 标识」，避免各模块硬编码魔法字符串；
- 不放依赖环境变量的配置（配置仍在 `backend.rag.config.RAGConfig` 与 `backend.core.config`）。
"""

from __future__ import annotations

# RAG 不可用或异常时返回给前端的统一降级文案（与历史行为保持一致）。
RAG_QUERY_FALLBACK_MESSAGE = "Knowledge base unavailable"

# 默认会话 ID（多会话 UI Phase-2 起可按用户切换）。
DEFAULT_CHAT_SESSION_ID = "default"

# 热记忆注入条数（最近 N 轮 user/assistant 消息）。
HOT_MEMORY_LIMIT = 6

# 上传入库允许的后缀（与 `backend.api.upload` 对齐）。
UPLOAD_ALLOWED_SUFFIXES: frozenset[str] = frozenset({".txt", ".pdf"})

# 上传临时文件前缀。
UPLOAD_TEMP_PREFIX = "xiaodesk_upload_"
