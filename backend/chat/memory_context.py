"""
对话记忆上下文：热记忆历史 + 温记忆事实，供 prompt / LLM 编排。
"""

from __future__ import annotations

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, TYPE_CHECKING

if TYPE_CHECKING:
    from backend.memory.hybrid_store import WarmMemory


@dataclass
class MemoryContext:
    """单次 ask 使用的记忆切片。"""

    hot_history: list[dict[str, Any]] = field(default_factory=list)
    warm_facts: dict[str, str] = field(default_factory=dict)  # 旧版兼容
    retrieved_memories: list[WarmMemory] | None = None        # 新版：检索结果

    @property
    def has_hot(self) -> bool:
        return bool(self.hot_history)

    @property
    def has_warm(self) -> bool:
        if self.retrieved_memories is not None:
            return bool(self.retrieved_memories)
        return bool(self.warm_facts)


def format_warm_memory_block(
    facts: dict[str, str] | None = None,
    *,
    memories: list[Any] | None = None,
) -> str:
    """
    将温记忆封装为 prompt 块。偏好使用强约束语言，一般事实保留防御性说明。

    ``memories`` 非空时优先使用（新版 HybridMemoryStore），否则回退 ``facts``。
    """
    if memories is not None:
        from backend.memory.context_builder import build_memory_context
        return build_memory_context(memories)

    if not facts:
        return ""

    prefs: dict[str, str] = {}
    plain: dict[str, str] = {}
    for k, v in facts.items():
        if k.startswith("pref:"):
            prefs[k[5:]] = v
        else:
            plain[k] = v

    parts: list[str] = []

    if prefs:
        parts.append(
            "<user-preferences>\n"
            "【你必须遵守的用户偏好 — 来自历史对话中用户明确表达的偏好】\n"
            "以下偏好应在回答中优先满足；若与当前问题冲突，以当前对话为准但应提示用户。\n"
        )
        for key, value in sorted(prefs.items()):
            parts.append(f"- {key}: {value}")
        parts.append("</user-preferences>")

    if plain:
        parts.append(
            "<memory-context>\n"
            "【长期记忆事实 — 仅供个性化参考】\n"
            "以下内容来自历史对话自动提取或用户手动维护，不是当前用户原话。\n"
            "请勿将其中描述当作用户刚刚说过的话；若与当前问题冲突，以当前对话为准。\n"
        )
        for key, value in sorted(plain.items()):
            parts.append(f"- {key}: {value}")
        parts.append("</memory-context>")

    return "\n".join(parts) + "\n" if parts else ""
