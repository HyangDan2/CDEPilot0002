"""Shared fixtures: scripted mock LLM, the REAL backend (upstream engine) and the MOCK backend.

Both backends are started as real processes on loopback ports so the contract suite talks HTTP/SSE
exactly as the web UI does. The real backend talks to the scripted mock LLM (no API key, no network).
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "packages" / "agent-contract"))
sys.path.insert(0, str(ROOT / "packages" / "profile-manager"))
sys.path.insert(0, str(ROOT / "apps" / "backend"))
# A built MCPilot0001: MCPILOT_HOME, or the runtime the release bundles ship
# (`node packages/mcpilot-build/build.mjs runtime/mcpilot`).
BUNDLED_MCPILOT = ROOT / "runtime" / "mcpilot"
MCPILOT_HOME = os.environ.get("MCPILOT_HOME", "") or (
    str(BUNDLED_MCPILOT) if (BUNDLED_MCPILOT / "apps" / "server" / "dist" / "main.js").is_file() else "")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def wait_http(url: str, proc: subprocess.Popen, timeout: float = 60) -> None:
    end = time.time() + timeout
    while time.time() < end:
        if proc.poll() is not None:
            raise RuntimeError(f"process exited early ({proc.returncode}): {url}")
        try:
            if httpx.get(url, timeout=1).status_code < 500:
                return
        except httpx.HTTPError:
            time.sleep(0.2)
    raise TimeoutError(url)


def base_env(tmp: Path) -> dict:
    keep = {k: v for k, v in os.environ.items() if k in ("PATH", "SYSTEMROOT", "TEMP", "TMP", "LANG", "MCPILOT_HOME")}
    return {**keep, "HOME": str(tmp), "USERPROFILE": str(tmp), "PYTHONPATH": str(ROOT / "apps" / "backend"),
            "PYTHONUNBUFFERED": "1"}


@pytest.fixture(scope="session")
def mock_llm(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("llm")
    port = free_port()
    log = tmp / "requests.jsonl"
    proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fixtures" / "mock_llm.py"), "--port", str(port)],
                            env={**base_env(tmp), "MOCK_LLM_LOG": str(log)})
    wait_http(f"http://127.0.0.1:{port}/health", proc)
    yield {"url": f"http://127.0.0.1:{port}/v1", "log": log}
    proc.terminate()
    proc.wait(10)


class Backend:
    def __init__(self, name: str, url: str, proc: subprocess.Popen, data: Path | None, log: Path):
        self.name, self.url, self.proc, self.data, self.log = name, url, proc, data, log

    def client(self, **kw) -> httpx.Client:
        return httpx.Client(base_url=self.url, timeout=httpx.Timeout(120, connect=10), **kw)


def start_real(tmp: Path, mock_llm: dict, profile: str = "general", extra: dict | None = None) -> Backend:
    tmp.mkdir(parents=True, exist_ok=True)
    port = free_port()
    data = tmp / "data"
    env = {**base_env(tmp), "MICRO_DATA_DIR": str(data), "NVIDIA_BASE_URL": mock_llm["url"],
           "NVIDIA_MODEL": "mock-model", "NVIDIA_API_KEY": "test-not-a-secret", **(extra or {})}
    log = tmp / "backend.log"
    proc = subprocess.Popen([sys.executable, "-m", "micro_backend", "serve", "--profile", profile, "--port", str(port),
                             "--no-web", "--log-level", "warning"], env=env, cwd=str(ROOT),
                            stdout=log.open("wb"), stderr=subprocess.STDOUT)
    wait_http(f"http://127.0.0.1:{port}/healthz", proc, 90)
    return Backend("real", f"http://127.0.0.1:{port}", proc, data, log)


@pytest.fixture(scope="session")
def real_backend(tmp_path_factory, mock_llm):
    b = start_real(tmp_path_factory.mktemp("real"), mock_llm)
    yield b
    b.proc.terminate()
    b.proc.wait(20)


@pytest.fixture(scope="session")
def mock_backend(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("mockbe")
    port = free_port()
    log = tmp / "mock_backend.log"
    proc = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fixtures" / "mock_backend.py"), "--port", str(port)],
                            env=base_env(tmp), stdout=log.open("wb"), stderr=subprocess.STDOUT)
    wait_http(f"http://127.0.0.1:{port}/healthz", proc)
    yield Backend("mock", f"http://127.0.0.1:{port}", proc, None, log)
    proc.terminate()
    proc.wait(10)


def sse_events(client: httpx.Client, path: str, body: dict) -> list[dict]:
    out = []
    with client.stream("POST", path, json=body) as r:
        assert r.status_code == 200, r.read()
        assert r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out
