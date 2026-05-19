"""LLM Provider 抽象包（与 `backend.rag` 中的 OpenAI 栈解耦，供后续多厂商扩展）。"""

from backend.llm.base import BaseLLMProvider
from backend.llm.ollama_provider import OllamaProvider

__all__ = ["BaseLLMProvider", "OllamaProvider"]
