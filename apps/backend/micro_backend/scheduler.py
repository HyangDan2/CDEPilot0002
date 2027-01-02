"""Generic, profile-agnostic MicroAgent Scheduler backed by SQLite (WAL mode).

Stores per-(profile_id, owner_user) schedules in ``schedules.sqlite3`` under ``CHAI_DATA_DIR``
and executes scheduled runs headlessly against the in-process ASGI ``/v1/runs`` endpoint.
"""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
import logging
import os
from pathlib import Path
import sqlite3
from typing import Any, Callable
import uuid
from zoneinfo import ZoneInfo

log = logging.getLogger("micro_backend.scheduler")

KST = ZoneInfo("Asia/Seoul")
VALID_KINDS = frozenset({"daily", "weekdays", "weekly", "cron"})


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _iso_utc(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat()


def _parse_time_kst(time_kst: str | None) -> tuple[int, int]:
    raw = (time_kst or "").strip()
    if not raw or ":" not in raw:
        raise ValueError("time_kst must be in HH:MM format")
    parts = raw.split(":")
    if len(parts) != 2:
        raise ValueError("time_kst must be in HH:MM format")
    hour, minute = int(parts[0]), int(parts[1])
    if not (0 <= hour <= 23 and 0 <= minute <= 59):
        raise ValueError("time_kst hour must be 0..23 and minute 0..59")
    return hour, minute


def _parse_cron_field(expr: str, min_val: int, max_val: int, *, map_dow: bool = False) -> set[int]:
    """Parse a single 5-field cron component supporting *, */n, a-b, a-b/n, and comma lists."""
    out: set[int] = set()
    for part in expr.split(","):
        part = part.strip()
        if not part:
            raise ValueError(f"empty cron field part in {expr!r}")
        if "/" in part:
            base, step_s = part.split("/", 1)
            step = int(step_s)
            if step <= 0:
                raise ValueError(f"cron step must be > 0 in {expr!r}")
        else:
            base, step = part, 1

        if base == "*":
            lo, hi = min_val, max_val
        elif "-" in base:
            lo_s, hi_s = base.split("-", 1)
            lo, hi = int(lo_s), int(hi_s)
            if lo > hi or lo < min_val or hi > max_val:
                raise ValueError(f"cron range {base!r} out of bounds [{min_val}, {max_val}]")
        else:
            val = int(base)
            if val < min_val or val > max_val:
                raise ValueError(f"cron value {val} out of bounds [{min_val}, {max_val}]")
            lo, hi = val, val

        for v in range(lo, hi + 1, step):
            if map_dow:
                # Standard cron: 0 or 7 = Sunday -> Python weekday() 6; 1..6 = Mon..Sat -> 0..5
                out.add(6 if v in (0, 7) else v - 1)
            else:
                out.add(v)
    return out


def _parse_cron(cron_expr: str | None) -> tuple[set[int], set[int], set[int], set[int], set[int]]:
    fields = (cron_expr or "").strip().split()
    if len(fields) != 5:
        raise ValueError("cron_expr must have exactly 5 fields: minute hour dom month dow")
    mins = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    months = _parse_cron_field(fields[3], 1, 12)
    dows = _parse_cron_field(fields[4], 0, 7, map_dow=True)
    return mins, hours, doms, months, dows


def compute_next_run_utc(
    schedule_kind: str,
    time_kst: str | None = None,
    weekday: int | None = None,
    cron_expr: str | None = None,
    timezone_name: str = "Asia/Seoul",
    *,
    now: datetime | None = None,
) -> str:
    """Compute the next scheduled run timestamp in UTC ISO-8601 format."""
    kind = (schedule_kind or "").strip().lower()
    if kind not in VALID_KINDS:
        raise ValueError(f"unsupported schedule_kind: {schedule_kind!r}")

    tz = ZoneInfo((timezone_name or "Asia/Seoul").strip() or "Asia/Seoul")
    ref_utc = (now or _utc_now()).astimezone(timezone.utc)
    ref_local = ref_utc.astimezone(tz)

    if kind == "daily":
        hour, minute = _parse_time_kst(time_kst)
        cand = ref_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= ref_local:
            cand += timedelta(days=1)
        return _iso_utc(cand)

    if kind == "weekdays":
        hour, minute = _parse_time_kst(time_kst)
        cand = ref_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if cand <= ref_local:
            cand += timedelta(days=1)
        while cand.weekday() >= 5:  # 5=Sat, 6=Sun
            cand += timedelta(days=1)
        return _iso_utc(cand)

    if kind == "weekly":
        if weekday is None or isinstance(weekday, bool) or not (0 <= int(weekday) <= 6):
            raise ValueError("weekday must be an integer 0 (Mon) .. 6 (Sun) for weekly schedules")
        target_wd = int(weekday)
        hour, minute = _parse_time_kst(time_kst)
        cand = ref_local.replace(hour=hour, minute=minute, second=0, microsecond=0)
        days_ahead = (target_wd - cand.weekday()) % 7
        cand += timedelta(days=days_ahead)
        if cand <= ref_local:
            cand += timedelta(days=7)
        return _iso_utc(cand)

    # kind == "cron"
    mins, hours, doms, months, dows = _parse_cron(cron_expr)
    fields = (cron_expr or "").strip().split()
    dom_wildcard = fields[2] == "*"
    dow_wildcard = fields[4] == "*"

    cand = ref_local.replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = cand + timedelta(days=366)
    while cand < limit:
        if cand.month not in months:
            # Advance to first day of next month
            if cand.month == 12:
                cand = cand.replace(year=cand.year + 1, month=1, day=1, hour=0, minute=0)
            else:
                cand = cand.replace(month=cand.month + 1, day=1, hour=0, minute=0)
            continue

        dom_match = cand.day in doms
        dow_match = cand.weekday() in dows
        if not dom_wildcard and not dow_wildcard:
            day_ok = dom_match or dow_match
        else:
            day_ok = dom_match and dow_match

        if not day_ok:
            cand = (cand + timedelta(days=1)).replace(hour=0, minute=0)
            continue
        if cand.hour not in hours:
            cand = (cand + timedelta(hours=1)).replace(minute=0)
            continue
        if cand.minute not in mins:
            cand = cand + timedelta(minutes=1)
            continue
        return _iso_utc(cand)

    raise ValueError(f"cron_expr {cron_expr!r} did not match any date within 366 days")


class ScheduleStore:
    """SQLite persistence for schedules and schedule_runs (WAL mode)."""

    def __init__(self, data_dir: Path | str | None = None):
        base = Path(data_dir or os.environ.get("CHAI_DATA_DIR") or ".").expanduser().resolve()
        base.mkdir(parents=True, exist_ok=True)
        self.db_path = base / "schedules.sqlite3"
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=10.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _init_db(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS schedules (
                    id TEXT PRIMARY KEY,
                    profile_id TEXT NOT NULL,
                    owner_user TEXT NOT NULL,
                    owner_role TEXT NOT NULL DEFAULT '',
                    name TEXT NOT NULL,
                    schedule_kind TEXT NOT NULL,
                    time_kst TEXT,
                    weekday INTEGER,
                    cron_expr TEXT,
                    timezone TEXT NOT NULL DEFAULT 'Asia/Seoul',
                    prompt TEXT NOT NULL,
                    preauthorized_tools_json TEXT NOT NULL DEFAULT '[]',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    max_runs_per_day INTEGER NOT NULL DEFAULT 3,
                    runs_today INTEGER NOT NULL DEFAULT 0,
                    runs_today_date TEXT,
                    next_run_at TEXT,
                    last_run_at TEXT,
                    last_status TEXT,
                    last_summary TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_schedules_owner
                    ON schedules (profile_id, owner_user);
                CREATE INDEX IF NOT EXISTS idx_schedules_due
                    ON schedules (enabled, next_run_at);

                CREATE TABLE IF NOT EXISTS schedule_runs (
                    id TEXT PRIMARY KEY,
                    schedule_id TEXT NOT NULL,
                    started_at TEXT NOT NULL,
                    finished_at TEXT,
                    status TEXT NOT NULL,
                    summary TEXT,
                    error TEXT,
                    FOREIGN KEY (schedule_id) REFERENCES schedules(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_schedule_runs_sched
                    ON schedule_runs (schedule_id, started_at DESC);
                """
            )

    @staticmethod
    def _row_to_schedule(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        try:
            d["preauthorized_tools"] = json.loads(d.get("preauthorized_tools_json") or "[]")
        except ValueError:
            d["preauthorized_tools"] = []
        d["enabled"] = bool(d.get("enabled"))
        return d

    def list_schedules(self, profile_id: str, owner_user: str) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM schedules WHERE profile_id = ? AND owner_user = ? ORDER BY created_at DESC",
                (profile_id, owner_user),
            ).fetchall()
        return [self._row_to_schedule(r) for r in rows]

    def get_schedule(self, schedule_id: str, profile_id: str, owner_user: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM schedules WHERE id = ? AND profile_id = ? AND owner_user = ?",
                (schedule_id, profile_id, owner_user),
            ).fetchone()
        return self._row_to_schedule(row) if row else None

    def get_schedule_by_id(self, schedule_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM schedules WHERE id = ?", (schedule_id,)).fetchone()
        return self._row_to_schedule(row) if row else None

    def list_recent_runs(self, profile_id: str, owner_user: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT r.*, s.name AS schedule_name, s.profile_id AS profile_id
                FROM schedule_runs r
                JOIN schedules s ON s.id = r.schedule_id
                WHERE s.profile_id = ? AND s.owner_user = ?
                ORDER BY r.started_at DESC
                LIMIT ?
                """,
                (profile_id, owner_user, max(1, int(limit))),
            ).fetchall()
        return [dict(r) for r in rows]

    def create_schedule(
        self,
        profile_id: str,
        owner_user: str,
        owner_role: str,
        data: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any]:
        name = str(data.get("name") or "").strip()
        if not name:
            raise ValueError("name is required")
        prompt = str(data.get("prompt") or "").strip()
        if not prompt:
            raise ValueError("prompt is required")
        kind = str(data.get("schedule_kind") or "daily").strip().lower()
        time_kst = data.get("time_kst")
        weekday = data.get("weekday")
        cron_expr = data.get("cron_expr")
        tz_name = str(data.get("timezone") or "Asia/Seoul").strip() or "Asia/Seoul"
        enabled = bool(data.get("enabled", True))
        max_runs = int(data.get("max_runs_per_day", 3))
        if max_runs < 1:
            raise ValueError("max_runs_per_day must be >= 1")
        preauth = [str(t).strip() for t in (data.get("preauthorized_tools") or []) if str(t).strip()]

        ref = now or _utc_now()
        # Validate timing expression even if disabled
        next_run = compute_next_run_utc(kind, time_kst, weekday, cron_expr, tz_name, now=ref)
        if not enabled:
            next_run = None

        sid = uuid.uuid4().hex[:16]
        now_iso = _iso_utc(ref)
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schedules (
                    id, profile_id, owner_user, owner_role, name, schedule_kind,
                    time_kst, weekday, cron_expr, timezone, prompt,
                    preauthorized_tools_json, enabled, max_runs_per_day,
                    runs_today, runs_today_date, next_run_at,
                    created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?, ?)
                """,
                (
                    sid, profile_id, owner_user, owner_role or "", name, kind,
                    time_kst, int(weekday) if weekday is not None else None, cron_expr, tz_name, prompt,
                    json.dumps(preauth, ensure_ascii=False), 1 if enabled else 0, max_runs,
                    next_run, now_iso, now_iso,
                ),
            )
        created = self.get_schedule(sid, profile_id, owner_user)
        assert created is not None
        return created

    def update_schedule(
        self,
        schedule_id: str,
        profile_id: str,
        owner_user: str,
        data: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> dict[str, Any] | None:
        cur = self.get_schedule(schedule_id, profile_id, owner_user)
        if cur is None:
            return None

        name = str(data["name"]).strip() if "name" in data and data["name"] is not None else cur["name"]
        if not name:
            raise ValueError("name cannot be empty")
        prompt = str(data["prompt"]).strip() if "prompt" in data and data["prompt"] is not None else cur["prompt"]
        if not prompt:
            raise ValueError("prompt cannot be empty")
        kind = str(data.get("schedule_kind") or cur["schedule_kind"]).strip().lower()
        time_kst = data["time_kst"] if "time_kst" in data else cur["time_kst"]
        weekday = data["weekday"] if "weekday" in data else cur["weekday"]
        cron_expr = data["cron_expr"] if "cron_expr" in data else cur["cron_expr"]
        tz_name = str(data.get("timezone") or cur["timezone"] or "Asia/Seoul").strip() or "Asia/Seoul"
        enabled = bool(data["enabled"]) if "enabled" in data else bool(cur["enabled"])
        max_runs = int(data["max_runs_per_day"]) if "max_runs_per_day" in data else int(cur["max_runs_per_day"])
        if max_runs < 1:
            raise ValueError("max_runs_per_day must be >= 1")
        if "preauthorized_tools" in data:
            preauth = [str(t).strip() for t in (data["preauthorized_tools"] or []) if str(t).strip()]
        else:
            preauth = cur["preauthorized_tools"]

        ref = now or _utc_now()
        next_run = compute_next_run_utc(kind, time_kst, weekday, cron_expr, tz_name, now=ref)
        if not enabled:
            next_run = None

        now_iso = _iso_utc(ref)
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE schedules
                SET name = ?, schedule_kind = ?, time_kst = ?, weekday = ?, cron_expr = ?,
                    timezone = ?, prompt = ?, preauthorized_tools_json = ?, enabled = ?,
                    max_runs_per_day = ?, next_run_at = ?, updated_at = ?
                WHERE id = ? AND profile_id = ? AND owner_user = ?
                """,
                (
                    name, kind, time_kst, int(weekday) if weekday is not None else None, cron_expr,
                    tz_name, prompt, json.dumps(preauth, ensure_ascii=False), 1 if enabled else 0,
                    max_runs, next_run, now_iso, schedule_id, profile_id, owner_user,
                ),
            )
        return self.get_schedule(schedule_id, profile_id, owner_user)

    def delete_schedule(self, schedule_id: str, profile_id: str, owner_user: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "DELETE FROM schedules WHERE id = ? AND profile_id = ? AND owner_user = ?",
                (schedule_id, profile_id, owner_user),
            )
            return cur.rowcount > 0

    def due_schedules(self, now: datetime | None = None) -> list[dict[str, Any]]:
        now_iso = _iso_utc(now or _utc_now())
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM schedules WHERE enabled = 1 AND next_run_at IS NOT NULL AND next_run_at <= ?",
                (now_iso,),
            ).fetchall()
        return [self._row_to_schedule(r) for r in rows]

    def advance_next_run(self, schedule_id: str, *, now: datetime | None = None) -> str | None:
        sched = self.get_schedule_by_id(schedule_id)
        if sched is None or not sched["enabled"]:
            return None
        nxt = compute_next_run_utc(
            sched["schedule_kind"],
            sched["time_kst"],
            sched["weekday"],
            sched["cron_expr"],
            sched["timezone"],
            now=now or _utc_now(),
        )
        with self._connect() as conn:
            conn.execute(
                "UPDATE schedules SET next_run_at = ?, updated_at = ? WHERE id = ?",
                (nxt, _iso_utc(now or _utc_now()), schedule_id),
            )
        return nxt

    def try_consume_daily_quota(self, schedule_id: str, *, now: datetime | None = None) -> tuple[bool, int, int]:
        """Atomically check and increment today's (KST) run counter if below max_runs_per_day."""
        ref = now or _utc_now()
        today_kst = ref.astimezone(KST).date().isoformat()
        with self._connect() as conn:
            row = conn.execute(
                "SELECT max_runs_per_day, runs_today, runs_today_date FROM schedules WHERE id = ?",
                (schedule_id,),
            ).fetchone()
            if row is None:
                return False, 0, 0
            cap = int(row["max_runs_per_day"] or 3)
            cur_runs = int(row["runs_today"] or 0) if row["runs_today_date"] == today_kst else 0
            if cur_runs >= cap:
                return False, cur_runs, cap
            new_runs = cur_runs + 1
            conn.execute(
                "UPDATE schedules SET runs_today = ?, runs_today_date = ?, updated_at = ? WHERE id = ?",
                (new_runs, today_kst, _iso_utc(ref), schedule_id),
            )
            return True, new_runs, cap

    def record_run(
        self,
        schedule_id: str,
        *,
        started_at: str,
        finished_at: str,
        status: str,
        summary: str | None = None,
        error: str | None = None,
    ) -> dict[str, Any]:
        run_id = uuid.uuid4().hex[:16]
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO schedule_runs (id, schedule_id, started_at, finished_at, status, summary, error)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (run_id, schedule_id, started_at, finished_at, status, summary, error),
            )
            conn.execute(
                """
                UPDATE schedules
                SET last_run_at = ?, last_status = ?, last_summary = ?, updated_at = ?
                WHERE id = ?
                """,
                (finished_at, status, summary or error or "", finished_at, schedule_id),
            )
        return {
            "id": run_id,
            "schedule_id": schedule_id,
            "started_at": started_at,
            "finished_at": finished_at,
            "status": status,
            "summary": summary,
            "error": error,
        }


async def _call_asgi(
    asgi_app: Any,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    body: bytes = b"",
) -> tuple[int, list[tuple[bytes, bytes]], bytes]:
    """Invoke an ASGI 3.0 HTTP app in-process and return (status, headers, body)."""
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "root_path": "",
        "headers": headers,
        "client": ("127.0.0.1", 0),
        "server": ("scheduler.internal", 80),
    }
    sent_body = False

    async def receive():
        nonlocal sent_body
        if not sent_body:
            sent_body = True
            return {"type": "http.request", "body": body, "more_body": False}
        return {"type": "http.disconnect"}

    status = 500
    resp_headers: list[tuple[bytes, bytes]] = []
    chunks: list[bytes] = []

    async def send(msg: dict):
        nonlocal status, resp_headers
        if msg["type"] == "http.response.start":
            status = int(msg["status"])
            resp_headers = list(msg.get("headers") or [])
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body") or b"")

    await asgi_app(scope, receive, send)
    return status, resp_headers, b"".join(chunks)


