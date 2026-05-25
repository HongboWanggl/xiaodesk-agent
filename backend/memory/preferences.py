"""
用户偏好持久化：基于 warm_facts 表，以 ``pref:`` 前缀区分配好与一般事实。

偏好是无免责声明的约束项，注入 system prompt 顶部；一般事实是弱参考项。
"""

from __future__ import annotations

from backend.memory.sqlite_store import SQLiteMemoryStore, get_sqlite_memory_store

_PREF_PREFIX = "pref:"


def _strip_prefix(key: str) -> str:
    return key[len(_PREF_PREFIX) :] if key.startswith(_PREF_PREFIX) else key


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def get_preferences(store: SQLiteMemoryStore | None = None) -> dict[str, str]:
    """读取所有用户偏好（去掉 ``pref:`` 前缀）。"""
    mem = store or get_sqlite_memory_store()
    all_facts = mem.get_all_facts()
    return {
        _strip_prefix(k): v
        for k, v in all_facts.items()
        if k.startswith(_PREF_PREFIX)
    }


def get_facts_without_preferences(store: SQLiteMemoryStore | None = None) -> dict[str, str]:
    """读取所有非偏好 warm fact（供 format_warm_memory_block 使用）。"""
    mem = store or get_sqlite_memory_store()
    return {
        k: v
        for k, v in mem.get_all_facts().items()
        if not k.startswith(_PREF_PREFIX)
    }


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------


def set_preference(key: str, value: str, store: SQLiteMemoryStore | None = None) -> None:
    """显式设置一项用户偏好。key 不需要带 ``pref:`` 前缀，内部自动添加。"""
    mem = store or get_sqlite_memory_store()
    k = (key or "").strip()
    v = (value or "").strip()
    if not k or not v:
        return
    if not k.startswith(_PREF_PREFIX):
        k = f"{_PREF_PREFIX}{k}"
    mem.upsert_fact(k, v)


def delete_preference(key: str, store: SQLiteMemoryStore | None = None) -> bool:
    """删除一项用户偏好。"""
    mem = store or get_sqlite_memory_store()
    k = (key or "").strip()
    if not k:
        return False
    if not k.startswith(_PREF_PREFIX):
        k = f"{_PREF_PREFIX}{k}"
    return mem.delete_fact(k)


# ---------------------------------------------------------------------------
# Prompt 注入
# ---------------------------------------------------------------------------


def format_preferences_block(prefs: dict[str, str]) -> str:
    """将偏好格式化为 system prompt 块（强约束语言，无免责声明）。"""
    if not prefs:
        return ""
    lines = [
        "<user-preferences>",
        "【你必须遵守的用户偏好 — 来自历史对话中用户明确表达的偏好】",
        "以下偏好应在回答中优先满足；若与当前问题冲突，以当前对话为准但应提示用户。",
        "",
    ]
    for key, value in sorted(prefs.items()):
        lines.append(f"- {key}: {value}")
    lines.append("</user-preferences>")
    return "\n".join(lines)
