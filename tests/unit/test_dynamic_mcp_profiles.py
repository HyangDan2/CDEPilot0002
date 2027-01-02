"""Unit tests: Dynamic MCP Gateway profile discovery, synthesis, and ProfileMux hot-reload."""
from __future__ import annotations

import json
import sys
from pathlib import Path

import httpx
import micro_profile as mp
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages" / "agent-contract"))
sys.path.insert(0, str(ROOT / "packages" / "profile-manager"))
sys.path.insert(0, str(ROOT / "apps" / "backend"))

from micro_backend import mcp_gateway  # noqa: E402
from micro_backend.app import Gateway, ProfileMux  # noqa: E402


def _make_dummy_inner(label: str, *, track_lifespan: list[str] | None = None):
    async def inner(scope, receive, send):
        if scope["type"] == "lifespan":
            while True:
                ev = await receive()
                if ev["type"] == "lifespan.startup":
                    if track_lifespan is not None:
                        track_lifespan.append(f"start:{label}")
                    await send({"type": "lifespan.startup.complete"})
                elif ev["type"] == "lifespan.shutdown":
                    if track_lifespan is not None:
                        track_lifespan.append(f"stop:{label}")
                    await send({"type": "lifespan.shutdown.complete"})
                    return
            return
        body = json.dumps({"handled_by": label, "path": scope["path"]}).encode()
        await send({
            "type": "http.response.start",
            "status": 200,
            "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode())],
        })
        await send({"type": "http.response.body", "body": body})

    return inner


def _make_gateway(profile: mp.Profile, data_dir: Path, label: str, track_lifespan: list[str] | None = None) -> Gateway:
    return Gateway(
        _make_dummy_inner(label, track_lifespan=track_lifespan),
        ctx={"root": ROOT, "data": data_dir, "profile": profile, "env": {}},
    )


# --------------------------------------------------------------------------- 1. Base URL derivation
def test_resolve_gateway_url_explicit_and_fallback():
    assert mcp_gateway.resolve_gateway_url({"HD2_MCP_GATEWAY_URL": "http://127.0.0.1:4100/hd2-mcp/"}) == "http://127.0.0.1:4100/hd2-mcp"
    assert mcp_gateway.resolve_gateway_url({
        "HD2_MCP_GATEWAY_URL": "http://127.0.0.1:4100",
        "HD2_MCP_TODO_URL": "http://other:9999/mcp/p/todo",
    }) == "http://127.0.0.1:4100"
    assert mcp_gateway.resolve_gateway_url({"HD2_MCP_TODO_URL": "http://127.0.0.1:4100/hd2-mcp/mcp/p/todo"}) == "http://127.0.0.1:4100/hd2-mcp"
    assert mcp_gateway.resolve_gateway_url({"HD2_MCP_TODO_URL": "http://127.0.0.1:4100/mcp/p/todo/"}) == "http://127.0.0.1:4100"
    assert mcp_gateway.resolve_gateway_url({}) == ""


# --------------------------------------------------------------------------- 2. Manifest -> Profile synthesis
def test_synthesize_profile_from_manifest(tmp_path):
    manifest = {
        "schemaVersion": "1",
        "profileId": "todo-ops",
        "name": "Todo Ops",
        "description": "Manage todos via hd2-mcp",
        "revision": 7,
        "tools": [
            {"name": "todo_task_list", "effect": "read", "approval": "auto"},
            {"exposedName": "todo_task_create", "effect": "write", "defaultApproval": "ask"},
            {"name": "todo_task_update", "effect": "write"},  # missing approval -> fallback to effect == write
        ],
    }
    entry = mcp_gateway.synthesize_profile(manifest, "http://127.0.0.1:4100/hd2-mcp", "Bearer secret-tok")
    p = entry.profile

    assert p.id == "todo-ops"
    assert entry.revision == 7
    assert entry.tools_count == 3
    assert entry.source == "gateway"

    assert p.modules() == {
        "attachments": False,
        "artifacts": False,
        "sessions": False,
        "mcp": True,
        "workspace": False,
        "memory": False,
        "subagents": False,
        "skills": False,
    }
    assert p.data["security"] == {"shell": False, "filesystem": "none", "allow_settings_edit": False}
    assert p.data["ui"]["title"] == "Todo Ops"
    assert p.data["ui"]["locale"] == "ko-KR"
    assert p.data["ui"]["welcome"] == "Manage todos via hd2-mcp"

    srv = p.data["mcp"]["servers"]["todo-ops"]
    assert srv == {
        "transport": "streamable_http",
        "url": "http://127.0.0.1:4100/hd2-mcp/mcp/p/todo-ops",
        "headers": {"Authorization": "Bearer secret-tok"},
    }
    assert p.data["tools"]["allow"] == [
        "todo-ops_todo_task_list",
        "todo_task_list",
        "todo-ops_todo_task_create",
        "todo_task_create",
        "todo-ops_todo_task_update",
        "todo_task_update",
    ]
    assert p.data["tools"]["approval_required"] == [
        "todo-ops_todo_task_create",
        "todo_task_create",
        "todo-ops_todo_task_update",
        "todo_task_update",
    ]

    # Verify micro_profile.to_env compiles it cleanly
    env = mp.to_env(p, tmp_path, {})
    assert env["CHAI_MCP_INTERRUPT"] == "todo-ops_todo_task_create,todo_task_create,todo-ops_todo_task_update,todo_task_update"
    assert "http://127.0.0.1:4100/hd2-mcp/mcp/p/todo-ops" in env["CHAI_MCP_SERVERS"]

    # Without auth_header, headers key is omitted
    entry_no_auth = mcp_gateway.synthesize_profile(manifest, "http://127.0.0.1:4100", "")
    assert "headers" not in entry_no_auth.profile.data["mcp"]["servers"]["todo-ops"]


