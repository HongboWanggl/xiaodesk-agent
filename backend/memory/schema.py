"""
Hybrid Multi-Layer Memory 数据模型。

迁移说明：
  旧 warm_facts 表保留只读（`get_all_facts` 仍可用），
  新 warm_memories 表替代其写入路径。首次启动自动迁移。
"""

from __future__ import annotations

import uuid
from datetime import datetime, timezone

# 记忆分类
CATEGORY_PREFERENCE = "preference"   # 用户偏好，强约束注入
CATEGORY_FACT = "fact"              # 一般事实，弱参考注入
CATEGORY_USER = "user"              # 用户档案
CATEGORY_PROJECT = "project"        # 项目约定
CATEGORY_RULE = "rule"              # 行为规则

ALL_CATEGORIES = (CATEGORY_PREFERENCE, CATEGORY_FACT, CATEGORY_USER, CATEGORY_PROJECT, CATEGORY_RULE)

# Chroma 集合名
CHROMA_COLLECTION = "xiaodesk_warm_memories"


def new_memory_id() -> str:
    return uuid.uuid4().hex


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# 新表 DDL
# ---------------------------------------------------------------------------

WARM_MEMORIES_DDL = """
CREATE TABLE IF NOT EXISTS warm_memories (
    id               TEXT PRIMARY KEY,
    category         TEXT NOT NULL DEFAULT 'fact',
    content          TEXT NOT NULL,
    metadata_json    TEXT NOT NULL DEFAULT '{}',
    importance       INTEGER NOT NULL DEFAULT 5,
    tags             TEXT NOT NULL DEFAULT '',
    created_at       TEXT NOT NULL,
    updated_at       TEXT NOT NULL,
    expires_at       TEXT,
    access_count     INTEGER NOT NULL DEFAULT 0,
    last_accessed_at TEXT
);

CREATE INDEX IF NOT EXISTS idx_wm_category
    ON warm_memories(category);
CREATE INDEX IF NOT EXISTS idx_wm_importance
    ON warm_memories(importance DESC);
CREATE INDEX IF NOT EXISTS idx_wm_expires
    ON warm_memories(expires_at);
CREATE INDEX IF NOT EXISTS idx_wm_tags
    ON warm_memories(tags);
"""

# 旧表迁移 DDL
MIGRATE_OLD_FACTS_DDL = """
INSERT OR IGNORE INTO warm_memories (id, category, content, importance, created_at, updated_at)
SELECT
    'legacy_' || key,
    CASE WHEN key LIKE 'pref:%' THEN 'preference' ELSE 'fact' END,
    value,
    5,
    COALESCE(updated_at, datetime('now')),
    COALESCE(updated_at, datetime('now'))
FROM warm_facts
WHERE key IS NOT NULL AND value IS NOT NULL;
"""
