"""세션 메타 인덱스 — ARCHITECTURE_PROPOSAL §4.2에서 API Service 소유인 부분만.

대화 본문과 그래프 상태는 LangGraph checkpointer(SQLite)가 소유한다.
여기서는 목록/정렬에 필요한 메타(제목·provider·model·턴 수·시각·워크스페이스 바인딩)만 둔다.

B0.2(S01-U03): 세션 생성 시 워크스페이스를 바인딩한다.
FIX-02(HF02): 바인딩은 세션 생성 시점에 확정되며 이후 run에서 변경되지 않는다.
workspace_id가 NULL인 기존 행은 확립된 일반 대화로 유지되고 자동 재바인딩하지 않는다.
"""

from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path

import aiosqlite

log = logging.getLogger("chai.host.sessions")

SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions (
  thread_id    TEXT PRIMARY KEY,
  title        TEXT NOT NULL,
  provider     TEXT,
  model        TEXT,
  turns        INTEGER NOT NULL DEFAULT 0,
  created_at   REAL NOT NULL,
  updated_at   REAL NOT NULL,
  workspace_id TEXT,
  reasoning    TEXT
);
"""

# 기존 DB는 필요한 열만 순서대로 추가한다 (행 보존). reasoning은 FIX-06의 세션 단위 추론 값이다.
MIGRATIONS = (
    ("workspace_id", "ALTER TABLE sessions ADD COLUMN workspace_id TEXT"),
    ("reasoning", "ALTER TABLE sessions ADD COLUMN reasoning TEXT"),
)


class SessionStore:
    def __init__(self, path: Path):
        self.path = path
        self._db: aiosqlite.Connection | None = None

    async def startup(self) -> None:
        self._db = await aiosqlite.connect(self.path)
        await self._db.executescript(SCHEMA)
        # B0.1 데이터베이스는 workspace_id 열이 없다 — 기존 행을 잃지 않고 열만 추가한다.
        cursor = await self._db.execute("PRAGMA table_info(sessions)")
        columns = {row[1] for row in await cursor.fetchall()}
        missing = [(name, statement) for name, statement in MIGRATIONS if name not in columns]
        if missing:
            # B0.1 -> B0.2/B0.3 업그레이드: 열을 붙이기 전에 파일을 백업하고 행 수가 그대로인지 확인한다.
            backup = self.path.with_name(self.path.name + ".schema-backup")
            if not backup.exists():
                shutil.copy2(self.path, backup)
                log.info("sessions backup: %s", backup)
            before = await self._row_count()
            for _name, statement in missing:
                await self._db.execute(statement)
            await self._db.commit()
            after = await self._row_count()
            if after != before:
                raise RuntimeError(f"세션 마이그레이션 행 수 불일치: {before} -> {after}")
            log.info("sessions migrated: %s added, rows=%d preserved",
                     ",".join(name for name, _ in missing), after)
        await self._db.commit()

    async def _row_count(self) -> int:
        cursor = await self._db.execute("SELECT COUNT(*) FROM sessions")
        row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def shutdown(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    async def touch(self, thread_id: str, *, title: str | None = None, provider: str | None = None,
                    model: str | None = None, turns: int | None = None,
                    workspace_id: str | None = None, reasoning: str | None = None,
                    clear_reasoning: bool = False) -> None:
        """run 시작/끝에서 upsert. 기존 값은 새 값이 있을 때만 덮는다.

        workspace_id는 세션 최초 INSERT에만 기록한다 — 기존 세션의 바인딩은 실행 중에
        조용히 바뀌지 않는다 (U03/FIX-02). NULL 바인딩(일반 대화)도 고정된 바인딩이다.
        clear_reasoning은 V03: 명시적 default가 세션의 이전 추론 값을 제거하는 경로다.
        """
        assert self._db is not None, "startup() 전에 호출했다"
        now = time.time()
        await self._db.execute(
            "INSERT INTO sessions(thread_id,title,provider,model,turns,created_at,updated_at,workspace_id,"
            "reasoning) VALUES(?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(thread_id) DO UPDATE SET "
            "title=COALESCE(?,title), provider=COALESCE(?,provider), model=COALESCE(?,model), "
            "turns=COALESCE(?,turns), updated_at=?, "
            "reasoning=CASE WHEN ? THEN NULL ELSE COALESCE(?,reasoning) END",
            (thread_id, title or "세션", provider, model, turns or 0, now, now, workspace_id,
             None if clear_reasoning else reasoning,
             title, provider, model, turns, now, 1 if clear_reasoning else 0, reasoning),
        )
        await self._db.commit()

    async def increment(self, thread_id: str) -> None:
        """run.end에서 턴 수만 올린다 (resume run은 세지 않는다)."""
        assert self._db is not None, "startup() 전에 호출했다"
        await self._db.execute("UPDATE sessions SET turns = turns + 1, updated_at = ? WHERE thread_id = ?",
                               (time.time(), thread_id))
        await self._db.commit()

    async def get(self, thread_id: str) -> dict | None:
        assert self._db is not None, "startup() 전에 호출했다"
        cursor = await self._db.execute(
            "SELECT thread_id,title,provider,model,turns,created_at,updated_at,workspace_id,reasoning "
            "FROM sessions WHERE thread_id=?",
            (thread_id,),
        )
        row = await cursor.fetchone()
        if row is None:
            return None
        return _row(row)

    async def thread_ids(self, workspace_id: str) -> list[str]:
        """워크스페이스의 모든 세션 id — 조회 개수 제한 없이 실행 상태를 검사한다."""
        assert self._db is not None, "startup() 전에 호출했다"
        cursor = await self._db.execute("SELECT thread_id FROM sessions WHERE workspace_id=?", (workspace_id,))
        return [row[0] for row in await cursor.fetchall()]

    async def list(self, limit: int = 50, workspace_id: str | None = None,
                   include_unbound: bool = False, general: bool = False) -> list[dict]:
        assert self._db is not None, "startup() 전에 호출했다"
        clause = ""
        params: list[object] = []
        if general:
            clause = "WHERE workspace_id IS NULL"
        elif workspace_id:
            clause = "WHERE workspace_id=? OR workspace_id IS NULL" if include_unbound else "WHERE workspace_id=?"
            params.append(workspace_id)
        cursor = await self._db.execute(
            "SELECT thread_id,title,provider,model,turns,created_at,updated_at,workspace_id,reasoning "
            f"FROM sessions {clause} ORDER BY updated_at DESC LIMIT ?",
            (*params, limit),
        )
        rows = await cursor.fetchall()
        return [_row(r) for r in rows]


def _row(row) -> dict:
    return {"thread_id": row[0], "title": row[1], "provider": row[2], "model": row[3],
            "turns": row[4], "created_at": row[5], "updated_at": row[6], "workspace_id": row[7],
            "reasoning": row[8] if len(row) > 8 else None}
