"""[CDEPilot0002 patch MA-P11] Tool arguments are brought into shape before the user is asked about them.

Some models send a list as a JSON string, at times without its last bracket. Such a value is opened here, right
after the model answered, so the approval card, the history and the tool all see the same list. What still does
not match an MCP tool's schema is refused without an approval card and is never sent to the server.
"""
from __future__ import annotations

import json
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError
from langchain.agents.middleware import AgentMiddleware
from langchain_core.messages import AIMessage, ToolMessage

CLOSERS = {"[": "]", "{": "}"}


def close_brackets(text: str) -> str:
    """Append closing brackets missing at the very end. Anything else that is broken stays broken."""
    stack, in_string, escaped = [], False, False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in CLOSERS:
            stack.append(CLOSERS[ch])
        elif ch in "]}" and (not stack or stack.pop() != ch):
            return text
    return text if in_string else text + "".join(reversed(stack))


def shape(value: Any, schema: Any) -> Any:
    """Open JSON strings where the schema wants a list or an object, and only there."""
    if not isinstance(schema, dict):
        return value
    want = {"array": list, "object": dict}.get(schema.get("type") if isinstance(schema.get("type"), str) else "")
    if want and isinstance(value, str):
        try:
            opened = json.loads(close_brackets(value.strip()))
        except ValueError:
            return value
        value = opened if isinstance(opened, want) else value
    if want is dict and isinstance(value, dict):
        properties = schema.get("properties") or {}
        return {k: shape(v, properties.get(k)) for k, v in value.items()}
    if want is list and isinstance(value, list):
        return [shape(v, schema.get("items")) for v in value]
    return value


def schema_of(tool: Any) -> dict | None:
    schema = getattr(tool, "args_schema", None)
    if isinstance(schema, dict):
        return schema
    try:
        return tool.tool_call_schema.model_json_schema()
    except Exception:  # noqa: BLE001 - a provider-side tool without a schema has nothing to shape
        return None


class ToolArgumentsMiddleware(AgentMiddleware):
    name = "MicroToolArguments"

    def __init__(self, mcp_tools: list):
        super().__init__()
        self._validators = {}
        for tool in mcp_tools:
            schema = getattr(tool, "args_schema", None)
            if isinstance(schema, dict):
                try:
                    Draft202012Validator.check_schema(schema)
                except SchemaError:
                    continue  # the server judges its own calls; approval still applies
                self._validators[tool.name] = Draft202012Validator(schema)

    def problem(self, call: dict) -> str | None:
        validator = self._validators.get(str(call.get("name") or ""))
        error = next(validator.iter_errors(call.get("args") or {}), None) if validator else None
        if error is None:
            return None
        where = ".".join(str(p) for p in error.absolute_path) or "arguments"
        if isinstance(error.instance, str) and error.validator == "type":
            return (f"{where} must be a JSON {error.validator_value}, but a string was sent and it is not valid JSON. "
                    f"Send the {error.validator_value} itself, without quotes around it.")
        return f"{where}: {error.message[:300]}"

    def needs_approval(self, request) -> bool:
        """An unusable call is refused in wrap_tool_call by the same check, so there is nothing to approve."""
        return self.problem(request.tool_call) is None

    def _shape(self, request, response):
        schemas = {getattr(t, "name", ""): t for t in request.tools or []}
        for message in getattr(response, "result", None) or []:
            if isinstance(message, AIMessage) and message.tool_calls:
                message.tool_calls = [
                    {**call, "args": shape(call["args"], {**(schema_of(schemas.get(call["name"])) or {}), "type": "object"})}
                    for call in message.tool_calls]
        return response

    def _refused(self, request) -> ToolMessage | None:
        problem = self.problem(request.tool_call)
        if problem is None:
            return None
        body = {"status": "error", "code": "INVALID_ARGUMENTS", "message": f"Nothing was changed. {problem}"}
        return ToolMessage(content=json.dumps(body, ensure_ascii=False), name=request.tool_call["name"],
                           tool_call_id=str(request.tool_call.get("id") or ""), status="error")

    def wrap_model_call(self, request, handler):
        return self._shape(request, handler(request))

    async def awrap_model_call(self, request, handler):
        return self._shape(request, await handler(request))

    def wrap_tool_call(self, request, handler):
        return self._refused(request) or handler(request)

    async def awrap_tool_call(self, request, handler):
        return self._refused(request) or await handler(request)
