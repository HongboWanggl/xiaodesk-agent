"""
Skill 检索：基于 embedding 相似度，从 SkillPool 中取 Top-K 匹配的 prose。

与温记忆共用 BAAI/bge-small-zh-v1.5 嵌入模型。
"""

from __future__ import annotations

import logging
from typing import Any

_logger = logging.getLogger(__name__)

_SKILL_MAX_ACTIVE = 3
_SKILL_MAX_TOKENS_PER = 200

_embed_fn: Any = None


def _get_embed_fn() -> Any:
    global _embed_fn
    if _embed_fn is None:
        from backend.rag.embeddings_setup import EmbeddingFactory
        from backend.rag.config import RAGConfig

        _embed_fn = EmbeddingFactory().create(RAGConfig())
    return _embed_fn


def embed_text(text: str) -> list[float]:
    try:
        return list(_get_embed_fn().embed_query(text))
    except Exception as exc:
        _logger.warning("Embedding failed for skill text: %s", exc)
        return []


def cosine_sim(a: list[float], b: list[float]) -> float:
    if not a or not b:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = sum(x * x for x in a) ** 0.5
    norm_b = sum(x * x for x in b) ** 0.5
    if norm_a == 0 or norm_b == 0:
        return 0.0
    return dot / (norm_a * norm_b)


def retrieve_active_prose(
    query: str,
    *,
    max_skills: int = _SKILL_MAX_ACTIVE,
    max_tokens_per: int = _SKILL_MAX_TOKENS_PER,
) -> list[dict[str, str]]:
    """检索与 query 最相关的 active Skill 的 prose 摘要。"""
    from backend.skills.skill_pool import STATUS_ACTIVE, get_skill_pool

    pool = get_skill_pool()
    active = pool.list_by_status(STATUS_ACTIVE)
    if not active:
        return []

    query_emb = embed_text(query)
    if not query_emb:
        # embedding 不可用 → 返回最近更新的 Top-K
        active.sort(key=lambda s: s.updated_at, reverse=True)
        return [
            {"name": s.name, "prose": _truncate(s.prose, max_tokens_per)}
            for s in active[:max_skills]
        ]

    # 相似度排序
    scored: list[tuple[float, Any]] = []
    for skill in active:
        if skill.description_embedding:
            sim = cosine_sim(query_emb, skill.description_embedding)
        else:
            sim = cosine_sim(query_emb, embed_text(skill.description))
        scored.append((sim, skill))
    scored.sort(key=lambda x: x[0], reverse=True)

    result: list[dict[str, str]] = []
    for sim, skill in scored[:max_skills]:
        if sim < 0.2:  # 太低的不注入
            continue
        result.append({"name": skill.name, "prose": _truncate(skill.prose, max_tokens_per)})
    return result


def format_active_skills_block(skills: list[dict[str, str]]) -> str:
    """将检索到的 Skill prose 格式化为 system prompt 注入块。"""
    if not skills:
        return ""
    lines = [
        "<active-skills>",
        "【匹配的技能指导 — 你在处理以下类型任务时应优先参考这些步骤】",
    ]
    for s in skills:
        lines.append(f"### {s['name']}\n{s['prose']}")
    lines.append("</active-skills>")
    return "\n".join(lines)


def _truncate(text: str, max_tokens: int) -> str:
    """粗略截断：中文 2 字符 ≈ 1 token。"""
    limit = max_tokens * 2
    if len(text) <= limit:
        return text
    return text[:limit] + "\n…（已截断）"