def _parse_sse_events(raw: bytes) -> list[dict[str, Any]]:
    events: list[dict[str, Any]] = []
    for line in raw.decode("utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("data:"):
            payload = line[5:].strip()
            if not payload:
                continue
            try:
                ev = json.loads(payload)
                if isinstance(ev, dict):
                    events.append(ev)
            except ValueError:
                continue
    return events


class SchedulerEngine:
    """Profile-agnostic scheduler loop and headless ASGI run executor."""

    def __init__(
        self,
        *,
        data_dir: Path | str | None = None,
        asgi_app: Any = None,
        tick_interval_s: float = 30.0,
        now_fn: Callable[[], datetime] = _utc_now,
    ):
        self.store = ScheduleStore(data_dir=data_dir)
        self.asgi_app = asgi_app
        self.tick_interval_s = tick_interval_s
        self.now_fn = now_fn
        self._task: asyncio.Task | None = None
        self._stop_event: asyncio.Event | None = None
        self._inflight: set[str] = set()

    def set_asgi_app(self, asgi_app: Any) -> None:
        self.asgi_app = asgi_app

    def start(self) -> None:
        if self._task is not None and not self._task.done():
            return
        self._stop_event = asyncio.Event()
        self._task = asyncio.create_task(self._loop(), name="micro_scheduler")

    async def stop(self) -> None:
        if self._stop_event is not None:
            self._stop_event.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None

    async def _loop(self) -> None:
        assert self._stop_event is not None
        while not self._stop_event.is_set():
            try:
                await self.tick_once()
            except Exception as exc:  # noqa: BLE001
                log.warning("scheduler tick failed: %s", exc)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=self.tick_interval_s)
            except asyncio.TimeoutError:
                continue

    async def tick_once(self) -> list[dict[str, Any]]:
        now = self.now_fn()
        due = self.store.due_schedules(now=now)
        results: list[dict[str, Any]] = []
        for sched in due:
            sid = sched["id"]
            if sid in self._inflight:
                continue
            self.store.advance_next_run(sid, now=now)
            res = await self._execute_schedule(sched)
            results.append(res)
        return results

    async def run_schedule_now(
        self,
        schedule_id: str,
        profile_id: str,
        owner_user: str,
        owner_role: str = "",
    ) -> dict[str, Any] | None:
        sched = self.store.get_schedule(schedule_id, profile_id, owner_user)
        if sched is None:
            return None
        if owner_role:
            sched = {**sched, "owner_role": owner_role}
        return await self._execute_schedule(sched)

    async def _execute_schedule(self, sched: dict[str, Any]) -> dict[str, Any]:
        sid = sched["id"]
        if sid in self._inflight:
            now_iso = _iso_utc(self.now_fn())
            return self.store.record_run(
                sid,
                started_at=now_iso,
                finished_at=now_iso,
                status="skipped",
                summary="schedule already running",
            )

        self._inflight.add(sid)
        started_dt = self.now_fn()
        started_at = _iso_utc(started_dt)
        try:
            allowed, runs_today, cap = self.store.try_consume_daily_quota(sid, now=started_dt)
            if not allowed:
                finished_at = _iso_utc(self.now_fn())
                return self.store.record_run(
                    sid,
                    started_at=started_at,
                    finished_at=finished_at,
                    status="skipped",
                    summary=f"daily run cap reached ({runs_today}/{cap})",
                )

            if self.asgi_app is None:
                raise RuntimeError("scheduler has no ASGI app configured")

            summary, error = await self._run_asgi_turn(sched)
            finished_at = _iso_utc(self.now_fn())
            if error:
                return self.store.record_run(
                    sid,
                    started_at=started_at,
                    finished_at=finished_at,
                    status="error",
                    summary=summary,
                    error=error,
                )
            return self.store.record_run(
                sid,
                started_at=started_at,
                finished_at=finished_at,
                status="ok",
                summary=summary,
            )
        except Exception as exc:  # noqa: BLE001
            finished_at = _iso_utc(self.now_fn())
            return self.store.record_run(
                sid,
                started_at=started_at,
                finished_at=finished_at,
                status="error",
                error=f"{type(exc).__name__}: {str(exc)[:400]}",
            )
        finally:
            self._inflight.discard(sid)

    async def _run_asgi_turn(self, sched: dict[str, Any]) -> tuple[str, str | None]:
        profile_id = sched["profile_id"]
        owner_user = sched["owner_user"]
        owner_role = sched.get("owner_role") or ""
        preauth = set(sched.get("preauthorized_tools") or [])

        headers: list[tuple[bytes, bytes]] = [
            (b"content-type", b"application/json"),
            (b"x-micro-profile", profile_id.encode("utf-8")),
            (b"x-hd2lab-user", owner_user.encode("utf-8")),
            (b"x-hd2lab-role", owner_role.encode("utf-8")),
            (b"x-hd2lab-account-role", owner_role.encode("utf-8")),
        ]
        token = os.environ.get("MICRO_API_TOKEN", "").strip()
        if token:
            headers.append((b"authorization", f"Bearer {token}".encode("utf-8")))

        path = "/v1/runs"
        payload: dict[str, Any] = {"message": sched["prompt"]}
        thread_id: str | None = None
        deltas: list[str] = []

        for _ in range(10):
            status, _, raw = await _call_asgi(
                self.asgi_app,
                "POST",
                path,
                headers,
                json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            )
            if status != 200:
                detail = raw.decode("utf-8", errors="replace")[:400]
                return "".join(deltas).strip(), f"HTTP {status}: {detail}"

            events = _parse_sse_events(raw)
            approval_ev: dict[str, Any] | None = None
            run_err: str | None = None
            for ev in events:
                thread_id = ev.get("thread_id") or thread_id
                etype = ev.get("type")
                if etype == "message.delta":
                    deltas.append(str(ev.get("delta") or ""))
                elif etype == "tool.approval.required":
                    approval_ev = ev
                elif etype == "run.error":
                    run_err = f"{ev.get('code', 'error')}: {ev.get('message', '')}".strip(": ")

            if run_err:
                return "".join(deltas).strip(), run_err

            if not approval_ev:
                return "".join(deltas).strip(), None

            tools = approval_ev.get("tools") or []
            tool_names = [str(t.get("name") or "") for t in tools]
            disallowed = [n for n in tool_names if not n or n not in preauth]
            if not tools or disallowed:
                # Reject non-preauthorized tool requests cleanly and stop.
                if thread_id:
                    reject_body = {"decisions": [{"type": "reject"} for _ in tools] or [{"type": "reject"}]}
                    await _call_asgi(
                        self.asgi_app,
                        "POST",
                        f"/v1/threads/{thread_id}/resume",
                        headers,
                        json.dumps(reject_body).encode("utf-8"),
                    )
                return (
                    "".join(deltas).strip(),
                    f"non-preauthorized tool approval requested: {', '.join(disallowed) or 'unknown'}",
                )

            if not thread_id:
                return "".join(deltas).strip(), "approval required without thread_id"

            path = f"/v1/threads/{thread_id}/resume"
            payload = {"decisions": [{"type": "approve"} for _ in tools]}

        return "".join(deltas).strip(), "exceeded maximum approval rounds"
