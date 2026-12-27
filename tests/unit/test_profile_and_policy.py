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


@pytest.mark.parametrize("pid", ["general", "reference-mcp", "office"])
def test_reference_profiles_valid(pid, tmp_path):
    p = mp.load(ROOT / "profiles" / pid)
    env = mp.to_env(p, tmp_path, {"MCPILOT_HOME": "/opt/mcpilot", "MICRO_NODE": "node"})
    allow = tuple(env["MICRO_TOOL_ALLOWLIST"].split(","))
    assert not allowlisted("execute", allow)
    assert not allowlisted("task", allow)
    assert Path(env["MICRO_SYSTEM_PROMPT_FILE"]).read_text().strip()


def test_general_tools(tmp_path):
    allow = tuple(mp.to_env(mp.load(ROOT / "profiles/general"), tmp_path, {})["MICRO_TOOL_ALLOWLIST"].split(","))
    assert allowlisted("calc", allow) and allowlisted("write_file", allow)
    assert not allowlisted("mcpilot_calculator_add", allow) and not allowlisted("recall", allow)


def test_reference_mcp_tools(tmp_path):
    env = mp.to_env(mp.load(ROOT / "profiles/reference-mcp"), tmp_path,
                    {"MCPILOT_HOME": "/opt/m", "MICRO_NODE": "/opt/node"})
    allow = tuple(env["MICRO_TOOL_ALLOWLIST"].split(","))
    assert allowlisted("mcpilot_calculator_add", allow)
    assert not allowlisted("write_file", allow) and not allowlisted("calc", allow)
    # attachments are on: text attachments in /uploads/ are read with read_file (UAT-07); no listing or search
    assert allowlisted("read_file", allow)
    assert not any(allowlisted(t, allow) for t in ("ls", "glob", "grep", "edit_file", "delete"))
    assert '"/opt/m/apps/server/dist/main.js"' in env["CHAI_MCP_SERVERS"]
    assert '"command": "/opt/node"' in env["CHAI_MCP_SERVERS"]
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


# --- Phase 03 branding / locale (contract 1.1.0) and QA-18 contract compatibility -----------------------
def write_profile(tmp_path, ui: str, files: dict | None = None) -> Path:
    d = tmp_path / "brand"
    d.mkdir(exist_ok=True)
    for name, body in (files or {}).items():
        (d / name).parent.mkdir(parents=True, exist_ok=True)
        (d / name).write_text(body)
    (d / "profile.yaml").write_text(BASE + ui)
    return d


def test_logo_and_locale_accepted(tmp_path):
    d = write_profile(tmp_path, "ui: {title: Acme Agent, locale: en-US, logo: assets/logo.svg}\n",
                      {"assets/logo.svg": "<svg xmlns='http://www.w3.org/2000/svg'/>"})
    p = mp.load(d)
    assert mp.logo_file(p) == (d / "assets/logo.svg").resolve()


@pytest.mark.parametrize("ui,files,msg", [
    ("ui: {logo: missing.svg}\n", {}, "inside the profile folder"),
    ("ui: {logo: ../outside.svg}\n", {}, "schema"),
    ("ui: {logo: logo.gif}\n", {"logo.gif": "x"}, "schema"),
    ("ui: {locale: fr-FR}\n", {}, "schema"),
    ("ui: {logo: big.png}\n", {"big.png": "x" * (300 * 1024)}, "larger than"),
])
def test_bad_branding_rejected(tmp_path, ui, files, msg):
    with pytest.raises(mp.ProfileError, match=msg):
        mp.load(write_profile(tmp_path, ui, files))


def test_contract_1_0_profiles_and_events_still_valid():
    """QA-18: 1.1.0 is additive; a 1.0.0-shaped profile and run request validate unchanged."""
    sys.path.insert(0, str(ROOT / "packages" / "agent-contract"))
    from contract import CONTRACT_VERSION, validate

    assert CONTRACT_VERSION == "1.2.0"
    v10_profile = {"schema": "micro-agent-profile/v1", "id": "old", "name": "Old",
                   "ui": {"title": "x", "density": "compact", "theme": "system", "suggestions": ["a"]}}
    assert validate("AgentProfile", v10_profile) == []
    assert validate("AgentRun", {"message": "hi", "thread_id": None, "attachments": []}) == []


def test_attachments_without_artifacts_allow_only_read_file(tmp_path):
    p = mp.parse(BASE + "modules: {attachments: true, artifacts: false}\n")
    allow = tuple(mp.to_env(p, tmp_path, {})["MICRO_TOOL_ALLOWLIST"].split(","))
    assert allowlisted("read_file", allow) and not allowlisted("ls", allow) and not allowlisted("write_file", allow)
    p = mp.parse(BASE + "modules: {attachments: false, artifacts: false}\n")
    allow = tuple(mp.to_env(p, tmp_path, {})["MICRO_TOOL_ALLOWLIST"].split(","))
    assert not allowlisted("read_file", allow)


