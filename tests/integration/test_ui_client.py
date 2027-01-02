"""Mock UI E2E (GATE 01): the web UI's own client modules (assistant-ui adapter, approval store, history,
artifacts, cancel) driven in Node against the MOCK backend and the REAL backend. No browser rendering."""
from __future__ import annotations

import json
import shutil
import subprocess

import pytest
from conftest import ROOT

WEB = ROOT / "apps" / "web"


@pytest.fixture(scope="module")
def bundle(tmp_path_factory):
    if not (WEB / "node_modules" / ".bin").is_dir() or not shutil.which("node"):
        pytest.skip("apps/web dependencies (npm ci) and node are required")
    out = tmp_path_factory.mktemp("uiclient")
    subprocess.run(["npx", "vite", "build", "--ssr", "tests/client-e2e.ts", "--outDir", str(out), "--emptyOutDir",
                    "--logLevel", "error"], cwd=WEB, check=True, timeout=300, shell=False)
    js = out / "client-e2e.js"
    mjs = out / "client-e2e.mjs"
    js.rename(mjs)
    # Vite SSR externalizes @hd2lab/chai-web; expose apps/web/node_modules for Node ESM resolution.
    (out / "node_modules").symlink_to(WEB / "node_modules", target_is_directory=True)
    return mjs


@pytest.mark.parametrize("kind", ["mock", "real"])
def test_ui_client_flow(bundle, kind, request):
    backend = request.getfixturevalue(f"{kind}_backend")
    p = subprocess.run(["node", str(bundle), backend.url, kind], capture_output=True, text=True, timeout=180)
    checks = [json.loads(line) for line in p.stdout.splitlines() if line.startswith("{")]
    assert p.returncode == 0 and checks and checks[-1]["check"] == "done", (p.stdout[-2000:], p.stderr[-2000:])
