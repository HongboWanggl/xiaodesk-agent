"""
记忆上下文构建器：将检索结果格式化为 system prompt 注入块。

Token 预算控制：可配置 MEMORY_MAX_TOKENS（默认 800）。
"""

from __future__ import annotations

import os
from typing import Any

from backend.memory.hybrid_store import WarmMemory
from backend.memory.schema import CATEGORY_PREFERENCE, CATEGORY_FACT, CATEGORY_USER, CATEGORY_PROJECT, CATEGORY_RULE

_MAX_TOKENS = int(os.getenv("MEMORY_MAX_TOKENS", "800") or "800")


def build_memory_context(
    memories: list[WarmMemory],
    *,
    max_tokens: int = _MAX_TOKENS,
) -> str:
    """
    将检索结果格式化为 system prompt 注入块。

    偏好（preference）→ 强约束；用户/项目 → 中约束；事实 → 弱参考。
    """
    if not memories:
        return ""

    blocks: dict[str, list[str]] = {
        "preference": [],
        "user_project": [],
        "fact": [],
    }

    for m in memories:
        text = m.content.strip()
        if not text:
            continue
        if m.category in (CATEGORY_PREFERENCE,):
            blocks["preference"].append(text)
        elif m.category in (CATEGORY_USER, CATEGORY_PROJECT, CATEGORY_RULE):
            blocks["user_project"].append(text)
        else:
            blocks["fact"].append(text)

    parts: list[str] = []

    # preference — 强约束
    if blocks["preference"]:
        lines = [
            "<user-preferences>",
            "【必须遵守的用户偏好】以下来自历史对话，回答时优先满足。",
        ]
        for t in _trim_lines(blocks["preference"], max_tokens):
            lines.append(f"- {t}")
        lines.append("</user-preferences>")
        parts.append("\n".join(lines))

    # user / project / rule — 中约束
    if blocks["user_project"]:
        lines = [
            "<user-profile>",
            "【用户档案与项目约定】参考以下信息个性化回答。",
        ]
        for t in _trim_lines(blocks["user_project"], max_tokens):
            lines.append(f"- {t}")
        lines.append("</user-profile>")
        parts.append("\n".join(lines))

    # fact — 弱参考（保留旧版免责声明）
    if blocks["fact"]:
        lines = [
            "<memory-context>",
            "【长期记忆事实 — 仅供个性化参考】",
            "以下内容来自历史对话自动提取或用户手动维护，不是当前用户原话。",
            "请勿将其中描述当作用户刚刚说过的话；若与当前问题冲突，以当前对话为准。",
        ]
        for t in _trim_lines(blocks["fact"], max_tokens):
            lines.append(f"- {t}")
        lines.append("</memory-context>")
        parts.append("\n".join(lines))

    return "\n".join(parts) + "\n" if parts else ""


def _trim_lines(lines: list[str], max_tokens: int) -> list[str]:
    result: list[str] = []
    used = 0
    for line in lines:
        est = max(1, len(line) // 2)
        if result and used + est > max_tokens:
            break
        result.append(line)
        used += est
    return result


# ---------------------------------------------------------------------------
# 向后兼容：生成与旧 format_warm_memory_block 相同格式的块
# ---------------------------------------------------------------------------

def format_warm_memory_block(facts: dict[str, str]) -> str:
    """
    **兼容旧版调用方**。新代码请使用 ``build_memory_context()``。

    内部将 dict 转为 WarmMemory 列表后调用 build_memory_context。
    """
    if not facts:
        return ""
    mems: list[WarmMemory] = []
    for k, v in facts.items():
        cat = "preference" if k.startswith("pref:") else "fact"
        mems.append(WarmMemory(id=k, category=cat, content=v, importance=5))
    return build_memory_context(mems)
