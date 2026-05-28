"""
请求取消注册表。前端 Stop → cancel(request_id)；Agent 循环检查 is_cancelled(request_id)。
"""

from __future__ import annotations

_cancelled: dict[str, bool] = {}


def cancel(request_id: str) -> None:
    _cancelled[request_id] = True


def is_cancelled(request_id: str) -> bool:
    return _cancelled.get(request_id, False)


def clear(request_id: str) -> None:
    _cancelled.pop(request_id, None)
