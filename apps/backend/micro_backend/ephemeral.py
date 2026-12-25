"""Conversations that are never saved (profile module `sessions: false`).

The engine keeps the running conversation in its checkpointer, because follow-up turns and approvals need it.
With this runtime the checkpointer and the session index live in memory only: nothing about a conversation is
written to disk, and a backend restart forgets everything. Settings and MCP switches are stored as before.
"""
from __future__ import annotations

import asyncio
import contextlib
import logging
import time
from pathlib import Path

from chai_host.agent import HostRuntime
from chai_host.sessions import SessionStore

log = logging.getLogger("micro_backend.ephemeral")

MEMORY = Path(":memory:")
IDLE_SECONDS = 24 * 3600   # a server that runs for weeks must not keep every closed conversation
SWEEP_SECONDS = 600


class EphemeralRuntime(HostRuntime):
    def __init__(self, settings):
        super().__init__(settings)
        self.db_path = MEMORY
        self.sessions = SessionStore(MEMORY)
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
        await super().shutdown()

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(SWEEP_SECONDS)
            try:
                await self.forget_idle(time.time() - IDLE_SECONDS)
            except Exception:  # noqa: BLE001 - cleanup must not stop the backend; the next pass retries
                log.exception("idle conversation cleanup failed")

    async def forget_idle(self, before: float) -> int:
        """Drop conversations last used before `before` (epoch seconds)."""
        db = self.sessions._db
        rows = await (await db.execute("SELECT thread_id FROM sessions WHERE updated_at < ?", (before,))).fetchall()
        for (thread_id,) in rows:
            await self.checkpointer.adelete_thread(thread_id)
            await db.execute("DELETE FROM sessions WHERE thread_id = ? AND updated_at < ?", (thread_id, before))
        await db.commit()
        return len(rows)
