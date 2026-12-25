"""Contract suite: the MOCK backend and the REAL backend must both satisfy packages/agent-contract."""
from __future__ import annotations

import threading
import time

import pytest
from conftest import sse_events
from contract import validate

PROMPTS = {
    "real": {"tool": 'CALL calc {"expression": "6*7"}',
             "approve": 'CALL write_file {"file_path": "/report.md", "content": "# report"}',
             "slow": "SLOW 60", "fail": "FAIL"},
    "mock": {"tool": "CALL calc", "approve": "APPROVE write", "slow": "SLOW", "fail": "FAIL"},
}


@pytest.fixture(params=["mock", "real"])
def backend(request):
    return request.getfixturevalue(f"{request.param}_backend")


def check_events(events: list[dict]) -> None:
    assert events, "no events"
    for e in events:
        assert validate("StreamEvent", e) == [], (e, validate("StreamEvent", e))
    assert events[0]["type"] == "run.start"
    assert events[-1]["type"] in ("run.end", "run.error")
    assert len({e["run_id"] for e in events}) == 1
    assert len({e["thread_id"] for e in events}) == 1


def text_of(events):
    return "".join(e.get("delta", "") for e in events if e["type"] == "message.delta")


def test_capabilities_and_profile(backend):
    with backend.client() as c:
        caps = c.get("/v1/capabilities").json()
        assert validate("Capability", caps) == []
        assert caps["modules"]["shell"] is False
        prof = c.get("/v1/profile").json()
        assert validate("AgentProfile", prof) == []
        assert validate("ProviderSettings", c.get("/v1/providers").json()) == []


def test_simple_run_streams_contract_events(backend):
    with backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": "hello micro"})
    check_events(ev)
    assert ev[-1]["type"] == "run.end" and ev[-1]["status"] == "completed"
    assert "ECHO" in text_of(ev)


def test_tool_call_and_result(backend):
    with backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": PROMPTS[backend.name]["tool"]})
    check_events(ev)
    kinds = [e["type"] for e in ev]
    assert "tool.call" in kinds and "tool.result" in kinds
    res = next(e for e in ev if e["type"] == "tool.result")
    assert "42" in res["content_head"]


def test_multi_turn_session_restore(backend):
    with backend.client() as c:
        first = sse_events(c, "/v1/runs", {"message": "turn one"})
        tid = first[0]["thread_id"]
        second = sse_events(c, "/v1/runs", {"message": "turn two", "thread_id": tid})
        assert second[0]["thread_id"] == tid
        state = c.get(f"/v1/threads/{tid}").json()
        assert validate("ThreadState", state) == []
        texts = [p.get("text", "") for m in state["messages"] for p in m["parts"]]
        assert any("turn one" in t for t in texts) and any("turn two" in t for t in texts)
        if backend.name == "real":  # the bundled profile saves no conversations; e2e_10 covers sessions: true
            assert c.get("/v1/sessions").status_code == 403
            return
        sessions = c.get("/v1/sessions").json()
        assert validate("SessionList", sessions) == []
        assert tid in {s["thread_id"] for s in sessions["sessions"]}


def test_approval_then_artifact_download(backend):
    with backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": PROMPTS[backend.name]["approve"]})
        check_events(ev)
        appr = [e for e in ev if e["type"] == "tool.approval.required"]
        assert appr and appr[0]["tools"][0]["name"] == "write_file"
        assert ev[-1]["status"] == "interrupted"
        tid = ev[0]["thread_id"]
        pending = c.get(f"/v1/threads/{tid}").json()["pending"]
        assert pending and validate("ApprovalRequest", pending[0]) == []
        body = {"decisions": [{"type": "approve"}]}
        assert validate("ResumeRequest", body) == []
        ev2 = sse_events(c, f"/v1/threads/{tid}/resume", body)
        check_events(ev2)
        assert ev2[-1]["type"] == "run.end" and ev2[-1]["status"] == "completed"
        files = c.get(f"/v1/threads/{tid}/files").json()
        assert validate("ArtifactList", files) == []
        assert "/report.md" in {f["path"] for f in files["files"]}
        dl = c.get(f"/v1/threads/{tid}/files/report.md")
        assert dl.status_code == 200 and dl.text == "# report"
        assert "attachment" in dl.headers.get("content-disposition", "")


def test_reject_does_not_execute(backend):
    with backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": PROMPTS[backend.name]["approve"]})
        tid = ev[0]["thread_id"]
        ev2 = sse_events(c, f"/v1/threads/{tid}/resume", {"decisions": [{"type": "reject"}]})
        check_events(ev2)
        files = c.get(f"/v1/threads/{tid}/files").json()["files"]
        assert "/report.md" not in {f["path"] for f in files}


def test_cancel(backend):
    result = {}
    with backend.client() as c:
        def run():
            result["events"] = sse_events(c, "/v1/runs", {"message": PROMPTS[backend.name]["slow"],
                                                          "thread_id": f"cancel-{backend.name}"})
        t = threading.Thread(target=run)
        t.start()
        time.sleep(1.5)
        with backend.client() as c2:
            r = c2.post(f"/v1/threads/cancel-{backend.name}/cancel").json()
        assert validate("Cancellation", r) == [] and r["cancelled"] is True
        t.join(30)
    check_events(result["events"])
    assert result["events"][-1]["type"] == "run.error" and result["events"][-1]["code"] == "Cancelled"


def test_provider_error_is_reported(backend):
    with backend.client() as c:
        ev = sse_events(c, "/v1/runs", {"message": PROMPTS[backend.name]["fail"]})
    check_events(ev)
    assert ev[-1]["type"] == "run.error"
    assert "test-not-a-secret" not in str(ev)


def test_invalid_request_rejected(backend):
    with backend.client() as c:
        assert c.post("/v1/runs", json={"message": ""}).status_code == 422


def test_profile_logo_endpoint(backend):
    with backend.client() as c:
        r = c.get("/v1/profile/logo")
        if backend.name == "mock":
            assert r.status_code == 404
        else:
            assert r.status_code == 200 and r.headers["content-type"].startswith("image/svg+xml")
            assert r.headers.get("x-content-type-options") == "nosniff"
            assert c.get("/v1/profile").json()["ui"]["locale"] == "ko-KR"
