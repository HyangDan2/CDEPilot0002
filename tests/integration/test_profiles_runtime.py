"""Runtime enforcement of profiles: module guards, tool allowlist, settings lock, API token, MCP interop."""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from conftest import ROOT, sse_events, start_real

MCPILOT = os.environ.get("MCPILOT_HOME", "")


def stop(b):
    b.proc.terminate()
    b.proc.wait(20)


def test_disabled_modules_are_blocked(real_backend):
    with real_backend.client() as c:
        for path in ("/v1/workspaces", "/v1/mcp", "/v1/memory", "/v1/skills"):
            assert c.get(path).status_code == 403, path
        assert c.get("/v1/sessions").status_code == 200


def test_hidden_tool_is_refused_at_runtime(real_backend, mock_llm):
    with real_backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": 'CALL execute {"command": "echo pwned"}'})
    res = [e for e in ev if e["type"] == "tool.result"]
    assert res and res[0]["status"] == "error"
    seen = [json.loads(l)["tools"] for l in mock_llm["log"].read_text().splitlines()]
    assert all("execute" not in t and "task" not in t for t in seen)


def test_profile_list_and_select(real_backend):
    with real_backend.client() as c:
        ids = {p["id"] for p in c.get("/v1/profiles").json()["profiles"]}
        assert {"general", "reference-mcp"} <= ids
        r = c.post("/v1/profile/select", json={"id": "reference-mcp"}).json()
        assert r == {"selected": "reference-mcp", "restart_required": True}
        c.post("/v1/profile/select", json={"id": "general"})
        assert c.post("/v1/profile/select", json={"id": "../etc"}).status_code == 400
        z = c.get("/v1/profile/export/general")
        assert z.status_code == 200 and z.content[:2] == b"PK"


def test_settings_locked_and_token(tmp_path, mock_llm):
    b = start_real(tmp_path, mock_llm, "reference-mcp", {"MICRO_API_TOKEN": "tok-123"})
    try:
        with b.client() as c:
            assert c.get("/v1/capabilities").status_code == 401
            assert c.get("/healthz").json() == {"status": "ok"}, "no settings or provider details without the token"
        with b.client(headers={"Authorization": "Bearer tok-123"}) as c:
            assert c.get("/v1/capabilities").json()["active_profile"] == "reference-mcp"
            assert c.put("/v1/settings", json={"env": {"NVIDIA_MODEL": "x"}}).status_code == 403
            assert c.put("/v1/mcp/servers/evil", json={"transport": "stdio", "command": "sh"}).status_code == 403
            assert c.delete("/v1/mcp/servers/mcpilot").status_code == 403
            assert c.get("/v1/threads/x/files").status_code == 403
    finally:
        stop(b)


def test_settings_cannot_override_profile_keys(real_backend):
    with real_backend.client() as c:
        r = c.put("/v1/settings", json={"env": {"MICRO_TOOL_ALLOWLIST": "*"}})
        assert r.status_code in (400, 422), r.text


@pytest.mark.mcpilot
@pytest.mark.skipif(not (MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file()),
                    reason="MCPILOT_HOME with a built MCPilot0001 is required")
def test_mcpilot_stdio_interop(tmp_path, mock_llm):
    b = start_real(tmp_path, mock_llm, "reference-mcp", {"MCPILOT_HOME": MCPILOT})
    try:
        with b.client() as c:
            mcp = c.get("/v1/mcp").json()
            ev = sse_events(c, "/v1/runs", {"message": 'CALL mcpilot_calculator_percentage {"value": 1250, "rate": 18}'})
            res = [e for e in ev if e["type"] == "tool.result"]
            assert res and res[0]["status"] == "success" and "225" in res[0]["content_head"], (mcp, res)
            ev2 = sse_events(c, "/v1/runs", {"message": 'CALL mcpilot_text_split {"text": "a b", "separator": " "}'})
            assert any(e["type"] == "tool.approval.required" for e in ev2)
    finally:
        stop(b)


@pytest.mark.mcpilot
@pytest.mark.skipif(not (MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file()),
                    reason="MCPILOT_HOME with a built MCPilot0001 is required")
def test_mcpilot_streamable_http_interop(tmp_path, mock_llm):
    import subprocess

    from conftest import free_port, wait_http

    port = free_port()
    srv = subprocess.Popen(["node", str(Path(MCPILOT, "apps/server/dist/main.js"))],
                           env={**os.environ, "MCPILOT_PORT": str(port)}, stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)
    prof = tmp_path / "http-mcp"
    prof.mkdir()
    (prof / "profile.yaml").write_text(
        "schema: micro-agent-profile/v1\nid: http-mcp\nname: HTTP MCP\nmodules: {mcp: true, artifacts: false}\n"
        "tools: {allow: ['mcpi_*']}\nmcp: {servers: {mcpi: {transport: streamable_http, url: '${MCPI_URL}'}}}\n")
    try:
        wait_http(f"http://127.0.0.1:{port}/healthz", srv, 30)
        b = start_real(tmp_path / "be", mock_llm, str(prof), {"MCPI_URL": f"http://127.0.0.1:{port}/mcp"})
        try:
            with b.client() as c:
                ev = sse_events(c, "/v1/runs", {"message": 'CALL mcpi_calculator_add {"a": 2, "b": 40}'})
                res = [e for e in ev if e["type"] == "tool.result"]
                assert res and res[0]["status"] == "success" and "42" in res[0]["content_head"], (res, c.get("/v1/mcp").json())
        finally:
            stop(b)
    finally:
        srv.terminate()
        srv.wait(10)
