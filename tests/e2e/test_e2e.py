"""Phase 02 product E2E (WO-MA-R10-0001 §4 E2E-01..12) against the REAL backend (sole runtime = ported CHAI).

Deterministic runtime checks only: the LLM is the scripted mock (tests/fixtures/mock_llm.py), so these
prove the runtime paths (streaming, tool dispatch, MCP, persistence, cancel, recovery, permissions),
NOT the model's judgement. Live judgement / multi-step success rate is tests/e2e/test_live.py (BLOCKED
without a provider key). MCP scenarios need a built MCPilot0001 (MCPILOT_HOME, or the bundled runtime/mcpilot).
"""
from __future__ import annotations

import json
import shutil
import os
import subprocess
import threading
import time
from pathlib import Path

import pytest
from conftest import MCPILOT_HOME, ROOT, free_port, sse_events, start_real, wait_http

MCPILOT = MCPILOT_HOME
HAS_MCPILOT = bool(MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file())
needs_mcpilot = pytest.mark.skipif(not HAS_MCPILOT, reason="MCPILOT_HOME with a built MCPilot0001 is required")


def stop(b) -> None:
    b.proc.terminate()
    b.proc.wait(20)


def text_of(ev) -> str:
    return "".join(e.get("delta", "") for e in ev if e["type"] == "message.delta")


def of(ev, kind):
    return [e for e in ev if e["type"] == kind]


def last_tools(log: Path) -> dict:
    """Tool definitions (name -> parameter names) the engine offered to the LLM on its latest request."""
    lines = [json.loads(x) for x in log.read_text().splitlines() if x.strip()]
    return lines[-1].get("tool_params", {}) if lines else {}


def run(c, message, **kw):
    return sse_events(c, "/v1/runs", {"message": message, **kw})


E2E_MCP_PROFILE = """schema: micro-agent-profile/v1
id: e2e-mcp
name: E2E MCP
modules: {attachments: true, artifacts: true, sessions: true, mcp: true}
tools:
  allow: [write_todos, read_file, calc, word_count, write_file, "mcpa_*", "mcpb_*"]
  approval_required: [write_file]
mcp:
  servers:
    mcpa:
      transport: stdio
      command: node
      args: ["${MCPILOT_HOME}/apps/server/dist/main.js", "--stdio", "--no-http"]
security: {shell: false, filesystem: none, allow_settings_edit: true}
"""


@pytest.fixture(scope="module")
def mcp_backend(tmp_path_factory, mock_llm):
    if not HAS_MCPILOT:
        pytest.skip("MCPILOT_HOME with a built MCPilot0001 is required")
    tmp = tmp_path_factory.mktemp("e2e-mcp")
    prof = tmp / "e2e-mcp"
    prof.mkdir()
    (prof / "profile.yaml").write_text(E2E_MCP_PROFILE)
    b = start_real(tmp / "be", mock_llm, str(prof), {"MCPILOT_HOME": MCPILOT})
    yield b
    stop(b)


