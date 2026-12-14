"""[CDEPilot0002 local addition MA-P04] Runtime Tool Allowlist enforcement.

This is NOT an agent loop. It is a LangChain ``AgentMiddleware`` attached to the upstream
``create_deep_agent()`` graph (official extension point) and only does two things:

1. ``wrap_model_call``: removes non-allowlisted tools from the tool list the model sees.
2. ``wrap_tool_call``: refuses any call to a non-allowlisted tool (defence in depth, e.g. a
   model that hallucinates a hidden built-in like ``execute``) with an error ``ToolMessage``.

Planning, tool selection and re-planning stay with Deep Agents / LangGraph.
Patterns are ``fnmatch`` globs (e.g. ``calc``, ``read_*``, ``mcpilot_*``); ``!name`` denies and wins.
"""

from __future__ import annotations

from fnmatch import fnmatchcase

from langchain.agents.middleware.types import AgentMiddleware
from langchain_core.messages import ToolMessage


def allowlisted(name: str, patterns: tuple[str, ...] | None) -> bool:
    """True if ``name`` matches an allow pattern and no ``!deny`` pattern (deny always wins)."""
    if patterns is None:
        return True
    if any(p.startswith("!") and fnmatchcase(name, p[1:]) for p in patterns):
        return False
    return any(fnmatchcase(name, p) for p in patterns if not p.startswith("!"))


def _tool_name(tool) -> str:
    if isinstance(tool, dict):
        return str(tool.get("name") or (tool.get("function") or {}).get("name") or "")
    return str(getattr(tool, "name", ""))


class ToolAllowlistMiddleware(AgentMiddleware):
    name = "MicroToolAllowlist"

    def __init__(self, patterns: tuple[str, ...]):
        super().__init__()
        self.patterns = tuple(patterns)

    def _filter(self, request):
        kept = [t for t in (request.tools or []) if allowlisted(_tool_name(t), self.patterns)]
        return request.override(tools=kept)

    def _denied(self, request) -> ToolMessage:
        name = str(request.tool_call.get("name") or "")
        return ToolMessage(content=f"Tool '{name}' is not allowed by the active Agent Profile.",
                           name=name, tool_call_id=str(request.tool_call.get("id") or ""), status="error")

    def wrap_model_call(self, request, handler):
        return handler(self._filter(request))

    async def awrap_model_call(self, request, handler):
        return await handler(self._filter(request))

    def wrap_tool_call(self, request, handler):
        if not allowlisted(str(request.tool_call.get("name") or ""), self.patterns):
            return self._denied(request)
        return handler(request)

    async def awrap_tool_call(self, request, handler):
        if not allowlisted(str(request.tool_call.get("name") or ""), self.patterns):
            return self._denied(request)
        return await handler(request)