def test_synthesize_office_artifact_profile_includes_unit_preservation_prompt():
    manifest = {
        "schemaVersion": "1",
        "profileId": "office-ops",
        "name": "Office Ops",
        "revision": 1,
        "tools": [
            {"name": "office_artifact_read", "effect": "read", "approval": "auto"},
            {"name": "office_artifact_create", "effect": "write", "approval": "auto"},
        ],
    }
    entry = mcp_gateway.synthesize_profile(manifest, "http://127.0.0.1:4100/hd2-mcp")
    prompt = entry.profile.data["system_prompt"]
    assert "Preserve exact source measurement units" in prompt
    assert "`chart.unit`" in prompt
    assert "`charts`" in prompt


# --------------------------------------------------------------------------- 3. ProfileMux mounting, routing, /v1/profiles
@pytest.mark.asyncio
async def test_profile_mux_dynamic_routing_and_profiles_endpoint(tmp_path):
    office = mp.load(ROOT / "profiles" / "office")
    todo = mp.load(ROOT / "profiles" / "todo")

    static_gateways = {
        "office": _make_gateway(office, tmp_path, "static:office"),
        "todo": _make_gateway(todo, tmp_path, "static:todo"),
    }

    state = {"revision": 1}

    def fetcher():
        return [
            mcp_gateway.synthesize_profile(
                {
                    "profileId": "ops-cross",
                    "name": "Ops Cross",
                    "description": "Cross-app ops",
                    "revision": state["revision"],
                    "tools": [
                        {"name": "todo_task_list", "effect": "read", "approval": "auto"},
                        {"name": "mail_send", "effect": "write", "defaultApproval": "ask"},
                    ],
                },
                "http://127.0.0.1:4100",
                "Bearer tok",
            )
        ]

    def builder(profile, base_env, base_data, web_dir):
        return _make_gateway(profile, base_data, f"dyn:{profile.id}:r{state['revision']}")

    mux = ProfileMux(
        static_gateways,
        "office",
        base_env={},
        base_data=tmp_path,
        sync_ttl_s=30.0,
        gateway_fetcher=fetcher,
        gateway_builder=builder,
    )
    mux.sync_gateway_profiles_sync()

    transport = httpx.ASGITransport(app=mux)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Route via default, ?profile=, and X-Micro-Profile
        r_def = await client.get("/v1/runs")
        assert r_def.status_code == 200
        assert r_def.json()["handled_by"] == "static:office"

        r_q = await client.get("/v1/runs?profile=ops-cross")
        assert r_q.status_code == 200
        assert r_q.json()["handled_by"] == "dyn:ops-cross:r1"

        r_hdr = await client.get("/v1/runs", headers={"X-Micro-Profile": "ops-cross"})
        assert r_hdr.status_code == 200
        assert r_hdr.json()["handled_by"] == "dyn:ops-cross:r1"

        # GET /v1/profiles without X-Auth-Role filters out 'todo' (allowed_roles: [crew, admiral, chairman])
        r_list = await client.get("/v1/profiles")
        assert r_list.status_code == 200
        body = r_list.json()
        assert body["active"] == "office"
        assert isinstance(body["warnings"], list)
        by_id = {p["id"]: p for p in body["profiles"]}
        assert "office" in by_id and by_id["office"]["mounted"] is True and by_id["office"]["source"] == "bundled"
        assert "todo" not in by_id
        assert by_id["ops-cross"] == {
            "id": "ops-cross",
            "name": "Ops Cross",
            "description": "Cross-app ops",
            "source": "gateway",
            "valid": True,
            "mounted": True,
            "revision": 1,
            "tools_count": 2,
        }
        # Remaining unmounted local profiles (e.g. general, reference-mcp) are included with mounted=False
        assert by_id["general"]["mounted"] is False

        # GET /v1/profiles with X-Auth-Role: crew includes 'todo'
        r_crew = await client.get("/v1/profiles", headers={"X-Auth-Role": "crew"})
        by_id_crew = {p["id"]: p for p in r_crew.json()["profiles"]}
        assert "todo" in by_id_crew and by_id_crew["todo"]["mounted"] is True


