"""Live-provider E2E (WO-MA-R10-0001 §4 Phase 02 "필수 Live Execution", QA-03).

Runs only when NVIDIA_API_KEY is in the environment (an already approved provider; set as a CI secret or
a local env var). Never prints the key. Without a key every test here is SKIPPED, which the QA report
records as BLOCKED: mock results are never counted as live.

Optional env: NVIDIA_BASE_URL, NVIDIA_MODEL (default: the profile's provider.base_url/model; an internal
OpenAI-compatible endpoint works the same way),
LIVE_TRIALS (default 3), LIVE_EVIDENCE (path for a JSON evidence file).
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

import pytest
from conftest import MCPILOT_HOME, ROOT, base_env, free_port, sse_events, wait_http

KEY = os.environ.get("NVIDIA_API_KEY", "").strip()
MCPILOT = MCPILOT_HOME  # explicit MCPILOT_HOME or the bundled runtime/mcpilot
pytestmark = [pytest.mark.live, pytest.mark.skipif(not KEY, reason="BLOCKED: no live provider key (NVIDIA_API_KEY)")]
_PROFILE_PROVIDER = __import__("yaml").safe_load((ROOT / "profiles" / "general" / "profile.yaml").read_text(encoding="utf-8"))["provider"]
EVIDENCE: dict = {"provider": "nvidia", "model": os.environ.get("NVIDIA_MODEL") or _PROFILE_PROVIDER.get("model"),
                  "base_url_set": bool(os.environ.get("NVIDIA_BASE_URL")), "results": []}


def start_live(tmp: Path, profile: str = "general") -> tuple[subprocess.Popen, str]:
    tmp.mkdir(parents=True, exist_ok=True)
    port = free_port()
    env = {**base_env(tmp), "MICRO_DATA_DIR": str(tmp / "data"), "NVIDIA_API_KEY": KEY}
    for k in ("NVIDIA_BASE_URL", "NVIDIA_MODEL", "MCPILOT_HOME"):
        if os.environ.get(k):
            env[k] = os.environ[k]
    proc = subprocess.Popen([sys.executable, "-m", "micro_backend", "serve", "--profile", profile, "--port",
                             str(port), "--no-web", "--log-level", "warning"], env=env, cwd=str(ROOT),
                            stdout=(tmp / "live.log").open("wb"), stderr=subprocess.STDOUT)
    wait_http(f"http://127.0.0.1:{port}/healthz", proc, 90)
    return proc, f"http://127.0.0.1:{port}"


@pytest.fixture(scope="module", autouse=True)
def write_evidence():
    yield
    out = os.environ.get("LIVE_EVIDENCE")
    if out:
        Path(out).write_text(json.dumps(EVIDENCE, indent=2, ensure_ascii=False), encoding="utf-8")


def live_run(url: str, message: str, **kw) -> tuple[list[dict], float]:
    import httpx

    t0 = time.monotonic()
    with httpx.Client(base_url=url, timeout=httpx.Timeout(300, connect=10)) as c:
        ev = sse_events(c, "/v1/runs", {"message": message, **kw})
    return ev, time.monotonic() - t0


def summarize(name: str, ev: list[dict], secs: float, ok: bool) -> dict:
    end = ev[-1]
    row = {"scenario": name, "ok": ok, "seconds": round(secs, 2), "final": end["type"],
           "status": end.get("status") or end.get("code"),
           "tool_calls": [e["name"] for e in ev if e["type"] == "tool.call"],
           "usage": end.get("usage")}   # provider-reported only; never synthesised
    EVIDENCE["results"].append(row)
    return row


def answer(ev):
    return "".join(e.get("delta", "") for e in ev if e["type"] == "message.delta")


def test_live_01_conversation_and_context(tmp_path):
    proc, url = start_live(tmp_path)
    try:
        ev, s = live_run(url, "내 이름은 미르야. 짧게 인사해 줘.")
        ev2, s2 = live_run(url, "내 이름이 뭐였지? 이름만 답해.", thread_id=ev[0]["thread_id"])
        ok = ev2[-1]["type"] == "run.end" and "미르" in answer(ev2)
        summarize("live_multi_turn", ev2, s + s2, ok)
        assert ok, answer(ev2)
    finally:
        proc.terminate()
        proc.wait(20)


def test_live_02_multi_step_tools_success_rate(tmp_path):
    trials = int(os.environ.get("LIVE_TRIALS", "3"))
    proc, url = start_live(tmp_path)
    ok_count = 0
    try:
        for i in range(trials):
            ev, s = live_run(url, "calc 도구로 1234*5678을 계산하고, word_count 도구로 'one two three four'의 "
                                  "단어 수를 센 다음 두 결과를 한 줄로 알려줘.")
            calls = {e["name"] for e in ev if e["type"] == "tool.call"}
            text = answer(ev).replace(",", "")
            ok = ev[-1]["type"] == "run.end" and {"calc", "word_count"} <= calls and "7006652" in text \
                and re.search(r"\b4\b|four|네", text) is not None
            ok_count += ok
            summarize(f"live_multi_step_{i + 1}", ev, s, ok)
    finally:
        proc.terminate()
        proc.wait(20)
    EVIDENCE["multi_step_success_rate"] = f"{ok_count}/{trials}"
    assert ok_count * 3 >= trials * 2, f"multi-step success {ok_count}/{trials}"


@pytest.mark.skipif(not (MCPILOT and Path(MCPILOT, "apps/server/dist/main.js").is_file()),
                    reason="no built MCPilot0001 (MCPILOT_HOME or runtime/mcpilot)")
def test_live_03_mcpilot_tool(tmp_path):
    proc, url = start_live(tmp_path, "reference-mcp")
    try:
        ev, s = live_run(url, "1250의 18%는 얼마야? 도구로 계산해서 숫자로 답해.")
        calls = [e["name"] for e in ev if e["type"] == "tool.call"]
        ok = ev[-1]["type"] == "run.end" and any(c.startswith("mcpilot_calculator") for c in calls) \
            and "225" in answer(ev)
        summarize("live_mcpilot", ev, s, ok)
        assert ok, (calls, answer(ev))
    finally:
        proc.terminate()
        proc.wait(20)
