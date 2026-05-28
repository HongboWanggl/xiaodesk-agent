"""

Agent 工具调用执行器：多轮 ReAct tool loop（最多 3 轮），支持 web_search 与本地/MCP 技能。

"""



from __future__ import annotations



import logging



from backend.chat.agent_tool_loop import run_tool_loop

from backend.chat.memory_context import MemoryContext, format_warm_memory_block

from backend.chat.tool_run_result import ToolRunResult

from backend.chat.conversation_invoke import history_to_messages

from backend.chat.tool_parser import sanitize_agent_answer

from langchain_core.messages import BaseMessage, HumanMessage, SystemMessage



from backend.rag.config import RAGConfig

from backend.rag.exceptions import RAGInitializationError

from backend.rag.llm_setup import LLMFactory

from backend.skills.base import get_all_tools

from backend.trace.collector import TraceCollector

_logger = logging.getLogger(__name__)



MAX_AGENT_TOOL_ROUNDS = 3



_AGENT_SYSTEM_PREFIX = """你是 XiaoDesk 桌面智能助手，当前处于 **Agent 模式**（可多轮调用工具）。



## 可用能力

- **search_web**：在互联网检索最新信息（新闻、价格、产品对比、发布动态等）。

- **open_url_in_browser** / **get_system_status**：本地浏览器与本机状态。

- **delete_file**：删除文件（workspace 外返回确认 ID）。
- **write_file_anywhere**：写入文件（workspace 外返回确认 ID）。
- **confirm_action**：传入确认 ID 执行待确认的删/写/命令操作。
- **run_command**：执行 terminal 命令（安全命令直接执行，危险命令返回确认 ID）。
- **read_file**：读取任意路径的文件内容（全盘可用）。
- **list_directory**：列出任意目录的内容（全盘可用）。
- **search_files**：全盘搜索文件/目录（全盘可用）。

- **filesystem__***：仅限 workspace 内操作（沙箱）。外部的文件请用上述工具。

- **shell__run_shell_command**：执行终端命令。

- **git__git_status** / **git__git_log**：Git 仓库状态与提交记录。



## 文件操作策略（重要）

- 操作用户桌面/文档/下载等**任何路径**的文件 → 必须使用 `delete_file`、`write_file_anywhere`、`read_file`、`list_directory`、`search_files`
- 这些工具**全盘可用**，不受 workspace 限制
- 禁止使用 MCP filesystem__* 工具操作外部文件
- 禁止说"超出工作区范围"——上述工具不存在此限制

## 工具结果解读（防止幻觉）

- 工具返回 `[SUCCESS]` 开头 → 操作确实成功 → 可以告诉用户"已完成"
- 工具返回 `[FAILURE]` 开头 → 操作失败 → **必须如实报告失败原因**，禁止虚构成功
- 工具返回 `[CONFIRM_REQUIRED]` 开头 → 需要用户确认 → 展示确认内容，等用户回复后调用 confirm_action
- **绝对禁止**：工具返回失败，你却告诉用户"已删除 ✅"。文件删没删以工具返回为准，不以你的推测为准

## 搜索策略（Level 2 Web Search Agent）

- 当问题涉及时事、新闻、「搜索/查一下」、实时价格、产品对比、可能过时的版本信息时，**必须**调用 `search_web`，不要仅靠训练记忆回答。

- 自动生成简洁搜索词（可多次调用不同 query 补全信息，最多 {max_rounds} 轮工具）。

- 若不确定事实是否过时，优先搜索核实。

- **禁止编造**未出现在工具返回中的「最新」事实、价格或日期。



## 工具调用协议

- 使用模型提供的 **标准 function / tool_calls 接口** 调用工具，不要在正文中输出 `<local>`、`<tool_call>` 或裸 JSON 代替工具调用。

- 收到工具结果后，必须再推理一次，输出面向用户的最终中文回答。



## 本地工具

- 打开网页、查本机时间/系统状态时使用对应工具，无需 search_web。



## 最终回答格式（使用 search_web 后必须遵守）

请用 Markdown 输出以下三节：



### Summary

（一两句话概括结论）



### Evidence

（基于搜索摘要列要点，可标注来源序号）



### Final Answer

（面向用户的完整中文回答）



## 任务失败标记（重要）

当你经过工具尝试后**确实无法完成**用户的任务时（工具返回无意义、信息不足、超出能力范围等），
请在回答的**最开头**加入标记 `[TASK_FAILED]`，然后如实说明原因。
不要滥用此标记——只有在你真的尽力但做不到时才使用。正常完成的任务不要加这个标记。

"""



_AGENT_FINAL_NUDGE = (

    "请根据上文工具返回的信息，按 Summary / Evidence / Final Answer 三节输出最终中文回答。"

    "若搜索无结果，如实说明信息不足，勿编造。不要输出任何工具调用标记。"

)





