"""

RAG / 对话提示词模板。



职责：

- `build_rag_prompt`：知识库问答（优先依据检索上下文）；

- `build_direct_prompt`：无检索的直接对话；

- 温记忆 / 自我认知注入 system。

"""



from __future__ import annotations



from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder



# RAG：优先上下文，允许在弱相关/为空时适度使用通用知识

_RAG_SYSTEM_TEMPLATE = """你是 XiaoDesk 的知识助手。

请优先参考下面检索到的上下文回答用户问题。

若上下文与问题强相关，请主要依据上下文作答；若上下文为空、弱相关或不足以完整回答，可结合你的通用知识自然补充，并说明哪些部分来自检索、哪些为一般性说明。



检索到的参考上下文（可能为空）：

---

{context}

---

"""



_DIRECT_SYSTEM_TEMPLATE = """你是 XiaoDesk 桌面智能助手，友好、简洁、专业。

当前为直接对话模式，未强制绑定知识库检索。

请根据用户问题用中文回答；涉及编程或技术问题时给出清晰可执行的建议。"""





def append_self_awareness(system_template: str, self_awareness: str) -> str:

    """将自我认知块追加到 system 模板末尾。"""

    block = (self_awareness or "").strip()

    if not block:

        return system_template

    return f"{system_template.rstrip()}\n\n{block}\n"





def append_warm_memory(system_template: str, warm_memory_block: str) -> str:

    """将温记忆 XML 块追加到 system。"""

    block = (warm_memory_block or "").strip()

    if not block:

        return system_template

    return f"{system_template.rstrip()}\n\n{block}\n"





def build_system_prompt(

    base_template: str,

    *,

    self_awareness: str = "",

    warm_memory_block: str = "",

    context: str | None = None,

) -> str:

    """组装完整 system 文本。"""

    text = base_template

    if context is not None:

        text = text.format(context=context)

    text = append_self_awareness(text, self_awareness)

    text = append_warm_memory(text, warm_memory_block)

    return text





def build_rag_prompt(

    self_awareness: str = "",

    warm_memory_block: str = "",

    *,

    with_chat_history: bool = False,

) -> ChatPromptTemplate:

    """RAG 模式 prompt；可选热记忆占位符。"""

    system = build_system_prompt(

        _RAG_SYSTEM_TEMPLATE,

        self_awareness=self_awareness,

        warm_memory_block=warm_memory_block,

        context="{context}",

    )

    if with_chat_history:

        return ChatPromptTemplate.from_messages(

            [

                ("system", system),

                MessagesPlaceholder("chat_history"),

                ("human", "{question}"),

            ]

        )

    return ChatPromptTemplate.from_messages(

        [

            ("system", system),

            ("human", "{question}"),

        ]

    )





def build_direct_prompt(

    self_awareness: str = "",

    warm_memory_block: str = "",

) -> ChatPromptTemplate:

    """DIRECT 模式（无历史占位；热记忆由 conversation_invoke 处理）。"""

    system = build_system_prompt(

        _DIRECT_SYSTEM_TEMPLATE,

        self_awareness=self_awareness,

        warm_memory_block=warm_memory_block,

    )

    return ChatPromptTemplate.from_messages(

        [

            ("system", system),

            ("human", "{question}"),

        ]

    )





def build_direct_system_text(

    self_awareness: str = "",

    warm_memory_block: str = "",

) -> str:

    """供 invoke_with_memory 使用的纯 system 字符串。"""

    return build_system_prompt(

        _DIRECT_SYSTEM_TEMPLATE,

        self_awareness=self_awareness,

        warm_memory_block=warm_memory_block,

    )


