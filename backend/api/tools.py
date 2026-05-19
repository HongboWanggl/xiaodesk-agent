"""
GET /api/tools — 列出当前已加载的 MCP / 工具元数据。
"""

from __future__ import annotations

from fastapi import APIRouter

from backend.mcp.registry import get_tool_registry
from backend.skills.base import get_skills_metadata

router = APIRouter(tags=["tools"])


@router.get("/tools")
def list_tools() -> dict:
    reg = get_tool_registry()
    payload = reg.as_api_payload()
    local = get_skills_metadata()
    if local and not payload.get("tools"):
        payload = {
            "enabled": False,
            "tools": [
                {
                    "name": s["name"],
                    "description": s["description"],
                    "server": "",
                    "input_schema": {},
                    "source": "local",
                }
                for s in local
            ],
        }
    elif local:
        payload["local_tools"] = local
    return payload
