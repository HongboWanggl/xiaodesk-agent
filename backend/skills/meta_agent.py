"""
Meta-Agent：分析 Worker Agent 失败轨迹，生成/修缮 Skill 资产。

复用现有 LLMClient，不引入新依赖。
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

import yaml

_logger = logging.getLogger(__name__)

_META_SYSTEM = """你是 XiaoDesk 的 Skill 工程师（Meta-Agent）。你的任务是：

1. 分析 Agent 执行失败的任务轨迹（Trace JSON）
2. 创作一个新的 Skill 资产来填补工具/知识缺口
3. 生成测试用例来验证 Skill 的有效性

## Skill 资产结构（严格按此格式输出 YAML）

```yaml
name: skill_name
category: data_processing | file_ops | search | system | general
description: "一句话描述此 Skill 解决什么问题"
prose: |
  当用户要求 {任务模式} 时，按以下步骤执行：
  1. 先用 {工具名} 确认 {前置条件}
  2. 用 {工具名} 执行 {核心操作}
  3. 将结果以 {格式} 呈现

code_tools:
  - name: tool_name
    description: "一句话描述"
    file: "tool_name.py"
    source: |
      import json
      def main(args: str) -> str:
          ...
          return json.dumps(result)

test_cases:
  - input: "用户可能的问法"
    success_criteria:
      - answer_contains: ["关键词1", "关键词2"]
```

## 规则
- name 用 snake_case 英文
- prose 用中文，写清步骤和工具名
- code_tools 不是必须的。如果现有工具已足够，只要 prose（纯指导型 Skill）
- 如果 code_tools 需要自定义 Python，写完整的可执行代码
- source 中的入口函数必须是 `main(args: str) -> str`，接收 JSON 字符串参数，返回 JSON 字符串
- test_cases 至少 1 条，success_criteria 包含 answer_contains（答案必须包含的关键词）

## 从失败轨迹中提取
- 用户原始任务是什么？
- Agent 尝试了哪些工具？哪些成功了？哪些失败了？
- 缺少什么工具或知识？
- 这个问题的通用模式是什么？

只输出 YAML，不要任何解释。"""


async def generate_skill(
    task: str,
    trace_json: str,
    *,
    existing_skill: str | None = None,
) -> str:
    """生成新 Skill（或修缮已有 Skill）。

    Args:
        task: 原始用户任务
        trace_json: 执行轨迹 JSON 字符串
        existing_skill: 已有 Skill 的 YAML（修缮模式），None 为从零创作

    Returns:
        生成的 Skill YAML 字符串
    """
    import asyncio

    return await asyncio.to_thread(_generate_sync, task, trace_json, existing_skill)


def _generate_sync(task: str, trace_json: str, existing_skill: str | None) -> str:
    try:
        from backend.rag.config import RAGConfig
        from backend.rag.llm_client import LLMClient

        config = RAGConfig()
        client = LLMClient(
            api_key=config.OPENAI_API_KEY or "",
            model=config.LLM_MODEL,  # thinking 模型：深度推理生成 Skill YAML
            base_url=config.OPENAI_API_BASE or "https://api.deepseek.com/v1",
            temperature=0.0,         # 结构化输出，零随机性
            timeout=120.0,           # thinking 模型推理更慢
        )

        prompt_user = _build_prompt(task, trace_json, existing_skill)
        messages = [
            {"role": "system", "content": _META_SYSTEM},
            {"role": "user", "content": prompt_user},
        ]
        raw = client.invoke(messages)
        return _extract_yaml(raw)
    except Exception as exc:
        _logger.warning("Meta-Agent generation failed: %s", exc)
        return ""


def _build_prompt(task: str, trace_json: str, existing_skill: str | None) -> str:
    parts = [f"## 原始任务\n{task}"]
    parts.append(f"## 执行轨迹\n```json\n{trace_json[:4000]}\n```")
    if existing_skill:
        parts.append(f"## 已有 Skill（需修缮）\n```yaml\n{existing_skill[:3000]}\n```")
        parts.append("请分析轨迹中的问题，修改上述已有 Skill 的定义和 code_tools。")
    else:
        parts.append("请从零编写一个新的 Skill 来弥补上述轨迹中暴露的能力缺口。")
    return "\n\n".join(parts)


def _extract_yaml(raw: str) -> str:
    text = (raw or "").strip()
    # 去掉可能的 markdown 包裹
    m = re.search(r"```(?:yaml)?\s*([\s\S]*?)```", text, re.I)
    if m:
        text = m.group(1).strip()
    # 验证 YAML 有效性
    try:
        yaml.safe_load(text)
        return text
    except yaml.YAMLError as exc:
        _logger.warning("Meta-Agent produced invalid YAML: %s", exc)
        # 尝试修复：找到 yaml 开始标记
        m2 = re.search(r"(name:\s*\w+[\s\S]*)", text)
        if m2:
            return m2.group(1).strip()
        return text
