"""Unit tests: Agent Profile manager, tool policy, lineage (no network, no engine run)."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import micro_profile as mp
import pytest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "packages" / "common-engine"))
from chai_host.micro_policy import allowlisted  # noqa: E402

BASE = "schema: micro-agent-profile/v1\nid: t1\nname: T\n"


@pytest.mark.parametrize("pid", ["general", "reference-mcp"])
def test_reference_profiles_valid(pid, tmp_path):
    p = mp.load(ROOT / "profiles" / pid)
    env = mp.to_env(p, tmp_path, {"MCPILOT_HOME": "/opt/mcpilot"})
    allow = tuple(env["MICRO_TOOL_ALLOWLIST"].split(","))
    assert not allowlisted("execute", allow)
    assert not allowlisted("task", allow)
    assert Path(env["MICRO_SYSTEM_PROMPT_FILE"]).read_text().strip()


def test_general_tools(tmp_path):
    allow = tuple(mp.to_env(mp.load(ROOT / "profiles/general"), tmp_path, {})["MICRO_TOOL_ALLOWLIST"].split(","))
    assert allowlisted("calc", allow) and allowlisted("write_file", allow)
    assert not allowlisted("mcpilot_calculator_add", allow) and not allowlisted("recall", allow)


def test_reference_mcp_tools(tmp_path):
    env = mp.to_env(mp.load(ROOT / "profiles/reference-mcp"), tmp_path, {"MCPILOT_HOME": "/opt/m"})
    allow = tuple(env["MICRO_TOOL_ALLOWLIST"].split(","))
    assert allowlisted("mcpilot_calculator_add", allow)
    assert not allowlisted("write_file", allow) and not allowlisted("calc", allow)
    assert '"/opt/m/apps/server/dist/main.js"' in env["CHAI_MCP_SERVERS"]
    assert env["CHAI_MCP_INTERRUPT"] == "mcpilot_text_split"


def test_missing_env_skips_server(tmp_path):
    p = mp.load(ROOT / "profiles/reference-mcp")
    env = mp.to_env(p, tmp_path, {})
    assert env["CHAI_MCP_SERVERS"] == "" and p.warnings


def test_deny_wins():
    assert allowlisted("calc", ("*",)) and not allowlisted("execute", ("*", "!execute"))
    assert allowlisted("anything", None)


@pytest.mark.parametrize("extra, msg", [
    ("security: {shell: true}\n", "shell"),
    ("modules: {shell: true}\n", "additional"),
    ("tools: {allow: [execute]}\n", "not supported"),
    ("modules: {workspace: true}\nsecurity: {filesystem: none}\n", "conflicts"),
    ("bogus: 1\n", "additional"),
    ("modules: {mcp: true}\nmcp: {servers: {s1: {transport: stdio}}}\n", "needs command"),
    ("modules: {mcp: true}\nmcp: {servers: {s1: {transport: streamable_http, url: 'http://x', headers: {X-Api-Key: abc}}}}\n",
     "secret"),
])
def test_unsupported_or_unsafe_profiles_rejected(extra, msg):
    with pytest.raises(mp.ProfileError) as e:
        mp.parse(BASE + extra)
    assert msg in str(e.value).lower() or msg in str(e.value)


def test_secret_reference_allowed(tmp_path):
    p = mp.parse(BASE + "modules: {mcp: true}\nmcp: {servers: {s1: {transport: streamable_http, url: 'http://127.0.0.1:9/mcp',"
                 " headers: {Authorization: '${S1_TOKEN}'}}}}\n")
    env = mp.to_env(p, tmp_path, {"S1_TOKEN": "Bearer t"})
    assert "Bearer t" in env["CHAI_MCP_SERVERS"]


def test_provider_env_wins_over_profile(tmp_path):
    p = mp.load(ROOT / "profiles/general")
    assert mp.to_env(p, tmp_path, {})["CHAI_PROVIDER"] == "nvidia"
    assert "CHAI_PROVIDER" not in mp.to_env(p, tmp_path, {"CHAI_PROVIDER": "ollama"})


def test_export_import_roundtrip(tmp_path):
    blob = mp.export_zip(ROOT / "profiles/general")
    p = mp.import_zip(blob, tmp_path)
    assert p.id == "general" and (tmp_path / "general" / "system.md").is_file()
    with pytest.raises(mp.ProfileError):
        mp.import_zip(blob, tmp_path)


def test_import_rejects_traversal(tmp_path):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("profile.yaml", BASE)
        z.writestr("../evil.txt", "x")
    with pytest.raises(mp.ProfileError):
        mp.import_zip(buf.getvalue(), tmp_path)
    assert not (tmp_path.parent / "evil.txt").exists()


def test_lineage_verify_passes():
    r = subprocess.run([sys.executable, str(ROOT / "scripts/sync-upstream/lineage.py"), "verify"],
                       capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr
