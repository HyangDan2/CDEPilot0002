"""MCP 서버 Registry 해석 + Scope Override / Approval Identity 저장 (D02, FIX-01/03).

- 서버 정의·Credential의 단일 원본은 기존 설정(CHAI_MCP_SERVERS -> settings.json/.env)이다.
  여기에는 **상태(inherit/enabled/disabled)와 승인 식별자만** 저장한다 — 정의·키를 복제하지 않는다.
- 저장 위치는 기존 Session Persistence(`sessions.sqlite3`)다. 별도 `mcp.sqlite3`는 만들지 않는다.
- 우선순위: Session > Workspace > Global(registry policy.default). 상위의 명시적 금지(blocked)와
  승인 요구(approval)는 하위 Scope가 바꿀 수 없다 — override 언어에 그 필드가 없기 때문이다.
- 표는 `CREATE TABLE IF NOT EXISTS`만 쓴다. 기존 행이 없으면 모두 inherit(전역 기본값)이고,
  재기동을 반복해도 행을 지우거나 바꾸지 않는다(데이터 손실 0).
- 승인 Identity는 Tool 이름 + 인자 지문 + 서버 + Schema 지문 + 승인 정책 스냅샷이며,
  재개 시 현재 Registry/연결과 대조한다. 불명확하면 fail-closed(409) 한다.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import time
from pathlib import Path

import aiosqlite

log = logging.getLogger("chai.host.mcp_scope")

SCHEMA = """
CREATE TABLE IF NOT EXISTS mcp_overrides (
  scope      TEXT NOT NULL,
  scope_id   TEXT NOT NULL,
  server     TEXT NOT NULL,
  state      TEXT NOT NULL,
  updated_at REAL NOT NULL,
  PRIMARY KEY (scope, scope_id, server)
);
CREATE TABLE IF NOT EXISTS mcp_tool_catalog (
  thread_id   TEXT NOT NULL,
  tool        TEXT NOT NULL,
  server      TEXT NOT NULL,
  schema_hash TEXT NOT NULL,
  approval    INTEGER NOT NULL,
  updated_at  REAL NOT NULL,
  PRIMARY KEY (thread_id, tool)
);
CREATE TABLE IF NOT EXISTS mcp_approval_context (
  thread_id      TEXT NOT NULL,
  tool_call_id   TEXT NOT NULL,
  tool           TEXT NOT NULL,
  args_hash      TEXT NOT NULL,
  server         TEXT NOT NULL,
  schema_hash    TEXT NOT NULL,
  approval_policy TEXT NOT NULL,
  created_at     REAL NOT NULL,
  PRIMARY KEY (thread_id, tool, args_hash)
);
"""

SCOPES = ("workspace", "session")
STATES = ("inherit", "enabled", "disabled")


class McpScopeError(ValueError):
    """사용자에게 그대로 보여줄 수 있는 override 오류."""


def args_hash(args: dict | None) -> str:
    raw = json.dumps(args or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:32]


def schema_hash(schema: object) -> str:
    raw = json.dumps(schema or {}, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]


class McpOverrideStore:
    def __init__(self, path: Path, legacy_path: Path | None = None):
        self.path = path
        self.legacy_path = legacy_path
        self._db: aiosqlite.Connection | None = None
        # aiosqlite 커넥션 하나를 여러 요청이 공유한다. 문장 단위 실행은 직렬화되지만
        # DELETE+INSERT 같은 다중 문장 트랜잭션은 코루틴 사이에서 끼어들 수 있으므로
        # 쓰기/읽기 구간을 명시적으로 직렬화한다.
        self._lock = asyncio.Lock()

    async def startup(self) -> None:
        existed = self.path.exists()
        self._db = await aiosqlite.connect(self.path)
        await self._db.executescript(SCHEMA)
        await self._db.commit()
        await self._migrate_legacy()
        log.info("mcp overrides: %s (%s, rows=%d)", self.path,
                 "existing" if existed else "created", await self.count())

    async def _migrate_legacy(self) -> None:
        """구 mcp.sqlite3가 있으면 행을 무손실 복사한다. 원본은 지우지 않는다(실패 시 보존)."""
        if self.legacy_path is None or not self.legacy_path.is_file():
            return
        before = await self.count()
        try:
            legacy = await aiosqlite.connect(self.legacy_path)
            try:
                rows = await (await legacy.execute(
                    "SELECT scope,scope_id,server,state,updated_at FROM mcp_overrides")).fetchall()
            finally:
                await legacy.close()
            for row in rows:
                await self._db.execute(
                    "INSERT INTO mcp_overrides(scope,scope_id,server,state,updated_at) VALUES(?,?,?,?,?) "
                    "ON CONFLICT(scope,scope_id,server) DO NOTHING", tuple(row))
            await self._db.commit()
            after = await self.count()
            if after < before or after < len(rows):
                raise RuntimeError(f"legacy mcp migration row mismatch: {before}+{len(rows)} -> {after}")
            log.info("legacy mcp migrated: %s rows=%d preserved=%d", self.legacy_path, len(rows), after)
        except Exception as exc:  # noqa: BLE001 - 원본을 남기고 기동은 계속한다
            log.warning("legacy mcp migration skipped (original preserved): %s", exc)

    async def shutdown(self) -> None:
        if self._db is not None:
            await self._db.close()
            self._db = None

    def _require(self) -> aiosqlite.Connection:
        assert self._db is not None, "startup() 전에 호출했다"
        return self._db

    async def count(self) -> int:
        async with self._lock:
            cursor = await self._require().execute("SELECT COUNT(*) FROM mcp_overrides")
            row = await cursor.fetchone()
        return int(row[0]) if row else 0

    async def get(self, scope: str, scope_id: str) -> dict[str, str]:
        async with self._lock:
            cursor = await self._require().execute(
                "SELECT server,state FROM mcp_overrides WHERE scope=? AND scope_id=? ORDER BY server",
                (scope, scope_id))
            rows = await cursor.fetchall()
        return {row[0]: row[1] for row in rows}

    async def pairs(self, workspace_id: str | None, thread_id: str | None) -> tuple[dict, dict]:
        workspace = await self.get("workspace", workspace_id) if workspace_id else {}
        session = await self.get("session", thread_id) if thread_id else {}
        return workspace, session

    async def set(self, scope: str, scope_id: str, server: str, state: str) -> None:
        if scope not in SCOPES:
            raise McpScopeError(f"scope는 {', '.join(SCOPES)} 중 하나여야 합니다")
        if state not in STATES:
            raise McpScopeError(f"state는 {', '.join(STATES)} 중 하나여야 합니다")
        async with self._lock:
            await self._require().execute(
                "INSERT INTO mcp_overrides(scope,scope_id,server,state,updated_at) VALUES(?,?,?,?,?) "
                "ON CONFLICT(scope,scope_id,server) DO UPDATE SET state=excluded.state, "
                "updated_at=excluded.updated_at",
                (scope, scope_id, server, state, time.time()))
            await self._require().commit()

    async def delete(self, scope: str, scope_id: str, server: str | None = None) -> int:
        async with self._lock:
            db = self._require()
            if server is None:
                cursor = await db.execute("DELETE FROM mcp_overrides WHERE scope=? AND scope_id=?",
                                          (scope, scope_id))
            else:
                cursor = await db.execute(
                    "DELETE FROM mcp_overrides WHERE scope=? AND scope_id=? AND server=?",
                    (scope, scope_id, server))
            await db.commit()
            return cursor.rowcount or 0

    async def delete_server_overrides(self, server: str) -> int:
        """서버 삭제 시 과거 Override를 함께 정리한다 — 동일 이름 재등록에 오적용 금지."""
        async with self._lock:
            cursor = await self._require().execute("DELETE FROM mcp_overrides WHERE server=?", (server,))
            await self._require().commit()
            return cursor.rowcount or 0

    async def set_catalog(self, thread_id: str, entries: dict[str, dict]) -> None:
        """조립 시점의 도구→서버/Schema/승인 정책 스냅샷. 재시작 후 Identity 대조에 쓴다.

        전량 교체는 하나의 IMMEDIATE 트랜잭션으로 수행한다. 중간 실패 시 이전 Catalog가
        그대로 남고(rollback), 동시 조립이 DELETE/INSERT 사이에 끼어들 수 없다.
        """
        db = self._require()
        now = time.time()
        rows = [(thread_id, tool, info["server"], info["schema_hash"], 1 if info.get("approval") else 0, now)
                for tool, info in entries.items()]
        async with self._lock:
            await db.execute("BEGIN IMMEDIATE")
            try:
                await db.execute("DELETE FROM mcp_tool_catalog WHERE thread_id=?", (thread_id,))
                if rows:
                    await db.executemany(
                        "INSERT INTO mcp_tool_catalog(thread_id,tool,server,schema_hash,approval,updated_at) "
                        "VALUES(?,?,?,?,?,?)", rows)
                await db.commit()
            except BaseException:
                await db.rollback()
                raise

    async def catalog_for(self, thread_id: str) -> dict[str, dict]:
        async with self._lock:
            cursor = await self._require().execute(
                "SELECT tool,server,schema_hash,approval FROM mcp_tool_catalog WHERE thread_id=?",
                (thread_id,))
            rows = await cursor.fetchall()
        return {row[0]: {"server": row[1], "schema_hash": row[2], "approval": bool(row[3])}
                for row in rows}

    async def record_context(self, thread_id: str, tool: str, args: dict, tool_call_id: str = "") -> dict | None:
        catalog = await self.catalog_for(thread_id)
        info = catalog.get(tool)
        if info is None:
            return None
        record = {"thread_id": thread_id, "tool_call_id": tool_call_id, "tool": tool,
                  "args_hash": args_hash(args), "server": info["server"],
                  "schema_hash": info["schema_hash"],
                  "approval_policy": json.dumps({"approval": info["approval"]}, sort_keys=True)}
        async with self._lock:
            await self._require().execute(
                "INSERT INTO mcp_approval_context(thread_id,tool_call_id,tool,args_hash,server,schema_hash,"
                "approval_policy,created_at) VALUES(?,?,?,?,?,?,?,?) "
                "ON CONFLICT(thread_id,tool,args_hash) DO UPDATE SET tool_call_id=excluded.tool_call_id, "
                "server=excluded.server, schema_hash=excluded.schema_hash, "
                "approval_policy=excluded.approval_policy, created_at=excluded.created_at",
                (thread_id, tool_call_id, tool, record["args_hash"], record["server"],
                 record["schema_hash"], record["approval_policy"], time.time()))
            await self._require().commit()
        return record

    async def context_for(self, thread_id: str, tool: str, args: dict) -> dict | None:
        cursor = await self._require().execute(
            "SELECT tool_call_id,server,schema_hash,approval_policy FROM mcp_approval_context "
            "WHERE thread_id=? AND tool=? AND args_hash=?",
            (thread_id, tool, args_hash(args)))
        row = await cursor.fetchone()
        if row is None:
            return None
        return {"tool_call_id": row[0], "server": row[1], "schema_hash": row[2],
                "approval_policy": row[3]}

    async def purge_context(self, thread_id: str) -> int:
        async with self._lock:
            cursor = await self._require().execute("DELETE FROM mcp_approval_context WHERE thread_id=?",
                                                   (thread_id,))
            await self._require().commit()
            return cursor.rowcount or 0

    async def purge_scope(self, scope: str, scope_id: str) -> None:
        async with self._lock:
            db = self._require()
            await db.execute("DELETE FROM mcp_overrides WHERE scope=? AND scope_id=?", (scope, scope_id))
            if scope == "session":
                await db.execute("DELETE FROM mcp_tool_catalog WHERE thread_id=?", (scope_id,))
                await db.execute("DELETE FROM mcp_approval_context WHERE thread_id=?", (scope_id,))
            await db.commit()


def policy_of(cfg: dict) -> dict:
    policy = cfg.get("policy") if isinstance(cfg, dict) else None
    return policy if isinstance(policy, dict) else {}


def _pick(session: dict[str, str], workspace: dict[str, str], name: str) -> tuple[str, str]:
    """상태와 출처. 'inherit'은 값이 없는 것과 같다(상위 Scope로 넘어간다)."""
    for source, table in (("session", session), ("workspace", workspace)):
        state = table.get(name)
        if state in ("enabled", "disabled"):
            return state, source
    return "inherit", "global"


def resolve(registry: dict, workspace: dict[str, str], session: dict[str, str]) -> dict[str, dict]:
    """실행에 쓸 서버만 고른다. 금지(blocked)는 어떤 Scope에서도 되살릴 수 없다."""
    effective: dict[str, dict] = {}
    for name, cfg in (registry or {}).items():
        policy = policy_of(cfg)
        if policy.get("blocked"):
            continue
        state, _source = _pick(session, workspace, name)
        if state == "inherit":
            state = "disabled" if policy.get("default") == "disabled" else "enabled"
        if state == "enabled":
            effective[name] = cfg
    return effective


def scoped_view(registry: dict, workspace: dict[str, str], session: dict[str, str]) -> dict[str, dict]:
    """진단용: 서버별 유효 상태와 출처(global default/workspace/session)를 남긴다."""
    out: dict[str, dict] = {}
    for name, cfg in (registry or {}).items():
        policy = policy_of(cfg)
        state, source = _pick(session, workspace, name)
        if state == "inherit":
            state = "disabled" if policy.get("default") == "disabled" else "enabled"
        out[name] = {"state": "blocked" if policy.get("blocked") else state, "source": source,
                     "approval": bool(policy.get("approval"))}
    return out


def approval_servers(registry: dict) -> set[str]:
    return {name for name, cfg in (registry or {}).items() if policy_of(cfg).get("approval")}