# --------------------------------------------------------------------------- 4. Revision hot-reload & unmount
@pytest.mark.asyncio
async def test_profile_mux_revision_hot_reload_and_unmount(tmp_path):
    office = mp.load(ROOT / "profiles" / "office")
    lifespan_log: list[str] = []
    static_gateways = {"office": _make_gateway(office, tmp_path, "static:office", track_lifespan=lifespan_log)}

    state = {"enabled": True, "revision": 1, "tools": [{"name": "t1", "effect": "read", "approval": "auto"}]}

    def fetcher():
        if not state["enabled"]:
            return []
        return [
            mcp_gateway.synthesize_profile(
                {
                    "profileId": "todo-ops",
                    "name": "Todo Ops",
                    "revision": state["revision"],
                    "tools": state["tools"],
                },
                "http://127.0.0.1:4100",
            )
        ]

    def builder(profile, base_env, base_data, web_dir):
        rev = state["revision"]
        return _make_gateway(profile, base_data, f"dyn:todo-ops:r{rev}", track_lifespan=lifespan_log)

    mux = ProfileMux(
        static_gateways,
        "office",
        base_env={},
        base_data=tmp_path,
        sync_ttl_s=30.0,
        gateway_fetcher=fetcher,
        gateway_builder=builder,
    )
    mux.sync_gateway_profiles_sync()

    # Simulate ASGI lifespan startup
    import asyncio

    in_q: asyncio.Queue = asyncio.Queue()
    out_q: asyncio.Queue = asyncio.Queue()
    lifespan_task = asyncio.create_task(mux({"type": "lifespan"}, in_q.get, out_q.put))
    await in_q.put({"type": "lifespan.startup"})
    msg = await out_q.get()
    assert msg["type"] == "lifespan.startup.complete"

    transport = httpx.ASGITransport(app=mux)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r1 = await client.get("/v1/runs?profile=todo-ops")
        assert r1.json()["handled_by"] == "dyn:todo-ops:r1"

        # Bump revision & add a tool -> POST /v1/profiles/refresh hot-swaps Gateway
        state["revision"] = 2
        state["tools"] = [
            {"name": "t1", "effect": "read", "approval": "auto"},
            {"name": "t2", "effect": "write", "defaultApproval": "ask"},
        ]
        r_ref = await client.post("/v1/profiles/refresh")
        assert r_ref.status_code == 200
        by_id = {p["id"]: p for p in r_ref.json()["profiles"]}
        assert by_id["todo-ops"]["revision"] == 2
        assert by_id["todo-ops"]["tools_count"] == 2

        r2 = await client.get("/v1/runs?profile=todo-ops")
        assert r2.json()["handled_by"] == "dyn:todo-ops:r2"
        assert "stop:dyn:todo-ops:r1" in lifespan_log
        assert "start:dyn:todo-ops:r2" in lifespan_log

        # Disable in gateway -> refresh unmounts it, office keeps working
        state["enabled"] = False
        r_ref2 = await client.post("/v1/profiles/refresh")
        assert "todo-ops" not in {p["id"] for p in r_ref2.json()["profiles"]}
        r_gone = await client.get("/v1/runs?profile=todo-ops")
        assert r_gone.status_code == 404
        assert (await client.get("/v1/runs?profile=office")).status_code == 200

    await in_q.put({"type": "lifespan.shutdown"})
    msg2 = await out_q.get()
    assert msg2["type"] == "lifespan.shutdown.complete"
    await lifespan_task


# --------------------------------------------------------------------------- 5. Graceful degradation when unreachable
@pytest.mark.asyncio
async def test_graceful_degradation_when_gateway_unreachable(tmp_path, caplog):
    # Point to an unreachable loopback port with short timeout
    entries = mcp_gateway.fetch_gateway_profiles("http://127.0.0.1:1", timeout=0.2)
    assert entries == []

    office = mp.load(ROOT / "profiles" / "office")
    mux = ProfileMux(
        {"office": _make_gateway(office, tmp_path, "static:office")},
        "office",
        base_env={"HD2_MCP_GATEWAY_URL": "http://127.0.0.1:1"},
        base_data=tmp_path,
        gateway_fetcher=lambda: mcp_gateway.fetch_gateway_profiles("http://127.0.0.1:1", timeout=0.2),
    )
    mux.sync_gateway_profiles_sync()
    assert list(mux.gateways) == ["office"]

    transport = httpx.ASGITransport(app=mux)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        r = await client.get("/v1/runs?profile=office")
        assert r.status_code == 200
        assert r.json()["handled_by"] == "static:office"
        r_prof = await client.get("/v1/profiles")
        assert r_prof.status_code == 200
        assert r_prof.json()["active"] == "office"
