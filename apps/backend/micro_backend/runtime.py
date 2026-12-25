"""The product's agent runtime: the upstream engine plus long-lived MCP sessions, pages and unsaved conversations.

Conversations that are never saved (profile module `sessions: false`): the engine keeps the running conversation
in its checkpointer, because follow-up turns and approvals need it. Here the checkpointer and the session index
live in memory only: nothing about a conversation is written to disk, and a backend restart forgets everything.
Settings and MCP switches are stored as before.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path

from chai_host.agent import HostRuntime
from chai_host.sessions import SessionStore

from .mcp_sessions import SessionPool
from .page_mcp import PageHub

log = logging.getLogger("micro_backend.runtime")

MEMORY = Path(":memory:")
IDLE_SECONDS = 24 * 3600   # a server that runs for weeks must not keep every closed conversation
SWEEP_SECONDS = 600


class MicroRuntime(HostRuntime):
    def __init__(self, settings, hub: PageHub | None = None, save_conversations: bool = True):
        super().__init__(settings)
        self.ephemeral = not save_conversations
        if self.ephemeral:
            self.db_path = MEMORY
            self.sessions = SessionStore(MEMORY)
        self.pages = hub or PageHub()
        self.pages.on_change = self._forget_agents
        self.pool = SessionPool(self._forget_agents)
        self._sweeper: asyncio.Task | None = None

    async def startup(self) -> None:
        await super().startup()
        self._sweeper = asyncio.create_task(self._sweep())

    async def shutdown(self) -> None:
        if self._sweeper is not None:
            self._sweeper.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._sweeper
            self._sweeper = None
        await self.pool.close()
        await super().shutdown()

    # ---------------------------------------------------------------- MCP (hooks of the engine, patch MA-P09)
    def _forget_agents(self, thread_id: str) -> None:
        for key in [k for k in self._agents if k[4] == thread_id]:
            self._agents.pop(key, None)

    def mcp_epoch(self, thread_id: str | None):
        return (self.pool.epoch(thread_id), self.pages.epoch(thread_id)) if thread_id else None

    async def load_mcp(self, servers: dict, thread_id: str | None = None) -> tuple[list, dict[str, dict]]:
        pages = {n for n, cfg in servers.items() if cfg.get("transport") == "page"}
        if not thread_id:  # a catalogue view without a conversation: nothing to keep open
            tools, status = await super().load_mcp({n: c for n, c in servers.items() if n not in pages})
            status.update({n: (await self.pages.load(None, n))[1] for n in pages})
            return tools, status
        names = sorted(servers)
        results = await asyncio.gather(*(
            self.pages.load(thread_id, n) if n in pages
            else self.pool.load(thread_id, n, servers[n], self.settings.mcp_tool_prefix) for n in names))
        return [t for tools, _ in results for t in tools], {n: r[1] for n, r in zip(names, results, strict=True)}

    # ---------------------------------------------------------------- cleanup
    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            try:
                await self.pool.close_idle()
                if self.ephemeral:
                    await self.forget_idle(time.time() - IDLE_SECONDS)
            except Exception:  # noqa: BLE001 - cleanup must not stop the backend; the next pass retries
                log.exception("idle cleanup failed")

    async def forget_idle(self, before: float) -> int:
        """Drop unsaved conversations last used before `before` (epoch seconds)."""
        db = self.sessions._db
        rows = await (await db.execute("SELECT thread_id FROM sessions WHERE updated_at < ?", (before,))).fetchall()
        for (thread_id,) in rows:
            await self.checkpointer.adelete_thread(thread_id)
            await db.execute("DELETE FROM sessions WHERE thread_id = ? AND updated_at < ?", (thread_id, before))
            await self.pool.forget(thread_id)
            self.pages.forget(thread_id)
            self._forget_agents(thread_id)
        await db.commit()
        return len(rows)