@pytest.fixture(scope="module")
def mcpilot_http():
    if not HAS_MCPILOT:
        pytest.skip("MCPILOT_HOME with a built MCPilot0001 is required")
    port = free_port()
    srv = subprocess.Popen(["node", str(Path(MCPILOT, "apps/server/dist/main.js"))],
                           env={**os.environ, "MCPILOT_PORT": str(port)},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    wait_http(f"http://127.0.0.1:{port}/healthz", srv, 30)
    yield f"http://127.0.0.1:{port}/mcp"
    srv.terminate()
    srv.wait(10)


# E2E-01 ----------------------------------------------------------------------------------------------
def test_e2e_01_general_conversation(real_backend):
    with real_backend.client() as c:
        ev = run(c, "안녕하세요, 자기소개 부탁해요")
        assert ev[0]["type"] == "run.start" and ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed"
        assert len(of(ev, "message.delta")) >= 2, "answer must stream in more than one delta"
        assert text_of(ev).startswith("ECHO: 안녕하세요")
        state = c.get(f"/v1/threads/{ev[0]['thread_id']}").json()
        assert [m["role"] for m in state["messages"]][-2:] == ["user", "assistant"]


# E2E-02 ----------------------------------------------------------------------------------------------
def test_e2e_02_multi_turn_context(real_backend):
    with real_backend.client() as c:
        tid = run(c, "first fact alpha")[0]["thread_id"]
        run(c, "second fact beta", thread_id=tid)
        ev = run(c, "RECALL", thread_id=tid)
    said = text_of(ev)
    assert "first fact alpha" in said and "second fact beta" in said, said


# E2E-03 ----------------------------------------------------------------------------------------------
def test_e2e_03_multi_tool_multi_step(real_backend):
    steps = [["calc", {"expression": "1234*5678"}], ["word_count", {"text": "one two three four"}]]
    with real_backend.client() as c:
        ev = run(c, "STEPS " + json.dumps(steps))
    calls = [e["name"] for e in of(ev, "tool.call")]
    results = of(ev, "tool.result")
    assert calls == ["calc", "word_count"], calls
    assert [r["status"] for r in results] == ["success", "success"]
    assert ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed"
    final = text_of(ev)
    assert "7006652" in final and "words=4" in final, final


# E2E-04 ----------------------------------------------------------------------------------------------
@needs_mcpilot
def test_e2e_04_mcp_connect_and_discovery(mcp_backend, mock_llm):
    with mcp_backend.client() as c:
        view = c.get("/v1/mcp").json()
        assert "mcpa" in json.dumps(view)
        run(c, "list your tools")
        offered = last_tools(mock_llm["log"])
        mcp_tools = {k: v for k, v in offered.items() if k.startswith("mcpa_")}
        assert {"mcpa_calculator_add", "mcpa_calculator_divide", "mcpa_text_transform"} <= set(mcp_tools), offered
        assert mcp_tools["mcpa_calculator_add"] == ["a", "b"], "MCP input schema must reach the model unchanged"
        ev = run(c, 'CALL mcpa_calculator_add {"a": 2, "b": 40}')
        res = of(ev, "tool.result")
        assert res and res[0]["status"] == "success" and "42" in res[0]["content_head"], res


# E2E-05 ----------------------------------------------------------------------------------------------
@needs_mcpilot
def test_e2e_05_mcp_catalogue_refresh(mcp_backend, mcpilot_http, mock_llm):
    with mcp_backend.client() as c:
        run(c, "before")
        assert not any(k.startswith("mcpb_") for k in last_tools(mock_llm["log"]))
        r = c.put("/v1/mcp/servers/mcpb", json={"transport": "streamable_http", "url": mcpilot_http})
        assert r.status_code == 200 and r.json()["applied"] == "next-run", r.text
        run(c, "after add")
        assert "mcpb_calculator_add" in last_tools(mock_llm["log"])
        ev = run(c, 'CALL mcpb_text_transform {"text": "micro agent", "mode": "upper"}')
        res = of(ev, "tool.result")
        assert res and res[0]["status"] == "success" and "MICRO AGENT" in res[0]["content_head"], res
        assert c.delete("/v1/mcp/servers/mcpb").status_code == 200
        assert c.post("/v1/mcp/refresh").json()["refreshed"] is True
        run(c, "after remove")
        offered = last_tools(mock_llm["log"])
        assert not any(k.startswith("mcpb_") for k in offered) and "mcpa_calculator_add" in offered


# E2E-06 ----------------------------------------------------------------------------------------------
def test_e2e_06_attachment_analysis(real_backend):
    att = {"name": "notes.txt", "mime": "text/plain", "data": "quarterly revenue rose 12 percent"}
    with real_backend.client() as c:
        ev = run(c, 'CALL read_file {"file_path": "/uploads/notes.txt"}', attachments=[att])
    res = of(ev, "tool.result")
    assert res and res[0]["status"] == "success" and "revenue rose 12" in res[0]["content_head"], res
    assert "revenue rose 12" in text_of(ev)


# E2E-07 ----------------------------------------------------------------------------------------------
def test_e2e_07_artifact_create_and_download(real_backend):
    steps = [["read_file", {"file_path": "/uploads/in.csv"}],
             ["write_file", {"file_path": "/summary.md", "content": "# Summary\nrows: 2\n"}]]
    att = {"name": "in.csv", "mime": "text/csv", "data": "a,b\n1,2\n"}
    with real_backend.client() as c:
        ev = run(c, "STEPS " + json.dumps(steps), attachments=[att])
        assert of(ev, "tool.approval.required") and ev[-1]["status"] == "interrupted"
        tid = ev[0]["thread_id"]
        ev2 = sse_events(c, f"/v1/threads/{tid}/resume", {"decisions": [{"type": "approve"}]})
        assert ev2[-1]["type"] == "run.end" and ev2[-1]["status"] == "completed"
        paths = {f["path"] for f in c.get(f"/v1/threads/{tid}/files").json()["files"]}
        assert "/summary.md" in paths
        dl = c.get(f"/v1/threads/{tid}/files/summary.md")
        assert dl.status_code == 200 and dl.text == "# Summary\nrows: 2\n"
        assert "attachment" in dl.headers.get("content-disposition", "")


# E2E-08 ----------------------------------------------------------------------------------------------
def test_e2e_08_cancel_then_continue(real_backend):
    out = {}
    tid = "e2e-cancel"
    with real_backend.client() as c:
        t = threading.Thread(target=lambda: out.setdefault("ev", run(c, "SLOW 80", thread_id=tid)))
        started = time.time()
        t.start()
        time.sleep(1.5)
        with real_backend.client() as c2:
            assert c2.post(f"/v1/threads/{tid}/cancel").json()["cancelled"] is True
        t.join(30)
        assert time.time() - started < 12, "cancel must stop the 16 s stream early"
        assert out["ev"][-1]["type"] == "run.error" and out["ev"][-1]["code"] == "Cancelled"
        again = run(c, "after cancel", thread_id=tid)
        assert again[-1]["type"] == "run.end" and again[-1]["status"] == "completed"


# E2E-09 ----------------------------------------------------------------------------------------------
def test_e2e_09_tool_failure_and_recovery(real_backend):
    with real_backend.client() as c:
        ev = run(c, 'CALL calc {"wrong_arg": "1/0"}')   # schema violation -> the tool fails
        res = of(ev, "tool.result")
        assert res and res[0]["status"] == "error", res
        assert ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed", "run must recover from a tool error"
        assert text_of(ev).startswith("RESULT:")
        ok = run(c, 'CALL calc {"expression": "2+2"}', thread_id=ev[0]["thread_id"])
        assert of(ok, "tool.result")[0]["status"] == "success" and "4" in of(ok, "tool.result")[0]["content_head"]


@needs_mcpilot
def test_e2e_09b_mcp_tool_failure_and_recovery(mcp_backend):
    with mcp_backend.client() as c:
        ev = run(c, 'CALL mcpa_calculator_divide {"a": 1, "b": 0}')
        res = of(ev, "tool.result")
        assert res and res[0]["status"] == "error", res
        assert ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed"
        ok = run(c, 'CALL mcpa_calculator_divide {"a": 9, "b": 3}', thread_id=ev[0]["thread_id"])
        assert of(ok, "tool.result")[0]["status"] == "success"


# E2E-10 ----------------------------------------------------------------------------------------------
def test_e2e_10_session_restore_after_restart(tmp_path, mock_llm):
    """Only for a profile that turns sessions on; the bundled ones never save a conversation."""
    prof = tmp_path / "keeps-sessions"
    shutil.copytree(ROOT / "profiles" / "general", prof)
    text = (prof / "profile.yaml").read_text(encoding="utf-8")
    assert "sessions: false" in text
    (prof / "profile.yaml").write_text(text.replace("sessions: false", "sessions: true"), encoding="utf-8")
    b = start_real(tmp_path, mock_llm, str(prof))
    try:
        with b.client() as c:
            tid = run(c, "remember kiwi")[0]["thread_id"]
            run(c, "remember mango", thread_id=tid)
            pending = run(c, 'CALL write_file {"file_path": "/kept.md", "content": "kept"}')
            ptid = pending[0]["thread_id"]
            assert pending[-1]["status"] == "interrupted"
    finally:
        stop(b)
    b = start_real(tmp_path, mock_llm, str(prof))   # same data dir, new process
    try:
        with b.client() as c:
            assert tid in {s["thread_id"] for s in c.get("/v1/sessions").json()["sessions"]}
            texts = [p.get("text", "") for m in c.get(f"/v1/threads/{tid}").json()["messages"] for p in m["parts"]]
            assert any("remember kiwi" in t for t in texts) and any("remember mango" in t for t in texts)
            said = text_of(run(c, "RECALL", thread_id=tid))
            assert "remember kiwi" in said and "remember mango" in said, said
            assert c.get(f"/v1/threads/{ptid}").json()["pending"], "pending approval must survive a restart"
            ev = sse_events(c, f"/v1/threads/{ptid}/resume", {"decisions": [{"type": "approve"}]})
            assert ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed"
            assert c.get(f"/v1/threads/{ptid}/files/kept.md").text == "kept"
    finally:
        stop(b)


# E2E-11 ----------------------------------------------------------------------------------------------
def test_e2e_11_disallowed_tool_blocked(real_backend, mock_llm):
    with real_backend.client() as c:
        ev = run(c, 'CALL execute {"command": "echo pwned"}')
        res = of(ev, "tool.result")
        assert res and res[0]["status"] == "error" and "pwned" not in res[0]["content_head"]
        assert "execute" not in last_tools(mock_llm["log"])
        ev = run(c, 'CALL read_file {"file_path": "/../../../../etc/passwd"}')
        assert "root:" not in json.dumps(ev), "filesystem scope must not reach the host"
        ev = run(c, 'CALL write_file {"file_path": "/x.md", "content": "x"}')
        tid = ev[0]["thread_id"]
        sse_events(c, f"/v1/threads/{tid}/resume", {"decisions": [{"type": "reject"}]})
        assert "/x.md" not in {f["path"] for f in c.get(f"/v1/threads/{tid}/files").json()["files"]}


# E2E-12 ----------------------------------------------------------------------------------------------
def test_e2e_12_provider_error(real_backend):
    with real_backend.client() as c:
        ev = run(c, "FAIL")
        assert ev[-1]["type"] == "run.error" and ev[-1]["message"]
        assert "test-not-a-secret" not in json.dumps(ev)
        ok = run(c, "after failure", thread_id=ev[0]["thread_id"])
        assert ok[-1]["type"] == "run.end" and ok[-1]["status"] == "completed"


def test_e2e_12b_provider_unreachable(tmp_path, mock_llm):
    dead = {"url": f"http://127.0.0.1:{free_port()}/v1"}
    b = start_real(tmp_path, dead)
    try:
        with b.client() as c:
            ev = run(c, "hello")
            assert ev[-1]["type"] == "run.error", ev[-1]
            assert "test-not-a-secret" not in json.dumps(ev)
            assert c.get("/healthz").status_code == 200, "backend must stay up after a provider failure"
    finally:
        stop(b)
