"""The product backend serves the compact web bundle (apps/web/dist) from the same origin as /v1."""
from __future__ import annotations

import re
import subprocess
import sys

import httpx
import pytest

from conftest import ROOT, base_env, free_port, wait_http

DIST = ROOT / "apps" / "web" / "dist"
pytestmark = pytest.mark.skipif(not (DIST / "index.html").is_file(), reason="web bundle not built (npm run build)")


def test_backend_serves_web_bundle(tmp_path, mock_llm):
    port = free_port()
    env = {**base_env(tmp_path), "MICRO_DATA_DIR": str(tmp_path / "data"), "NVIDIA_BASE_URL": mock_llm["url"],
           "NVIDIA_MODEL": "mock-model", "NVIDIA_API_KEY": "test-not-a-secret"}
    proc = subprocess.Popen([sys.executable, "-m", "micro_backend", "serve", "--profile", "general", "--port", str(port),
                             "--log-level", "warning"], env=env, cwd=str(ROOT),
                            stdout=(tmp_path / "be.log").open("wb"), stderr=subprocess.STDOUT)
    try:
        base = f"http://127.0.0.1:{port}"
        wait_http(f"{base}/healthz", proc, 90)
        with httpx.Client(base_url=base, timeout=20) as c:
            index = c.get("/")
            assert index.status_code == 200 and "text/html" in index.headers["content-type"]
            assert "<title>Micro Agent</title>" in index.text
            assets = re.findall(r'(?:src|href)="(/assets/[^"]+)"', index.text)
            assert any(a.endswith(".js") for a in assets) and any(a.endswith(".css") for a in assets)
            for a in assets:
                r = c.get(a)
                assert r.status_code == 200 and len(r.content) > 1000, a
            js = next(c.get(a).text for a in assets if a.endswith(".js"))
            # vendored CHAI adapter talks only to the contract endpoints (same origin, no hard-coded host)
            assert "/v1/runs" in js and "/v1/profile" in js
            assert "http://127.0.0.1:8787" not in js
            # API still answers next to the bundle
            assert c.get("/v1/capabilities").json()["active_profile"] == "general"
    finally:
        proc.terminate()
        proc.wait(20)
