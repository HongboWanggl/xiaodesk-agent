"""
用户偏好持久化：基于 HybridMemoryStore，以 ``pref:`` 前缀标签区分。

向后兼容：外部 API 不变，内部操作 hybrid_store。
"""

from __future__ import annotations

from backend.memory.schema import CATEGORY_PREFERENCE

_PREF_PREFIX = "pref:"


def _strip_prefix(key: str) -> str:
    return key[len(_PREF_PREFIX) :] if key.startswith(_PREF_PREFIX) else key


def _get_store():
    from backend.memory.hybrid_store import get_hybrid_memory_store
    return get_hybrid_memory_store()


# ---------------------------------------------------------------------------
# 读取
# ---------------------------------------------------------------------------


def get_preferences(store=None) -> dict[str, str]:
    """读取所有用户偏好（去 ``pref:`` 前缀）。"""
    mem = store or _get_store()
    prefs = mem.list_by_category(CATEGORY_PREFERENCE)
    return {_strip_prefix(p.tags): p.content for p in prefs if p.tags}


def get_facts_without_preferences(store=None) -> dict[str, str]:
    """读取所有非偏好事实。"""
    mem = store or _get_store()
    all_mems = mem.list_all()
    return {
        m.tags or m.id: m.content
        for m in all_mems
        if m.category != CATEGORY_PREFERENCE
    }


# ---------------------------------------------------------------------------
# 写入
# ---------------------------------------------------------------------------


def set_preference(key: str, value: str, store=None) -> None:
    """显式设置偏好。key 无需 ``pref:`` 前缀。"""
    mem = store or _get_store()
    k = (key or "").strip()
    v = (value or "").strip()
    if not k or not v:
        return
    tag = f"{_PREF_PREFIX}{k}" if not k.startswith(_PREF_PREFIX) else k
    mem.upsert(content=v, category=CATEGORY_PREFERENCE, tags=tag, importance=9)


def delete_preference(key: str, store=None) -> bool:
    """删除偏好（按 key 匹配 tags）。"""
    mem = store or _get_store()
    k = (key or "").strip()
    if not k:
        return False
    tag = f"{_PREF_PREFIX}{k}" if not k.startswith(_PREF_PREFIX) else k
    prefs = mem.list_by_category(CATEGORY_PREFERENCE)
    for p in prefs:
        if p.tags == tag:
            return mem.delete(p.id)
    return False


# ---------------------------------------------------------------------------
# Prompt 注入（向后兼容）
# ---------------------------------------------------------------------------


def format_preferences_block(prefs: dict[str, str]) -> str:
    """将偏好格式化为 system prompt 强约束块。"""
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
