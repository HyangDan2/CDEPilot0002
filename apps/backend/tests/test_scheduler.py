"""Unit tests for Generic MicroAgent Scheduler and /v1/schedules Gateway endpoints."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3
import sys
from zoneinfo import ZoneInfo

import httpx
import pytest

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

from micro_backend.app import Gateway  # noqa: E402
from micro_backend.scheduler import KST, ScheduleStore, SchedulerEngine, compute_next_run_utc  # noqa: E402


def _kst(y: int, m: int, d: int, hh: int, mm: int) -> datetime:
    return datetime(y, m, d, hh, mm, tzinfo=KST).astimezone(timezone.utc)


class _FakeProfile:
    def __init__(self, pid: str = "alpha", allowed_roles: list[str] | None = None):
        self.id = pid
        self.warnings: list[str] = []
        self.data = {
            "id": pid,
            "name": f"Profile {pid}",
            "modules": {"mcp": False, "sessions": False, "workspace": False, "memory": False, "skills": False, "artifacts": False},
            "security": {"allowed_roles": allowed_roles or ["crew", "admiral", "chairman"]},
        }

    def modules(self) -> dict:
        return dict(self.data["modules"])


class _MockAgentASGI:
    """In-process ASGI stub simulating /v1/runs and /v1/threads/{tid}/resume SSE."""

    def __init__(self, approval_tools: list[str] | None = None, reply_text: str = "Done!"):
        self.approval_tools = approval_tools or []
        self.reply_text = reply_text
        self.calls: list[dict] = []

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                ev = await receive()
                if ev["type"] == "lifespan.startup":
                    await send({"type": "lifespan.startup.complete"})
                elif ev["type"] == "lifespan.shutdown":
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return

        body_chunks = []
        while True:
            msg = await receive()
            body_chunks.append(msg.get("body", b""))
            if not msg.get("more_body"):
                break
        raw_body = b"".join(body_chunks)
        payload = json.loads(raw_body or b"{}")
        headers = {k.decode().lower(): v.decode() for k, v in scope.get("headers") or []}
        self.calls.append({"path": scope["path"], "headers": headers, "payload": payload})

        events: list[dict] = []
        if scope["path"] == "/v1/runs":
            if self.approval_tools:
                events.append({
                    "type": "tool.approval.required",
                    "thread_id": "thr-1",
                    "tools": [{"name": t, "args": {}} for t in self.approval_tools],
                })
                events.append({"type": "run.end", "thread_id": "thr-1", "status": "interrupted"})
            else:
                events.append({"type": "message.delta", "thread_id": "thr-1", "delta": self.reply_text})
                events.append({"type": "run.end", "thread_id": "thr-1", "status": "completed"})
        elif scope["path"] == "/v1/threads/thr-1/resume":
            decisions = payload.get("decisions") or []
            if decisions and all(d.get("type") == "approve" for d in decisions):
                events.append({"type": "message.delta", "thread_id": "thr-1", "delta": self.reply_text})
                events.append({"type": "run.end", "thread_id": "thr-1", "status": "completed"})
            else:
                events.append({"type": "run.end", "thread_id": "thr-1", "status": "cancelled"})

        sse = "".join(f"data: {json.dumps(e)}\n\n" for e in events).encode("utf-8")
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"text/event-stream"), (b"content-length", str(len(sse)).encode())],
        })
        await send({"type": "http.response.body", "body": sse})


# ---------------------------------------------------------------------------
# 1. KST compute_next_run_utc tests
# ---------------------------------------------------------------------------
def test_compute_next_run_daily_kst():
    # 2026-12-28 08:00 KST -> same day 08:30 KST
    nxt = compute_next_run_utc("daily", time_kst="08:30", now=_kst(2026, 12, 28, 8, 0))
    assert datetime.fromisoformat(nxt).astimezone(KST) == datetime(2026, 12, 28, 8, 30, tzinfo=KST)

    # 2026-12-28 08:30 KST (exact) -> next day 08:30 KST
    nxt2 = compute_next_run_utc("daily", time_kst="08:30", now=_kst(2026, 12, 28, 8, 30))
    assert datetime.fromisoformat(nxt2).astimezone(KST) == datetime(2026, 12, 29, 8, 30, tzinfo=KST)


def test_compute_next_run_weekdays_skips_weekend():
    # 2026-12-25 is Friday; 09:00 KST after 08:30 -> Monday 2026-12-28 08:30 KST
    nxt = compute_next_run_utc("weekdays", time_kst="08:30", now=_kst(2026, 12, 25, 9, 0))
    local = datetime.fromisoformat(nxt).astimezone(KST)
    assert local == datetime(2026, 12, 28, 8, 30, tzinfo=KST)
    assert local.weekday() == 0


def test_compute_next_run_weekly():
    # 2026-12-28 is Monday (weekday=0). Target Wednesday (weekday=2) at 14:15 KST
    nxt = compute_next_run_utc("weekly", time_kst="14:15", weekday=2, now=_kst(2026, 12, 28, 10, 0))
    assert datetime.fromisoformat(nxt).astimezone(KST) == datetime(2026, 12, 30, 14, 15, tzinfo=KST)

    # Same weekday after target time -> +7 days
    nxt2 = compute_next_run_utc("weekly", time_kst="10:00", weekday=0, now=_kst(2026, 12, 28, 10, 5))
    assert datetime.fromisoformat(nxt2).astimezone(KST) == datetime(2027, 1, 4, 10, 0, tzinfo=KST)


def test_compute_next_run_cron():
    # Every weekday at 08:45 KST; starting Friday 2026-12-25 09:00 KST -> Mon 2026-12-28 08:45 KST
    nxt = compute_next_run_utc("cron", cron_expr="45 8 * * 1-5", now=_kst(2026, 12, 25, 9, 0))
    assert datetime.fromisoformat(nxt).astimezone(KST) == datetime(2026, 12, 28, 8, 45, tzinfo=KST)

    # Invalid cron raises ValueError
    with pytest.raises(ValueError):
        compute_next_run_utc("cron", cron_expr="bad cron")


# ---------------------------------------------------------------------------
# 2. CRUD & User/Profile Isolation + WAL mode
# ---------------------------------------------------------------------------
def test_store_crud_and_isolation(tmp_path):
    store = ScheduleStore(data_dir=tmp_path)
    with sqlite3.connect(store.db_path) as conn:
        mode = conn.execute("PRAGMA journal_mode;").fetchone()[0]
    assert str(mode).lower() == "wal"

    s1 = store.create_schedule("alpha", "alice", "crew", {
        "name": "Morning Digest",
        "schedule_kind": "daily",
        "time_kst": "08:30",
        "prompt": "Summarize my tasks",
        "preauthorized_tools": ["mail_send_self"],
    })
    assert s1["profile_id"] == "alpha"
    assert s1["owner_user"] == "alice"
    assert s1["preauthorized_tools"] == ["mail_send_self"]
    assert s1["enabled"] is True

    # Bob cannot see/edit/delete Alice's schedule
    assert store.list_schedules("alpha", "bob") == []
    assert store.get_schedule(s1["id"], "alpha", "bob") is None
    assert store.update_schedule(s1["id"], "alpha", "bob", {"enabled": False}) is None
    assert store.delete_schedule(s1["id"], "alpha", "bob") is False

    # Alice on profile "beta" cannot see profile "alpha" schedule
    assert store.list_schedules("beta", "alice") == []
    assert store.get_schedule(s1["id"], "beta", "alice") is None

    # Alice updates and deletes her own schedule
    updated = store.update_schedule(s1["id"], "alpha", "alice", {"enabled": False, "name": "Paused"})
    assert updated is not None and updated["enabled"] is False and updated["next_run_at"] is None
    assert store.delete_schedule(s1["id"], "alpha", "alice") is True
    assert store.list_schedules("alpha", "alice") == []


# ---------------------------------------------------------------------------
# 3. Daily Cap & Preauthorized Tool Enforcement
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_daily_cap_and_reset(tmp_path):
    clock = [_kst(2026, 12, 28, 9, 0)]
    mock_agent = _MockAgentASGI(approval_tools=[], reply_text="Briefing OK")
    gw = Gateway(mock_agent, ctx={"profile": _FakeProfile("alpha"), "data": tmp_path})
    engine = SchedulerEngine(data_dir=tmp_path, asgi_app=gw, now_fn=lambda: clock[0])

    sched = engine.store.create_schedule("alpha", "alice", "crew", {
        "name": "Capped",
        "schedule_kind": "daily",
        "time_kst": "08:30",
        "prompt": "Run",
        "max_runs_per_day": 2,
    }, now=clock[0])

    r1 = await engine.run_schedule_now(sched["id"], "alpha", "alice", "crew")
    r2 = await engine.run_schedule_now(sched["id"], "alpha", "alice", "crew")
    r3 = await engine.run_schedule_now(sched["id"], "alpha", "alice", "crew")
    assert r1["status"] == "ok" and r1["summary"] == "Briefing OK"
    assert r2["status"] == "ok"
    assert r3["status"] == "skipped" and "daily run cap" in (r3["summary"] or "")
    assert len(mock_agent.calls) == 2

    # Next KST day resets quota
    clock[0] = _kst(2026, 12, 29, 9, 0)
    r4 = await engine.run_schedule_now(sched["id"], "alpha", "alice", "crew")
    assert r4["status"] == "ok"
    assert len(mock_agent.calls) == 3


@pytest.mark.asyncio
async def test_preauthorized_vs_non_preauthorized_tools(tmp_path):
    # Case A: preauthorized tool -> auto-approved and completes
    agent_ok = _MockAgentASGI(approval_tools=["mail_send_self"], reply_text="Mail sent to self")
    gw_ok = Gateway(agent_ok, ctx={"profile": _FakeProfile("alpha"), "data": tmp_path})
    engine_ok = SchedulerEngine(data_dir=tmp_path, asgi_app=gw_ok)
    s_ok = engine_ok.store.create_schedule("alpha", "alice", "crew", {
        "name": "Self Mail",
        "schedule_kind": "daily",
        "time_kst": "08:30",
        "prompt": "Send self mail",
        "preauthorized_tools": ["mail_send_self"],
    })
    res_ok = await engine_ok.run_schedule_now(s_ok["id"], "alpha", "alice", "crew")
    assert res_ok["status"] == "ok"
    assert res_ok["summary"] == "Mail sent to self"
    assert [c["path"] for c in agent_ok.calls] == ["/v1/runs", "/v1/threads/thr-1/resume"]
    assert agent_ok.calls[1]["payload"] == {"decisions": [{"type": "approve"}]}

    # Case B: non-preauthorized tool -> rejected and stopped with error
    agent_bad = _MockAgentASGI(approval_tools=["mail_send"], reply_text="Should not send")
    gw_bad = Gateway(agent_bad, ctx={"profile": _FakeProfile("alpha"), "data": tmp_path})
    engine_bad = SchedulerEngine(data_dir=tmp_path, asgi_app=gw_bad)
    s_bad = engine_bad.store.create_schedule("alpha", "alice", "crew", {
        "name": "External Mail",
        "schedule_kind": "daily",
        "time_kst": "08:30",
        "prompt": "Send external mail",
        "preauthorized_tools": ["mail_send_self"],
    })
    res_bad = await engine_bad.run_schedule_now(s_bad["id"], "alpha", "alice", "crew")
    assert res_bad["status"] == "error"
    assert "non-preauthorized tool approval requested: mail_send" in (res_bad["error"] or "")
    assert agent_bad.calls[1]["payload"] == {"decisions": [{"type": "reject"}]}


# ---------------------------------------------------------------------------
# 4. /v1/schedules HTTP endpoints via Gateway
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_gateway_schedules_endpoints(tmp_path):
    mock_agent = _MockAgentASGI(approval_tools=["mail_send_self"], reply_text="Scheduled OK")
    gw = Gateway(mock_agent, ctx={"profile": _FakeProfile("alpha", ["crew", "chairman"]), "data": tmp_path})

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gw), base_url="http://test") as client:
        # Unauthenticated -> 403 (role check) or 401
        r_no_user = await client.get("/v1/schedules")
        assert r_no_user.status_code in (401, 403)

        # Disallowed role -> 403
        r_bad_role = await client.get("/v1/schedules", headers={"X-HD2Lab-User": "alice", "X-HD2Lab-Role": "guest"})
        assert r_bad_role.status_code == 403

        alice_h = {"X-HD2Lab-User": "alice", "X-HD2Lab-Role": "crew"}
        bob_h = {"X-HD2Lab-User": "bob", "X-HD2Lab-Role": "crew"}

        # Create -> 201
        r_create = await client.post("/v1/schedules", headers=alice_h, json={
            "name": "Daily Summary",
            "schedule_kind": "weekdays",
            "time_kst": "08:30",
            "prompt": "Summarize tasks",
            "preauthorized_tools": ["mail_send_self"],
        })
        assert r_create.status_code == 201
        sid = r_create.json()["id"]

        # List -> 200
        r_list = await client.get("/v1/schedules", headers=alice_h)
        assert r_list.status_code == 200
        assert len(r_list.json()["schedules"]) == 1

        # Bob cannot see or mutate Alice's schedule
        assert len((await client.get("/v1/schedules", headers=bob_h)).json()["schedules"]) == 0
        assert (await client.patch(f"/v1/schedules/{sid}", headers=bob_h, json={"enabled": False})).status_code == 404
        assert (await client.delete(f"/v1/schedules/{sid}", headers=bob_h)).status_code == 404
        assert (await client.post(f"/v1/schedules/{sid}/run-now", headers=bob_h)).status_code == 404

        # Patch -> 200
        r_patch = await client.patch(f"/v1/schedules/{sid}", headers=alice_h, json={"name": "Updated Summary"})
        assert r_patch.status_code == 200
        assert r_patch.json()["name"] == "Updated Summary"

        # Run-now -> 200
        r_run = await client.post(f"/v1/schedules/{sid}/run-now", headers=alice_h)
        assert r_run.status_code == 200
        assert r_run.json()["run"]["status"] == "ok"

        # Recent runs populated
        r_list2 = await client.get("/v1/schedules", headers=alice_h)
        assert len(r_list2.json()["recent_runs"]) == 1

        # Delete -> 200
        r_del = await client.delete(f"/v1/schedules/{sid}", headers=alice_h)
        assert r_del.status_code == 200
        assert r_del.json()["deleted"] is True
