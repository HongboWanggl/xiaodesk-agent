"""
SkillEvolver：Evolution Loop 编排器。

1. 检测 Agent 失败 → 提取 trace
2. Meta-Agent 生成候选 Skill
3. Worker Agent 测试
4. 评估 → 通过则上线，失败则修缮（最多 3 轮）
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

import yaml

from backend.skills.skill_pool import (
    STATUS_ACTIVE,
    STATUS_DEPRECATED,
    STATUS_DRAFT,
    STATUS_TESTING,
    Skill,
    SkillPool,
    get_skill_pool,
)
from backend.skills.worker_agent import TestResult, evaluate_result, test_skill

_logger = logging.getLogger(__name__)

MAX_ITERATIONS = 3
MIN_CONFIDENCE_FOR_EVOLVE = 0.6


async def evolve_if_needed(
    task: str,
    trace_json: str,
    *,
    pool: SkillPool | None = None,
) -> Skill | None:
    """根据失败轨迹，尝试进化出新 Skill。"""
    pool = pool or get_skill_pool()

    # 判断是否需要进化
    if not _should_evolve(trace_json):
        return None

    _logger.info("[SkillEvolver] 检测到可进化的失败，开始进化: %s", task[:80])

    try:
        from backend.skills.meta_agent import generate_skill

        # 迭代生成
        skill_yaml = await generate_skill(task, trace_json)
        if not skill_yaml:
            _logger.warning("[SkillEvolver] Meta-Agent 未产出有效 YAML")
            return None

        skill = _parse_skill_yaml(skill_yaml)
        if not skill:
            return None

        skill.status = STATUS_DRAFT
        pool.save(skill)
        pool.write_code_tools(skill)
        _logger.info("[SkillEvolver] 候选 Skill 已生成: %s v%d", skill.name, skill.version)

        # 迭代测试
        existing_yaml = skill_yaml
        for iteration in range(MAX_ITERATIONS):
            skill.status = STATUS_TESTING
            pool.save(skill)

            # 测试每个 test_case（并行）
            if not skill.test_cases:
                _logger.warning(
                    "[SkillEvolver] Skill %s has no test_cases — rejecting",
                    skill.name,
                )
                all_passed = False
            else:
                async def _run_test(tc: dict) -> tuple[str, bool]:
                    test_input = tc.get("input", task)
                    result = await test_skill(
                        skill.name, test_input, skill_prose=skill.prose,
                    )
                    criteria = tc.get("success_criteria", {})
                    return test_input, evaluate_result(result, criteria)

                results = await asyncio.gather(*[_run_test(tc) for tc in skill.test_cases])
                all_passed = all(p for _, p in results)
                if not all_passed:
                    for test_input, passed in results:
                        if not passed:
                            _logger.info(
                                "[SkillEvolver] test failed iter=%d skill=%s input=%s",
                                iteration, skill.name, test_input[:60],
                            )

            if all_passed:
                from backend.skills.auditor import audit_skill

                audit_result = await audit_skill(skill, pool)
                skill.audit_passed = audit_result.passed
                skill.audit_failures = audit_result.failures

                if not audit_result.passed:
                    _logger.warning(
                        "[SkillEvolver] overfit audit failed skill=%s failures=%s",
                        skill.name, audit_result.failures,
                    )
                    skill.status = STATUS_DRAFT
                    pool.save(skill)
                    return None

                pool.promote(skill.name, STATUS_ACTIVE)
                pool.rebuild_embeddings()
                _logger.info(
                    "[SkillEvolver] Skill 上线: %s v%d (iter=%d)",
                    skill.name, skill.version, iteration + 1,
                )
                return skill

            # 修缮
            _logger.info(
                "[SkillEvolver] 修缮 Skill: %s (iter=%d/%d)",
                skill.name, iteration + 1, MAX_ITERATIONS,
            )
            refined_yaml = await generate_skill(task, trace_json, existing_skill=existing_yaml)
            if not refined_yaml:
                break

            skill = _parse_skill_yaml(refined_yaml)
            if not skill:
                break
            pool.save(skill)
            pool.write_code_tools(skill)
            existing_yaml = refined_yaml

        # 超过迭代次数
        pool.promote(skill.name, STATUS_DEPRECATED)
        _logger.warning("[SkillEvolver] Skill 废弃（超过迭代次数）: %s", skill.name)
        return None

    except Exception as exc:
        _logger.error("[SkillEvolver] 进化失败: %s", exc)
        return None


def _should_evolve(trace_json: str) -> bool:
    """判断 trace 是否值得触发进化。"""
    try:
        data = json.loads(trace_json)
    except json.JSONDecodeError:
        return False

    # 有 tool_calls 但大量失败 → 值得进化
    tools = data.get("tools") or {}
    calls = tools.get("calls") or []
    if not calls:
        return False
    failed = [c for c in calls if _is_failed_output(str(c.get("output", "")))]
    return len(failed) >= len(calls) * MIN_CONFIDENCE_FOR_EVOLVE


def _is_failed_output(output: str) -> bool:
    """检测工具输出是否为失败结果。

    agent_tool_loop 在 execute_tool 抛异常时写 "<error>"，
    execute_tool 本身兜底返回 "工具「...」执行失败" 或 "错误：..."。
    """
    return (
        "<error>" in output
        or "执行失败" in output
        or output.startswith("错误：")
    )


def _parse_skill_yaml(yaml_str: str) -> Skill | None:
    try:
        data = yaml.safe_load(yaml_str)
        if not isinstance(data, dict) or not data.get("name"):
            return None
        return Skill(
            name=str(data.get("name", "")).strip(),
            category=str(data.get("category", "general")),
            description=str(data.get("description", "")),
            prose=str(data.get("prose", "")),
            code_tools=list(data.get("code_tools") or []),
            test_cases=list(data.get("test_cases") or []),
        )
    except yaml.YAMLError as exc:
        _logger.warning("YAML parse failed: %s", exc)
        return None
