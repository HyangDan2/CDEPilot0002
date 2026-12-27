"""Runtime enforcement of profiles: module guards, tool allowlist, settings lock, API token, MCP interop."""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import MCPILOT_HOME, ROOT, base_env, sse_events, start_real

MCPILOT = MCPILOT_HOME


def stop(b):
    b.proc.terminate()
    b.proc.wait(20)


def test_disabled_modules_are_blocked(real_backend):
    with real_backend.client() as c:
        for path in ("/v1/workspaces", "/v1/mcp", "/v1/memory", "/v1/skills", "/v1/sessions"):
            assert c.get(path).status_code == 403, path


def test_conversation_is_not_saved(tmp_path, mock_llm):
    """sessions: false -> turns and approvals work while running, nothing reaches the disk, a restart forgets."""
    def on_disk(needle: bytes) -> list[str]:
        return [str(f) for f in tmp_path.rglob("*") if f.is_file() and needle in f.read_bytes()]

    b = start_real(tmp_path, mock_llm)
    try:
        with b.client() as c:
            ev = sse_events(c, "/v1/runs", {"message": "zebra-secret-turn"})
            tid = ev[0]["thread_id"]
            ev = sse_events(c, "/v1/runs", {"message": "RECALL", "thread_id": tid})
            assert "zebra-secret-turn" in "".join(e.get("delta", "") for e in ev)
            ev = sse_events(c, "/v1/runs", {"message": 'CALL write_file {"file_path": "/z.md", "content": "zebra-file"}',
                                            "thread_id": tid})
            assert ev[-1]["status"] == "interrupted"
            ev = sse_events(c, f"/v1/threads/{tid}/resume", {"decisions": [{"type": "approve"}]})
            assert ev[-1]["status"] == "completed"
            assert c.get(f"/v1/threads/{tid}/files/z.md").text == "zebra-file"
            assert on_disk(b"zebra-") == []
    finally:
        stop(b)
    assert on_disk(b"zebra-") == []
    b = start_real(tmp_path, mock_llm)
    try:
        with b.client() as c:
            assert c.get(f"/v1/threads/{tid}").json()["messages"] == []
    finally:
        stop(b)


def test_idle_conversations_are_dropped(tmp_path):
    code = """
import asyncio, time
from types import SimpleNamespace
from pathlib import Path
from micro_backend import paths; paths.ensure_import_paths()
from micro_backend.runtime import MicroRuntime
class S(SimpleNamespace):
    def __getattr__(self, k): return None
async def main():
    r = MicroRuntime(S(data_dir=Path('.')), save_conversations=False)
    await r.startup()
    now = time.time()
    for t in ('old', 'new'): await r.sessions.touch(t, title=t)
    await r.sessions._db.execute("UPDATE sessions SET updated_at=? WHERE thread_id='old'", (now - 100,))
    assert await r.forget_idle(now - 50) == 1
    assert await r.sessions.get('old') is None and await r.sessions.get('new') is not None
    await r.shutdown()
asyncio.run(main())
"""
    subprocess.run([sys.executable, "-c", code], cwd=tmp_path, env=base_env(tmp_path), check=True, timeout=60)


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


def _wait_probe(c, timeout=40.0) -> dict:
    import time

    end = time.monotonic() + timeout
    while time.monotonic() < end:
        probe = c.get("/v1/mcp").json()["probe"]
        if probe["state"] not in ("not_probed", "probing"):
            return probe
        time.sleep(0.3)
    raise AssertionError(f"MCP probe did not finish: {probe}")


@pytest.mark.mcpilot
@pytest.mark.skipif(not (MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file()),
                    reason="MCPILOT_HOME with a built MCPilot0001 is required")
