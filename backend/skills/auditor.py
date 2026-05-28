"""
Overfit Auditor：用独立 LLM 生成测试用例，闭卷验证 Skill 对陌生问法的有效性。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

_logger = logging.getLogger(__name__)

_AUDIT_SYSTEM = """你是一个测试用例生成器。给定一个 AI Skill 的名称和描述，
生成 3 个真实用户可能会提出的请求，这些请求应该触发该 Skill。
每个请求应该是不同的措辞和场景。

严格按以下格式输出（每行一个请求，不要编号，不要多余文字）：
请求内容1
请求内容2
请求内容3"""


@dataclass
class AuditResult:
    passed: bool
    failures: list[str] = field(default_factory=list)
    test_inputs: list[str] = field(default_factory=list)


async def generate_audit_test_cases(skill_name: str, description: str) -> list[str]:
    """用独立 LLM 生成测试输入，只给 name + description。"""
    import asyncio
    return await asyncio.to_thread(_generate_audit_test_cases_sync, skill_name, description)


def _generate_audit_test_cases_sync(skill_name: str, description: str) -> list[str]:
    try:
        from backend.rag.config import RAGConfig
        from backend.rag.llm_client import LLMClient

        config = RAGConfig()
        fast_model = config.LLM_MODEL_FAST or config.LLM_MODEL
        client = LLMClient(
            api_key=config.OPENAI_API_KEY or "",
            model=fast_model,
            base_url=config.OPENAI_API_BASE or "https://api.deepseek.com/v1",
            temperature=0.7,
            timeout=30.0,
        )

        user_prompt = f"Skill 名称: {skill_name}\nSkill 描述: {description}"
        messages = [
            {"role": "system", "content": _AUDIT_SYSTEM},
            {"role": "user", "content": user_prompt},
        ]
        raw = client.invoke(messages)
        return _parse_test_cases(raw)
    except Exception as exc:
        _logger.warning("Audit test case generation failed: %s", exc)
        return []


def _parse_test_cases(raw: str) -> list[str]:
    lines = [line.strip() for line in (raw or "").split("\n") if line.strip()]
    # 去掉可能的编号前缀 "1. " "- " 等
    import re
    cleaned = []
    for line in lines:
        line = re.sub(r"^[\d]+[\.\)、]\s*", "", line)
        line = re.sub(r"^[-*]\s*", "", line)
        cleaned.append(line.strip())
    return cleaned[:3]


async def audit_skill(skill, pool) -> AuditResult:
    """对 Skill 进行 overfit 审计。

    1. 用独立 LLM 生成测试输入（只看 name + description）
    2. 用完整 Skill（含 prose）执行测试
    3. 全部通过 → passed=True
    """
    test_inputs = await generate_audit_test_cases(skill.name, skill.description)
    if not test_inputs:
        _logger.warning("[Auditor] 未能生成审计测试用例 skill=%s", skill.name)
        return AuditResult(passed=False, failures=["测试用例生成失败"])

    import asyncio
    from backend.skills.worker_agent import test_skill

    async def _run_one(test_input: str) -> str | None:
        try:
            result = await test_skill(skill.name, test_input, skill_prose=skill.prose)
        except Exception as exc:
            return f"input='{test_input[:60]}' exception={exc}"
        if result.error:
            return f"input='{test_input[:60]}' error={result.error}"
        if not result.answer.strip():
            return f"input='{test_input[:60]}' empty_answer"
        if len(result.answer.strip()) < 10:
            return f"input='{test_input[:60]}' short_answer='{result.answer[:80]}'"
        return None

    results = await asyncio.gather(*[_run_one(ti) for ti in test_inputs])
    failures = [r for r in results if r is not None]
    passed = len(failures) == 0
    if not passed:
        _logger.warning(
            "[Auditor] overfit detected skill=%s failures=%d/%d",
            skill.name, len(failures), len(test_inputs),
        )

    return AuditResult(passed=passed, failures=failures, test_inputs=test_inputs)
