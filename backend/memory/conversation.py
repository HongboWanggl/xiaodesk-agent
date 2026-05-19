"""
模块职责：
    定义会话记忆协议与空实现（Null Object），与 RAG 解耦。

主要功能：
    - `MemoryStore`：Protocol 描述 append / list / clear；
    - `NullMemoryStore`：无操作实现，保证服务在未接入 DB 时仍可运行。

上下游依赖：
    - 被 `backend.chat.chat_service` 调用；未来可替换为 SQLite 等实现。

TODO(Phase-2): 增加消息 schema（时间戳、token、附件引用）与加密存储策略。
"""

from __future__ import annotations

from typing import Protocol, runtime_checkable


@runtime_checkable
class MemoryStore(Protocol):
    """会话记忆存储协议。"""

    def append(self, session_id: str, role: str, content: str) -> None:
        """追加一条消息；role 建议取值 user | assistant | system。"""

    def list_messages(self, session_id: str, limit: int = 50) -> list[dict]:
        """返回最近若干条消息，字典结构由具体实现约定。"""

    def clear_session(self, session_id: str) -> None:
        """清空某会话；用于 UI「新对话」。"""


class NullMemoryStore:
    """空记忆实现：满足协议但不持久化。"""

    def append(self, session_id: str, role: str, content: str) -> None:
        del session_id, role, content

    def list_messages(self, session_id: str, limit: int = 50) -> list[dict]:
        del session_id, limit
        return []

    def clear_session(self, session_id: str) -> None:
        del session_id