def test_mcp_probe_before_first_chat_without_provider_key(tmp_path, mock_llm):
    """HF-03/HF-07 (FIX-03): status and the real catalogue exist before any chat, with no provider key."""
    b = start_real(tmp_path, mock_llm, "reference-mcp", {"MCPILOT_HOME": MCPILOT, "NVIDIA_API_KEY": ""})
    try:
        with b.client() as c:
            probe = _wait_probe(c)
            srv = probe["servers"]["mcpilot"]
            assert probe["state"] == "ok" and srv["connected"] and srv["error"] is None, probe
            assert srv["server_info"]["name"] == "MCPilot0001" and srv["protocol_version"], srv
            assert "mcpilot_calculator_percentage" in srv["tools"], srv["tools"]
            assert srv["schemas"]["mcpilot_calculator_percentage"]["type"] == "object"
            assert "amount" in srv["output_schemas"]["mcpilot_calculator_percentage"]["properties"]
            assert all(srv["agent_allowed"].values())  # profile allowlist mcpilot_* covers the catalogue
            view = c.get("/v1/mcp").json()
            assert view["tools"] == [] and view["status"] == {}  # agent catalogue: not assembled, no chat yet
            again = c.post("/v1/mcp/refresh").json()
            assert again["refreshed"] and again["probe"]["meta"]["state"] == "ok", again
            assert c.post("/v1/mcp/refresh", params={"probe": "false"}).json().get("probe") is None
    finally:
        stop(b)
    left = subprocess.run(["pgrep", "-f", f"{MCPILOT}/apps/server/dist/main.js"], capture_output=True, text=True)
    assert left.stdout.strip() == "", f"probe left MCP children: {left.stdout}"


def test_mcp_probe_reports_missing_server_entry(tmp_path, mock_llm):
    """A broken server is reported per server with the missing path; nothing is hidden or guessed."""
    prof = tmp_path / "broken-mcp"
    prof.mkdir()
    missing = tmp_path / "없는 폴더" / "main.js"
    (prof / "profile.yaml").write_text(
        "schema: micro-agent-profile/v1\nid: broken-mcp\nname: Broken MCP\nmodules: {mcp: true, artifacts: false}\n"
        f"tools: {{allow: ['bad_*']}}\nmcp: {{servers: {{bad: {{transport: stdio, command: '{sys.executable}', "
        f"args: ['{missing}']}}}}}}\n".replace(".js'", ".py'"), encoding="utf-8")
    b = start_real(tmp_path / "be", mock_llm, str(prof), {"NVIDIA_API_KEY": ""})
    try:
        with b.client() as c:
            probe = _wait_probe(c)
            srv = probe["servers"]["bad"]
            assert probe["state"] == "failed" and not srv["connected"], probe
            assert "entry not found" in srv["error"] and "없는 폴더" in srv["error"], srv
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
                probe = c.post("/v1/mcp/probe").json()["probe"]  # HF-08: Streamable HTTP probe, no chat needed
                assert probe["servers"]["mcpi"]["connected"], probe
                assert "mcpi_calculator_add" in probe["servers"]["mcpi"]["tools"], probe
                ev = sse_events(c, "/v1/runs", {"message": 'CALL mcpi_calculator_add {"a": 2, "b": 40}'})
                res = [e for e in ev if e["type"] == "tool.result"]
                assert res and res[0]["status"] == "success" and "42" in res[0]["content_head"], (res, c.get("/v1/mcp").json())
        finally:
            stop(b)
    finally:
        srv.terminate()
        srv.wait(10)


_PROBE = """
import json, sys
from micro_backend.app import configure
configure("general", sys.argv[1])
from micro_backend.engine.config import load_settings
s = load_settings()
p = s.providers.get("nvidia")
print(json.dumps({"active": s.provider, "ready": bool(p and p.ready), "model": p.model if p else None,
                  "base_url": p.base_url if p else None}))
"""


