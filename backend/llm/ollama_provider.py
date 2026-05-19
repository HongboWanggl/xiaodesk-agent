"""
模块职责：
    Ollama 本地/远程大模型 Provider 占位实现。

TODO(Phase-2): 接入 ollama HTTP 或官方 Python 客户端，并纳入 `RAGPipeline` 可选分支。
"""

from __future__ import annotations

from backend.llm.base import BaseLLMProvider


class OllamaProvider(BaseLLMProvider):
    """Ollama Provider 骨架：尚未接线。"""

    def complete(self, prompt: str) -> str:
        del prompt
        raise NotImplementedError("OllamaProvider.complete is not wired yet.")
