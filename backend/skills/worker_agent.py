"""
Worker Agent：在受限环境中测试 Skill。

- 工具集 = 被测 Skill 的 code_tools + 基础只读工具（read_file, search_files）
- 沙箱 = workspace/skills/sandbox/{name}/
- 返回完整 trace 供 Meta-Agent 分析
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any

_logger = logging.getLogger(__name__)

_BASE_READONLY_TOOLS = [
    "filesystem__read_file",
    "filesystem__read_text_file",
    "filesystem__list_directory",
    "filesystem__list_allowed_directories",
    "filesystem__get_file_info",
    "filesystem__search_files",
    "filesystem__directory_tree",
    "shell__run_shell_command",  # 需要——用于执行 skill 脚本
]


@dataclass
class TestResult:
    skill_name: str
    test_input: str
    passed: bool
    answer: str = ""
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    error: str | None = None
    trace_json: str = ""


async def test_skill(
    skill_name: str,
    test_input: str,
    *,
    skill_prose: str = "",
    allowed_tools: list[str] | None = None,
) -> TestResult:
    """用 Worker Agent 测试一个 Skill。

    Args:
        skill_name: Skill 名称
        test_input: 测试用户输入
        skill_prose: Skill 的 prose（注入 system prompt）
        allowed_tools: 允许的工具名列表（默认：基础只读 + shell）

    Returns:
        TestResult 含完整执行信息
    """
    import asyncio

    allowed = allowed_tools or _BASE_READONLY_TOOLS
    return await asyncio.to_thread(
        _test_sync, skill_name, test_input, skill_prose, allowed
    )


def _test_sync(
    skill_name: str,
    test_input: str,
    skill_prose: str,
    allowed_tool_names: list[str],
) -> TestResult:
    from langchain_core.messages import HumanMessage, SystemMessage

    try:
        from backend.rag.config import RAGConfig
        from backend.rag.llm_setup import LLMFactory
        from backend.skills.base import get_all_tools
        from backend.skills.skill_pool import STATUS_ACTIVE, get_skill_pool
        from backend.chat.message_preservation import invoke_llm
        from backend.skills.base import execute_tool

        pool = get_skill_pool()
        skill = pool.load(skill_name)
        if not skill:
            return TestResult(
                skill_name=skill_name,
                test_input=test_input,
                passed=False,
                error=f"Skill {skill_name} 不存在",
            )

        # 构建受限工具集
        all_tools = get_all_tools()
        tools = [t for t in all_tools if t.name in allowed_tool_names]
        if not tools:
            return TestResult(
                skill_name=skill_name,
                test_input=test_input,
                passed=False,
                error="没有可用工具",
            )

        config = RAGConfig()
        llm = LLMFactory().create(config)
        llm_with_tools = llm.bind_tools(tools)

        system_text = _build_worker_system(skill_prose)
        messages = [SystemMessage(content=system_text), HumanMessage(content=test_input)]

        tool_traces: list[dict[str, Any]] = []
        max_rounds = 3

        for round_idx in range(max_rounds):
            ai_msg = invoke_llm(llm_with_tools, messages, tag=f"worker_skill_r{round_idx + 1}")
            tool_calls = list(getattr(ai_msg, "tool_calls", None) or [])
            if not tool_calls:
                answer = str(getattr(ai_msg, "content", "") or "")
                if answer.strip():
                    trace = json.dumps(tool_traces, ensure_ascii=False)
                    return TestResult(
                        skill_name=skill_name,
                        test_input=test_input,
                        passed=False,  # 待上层评估
                        answer=answer,
                        tool_calls=tool_traces,
                        trace_json=trace,
                    )
                continue

            messages.append(ai_msg)
            for tc in tool_calls:
                name = str(tc.get("name", "")).strip()
                args = tc.get("args") or {}
                try:
                    output = execute_tool(name, args)
                except Exception as exc:
                    output = f"<error>{exc}</error>"
                call_id = str(tc.get("id", ""))
                tool_traces.append({"tool": name, "input": args, "output": str(output)[:500]})
                from langchain_core.messages import ToolMessage
                messages.append(ToolMessage(content=str(output), tool_call_id=call_id))

        trace = json.dumps(tool_traces, ensure_ascii=False)
        return TestResult(
            skill_name=skill_name,
            test_input=test_input,
            passed=False,
            answer="（Worker Agent 未产出最终回答）",
            tool_calls=tool_traces,
            trace_json=trace,
        )

    except Exception as exc:
        _logger.warning("Worker Agent test failed: %s", exc)
        return TestResult(
            skill_name=skill_name,
            test_input=test_input,
            passed=False,
            error=str(exc),
        )


def evaluate_result(result: TestResult, success_criteria: dict[str, Any]) -> bool:
    """检查测试结果是否符合成功条件。"""
    if result.error:
        return False

    checks: list[bool] = []

    # 答案包含指定关键词
    keywords = success_criteria.get("answer_contains") or []
    for kw in keywords:
        checks.append(kw.lower() in result.answer.lower())

    # 指定工具被调用
    required_tools = success_criteria.get("tool_called") or []
    if isinstance(required_tools, str):
        required_tools = [required_tools]
    called_names = [t.get("tool", "") for t in result.tool_calls]
    for tool_name in required_tools:
        checks.append(any(tool_name in name for name in called_names))

    return all(checks) if checks else bool(result.answer.strip())


def _build_worker_system(skill_prose: str) -> str:
    return (
        "你是 XiaoDesk 的 Worker Agent，当前处于 Skill 测试模式。\n"
        "你可以调用已注册的工具来完成测试任务。\n"
        "请严格按照以下 Skill 指导执行：\n\n"
        f"{skill_prose}\n\n"
        "## 规则\n"
        "- 严格遵循 Skill 指导中的步骤\n"
        "- 工具执行失败时，记录错误并尝试下一步\n"
        "- 最终用中文汇报执行结果"
    )
