"""
对话模型工厂：创建 stateless HTTP LLM（不经过 LangChain ChatOpenAI）。

- 底层：`LLMClient` → POST {base_url}/chat/completions
- 对外：`StatelessChatModel`（`BaseChatModel`），兼容 RAG LCEL 与 Agent `bind_tools`
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel

from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError
from backend.rag.llm_client import DEFAULT_API_BASE, LLMClient, normalize_chat_model
from backend.rag.stateless_chat_model import StatelessChatModel


class LLMFactory:
    """
    大语言模型工厂（OpenAI 兼容 HTTP，默认 DeepSeek）。

    不使用 ChatOpenAI，避免 reasoning/thinking 模式与 stateless 架构冲突。
    """

    def create(
        self,
        config: RAGConfig,
        *,
        temperature: float | None = None,
        streaming: bool = False,
        model: str | None = None,
    ) -> BaseChatModel:
        """
        构造可 `invoke` / `bind_tools` 的 Chat 模型。

        参数
        ----
        config:
            全局配置；`OPENAI_API_KEY`、`OPENAI_API_BASE`、`LLM_MODEL`。
        temperature:
            覆盖 `config.LLM_TEMPERATURE`。
        streaming:
            当前未实现流式；传 True 时记录警告并仍用同步请求。
        model:
            覆盖 `config.LLM_MODEL`（例如 LLM_MODEL_FAST 用于工具决策轮次）。
        """
        if not (config.OPENAI_API_KEY or "").strip():
            raise RAGInitializationError("OPENAI_API_KEY 为空，无法创建 LLM。")

        if streaming:
            import logging

            logging.getLogger(__name__).warning(
                "StatelessChatModel 暂不支持 streaming=True，已使用同步 complete。"
            )

        temp = config.LLM_TEMPERATURE if temperature is None else temperature
        base_url = (config.OPENAI_API_BASE or DEFAULT_API_BASE).strip() or DEFAULT_API_BASE
        model_name = model or config.LLM_MODEL
        model = normalize_chat_model(model_name)

        try:
            client = LLMClient(
                api_key=config.OPENAI_API_KEY or "",
                model=model,
                base_url=base_url,
                temperature=temp,
            )
            return StatelessChatModel(client=client)
        except RAGInitializationError:
            raise
        except Exception as exc:
            raise RAGInitializationError(f"创建 LLMClient 失败: {exc}") from exc
