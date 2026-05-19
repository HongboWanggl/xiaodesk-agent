"""
模块职责：
    定义大模型 Provider 抽象接口，便于替换 OpenAI / Ollama / 本地推理等实现。

主要功能：
    - `BaseLLMProvider.complete`：同步补全占位（流式等扩展在 Phase-2）。

上下游依赖：
    - 被 `backend.llm.ollama_provider` 等具体实现继承。
"""

from __future__ import annotations

from abc import ABC, abstractmethod


class BaseLLMProvider(ABC):
    """大模型调用统一抽象。"""

    @abstractmethod
    def complete(self, prompt: str) -> str:
        """单次文本补全；子类实现具体协议。"""
