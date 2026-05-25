"""
Hermes 路线：对话结束后由 LLM 自主提取可长期保存的用户事实（温记忆）。
"""

from __future__ import annotations

import json
import logging
import re

from langchain_core.messages import HumanMessage, SystemMessage
from langchain_core.output_parsers import StrOutputParser

from backend.memory.sqlite_store import SQLiteMemoryStore, get_sqlite_memory_store
from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_setup import LLMFactory

_logger = logging.getLogger(__name__)

_EXTRACT_SYSTEM = """你是 XiaoDesk 的记忆整理助手。根据「最新一轮」用户与助手对话，判断是否含有值得长期记住的事实。

仅提取以下类型（必须对未来多轮对话仍有价值）：
- 用户偏好（语言、风格、工具选择）→ 键名**必须**以 `pref:` 开头
- 稳定技术栈 / 运行环境
- 项目约定、角色设定、重复出现的约束

键名规范：
- 用户偏好：`pref:language`、`pref:answer_style`、`pref:code_style`、`pref:tool_choice`
- 技术栈：`tech_stack`、`python_version`、`os`
- 项目约定：`project_name`、`code_convention`

不要提取：
- 寒暄、感谢、一次性问题
- 会快速过期的临时状态（如「我正在调试某行」）
- 可从当前问题直接推断且无需记忆的内容

若无可提取内容，只输出：{"facts": {}}
若有，输出严格 JSON（不要 markdown 代码块）：
{"facts": {"pref:language": "用户偏好中文", "tech_stack": "Python 3.12 + FastAPI", ...}}
键名使用中文或英文短语，每条 value 不超过 120 字。"""


def _parse_facts_json(text: str) -> dict[str, str]:
    raw = (text or "").strip()
    if not raw:
        return {}
    # 去掉可能的 ```json 包裹
    if "```" in raw:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)```", raw, re.I)
        if m:
            raw = m.group(1).strip()
    try:
        data = json.loads(raw)
    except json.JSONDecodeError:
        m = re.search(r"\{[\s\S]*\}", raw)
        if not m:
            return {}
        try:
            data = json.loads(m.group(0))
        except json.JSONDecodeError:
            _logger.warning("memory_extractor: JSON parse failed: %s", raw[:200])
            return {}
    if not isinstance(data, dict):
        return {}
    facts = data.get("facts", data)
    if not isinstance(facts, dict):
        return {}
    out: dict[str, str] = {}
    for k, v in facts.items():
        key = str(k).strip()
        val = str(v).strip()
        if key and val and len(val) <= 500:
            out[key] = val
    return out


def extract_warm_facts_sync(
    user_message: str,
    assistant_message: str,
    *,
    store: SQLiteMemoryStore | None = None,
) -> dict[str, str]:
    """
    同步提取并写入温记忆；失败时返回空 dict，不抛异常。
    """
    user_message = (user_message or "").strip()
    assistant_message = (assistant_message or "").strip()
    if not user_message or not assistant_message:
        return {}

    mem = store or get_sqlite_memory_store()
    existing = mem.get_all_facts()
    existing_hint = ""
    if existing:
        existing_hint = "\n已有温记忆（避免重复键，可更新 value）：\n" + "\n".join(
            f"- {k}: {v}" for k, v in list(existing.items())[:20]
        )

    prompt_user = (
        f"{existing_hint}\n\n"
        f"【用户】\n{user_message}\n\n"
        f"【助手】\n{assistant_message}\n"
    )

    try:
        config = RAGConfig()
        llm = LLMFactory().create(config, temperature=0.0)
        messages = [
            SystemMessage(content=_EXTRACT_SYSTEM),
            HumanMessage(content=prompt_user),
        ]
        raw = str(llm.invoke(messages).content)
        new_facts = _parse_facts_json(raw)
        if not new_facts:
            return {}
        for key, value in new_facts.items():
            mem.upsert_fact(key, value)
        _logger.info("memory_extractor upserted %d fact(s)", len(new_facts))
        return new_facts
    except RAGInitializationError as exc:
        _logger.warning("memory_extractor skipped (LLM unavailable): %s", exc)
        return {}
    except Exception as exc:
        _logger.error("memory_extractor failed: %s", exc)
        return {}