def test_reasoning_requires_explicit_model_and_rejects_wildcard(tmp_path, monkeypatch):
    from chai_host import config as chai_config

    # Office profile does not emit wildcard reasoning env vars; AI Gateway owns flow control.
    p = mp.load(ROOT / "profiles" / "office")
    env = mp.to_env(p, tmp_path, {})
    assert "CHAI_REASONING_MODELS" not in env
    assert env["CHAI_MAX_TOKENS"] == "32768"

    # Profile schema/validation rejects wildcard '*' in reasoning.models.
    with pytest.raises(mp.ProfileError):
        mp.parse(BASE + "reasoning: {delivery: effort, modes: [default, high], models: ['*']}\n")

    for key in ("GATEWAY_REASONING_MODELS", "GATEWAY_REASONING_MODES", "GATEWAY_REASONING_DELIVERY",
                "CHAI_REASONING_MODELS", "CHAI_REASONING_MODES", "CHAI_REASONING_DELIVERY", "CHAI_REASONING_DEFAULT"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("CHAI_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("CHAI_PROVIDER", "gateway")
    monkeypatch.setenv("GATEWAY_BASE_URL", "http://127.0.0.1:8770/v1")
    monkeypatch.setenv("GATEWAY_MODEL", "any-runtime-model-id")

    # Even if '*' is manually injected into env, _reasoning must NOT match arbitrary models.
    monkeypatch.setenv("CHAI_REASONING_DELIVERY", "effort")
    monkeypatch.setenv("CHAI_REASONING_MODES", "default,off,low,medium,high")
    monkeypatch.setenv("CHAI_REASONING_MODELS", "*")
    cap = chai_config._reasoning("gateway", "openai", "any-runtime-model-id")
    assert cap["supported"] is False

    # Explicit concrete model ID enables reasoning control (including 'off').
    monkeypatch.setenv("GATEWAY_REASONING_MODELS", "explicit-model-v1")
    monkeypatch.setenv("CHAI_REASONING_DEFAULT", "off")
    cap_unlisted = chai_config._reasoning("gateway", "openai", "other-model")
    assert cap_unlisted["supported"] is False
    cap_listed = chai_config._reasoning("gateway", "openai", "explicit-model-v1")
    assert cap_listed["supported"] is True
    assert cap_listed["delivery"] == "effort"
    assert cap_listed["options"] == ["default", "off", "low", "medium", "high"]
    assert cap_listed["default"] == "off"


def test_sync_gateway_limits_from_models_endpoint(monkeypatch):
    import httpx

    sys.path.insert(0, str(ROOT / "apps" / "backend"))
    from micro_backend import app as backend_app

    class _FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {
                "data": [
                    {"id": "micro-agent", "context_length": 131072, "max_output_tokens": 32768},
                ]
            }

    captured = {}

    class _FakeClient:
        def __init__(self, **kwargs):
            captured["kwargs"] = kwargs

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def get(self, url, headers=None):
            captured["url"] = url
            captured["headers"] = headers
            return _FakeResponse()

    monkeypatch.setattr(httpx, "Client", _FakeClient)
    monkeypatch.setenv("CHAI_PROVIDER", "gateway")
    monkeypatch.setenv("GATEWAY_BASE_URL", "http://127.0.0.1:8770/v1")
    monkeypatch.setenv("GATEWAY_MODEL", "micro-agent")
    monkeypatch.setenv("GATEWAY_API_KEY", "test-key")
    monkeypatch.delenv("GATEWAY_SOCKET", raising=False)
    monkeypatch.delenv("AI_GATEWAY_SOCKET", raising=False)
    monkeypatch.delenv("GATEWAY_CONTEXT_TOKENS", raising=False)
    monkeypatch.delenv("CHAI_MAX_TOKENS", raising=False)

    env: dict[str, str] = {}
    backend_app._sync_gateway_limits(env)

    assert captured["url"] == "http://127.0.0.1:8770/v1/models"
    assert captured["headers"] == {"Authorization": "Bearer test-key"}
    assert backend_app.os.environ["GATEWAY_CONTEXT_TOKENS"] == "131072"
    assert backend_app.os.environ["CHAI_MAX_TOKENS"] == "32768"
    assert env["GATEWAY_CONTEXT_TOKENS"] == "131072"
    assert env["CHAI_MAX_TOKENS"] == "32768"


def test_contract_accepts_reasoning_off():
    sys.path.insert(0, str(ROOT / "packages" / "agent-contract"))
    from contract import validate

    assert validate("AgentRun", {"message": "hi", "reasoning": "off"}) == []
