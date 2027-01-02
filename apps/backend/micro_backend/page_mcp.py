"""MCP servers that run inside an open web page (transport `page`).

The page opens a WebSocket to this backend, but the MCP roles are the usual ones: the page is the server and
this backend is the client and sends `initialize`. The page owns its tools; nothing here knows what they do.

  POST /v1/page           {"page_id"?}             -> {"page_id", "ticket", "expires_in"}
  WS   /v1/page/ws        subprotocols: mcp, ticket.<ticket>
  POST /v1/page/bind      {"page_id", "thread_id"} -> {"page_id", "connected"}

`page_id` is an unguessable value known only to the page and the chat window inside it. A ticket works once.
"""
from __future__ import annotations

import asyncio
import json
import logging
import secrets
import time
from datetime import timedelta
from urllib.parse import urlsplit

from .mcp_sessions import cause, guard, offline, status_of, until_gone

log = logging.getLogger("micro_backend.page_mcp")

MAX_FRAME = 1024 * 1024
TICKET_SECONDS = 60
FORGET_SECONDS = 30 * 60
CALL_TIMEOUT = 120
MAX_PAGES = 1000


class PageError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


class Page:
    def __init__(self, page_id: str):
        self.id = page_id
        self.session = None
        self.gone = asyncio.Event()   # set when the current session ends
        self.epoch = 0
        self.seen = time.monotonic()
        self.threads: set[str] = set()


