"""Agent 自我认知：扫描代码与配置，生成能力快照并注入对话。"""

from backend.self_awareness.service import (
    SelfAwarenessService,
    get_self_awareness_service,
)

__all__ = ["SelfAwarenessService", "get_self_awareness_service"]
