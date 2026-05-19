"""
ToolRegistry：汇总所有 MCP Client 暴露的工具，并生成 LangChain 可绑定工具。
"""

from __future__ import annotations

import logging
from functools import partial
from typing import Any, Callable

from langchain_core.tools import StructuredTool
from pydantic import Field, create_model

from backend.mcp.models import ToolSpec

_logger = logging.getLogger(__name__)

_registry: "ToolRegistry | None" = None


class ToolRegistry:
    """动态注册 MCP 工具规格。"""

    def __init__(self) -> None:
        self._tools: dict[str, ToolSpec] = {}
        self._enabled = False

    @property
    def enabled(self) -> bool:
        return self._enabled

    @property
    def tool_count(self) -> int:
        return len(self._tools)

    def clear(self) -> None:
        self._tools.clear()
        self._enabled = False

    def register_specs(self, specs: list[ToolSpec], *, enabled: bool) -> None:
        for spec in specs:
            self._tools[spec.name] = spec
        self._enabled = enabled and bool(self._tools)
        _logger.info("[MCP] registry loaded tools=%d enabled=%s", len(self._tools), self._enabled)

    def list_specs(self) -> list[ToolSpec]:
        return list(self._tools.values())

    def has(self, name: str) -> bool:
        return name in self._tools

    def get(self, name: str) -> ToolSpec | None:
        return self._tools.get(name)

    def summary_for_self_awareness(self) -> dict[str, Any]:
        tools = self.list_specs()
        skills = [
            {
                "name": t.name,
                "description": t.description[:200],
                "server": t.server,
                "source": t.source,
            }
            for t in tools
        ]
        return {
            "mcp_enabled": self._enabled,
            "loaded_tools": [t.name for t in tools],
            "tool_count": len(tools),
            "available_skills": skills,
        }

    def as_api_payload(self) -> dict[str, Any]:
        return {
            "enabled": self._enabled,
            "tools": [
                {
                    "name": t.name,
                    "description": t.description,
                    "server": t.server,
                    "input_schema": t.input_schema,
                    "source": t.source,
                }
                for t in self.list_specs()
            ],
        }

    def as_langchain_tools(self, invoke_fn: Callable[[str, dict[str, Any]], str]) -> list[StructuredTool]:
        """将 MCP 工具转为 LangChain StructuredTool（invoke 由外部注入）。"""
        out: list[StructuredTool] = []
        for spec in self.list_specs():
            args_schema = _schema_to_pydantic(spec.name, spec.input_schema)
            reg_name = spec.name
            _run = partial(lambda tn, **kw: invoke_fn(tn, kw), reg_name)

            out.append(
                StructuredTool.from_function(
                    func=_run,
                    name=_langchain_safe_name(spec.name),
                    description=spec.description,
                    args_schema=args_schema,
                )
            )
        return out


def get_tool_registry() -> ToolRegistry:
    global _registry
    if _registry is None:
        _registry = ToolRegistry()
    return _registry


def _langchain_safe_name(name: str) -> str:
    return name.replace("-", "_").replace(".", "_")


def _schema_to_pydantic(tool_name: str, schema: dict[str, Any]) -> type | None:
    props = (schema or {}).get("properties") or {}
    if not props:
        return None
    required = set((schema or {}).get("required") or [])
    fields: dict[str, Any] = {}
    for key, prop in props.items():
        py_type = str
        t = (prop or {}).get("type")
        if t == "integer":
            py_type = int
        elif t == "number":
            py_type = float
        elif t == "boolean":
            py_type = bool
        if key in required:
            fields[key] = (py_type, Field(description=(prop or {}).get("description", "")))
        else:
            fields[key] = (
                py_type | None,
                Field(default=None, description=(prop or {}).get("description", "")),
            )
    model_name = f"MCP_{_langchain_safe_name(tool_name)}_Args"
    try:
        return create_model(model_name, **fields)  # type: ignore[call-overload]
    except Exception:
        return None