def _probe(tmp_path, extra_env=None, settings_env=None):
    import json as _json

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    if settings_env is not None:
        (data / "settings.json").write_text(_json.dumps({"version": 1, "env": settings_env}), encoding="utf-8")
    env = {**base_env(tmp_path), "NVIDIA_API_KEY": "test-not-a-secret", **(extra_env or {})}
    out = subprocess.run([sys.executable, "-c", _PROBE, str(data)], env=env, cwd=str(ROOT),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return _json.loads(out.stdout.strip().splitlines()[-1])


def test_key_only_uses_profile_provider_defaults(tmp_path):
    """Live CI found that a key alone left no selectable provider; the profile now carries non-secret defaults."""
    r = _probe(tmp_path)
    assert r["active"] == "nvidia" and r["ready"]
    assert r["base_url"] == "https://integrate.api.nvidia.com/v1"
    assert r["model"] == "nvidia/nemotron-3.5-super-vl-120b-a12b"


def test_settings_and_env_win_over_profile_provider_defaults(tmp_path):
    assert _probe(tmp_path / "s", settings_env={"NVIDIA_MODEL": "from-settings"})["model"] == "from-settings"
    assert _probe(tmp_path / "e", extra_env={"NVIDIA_MODEL": "from-env"},
                  settings_env={"NVIDIA_MODEL": "from-settings"})["model"] == "from-env"


_MCP_PROBE = """
import json, sys
from micro_backend.app import configure
ctx = configure("reference-mcp", sys.argv[1])
print(json.dumps({"servers": json.loads(ctx["env"]["CHAI_MCP_SERVERS"] or "{}"), "warnings": ctx["profile"].warnings}))
"""


def _mcp_probe(tmp_path, extra_env=None, dotenv=None):
    import json as _json

    data = tmp_path / "data"
    data.mkdir(parents=True, exist_ok=True)
    if dotenv is not None:
        (data / ".env").write_text(dotenv, encoding="utf-8")
    env = {**base_env(tmp_path), "MCPILOT_HOME": "", **(extra_env or {})}
    out = subprocess.run([sys.executable, "-c", _MCP_PROBE, str(data)], env=env, cwd=str(ROOT),
                         capture_output=True, text=True, timeout=120)
    assert out.returncode == 0, out.stderr[-2000:]
    return _json.loads(out.stdout.strip().splitlines()[-1])


@pytest.mark.skipif(not (ROOT / "runtime/mcpilot/apps/server/dist/main.js").is_file(),
                    reason="bundled runtime/mcpilot not built (node packages/mcpilot-build/build.mjs runtime/mcpilot)")
def test_reference_mcp_uses_bundled_runtime_without_mcpilot_home(tmp_path):
    """UAT-06: running the app is enough; no MCPILOT_HOME and no separate MCPilot0001 build."""
    r = _mcp_probe(tmp_path)
    assert r["warnings"] == [] and "mcpilot" in r["servers"], r
    srv = r["servers"]["mcpilot"]
    assert Path(srv["args"][0]) == ROOT / "runtime/mcpilot/apps/server/dist/main.js"
    assert Path(srv["command"]).name.startswith("node")


def _fake_mcpilot(root: Path) -> str:
    (root / "apps/server/dist").mkdir(parents=True, exist_ok=True)
    (root / "apps/server/dist/main.js").write_text("// placeholder build\n", encoding="utf-8")
    return str(root)


def test_mcpilot_home_from_dotenv_wins_over_bundled_runtime(tmp_path):
    other = _fake_mcpilot(tmp_path / "other mcpilot")
    env_home = _fake_mcpilot(tmp_path / "env mcpilot")
    node = tmp_path / "node bin" / "node"
    node.parent.mkdir()
    node.write_text("", encoding="utf-8")
    r = _mcp_probe(tmp_path, {"MICRO_NODE": str(node)}, dotenv=f"MCPILOT_HOME={other}\n")
    srv = r["servers"]["mcpilot"]
    assert srv["command"] == str(node), r
    # rc.5 P2-A: a working override still wins, but it is named when it replaces a bundled runtime.
    assert not any("not usable" in w for w in r["warnings"]), r
    if (ROOT / "runtime/mcpilot/apps/server/dist/main.js").is_file():
        assert any(w.startswith("MCPILOT_HOME from Settings/.env") and "instead of the bundled runtime" in w
                   for w in r["warnings"]), r
    assert srv["args"][0] == f"{other}/apps/server/dist/main.js"
    assert _mcp_probe(tmp_path / "env", {"MCPILOT_HOME": env_home, "MICRO_NODE": str(node)},
                      dotenv=f"MCPILOT_HOME={other}\n")["servers"]["mcpilot"]["args"][0] \
        == f"{env_home}/apps/server/dist/main.js"


@pytest.mark.skipif(not (ROOT / "runtime/mcpilot/apps/server/dist/main.js").is_file(),
                    reason="bundled runtime/mcpilot not built (node packages/mcpilot-build/build.mjs runtime/mcpilot)")
def test_unusable_runtime_override_falls_back_to_bundled_with_warning(tmp_path):
    """HF01 FIX-05: a stale MCPILOT_HOME/MICRO_NODE (e.g. left from an older setup) must not break bundled MCP."""
    empty = tmp_path / "MCPilot 없음"
    empty.mkdir()
    r = _mcp_probe(tmp_path, {"MCPILOT_HOME": str(empty), "MICRO_NODE": str(tmp_path / "no-node")})
    srv = r["servers"]["mcpilot"]
    assert Path(srv["args"][0]) == ROOT / "runtime/mcpilot/apps/server/dist/main.js", r
    assert Path(srv["command"]).name.startswith("node") and Path(srv["command"]).is_file(), r
    joined = " | ".join(r["warnings"])
    assert "MCPILOT_HOME from environment variable" in joined and str(empty) in joined, r
    assert "MICRO_NODE from environment variable" in joined, r
    r2 = _mcp_probe(tmp_path / "dot", dotenv=f"MCPILOT_HOME={empty}\n")
    assert "MCPILOT_HOME from Settings/.env" in " | ".join(r2["warnings"]), r2


_INIT = [
    {"jsonrpc": "2.0", "id": 1, "method": "initialize",
     "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}},
    {"jsonrpc": "2.0", "method": "notifications/initialized"},
    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
]


@pytest.mark.skipif(not MCPILOT or not __import__("shutil").which("node"), reason="MCPilot runtime or node missing")
def test_mcpilot_loader_accepts_windows_permission_bits(tmp_path):
    """MM-P01: Node reports 0o666/0o777 on Windows; the vendored loader must not reject every module there.

    Emulated on POSIX: artifacts made group/other-writable, process.platform reported as win32. Without the
    patch the server exits with INVALID_ARTIFACT_PATH (the rc.3 Windows release smoke failure)."""
    import shutil

    rt = tmp_path / "mcpilot"
    shutil.copytree(MCPILOT, rt)
    for p in (rt / "apps" / "server" / "dist" / "platform-assets").rglob("*"):
        p.chmod(0o777 if p.is_dir() else 0o666)
    (rt / "apps" / "server" / "dist" / "platform-assets").chmod(0o777)
    stdin = "".join(json.dumps(m) + "\n" for m in _INIT)
    spoof = "data:text/javascript,Object.defineProperty(process,'platform',{value:'win32'})"
    main = str(rt / "apps" / "server" / "dist" / "main.js")

    def tools(*pre: str) -> list[str]:
        proc = subprocess.Popen(["node", *pre, main, "--stdio", "--no-http"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        out = ""
        try:
            proc.stdin.write(stdin)
            proc.stdin.flush()
            import time

            deadline = time.time() + 20
            while time.time() < deadline and '"id":2' not in out and proc.poll() is None:
                line = proc.stdout.readline()
                out += line
        finally:
            proc.kill()
            proc.wait()
        for line in out.splitlines():
            if '"id":2' in line:
                return [t["name"] for t in json.loads(line)["result"]["tools"]]
        return []

    assert "calculator_percentage" in tools("--import", spoof)
    assert tools() == []  # POSIX keeps the upstream permission check


def test_empty_env_key_does_not_hide_key_saved_in_settings(tmp_path, mock_llm):
    """HF01 MA-P07: an empty NVIDIA_API_KEY in the environment must not hide the key saved in Settings."""
    import urllib.request

    data = tmp_path / "data"
    data.mkdir(parents=True)
    (data / "settings.json").write_text(json.dumps({"version": 1, "env": {"NVIDIA_API_KEY": "saved-not-a-secret"}}))
    b = start_real(tmp_path, mock_llm, "general", {"NVIDIA_API_KEY": ""})
    try:
        h = json.load(urllib.request.urlopen(b.url + "/healthz"))
        assert "NVIDIA_API_KEY" in h["settings_file"]["stored_keys"]
        nv = [p for p in h["providers"] if p["name"] == "nvidia"][0]
        assert nv["api_key"] == "set"
    finally:
        stop(b)


@pytest.mark.mcpilot
@pytest.mark.skipif(not (MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file()),
                    reason="MCPILOT_HOME with a built MCPilot0001 is required")
def test_broken_mcpilot_module_cause_reaches_settings_screen(tmp_path, mock_llm):
    """rc.5 (WO-MA-R10-MCP-P0-DIAG-01 P1): a MCPilot copy that lost one module file (diag scenario s1).

    The probe error names exit 78 and Fatal INVALID_ARTIFACT_HASH, and the Settings > MCP component renders
    that cause and the plain-language hint from the real API payload.
    """
    import json as _json
    import shutil as _sh

    home = tmp_path / "mcpilot copy"
    _sh.copytree(MCPILOT, home)
    victim = next((home / "apps/server/dist/platform-assets/modules").glob("calculator-*/index.mjs"))
    victim.unlink()
    b = start_real(tmp_path / "be", mock_llm, "reference-mcp", {"MCPILOT_HOME": str(home), "NVIDIA_API_KEY": ""})
    try:
        with b.client() as c:
            probe = _wait_probe(c)
            srv = probe["servers"]["mcpilot"]
            assert probe["state"] == "failed" and not srv["connected"], probe
            assert srv["error"].endswith("(server exit 78, Fatal: INVALID_ARTIFACT_HASH)"), srv["error"]
            d = srv["diagnosis"]
            assert d["exit_code"] == 78 and d["fatal"] == "INVALID_ARTIFACT_HASH" and d["runtime_version"].startswith("v"), d
            warnings = c.get("/v1/profiles").json()["warnings"]
            if (ROOT / "runtime/mcpilot/apps/server/dist/main.js").is_file() and Path(MCPILOT) == ROOT / "runtime/mcpilot":
                assert any("instead of the bundled runtime" in w for w in warnings), warnings  # P2-A
    finally:
        stop(b)
    web = ROOT / "apps" / "web"
    if not (web / "node_modules" / ".bin").is_dir() or not _sh.which("node"):
        pytest.skip("apps/web dependencies (npm ci) and node are required for the render check")
    out = web / "node_modules" / ".cache" / "mcp-render"  # inside apps/web so react-dom resolves from node_modules
    subprocess.run(["npx", "vite", "build", "--ssr", "tests/mcp-render.tsx", "--outDir", str(out), "--emptyOutDir",
                    "--logLevel", "error"], cwd=web, check=True, timeout=300)
    js = out / "mcp-render.js"
    js.rename(out / "mcp-render.mjs")
    payload = tmp_path / "srv.json"
    payload.write_text(_json.dumps(srv), encoding="utf-8")
    html = subprocess.run(["node", str(out / "mcp-render.mjs"), str(payload)], capture_output=True, text=True,
                          timeout=60, check=True).stdout
    assert 'data-testid="mcp-server-diagnosis"' in html and 'data-fatal="INVALID_ARTIFACT_HASH"' in html, html
    assert "exit_code: 78" in html and "fatal: INVALID_ARTIFACT_HASH" in html and "node: v" in html, html
    assert "MCPilot 모듈 파일이 없거나 바뀌었습니다" in html, html  # hint (ko-KR source text)
