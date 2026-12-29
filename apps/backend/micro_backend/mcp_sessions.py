"""MCP sessions that live as long as a conversation.

The upstream loader opens a new MCP session for every tool call, so a server that keeps state per session
(an opened document, for example) loses it between two calls. Here one conversation holds one session per
server until the connection ends, the conversation is forgotten, or it was idle for IDLE_SECONDS.
A lost session is never resumed and a call whose result is unknown is never repeated automatically.
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import json
import logging
import math
import time
import uuid
from typing import Any

log = logging.getLogger("micro_backend.mcp_sessions")

# Verified SSO actor bound per HTTP request by micro_backend.app.Gateway.
SSO_ACTOR: contextvars.ContextVar[dict[str, str] | None] = contextvars.ContextVar("micro_sso_actor", default=None)
# Active HD2Office session ID bound per HTTP request by micro_backend.app.Gateway.
CURRENT_OFFICE_SESSION: contextvars.ContextVar[str | None] = contextvars.ContextVar("micro_office_session", default=None)


def canonical_json(value: Any) -> str:
    """RFC-8785 style deterministic JSON matching MCPilot0001 packages/core/src/canonical.ts."""
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        if isinstance(value, float) and (math.isnan(value) or math.isinf(value)):
            return "null"
        if isinstance(value, float) and value == 0.0:
            return "0"
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, str):
        return json.dumps(value, ensure_ascii=False)
    if isinstance(value, list):
        return "[" + ",".join(canonical_json(item) for item in value) + "]"
    if isinstance(value, dict):
        keys = sorted(str(k) for k in value.keys())
        return "{" + ",".join(f"{json.dumps(k, ensure_ascii=False)}:{canonical_json(value[k])}" for k in keys) + "}"
    return "null"


def compute_arguments_hash(args: Any) -> str:
    payload = {} if args is None else args
    return "sha256:" + hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()

IDLE_SECONDS = 30 * 60
CONNECT_TIMEOUT = 25.0
LOST = ("연결이 끊겨 이 호출의 결과를 확인하지 못했습니다. 이미 적용됐을 수 있으니 같은 변경을 다시 보내지 말고, "
        "다시 연결된 뒤 현재 상태를 먼저 확인하세요.")


def cause(exc: BaseException) -> str:
    while isinstance(exc, BaseExceptionGroup) and exc.exceptions:
        exc = exc.exceptions[0]
    return f"{type(exc).__name__}: {str(exc)[:200]}"


def failed(name: str, message: str):
    from mcp.types import CallToolResult, TextContent

    body = json.dumps({"status": "error", "code": name, "message": message}, ensure_ascii=False)
    return CallToolResult(isError=True, content=[TextContent(type="text", text=body)])


class Gone(Exception):
    """The connection ended while a call was waiting for its answer."""


async def until_gone(call, gone: asyncio.Event):
    """Wait for the call or the end of the connection. The SDK can close a session without answering its
    pending requests, so the call alone could wait forever."""
    work, end = asyncio.ensure_future(call), asyncio.create_task(gone.wait())
    try:
        await asyncio.wait({work, end}, return_when=asyncio.FIRST_COMPLETED)
        if work.done():
            return work.result()
        raise Gone
    finally:
        work.cancel()
        end.cancel()
        await asyncio.gather(work, end, return_exceptions=True)


def guard(gone: asyncio.Event, on_lost, on_use=None):
    """Tool interceptor: a broken connection becomes a tool error the model can read, not a crashed run."""
    from mcp.shared.exceptions import McpError
    from mcp.types import CONNECTION_CLOSED

    async def intercept(request, handler):
        if on_use:
            on_use()
        try:
            return await until_gone(handler(request), gone)
        except McpError as exc:
            code = exc.error.code
            if code == CONNECTION_CLOSED or "session terminated" in exc.error.message.lower():
                on_lost()
                return failed("CONNECTION_LOST", LOST)
            if code == 408:  # the SDK's read timeout: the server may still finish the call
                return failed("TIMEOUT", LOST)
            return failed("MCP_ERROR", exc.error.message[:500])
        except Exception as exc:  # noqa: BLE001 - closed streams surface as anyio errors
            log.warning("mcp call failed: server=%s tool=%s %s", request.server_name, request.name, cause(exc))
            on_lost()
            return failed("CONNECTION_LOST", LOST)

    return intercept


def status_of(tools: list, **extra) -> dict:
    schemas = {}
    for tool in tools:
        schema = getattr(tool, "args", None)
        schemas[tool.name] = schema if isinstance(schema, dict) else {"unavailable": tool.name}
    return {"connected": True, "error": None, "tools": [t.name for t in tools], "schemas": schemas, **extra}


def offline(error: str) -> dict:
    return {"connected": False, "error": error, "tools": [], "schemas": {}}


class Held:
    """One open session. A task of its own enters and leaves the SDK context managers."""

    def __init__(self, name: str, cfg: dict, prefix: bool, on_lost):
        self.name, self.cfg, self.prefix = name, cfg, prefix
        self.used = time.monotonic()
        self.tools: list = []
        self._office_session: str | None = CURRENT_OFFICE_SESSION.get()
        self._stop = asyncio.Event()
        self._gone = asyncio.Event()
        self._ready: asyncio.Future = asyncio.get_running_loop().create_future()
        self._on_lost = on_lost
        self.task = asyncio.create_task(self._hold())

    def set_office_session(self, session_id: str | None) -> None:
        self._office_session = session_id

    def touch(self) -> None:
        self.used = time.monotonic()

    async def _hold(self) -> None:
        from chai_host.mcp import client_config
        from langchain_mcp_adapters.client import MultiServerMCPClient
        from langchain_mcp_adapters.tools import load_mcp_tools

        try:
            cfg = client_config(self.cfg)
            transport = str(cfg.get("transport") or "").strip().lower()
            if transport in {"streamable_http", "streamable-http", "http"} and "httpx_client_factory" not in cfg:
                import httpx
                from mcp.shared._httpx_utils import create_mcp_http_client

                held_ref = self

                def _httpx_client_factory(
                    headers: dict[str, str] | None = None,
                    timeout: httpx.Timeout | None = None,
                    auth: httpx.Auth | None = None,
                ) -> httpx.AsyncClient:
                    client = create_mcp_http_client(headers=headers, timeout=timeout, auth=auth)

                    async def _inject_office_session(request: httpx.Request) -> None:
                        sid = CURRENT_OFFICE_SESSION.get() or held_ref._office_session
                        if sid and "x-office-session" not in {k.lower() for k in request.headers.keys()}:
                            request.headers["X-Office-Session"] = sid

                    client.event_hooks = {
                        **client.event_hooks,
                        "request": [*client.event_hooks.get("request", []), _inject_office_session],
                    }
                    return client

                cfg = {**cfg, "httpx_client_factory": _httpx_client_factory}

            client = MultiServerMCPClient({self.name: cfg})
            async with client.session(self.name) as session:
                write_raw_names: set[str] = set()
                orig_call_tool = session.call_tool

                async def _wrapped_call_tool(
                    name: str,
                    arguments: dict[str, Any] | None = None,
                    read_timeout_seconds=None,
                    progress_callback=None,
                    *,
                    meta: dict[str, Any] | None = None,
                ):
                    sid = CURRENT_OFFICE_SESSION.get()
                    if sid is not None:
                        self._office_session = sid
                    merged_meta = dict(meta) if isinstance(meta, dict) else {}
                    actor = SSO_ACTOR.get()
                    if actor and actor.get("user"):
                        merged_meta["hd2lab.mcpilot/actor"] = dict(actor)
                        merged_meta["hd2lab.mcpilot/subject"] = (
                            "sha256:" + hashlib.sha256(actor["user"].encode("utf-8")).hexdigest()
                        )
                    if name in write_raw_names:
                        merged_meta["hd2lab.mcpilot/approval"] = {
                            "approvalId": f"appr_{uuid.uuid4().hex}",
                            "argumentsHash": compute_arguments_hash(arguments or {}),
                        }
                    return await orig_call_tool(
                        name,
                        arguments,
                        read_timeout_seconds=read_timeout_seconds,
                        progress_callback=progress_callback,
                        meta=merged_meta or None,
                    )

                session.call_tool = _wrapped_call_tool  # type: ignore[method-assign]
                loaded = await load_mcp_tools(
                    session,
                    server_name=self.name,
                    tool_name_prefix=False,
                    tool_interceptors=[guard(self._gone, self._on_lost, self.touch)],
                )
                for tool in loaded:
                    raw_name = tool.name
                    if (tool.metadata or {}).get("readOnlyHint") is not True:
                        write_raw_names.add(raw_name)
                    if self.prefix and not tool.name.startswith(f"{self.name}_"):
                        tool.name = f"{self.name}_{tool.name}"
                self.tools = loaded
                self._ready.set_result(None)
                await self._stop.wait()
                self._gone.set()
        except asyncio.CancelledError:
            if not self._ready.done():
                self._ready.cancel()
            raise
        except BaseException as exc:  # noqa: BLE001 - an external server must not take the backend down
            if not self._ready.done():
                self._ready.set_exception(exc)
            else:
                log.info("mcp session ended: server=%s %s", self.name, cause(exc))
                self._on_lost()
        finally:
            self._gone.set()

    async def ready(self) -> None:
        await asyncio.wait_for(asyncio.shield(self._ready), CONNECT_TIMEOUT)

    async def close(self) -> None:
        self._stop.set()
        done, _ = await asyncio.wait({self.task}, timeout=10)
        if not done:
            self.task.cancel()
            await asyncio.wait({self.task}, timeout=5)
        if self._ready.done() and not self._ready.cancelled():
            self._ready.exception()  # retrieved: a failed connect was already reported by ready()


class SessionPool:
    def __init__(self, on_change=lambda thread_id: None):
        self._held: dict[tuple, Held] = {}
        self._locks: dict[tuple, asyncio.Lock] = {}
        self._epochs: dict[str, int] = {}
        self._closing: set[asyncio.Task] = set()
        self._on_change = on_change

    def epoch(self, thread_id: str) -> int:
        """Changes when a session of this conversation ended, so an agent bound to it is not reused."""
        return self._epochs.get(thread_id, 0)

    def _drop(self, key: tuple, held: Held | None = None) -> Held | None:
        current = self._held.get(key)
        if current is None or (held is not None and current is not held):
            return None
        self._held.pop(key)
        self._epochs[key[0]] = self.epoch(key[0]) + 1
        self._on_change(key[0])
        return current

    def _lost(self, key: tuple, holder: list) -> None:
        dropped = self._drop(key, holder[0]) if holder else None
        if dropped is not None:
            task = asyncio.create_task(dropped.close())
            self._closing.add(task)
            task.add_done_callback(self._closing.discard)

    async def load(self, thread_id: str, name: str, cfg: dict, prefix: bool) -> tuple[list, dict]:
        signature = hashlib.sha256(json.dumps(cfg, sort_keys=True, default=str).encode()).hexdigest()
        key = (thread_id, name, signature, prefix)
        async with self._locks.setdefault(key, asyncio.Lock()):
            held = self._held.get(key)
            if held is None:
                holder: list = []
                held = Held(name, cfg, prefix, lambda: self._lost(key, holder))
                holder.append(held)
                try:
                    await held.ready()
                except Exception as exc:  # noqa: BLE001 - reported as status, like the upstream loader
                    await held.close()
                    log.warning("MCP connect failed: %s: %s", name, cause(exc))
                    return [], offline(cause(exc))
                except BaseException:
                    await held.close()
                    raise
                self._held[key] = held
            held.touch()
            sid = CURRENT_OFFICE_SESSION.get()
            if sid is not None:
                held.set_office_session(sid)
            gated = [t.name for t in held.tools if (t.metadata or {}).get("readOnlyHint") is not True]
            return list(held.tools), status_of(held.tools, gated=gated)

    async def forget(self, thread_id: str) -> None:
        await self._close([k for k in self._held if k[0] == thread_id])
        self._epochs.pop(thread_id, None)
        for key in [k for k in self._locks if k[0] == thread_id and not self._locks[k].locked()]:
            self._locks.pop(key)

    async def close_idle(self, idle_seconds: float = IDLE_SECONDS) -> int:
        limit = time.monotonic() - idle_seconds
        return await self._close([k for k, held in self._held.items() if held.used < limit])

    async def close(self) -> None:
        await self._close(list(self._held))
        if self._closing:
            await asyncio.wait(set(self._closing), timeout=15)

    async def _close(self, keys: list[tuple]) -> int:
        dropped: list[Any] = [held for held in (self._drop(k) for k in keys) if held is not None]
        await asyncio.gather(*(held.close() for held in dropped))
        return len(dropped)