class PageHub:
    def __init__(self):
        self.pages: dict[str, Page] = {}
        self.threads: dict[str, str] = {}
        self._tickets: dict[str, tuple[str, float]] = {}
        self.on_change = lambda thread_id: None

    # ---------------------------------------------------------------- pages and conversations
    def register(self, page_id: str | None = None) -> dict:
        now = time.monotonic()
        self._tickets = {t: v for t, v in self._tickets.items() if v[1] > now}
        for old in [p for p in self.pages.values() if p.session is None and now - p.seen > FORGET_SECONDS]:
            self._remove(old)
        page = self.pages.get(page_id or "")
        if page is None:
            if len(self.pages) >= MAX_PAGES:
                raise PageError(503, "too many open pages")
            page = Page(secrets.token_urlsafe(24))
            self.pages[page.id] = page
        page.seen = now
        ticket = secrets.token_urlsafe(24)
        self._tickets[ticket] = (page.id, now + TICKET_SECONDS)
        return {"page_id": page.id, "ticket": ticket, "expires_in": TICKET_SECONDS}

    def _remove(self, page: Page) -> None:
        self.pages.pop(page.id, None)
        for thread_id in page.threads:
            self.threads.pop(thread_id, None)

    def bind(self, page_id: str, thread_id: str) -> dict:
        page = self.pages.get(page_id)
        if page is None:
            raise PageError(404, "unknown page")
        owner = self.pages.get(self.threads.get(thread_id, ""))
        if owner is not None and owner is not page:
            raise PageError(409, "this conversation belongs to another page")
        if owner is None:
            page.threads.add(thread_id)
            self.threads[thread_id] = page.id
            self.on_change(thread_id)
        return {"page_id": page.id, "connected": page.session is not None}

    def forget(self, thread_id: str) -> None:
        page = self.pages.get(self.threads.pop(thread_id, ""))
        if page is not None:
            page.threads.discard(thread_id)

    def epoch(self, thread_id: str) -> tuple | None:
        page = self.pages.get(self.threads.get(thread_id, ""))
        return (page.id, page.epoch) if page is not None else None

    def _changed(self, page: Page) -> None:
        page.epoch += 1
        page.seen = time.monotonic()
        for thread_id in page.threads:
            self.on_change(thread_id)

    async def load(self, thread_id: str | None, name: str) -> tuple[list, dict]:
        from langchain_mcp_adapters.tools import load_mcp_tools

        page = self.pages.get(self.threads.get(thread_id or "", ""))
        session = page.session if page is not None else None
        if session is None:
            return [], offline("화면이 연결되지 않았습니다")
        try:
            gone = page.gone
            tools = await until_gone(load_mcp_tools(
                session, server_name=name,
                tool_interceptors=[guard(gone, lambda: self._lost(page, session))]), gone)
        except Exception as exc:  # noqa: BLE001 - a page that goes away is a normal event
            return [], offline(cause(exc))
        for tool in tools:
            if not tool.name.startswith(f"{name}_"):
                tool.name = f"{name}_{tool.name}"
        # The page declares what only reads; everything else, including a missing hint, needs an approval.
        gated = [t.name for t in tools if (t.metadata or {}).get("readOnlyHint") is not True]
        return tools, status_of(tools, gated=gated)

    def _lost(self, page: Page, session) -> None:
        if page.session is session:
            page.session = None
            page.gone.set()
            self._changed(page)

    # ---------------------------------------------------------------- WebSocket
    @staticmethod
    def _origin_ok(ws, allowed: frozenset[str]) -> bool:
        origin = (ws.headers.get("origin") or "").rstrip("/")
        if not origin:
            return False
        return origin in allowed or urlsplit(origin).netloc.lower() == (ws.headers.get("host") or "").lower()

    async def serve(self, scope, receive, send, allowed_origins: frozenset[str] = frozenset()) -> None:
        import anyio
        from mcp import ClientSession, types
        from mcp.shared.message import SessionMessage
        from starlette.websockets import WebSocket, WebSocketDisconnect

        ws = WebSocket(scope, receive, send)
        offered = scope.get("subprotocols") or []
        ticket = next((p[7:] for p in offered if p.startswith("ticket.")), "")
        if not self._origin_ok(ws, allowed_origins) or "mcp" not in offered:
            return await ws.close(1008)
        page_id, expires = self._tickets.pop(ticket, ("", 0.0))
        page = self.pages.get(page_id)
        if page is None or expires < time.monotonic():
            return await ws.close(1008)
        await ws.accept(subprotocol="mcp")
        if page.session is not None:  # the page reconnected before the old socket was noticed as dead
            self._lost(page, page.session)

        incoming, session_in = anyio.create_memory_object_stream(0)
        session_out, outgoing = anyio.create_memory_object_stream(0)
        close_code = 1000

        async def read() -> None:
            nonlocal close_code
            try:
                while True:
                    frame = await ws.receive()
                    if frame["type"] == "websocket.disconnect":
                        close_code = 0
                        return
                    text = frame.get("text")
                    if text is None:
                        close_code = 1003
                        return
                    if len(text.encode("utf-8", "surrogatepass")) > MAX_FRAME:
                        close_code = 1009
                        return
                    try:
                        message = types.JSONRPCMessage.model_validate_json(text)
                    except ValueError:
                        close_code = 1007
                        return
                    await incoming.send(SessionMessage(message))
            except (WebSocketDisconnect, anyio.ClosedResourceError, anyio.BrokenResourceError):
                close_code = 0
            finally:
                await incoming.aclose()
                ended.set()

        async def write() -> None:
            async for item in outgoing:
                try:
                    await ws.send_text(item.message.model_dump_json(by_alias=True, exclude_none=True))
                except Exception:  # noqa: BLE001 - the socket is gone; read() ends the session
                    ended.set()
                    return

        session = None

        async def on_message(message) -> None:
            root = getattr(message, "root", None)
            if isinstance(root, types.ToolListChangedNotification) and page.session is session:
                self._changed(page)

        ended, gone = asyncio.Event(), asyncio.Event()
        try:
            async with anyio.create_task_group() as group:
                group.start_soon(read)
                group.start_soon(write)
                async with ClientSession(session_in, session_out, message_handler=on_message,
                                         read_timeout_seconds=timedelta(seconds=CALL_TIMEOUT)) as session:
                    with anyio.fail_after(20):
                        info = await session.initialize()
                    page.session, page.gone = session, gone
                    self._changed(page)
                    log.info("page connected: server=%s %s", info.serverInfo.name, info.serverInfo.version)
                    await ended.wait()
                    gone.set()
                group.cancel_scope.cancel()
        except Exception as exc:  # noqa: BLE001 - one page must not affect the others
            log.info("page connection failed: %s", cause(exc))
            close_code = close_code or 0
        finally:
            if session is not None:
                self._lost(page, session)
            if close_code:
                try:
                    await ws.close(close_code)
                except Exception:  # noqa: BLE001 - already closed by the page
                    pass


async def handle_http(hub: PageHub, path: str, body: bytes) -> tuple[int, dict]:
    try:
        data = json.loads(body or b"{}")
        if not isinstance(data, dict):
            raise ValueError
        for key in ("page_id", "thread_id"):
            if not isinstance(data.get(key, ""), str) or len(data.get(key, "")) > 128:
                raise ValueError
    except ValueError:
        return 400, {"detail": "invalid request"}
    try:
        if path == "/v1/page":
            return 200, hub.register(data.get("page_id"))
        if not data.get("page_id") or not data.get("thread_id"):
            return 400, {"detail": "page_id and thread_id are required"}
        return 200, hub.bind(data["page_id"], data["thread_id"])
    except PageError as exc:
        return exc.status, {"detail": exc.detail}
