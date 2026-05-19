"""
对话模型工厂：创建 `ChatOpenAI` 实例。

可替换性：
- 与 `EmbeddingFactory` 对称：LLM 的厂商/部署差异集中在此；
- `RAGPipeline` 只依赖「可 Runnable 的 Chat 模型」，便于替换为 `ChatAnthropic` 等。

参数：
- `temperature`：控制随机性；RAG 事实问答通常偏低；
- `streaming`：为 True 时模型以流式 token 输出；当前 `RAGPipeline.query` 使用同步 `invoke`，
  故默认 False；后续可在 HTTP 层改为 `astream` 事件流。
"""

from __future__ import annotations

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_openai import ChatOpenAI

from backend.rag.config import RAGConfig
from backend.rag.exceptions import RAGInitializationError


class LLMFactory:
    """
    大语言模型工厂（当前仅实现 OpenAI 协议栈）。

    扩展建议：
    - 增加 `LLM_PROVIDER` 配置项；
    - 对本地部署可返回 `ChatOllama` 等实现 `BaseChatModel` 的类。
    """

    def create(
        self,
        config: RAGConfig,
        *,
        temperature: float | None = None,
        streaming: bool = False,
    ) -> BaseChatModel:
        """
        构造 Chat 模型。

        参数
        ----
        config:
            全局配置；提供模型名、密钥与可选 base_url。
        temperature:
            覆盖 `config.LLM_TEMPERATURE`；为 None 时使用配置默认值。
        streaming:
            是否启用流式输出（与 `invoke`/`stream` 调用方式配合使用）。
        """
        if not (config.OPENAI_API_KEY or "").strip():
            raise RAGInitializationError("OPENAI_API_KEY 为空，无法创建 Chat 模型。")
        temp = config.LLM_TEMPERATURE if temperature is None else temperature
        try:
            kwargs: dict[str, object] = {
                "model": config.LLM_MODEL,
                "api_key": config.OPENAI_API_KEY,
                "temperature": temp,
                "streaming": streaming,
            }
            if config.OPENAI_API_BASE:
                kwargs["base_url"] = config.OPENAI_API_BASE
            return ChatOpenAI(**kwargs)  # type: ignore[arg-type]
        except Exception as exc:
            raise RAGInitializationError(f"创建 ChatOpenAI 失败: {exc}") from exc