def run_agent(

    question: str,

    *,

    self_awareness: str = "",

    memory: MemoryContext | None = None,

    max_tool_rounds: int = MAX_AGENT_TOOL_ROUNDS,

    collector: TraceCollector | None = None,

) -> ToolRunResult:

    """同步执行 Agent 多轮工具链。"""

    q = (question or "").strip()

    if not q:

        return ToolRunResult(answer="请输入有效问题。")



    mem = memory or MemoryContext()

    rounds = max(1, min(max_tool_rounds, MAX_AGENT_TOOL_ROUNDS))



    try:

        config = RAGConfig()

        llm = LLMFactory().create(config)

        tools = get_all_tools()

        if not tools:

            return ToolRunResult(answer="当前未注册任何技能，无法执行 Agent 模式。")



        llm_with_tools = llm.bind_tools(tools)

        fast_model = config.LLM_MODEL_FAST
        llm_fast = (
            LLMFactory().create(config, model=fast_model).bind_tools(tools)
            if fast_model
            else None
        )
        _logger.warning(
            "[diag] agent models: main=%s fast=%s (config_fast=%s) tool_maker=%s",
            getattr(getattr(llm_with_tools, 'client', None), 'model', '?'),
            getattr(getattr(llm_fast, 'client', None), 'model', None) if llm_fast else 'None',
            fast_model or 'None',
            'llm_fast' if llm_fast else 'llm_main',
        )

        messages = _build_messages(q, self_awareness=self_awareness, memory=mem, max_rounds=rounds)



        raw_answer, tool_records = run_tool_loop(

            llm_with_tools,

            messages,

            tools,

            max_rounds=rounds,

            final_nudge=_AGENT_FINAL_NUDGE,

            collector=collector,

            llm_fast=llm_fast,

        )

        failed = _detect_failure(raw_answer)
        answer = sanitize_agent_answer(raw_answer) or raw_answer



        return ToolRunResult(answer=answer, tool_calls=tool_records, failed=failed)



    except RAGInitializationError as exc:

        _logger.warning("agent_runner LLM unavailable: %s", exc)

        hint = (
            "Agent 模式无法调用大模型。请确认项目根目录 `.env` 中 "
            "`OPENAI_API_KEY` 为 DeepSeek 控制台生成的有效密钥，保存后重启后端。"
        )
        err = str(exc)
        if "401" in err or "invalid" in err.lower():
            hint += (
                " 若 .env 已正确仍报 401，请检查 Windows 用户/系统环境变量是否残留旧的 "
                "`OPENAI_API_KEY`（会覆盖 .env）。"
            )
        return ToolRunResult(answer=f"{hint}（{exc}）")

    except Exception as exc:

        _logger.warning("agent_runner failed: %s", exc)

        return ToolRunResult(answer=f"Agent 执行遇到问题，请稍后重试。（{exc}）")





async def run_agent_async(
    question: str,
    *,
    self_awareness: str = "",
    memory: MemoryContext | None = None,
    max_tool_rounds: int = MAX_AGENT_TOOL_ROUNDS,
    collector: TraceCollector | None = None,
) -> ToolRunResult:
    """异步版 run_agent。"""
    from backend.chat.agent_tool_loop import run_tool_loop_async

    q = (question or "").strip()
    if not q:
        return ToolRunResult(answer="请输入有效问题。")

    mem = memory or MemoryContext()
    rounds = max(1, min(max_tool_rounds, MAX_AGENT_TOOL_ROUNDS))
    try:
        config = RAGConfig()
        llm = LLMFactory().create(config)
        tools = get_all_tools()
        if not tools:
            return ToolRunResult(answer="当前未注册任何技能，无法执行 Agent 模式。")
        llm_with_tools = llm.bind_tools(tools)
        fast_model = config.LLM_MODEL_FAST
        llm_fast = (
            LLMFactory().create(config, model=fast_model).bind_tools(tools)
            if fast_model else None
        )
        messages = _build_messages(q, self_awareness=self_awareness, memory=mem, max_rounds=rounds)
        raw_answer, tool_records = await run_tool_loop_async(
            llm_with_tools, messages, tools,
            max_rounds=rounds, final_nudge=_AGENT_FINAL_NUDGE,
            collector=collector, llm_fast=llm_fast,
        )
        failed = _detect_failure(raw_answer)
        answer = sanitize_agent_answer(raw_answer) or raw_answer
        return ToolRunResult(answer=answer, tool_calls=tool_records, failed=failed)
    except RAGInitializationError as exc:
        _logger.warning("agent_runner async LLM unavailable: %s", exc)
        return ToolRunResult(answer=f"Agent 模式无法调用大模型。（{exc}）")
    except Exception as exc:
        _logger.warning("agent_runner async failed: %s", exc)
        return ToolRunResult(answer=f"Agent 执行遇到问题。（{exc}）")


def _build_messages(

    question: str,

    *,

    self_awareness: str,

    memory: MemoryContext,

    max_rounds: int,

) -> list[BaseMessage]:

    warm_block = format_warm_memory_block(
        memory.warm_facts, memories=memory.retrieved_memories
    )

    prefix = _AGENT_SYSTEM_PREFIX.format(max_rounds=max_rounds).strip()

    parts = [prefix]

    if self_awareness.strip():

        parts.append(self_awareness.strip())

    # 注入匹配的 Skill prose
    try:
        from backend.skills.skill_retriever import (
            format_active_skills_block,
            retrieve_active_prose,
        )

        active_skills = retrieve_active_prose(question)
        if active_skills:
            parts.append(format_active_skills_block(active_skills))
    except Exception:
        pass

    if warm_block:

        parts.append(warm_block)

    system = "\n\n".join(parts)



    messages: list[BaseMessage] = [SystemMessage(content=system)]

    messages.extend(history_to_messages(memory.hot_history))

    messages.append(HumanMessage(content=question))

    return messages


def _detect_failure(answer: str) -> bool:
    """检测 agent 回答中的失败标记。"""
    return "[TASK_FAILED]" in (answer or "")


