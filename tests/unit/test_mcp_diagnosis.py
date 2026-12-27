"""rc.5 (WO-MA-R10-MCP-P0-DIAG-01 P1/P3): the cause of a failed stdio MCP server is captured and shown.

Fault injection mirrors the diagnostic scenarios s1/s2 (MCPilot exits 78 with Fatal INVALID_ARTIFACT_HASH)
and s3 (a launch the OS refuses) without needing a broken Windows bundle.
"""
from __future__ import annotations

import asyncio
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "apps" / "backend"))
from micro_backend.engine import mcp  # noqa: E402

FATAL_SERVER = "import sys; sys.stderr.write('Fatal: INVALID_ARTIFACT_HASH\\n'); sys.exit(78)"
QUIET_SERVER = "import sys, time; sys.stderr.write('ready\\n'); sys.stderr.flush(); time.sleep(60)"


def _cfg(code: str, **extra) -> dict:
    return {"transport": "stdio", "command": sys.executable, "args": ["-c", code], **extra}


def test_diagnosis_reports_exit_code_and_fatal_code():
    d = mcp.diagnose_stdio(_cfg(FATAL_SERVER))
    assert d["exit_code"] == 78 and d["fatal"] == "INVALID_ARTIFACT_HASH", d
    assert "Fatal: INVALID_ARTIFACT_HASH" in d["stderr_tail"] and not d["still_running"], d
    assert mcp.diagnosis_summary(d) == "server exit 78, Fatal: INVALID_ARTIFACT_HASH"


def test_diagnosis_passes_server_env_and_cwd(tmp_path):
    code = "import os, sys; sys.stderr.write(os.environ['DIAG_X'] + ' ' + os.getcwd()); sys.exit(3)"
    d = mcp.diagnose_stdio(_cfg(code, env={"DIAG_X": "seen"}, cwd=str(tmp_path)))
    assert d["exit_code"] == 3 and d["stderr_tail"].startswith("seen "), d
    assert mcp.diagnosis_summary(d).startswith("server exit 3, stderr: seen "), d


def test_diagnosis_stops_a_server_that_stays_up():
    d = mcp.diagnose_stdio(_cfg(QUIET_SERVER), wait_s=1.5)
    assert d["still_running"] and d["exit_code"] is None and d["stderr_tail"] == "ready", d
    assert mcp.diagnosis_summary(d) == "server starts and stays up when run alone; stderr: ready"


def test_diagnosis_reports_a_launch_the_os_refuses(tmp_path):
    fake = tmp_path / "not-a-program.exe"
    fake.write_text("x", encoding="utf-8")
    d = mcp.diagnose_stdio({"transport": "stdio", "command": str(fake), "args": []})
    assert d["launch_error"] and d["exit_code"] is None, d
    assert mcp.diagnosis_summary(d).startswith("server could not start: "), d


def test_remote_servers_are_not_diagnosed():
    assert mcp.diagnose_stdio({"transport": "streamable_http", "url": "http://127.0.0.1:1/mcp"}) is None
    assert mcp.diagnosis_summary(None) == ""


@pytest.mark.skipif(not shutil.which("node"), reason="node not on PATH")
def test_node_version_is_recorded():
    d = mcp.diagnose_stdio({"transport": "stdio", "command": shutil.which("node"),
                            "args": ["-e", "process.stderr.write('Fatal: STARTUP_FAILED\\n'); process.exit(78)"]})
    assert d["fatal"] == "STARTUP_FAILED" and d["runtime_version"].startswith("v"), d


def test_probe_error_carries_the_cause():
    """The probe error the Settings > MCP screen shows names the exit code and the Fatal code."""
    r = asyncio.run(mcp.probe_one("broken", _cfg(FATAL_SERVER)))
    assert not r["connected"], r
    assert "(server exit 78, Fatal: INVALID_ARTIFACT_HASH)" in r["error"], r["error"]
    assert r["diagnosis"]["fatal"] == "INVALID_ARTIFACT_HASH", r


# ------------------------------------------------------------------ P3: bundle integrity warning

sys.path.insert(0, str(ROOT / "apps" / "backend"))
BUNDLED = ROOT / "runtime" / "mcpilot"
needs_bundle = pytest.mark.skipif(not (BUNDLED / "apps/server/dist/platform-assets/catalog.json").is_file(),
                                  reason="bundled runtime/mcpilot not built")


def _check(home: Path) -> list[str]:
    from micro_backend.app import _check_bundled_mcpilot

    prof = SimpleNamespace(warnings=[])
    _check_bundled_mcpilot(str(home), {"MCPILOT_HOME": str(home)}, prof)
    return prof.warnings


@needs_bundle
def test_complete_bundle_has_no_warning(tmp_path):
    home = tmp_path / "mcpilot"
    shutil.copytree(BUNDLED, home)
    assert _check(home) == []


@needs_bundle
def test_missing_module_file_is_reported(tmp_path):
    home = tmp_path / "mcpilot"
    shutil.copytree(BUNDLED, home)
    removed = next((home / "apps/server/dist/platform-assets/modules").glob("calculator-*/index.mjs"))
    removed.unlink()
    w = _check(home)
    assert len(w) == 1 and "MCPILOT_HOME bundled runtime is incomplete" in w[0] and "calculator: index.mjs missing" in w[0], w


@needs_bundle
def test_override_home_is_not_checked(tmp_path):
    from micro_backend.app import _check_bundled_mcpilot

    prof = SimpleNamespace(warnings=[])
    _check_bundled_mcpilot(str(tmp_path / "elsewhere"), {"MCPILOT_HOME": str(BUNDLED)}, prof)
    assert prof.warnings == []
