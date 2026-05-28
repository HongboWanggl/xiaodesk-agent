"""
异步记忆提取器：对话结束后由 LLM 提取结构化事实 + 重要性评分。

不阻塞主聊天流程，通过 ``asyncio.create_task`` 启动。
"""

from __future__ import annotations

import json
import logging
import re

from langchain_core.messages import HumanMessage, SystemMessage

_logger = logging.getLogger(__name__)

_EXTRACT_SYSTEM = """你是 XiaoDesk 的记忆整理助手。根据最新一轮对话，提取值得长期记住的内容。

## 输出格式
严格输出 JSON（不要 markdown 代码块）：
{
  "memories": [
    {
      "category": "preference | fact | user | project | rule",
      "content": "简洁事实描述（≤120 字）",
      "importance": 1-10,
      "tags": "逗号分隔标签",
      "expires_days": null 或 整数天数
    }
  ]
}
若无值得记忆的内容，输出 {"memories": []}。

## 过期规则（expires_days）
- null：永久有效（用户偏好、技术栈、项目约定）
- 90：一般事实、临时状态
- 30：短效信息（"正在调试"、"本周任务"）
- 7：一次性上下文（"今天要用 X 工具"）

## 分类规则
- preference：用户的长期偏好（语言、风格、工具选择）
- fact：稳定技术栈、环境、一般事实
- user：用户角色、身份、目标
- project：项目约定、命名规范、架构决策
- rule：行为规则（"以后都这样"、"尽量用 X"）

## 重要性评分
- 9-10：用户强烈偏好、核心项目约束
- 7-8：技术栈信息、持久约定
- 5-6：一般参考事实
- 3-4：弱相关背景
- 1-2：不提取

## 冲突处理
若新内容与已有记忆明显矛盾（如"用 Python" vs "用 Rust"），取最新表达，content 末尾加"（更新：旧偏好已替代）"。
"""


async def extract_and_store(
    user_msg: str,
    assistant_msg: str,
    store: Any = None,
) -> list[dict]:
    """异步提取记忆并写入 HybridMemoryStore。"""
    import asyncio

    try:
        memories = await asyncio.to_thread(
            _extract_sync, user_msg, assistant_msg, store
        )
        return memories
    except Exception as exc:
        _logger.warning("Async memory extractor failed: %s", exc)
        return []


def _extract_sync(
    user_msg: str,
    assistant_msg: str,
    store: Any = None,
) -> list[dict]:
    user_msg = (user_msg or "").strip()
    assistant_msg = (assistant_msg or "").strip()
    if not user_msg or not assistant_msg:
        return []

    if store is None:
        from backend.memory.hybrid_store import get_hybrid_memory_store
        store = get_hybrid_memory_store()

    try:
        from backend.rag.config import RAGConfig
        from backend.rag.llm_setup import LLMFactory

        config = RAGConfig()
        llm = LLMFactory().create(config, temperature=0.0)
        messages = [
            SystemMessage(content=_EXTRACT_SYSTEM),
            HumanMessage(content=f"【用户】\n{user_msg}\n\n【助手】\n{assistant_msg}"),
        ]
        raw = str(llm.invoke(messages).content)
        memories = _parse_memories_json(raw)
        if not memories:
            return []

        stored = []
        for m in memories:
            content = (m.get("content") or "").strip()
            if not content or len(content) > 200:
                continue
            category = m.get("category", "fact")
            importance = max(1, min(int(m.get("importance", 5)), 10))
            tags = str(m.get("tags", ""))

            # 过期时间
            expires_at = None
            expires_days = m.get("expires_days")
            if isinstance(expires_days, (int, float)) and expires_days > 0:
                from datetime import datetime, timezone, timedelta
                expires_at = (datetime.now(timezone.utc) + timedelta(days=int(expires_days))).isoformat()

            # 合并检测：查找同 category + 相似 tags 的已有记忆，更新而非新增
            existing = store.list_by_category(category, limit=30)
            merged = False
            for old in existing:
                old_tags = set(old.tags or [])
                new_tags = set(t.strip() for t in tags.split(",") if t.strip())
                if old_tags and new_tags and old_tags & new_tags:
                    store.upsert(
                        content=content,
                        category=category,
                        importance=importance,
                        tags=tags,
                        expires_at=expires_at,
                        memory_id=old.id,
                    )
                    merged = True
                    stored.append({"id": old.id, "merged": True, **m})
                    break

            if not merged:
                mid = store.upsert(
                    content=content,
                    category=category,
                    importance=importance,
                    tags=tags,
                    expires_at=expires_at,
                )
                stored.append({"id": mid, **m})
        if stored:
            _logger.info("memory_extractor stored %d memory(s)", len(stored))
        return stored
    except Exception as exc:
        _logger.warning("memory_extractor extract failed: %s", exc)
        return []


def _parse_memories_json(text: str) -> list[dict]:
    raw = (text or "").strip()
    if not raw:
        return []
    # 去掉 markdown 包裹
    if "```" in raw:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.I)
        if m:
            raw = m.group(1).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return []
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            _logger.warning("memory_extractor: JSON parse failed: %s", raw[:200])
            return []
    if not isinstance(data, dict):
        return []
    memories = data.get("memories")
    if isinstance(memories, list):
        return [m for m in memories if isinstance(m, dict)]
    return []
