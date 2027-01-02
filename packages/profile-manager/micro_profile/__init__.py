"""Agent Profile manager (configuration adapter, AC-07).

Reads ``profile.yaml`` (schema ``micro-agent-profile/v1`` in packages/agent-contract), checks it
against what the runtime supports, and compiles it into the engine's own configuration
(environment variables understood by the internalized ``micro_backend.engine``).
It never runs an agent and never stores secrets.
"""
from __future__ import annotations

import io
import json
import os
import re
import sys
import zipfile
from dataclasses import dataclass, field
from pathlib import Path

import yaml

_CONTRACT = Path(__file__).resolve().parents[2] / "agent-contract"
if str(_CONTRACT) not in sys.path:
    sys.path.insert(0, str(_CONTRACT))
from contract import validate  # noqa: E402

PROFILE_FILE = "profile.yaml"

# Built-in tools of the selected engine (Deep Agents filesystem/planning/subagent + CHAI tools).
FS_READ = ["ls", "read_file", "glob", "grep"]
FS_WRITE = ["write_file", "edit_file"]
FS_DELETE = ["delete"]
ALWAYS_DENIED = ["execute"]          # shell: no sandbox backend in the engine -> unsupported
DEFAULT_APPROVAL = ["write_file", "edit_file", "delete"]
BUILTIN = set(FS_READ + FS_WRITE + FS_DELETE + ALWAYS_DENIED + ["task", "write_todos", "calc", "word_count", "recall"])

# What this runtime can enable (reported by /v1/capabilities).
RUNTIME_MODULES = {"chat": True, "attachments": True, "artifacts": True, "sessions": True, "mcp": True,
                   "workspace": True, "memory": True, "subagents": True, "skills": True, "approval": True,
                   "shell": False}
DEFAULT_MODULES = {"attachments": True, "artifacts": True, "sessions": False, "mcp": False, "workspace": False,
                   "memory": False, "subagents": False, "skills": False}
SECRET_KEY = re.compile(r"(key|token|secret|password|passwd|authorization|cookie)", re.I)
LOGO_MAX_BYTES = 256 * 1024
ENV_REF = re.compile(r"^\$\{([A-Z_][A-Z0-9_]*)\}$")


class ProfileError(ValueError):
    pass


@dataclass
class Profile:
    data: dict
    root: Path | None = None
    warnings: list[str] = field(default_factory=list)

    @property
    def id(self) -> str:
        return self.data["id"]

    def modules(self) -> dict:
        return {**DEFAULT_MODULES, **(self.data.get("modules") or {})}


# ----------------------------------------------------------------------------- load / validate
def parse(text: str, root: Path | None = None) -> Profile:
    try:
        data = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        raise ProfileError(f"profile.yaml is not valid YAML: {exc}") from exc
    if not isinstance(data, dict):
        raise ProfileError("profile.yaml must be a mapping")
    # YAML 1.1 (PyYAML) parses unquoted `off` as boolean False; normalize inside reasoning config.
    rcfg = data.get("reasoning")
    if isinstance(rcfg, dict):
        if isinstance(rcfg.get("modes"), list):
            rcfg["modes"] = ["off" if m is False else m for m in rcfg["modes"]]
        if rcfg.get("default") is False:
            rcfg["default"] = "off"
    errors = validate("AgentProfile", data)
    if errors:
        raise ProfileError("profile schema violations: " + "; ".join(errors[:8]))
    profile = Profile(data=data, root=root)
    problems = check_supported(profile) + check_no_secrets(profile)
    if problems:
        raise ProfileError("; ".join(problems))
    return profile


def load(path: str | Path) -> Profile:
    p = Path(path).expanduser()
    if p.is_dir():
        p = p / PROFILE_FILE
    if not p.is_file():
        raise ProfileError(f"profile not found: {p}")
    return parse(p.read_text(encoding="utf-8"), root=p.parent)


def resolve(ref: str | None, profiles_dir: str | Path) -> Profile:
    """``ref`` is a profile id (folder under profiles_dir) or a path; None -> 'general'."""
    ref = (ref or "general").strip()
    candidate = Path(ref).expanduser()
    if candidate.exists():
        return load(candidate)
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{1,47}", ref):
        raise ProfileError(f"unknown profile: {ref}")
    return load(Path(profiles_dir) / ref)


def check_supported(profile: Profile) -> list[str]:
    """AC-07: a profile can't switch on what the runtime doesn't support."""
    d, out = profile.data, []
    sec = d.get("security") or {}
    if sec.get("shell"):
        out.append("security.shell=true is not supported by this runtime (no sandboxed execution backend)")
    for name, on in (d.get("modules") or {}).items():
        if on and not RUNTIME_MODULES.get(name, False):
            out.append(f"module '{name}' is not supported by this runtime")
    mods = profile.modules()
    if sec.get("filesystem") == "none" and mods.get("workspace"):
        out.append("modules.workspace=true conflicts with security.filesystem=none")
    servers = (d.get("mcp") or {}).get("servers") or {}
    if servers and not mods.get("mcp"):
        profile.warnings.append("mcp.servers defined but modules.mcp=false: servers are ignored")
    for name, srv in servers.items():
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,31}", name):
            out.append(f"mcp server name '{name}' must match [a-z][a-z0-9_]{{0,31}}")
        if srv["transport"] == "stdio" and not srv.get("command"):
            out.append(f"mcp server '{name}': stdio needs command")
        if srv["transport"] in ("streamable_http", "sse") and not srv.get("url"):
            out.append(f"mcp server '{name}': {srv['transport']} needs url")
    logo = (d.get("ui") or {}).get("logo")
    if logo and profile.root is not None:
        f = (profile.root / logo).resolve()
        if profile.root.resolve() not in f.parents or not f.is_file():
            out.append("ui.logo must be a file inside the profile folder")
        elif f.stat().st_size > LOGO_MAX_BYTES:
            out.append(f"ui.logo is larger than {LOGO_MAX_BYTES // 1024} KB")
    for pat in (d.get("tools") or {}).get("allow") or []:
        if pat.lstrip("!") in ALWAYS_DENIED and not pat.startswith("!"):
            out.append(f"tool '{pat}' is not supported by this runtime (shell disabled)")
    for m in (d.get("reasoning") or {}).get("models") or []:
        if str(m).strip() == "*":
            out.append("reasoning.models must list concrete model IDs (wildcard '*' is not allowed)")
    return out


def check_no_secrets(profile: Profile) -> list[str]:
    """Secrets never live in a profile: secret-looking env/header values must be ${ENV} references."""
    out = []
    for name, srv in ((profile.data.get("mcp") or {}).get("servers") or {}).items():
        for section in ("env", "headers"):
            for k, v in (srv.get(section) or {}).items():
                if (SECRET_KEY.search(k) or v.lower().startswith("bearer ")) and not ENV_REF.match(v.strip()):
                    out.append(f"mcp server '{name}' {section}.{k}: secret values must be written as ${{ENV_NAME}}")
    for k in ("provider",):
        for key in (profile.data.get(k) or {}):
            if SECRET_KEY.search(key):
                out.append("provider credentials are not allowed in a profile (use Settings or env)")
    return out


# ----------------------------------------------------------------------------- compile
def tool_policy(profile: Profile) -> tuple[list[str], list[str]]:
    """Return (allowlist patterns incl. !denies, approval-required names)."""
    d, mods = profile.data, profile.modules()
    servers = list(((d.get("mcp") or {}).get("servers") or {}).keys()) if mods.get("mcp") else []
    tools = d.get("tools") or {}
    allow = list(tools.get("allow") or [])
    if not allow:
        allow = ["write_todos", "calc", "word_count"]
        if mods.get("artifacts") or mods.get("workspace"):
            allow += FS_READ + FS_WRITE
        elif mods.get("attachments"):
            allow += ["read_file"]
        if mods.get("workspace"):
            allow += FS_DELETE
        allow += [f"{s}_*" for s in servers]
    deny = list(ALWAYS_DENIED)
    if not mods.get("subagents"):
        deny.append("task")
    if not mods.get("memory"):
        deny.append("recall")
    if not (mods.get("artifacts") or mods.get("workspace")):
        # Text attachments land in /uploads/ of the agent state and are read with read_file. Without the
        # workspace module the backend is graph state only, so read_file cannot reach the disk.
        reads = [t for t in FS_READ if t != "read_file"] if mods.get("attachments") else FS_READ
        deny += reads + FS_WRITE + FS_DELETE
    if not mods.get("mcp"):
        # tools of any MCP server (even one added at runtime) stay hidden when the module is off
        allow = [p for p in allow if p.rstrip("*").rstrip("_") in BUILTIN or "*" not in p]
    approval = list(tools.get("approval_required") or DEFAULT_APPROVAL)
    return allow + [f"!{t}" for t in dict.fromkeys(deny)], approval


_REF = re.compile(r"\$\{([A-Z_][A-Z0-9_]*)\}")


def _subst(text: str, environ: dict, root: Path | None) -> str | None:
    """Expand ${VAR} (and ${PROFILE_DIR}) in non-secret fields; None if a variable is missing."""
    values = {**environ, "PROFILE_DIR": str(root or ".")}
    missing = [m for m in _REF.findall(text) if m not in values]
    return None if missing else _REF.sub(lambda m: values[m.group(1)], text)


def mcp_servers(profile: Profile, environ: dict) -> dict:
    """Engine MCP config. A server whose ${VAR} is unset is skipped with a warning (never guessed)."""
    if not profile.modules().get("mcp"):
        return {}
    out = {}
    for name, srv in ((profile.data.get("mcp") or {}).get("servers") or {}).items():
        cfg = {k: v for k, v in srv.items() if k not in ("env", "headers", "args", "command", "url")}
        fields = {"command": srv.get("command"), "url": srv.get("url")}
        ok = True
        for k, v in fields.items():
            if v is None:
                continue
            val = _subst(v, environ, profile.root)
            if val is None:
                ok = False
            elif k == "command" and val.startswith("./") and profile.root:
                val = str((profile.root / val).resolve())
            cfg[k] = val
        args = [_subst(a, environ, profile.root) for a in srv.get("args") or []]
        ok = ok and None not in args
        if srv["transport"] == "stdio":
            cfg["args"] = args
        for section in ("env", "headers"):
            if srv.get(section):
                vals = {k: _subst(v, environ, profile.root) for k, v in srv[section].items()}
                ok = ok and None not in vals.values()
                cfg[section] = vals
        if not ok:
            profile.warnings.append(f"mcp server '{name}' skipped: a ${{VAR}} it references is not set")
            continue
        out[name] = cfg
    return out


def to_env(profile: Profile, data_dir: str | Path, environ: dict | None = None,
           subst: dict | None = None) -> dict[str, str]:
    """Compile the profile into upstream engine configuration (env). Explicit user env wins for provider.

    subst holds the values for ${VAR} in MCP server fields (defaults to environ).
    """
    environ = dict(os.environ if environ is None else environ)
    d = profile.data
    env: dict[str, str] = {"MICRO_PROFILE": profile.id}
    allow, approval = tool_policy(profile)
    env["MICRO_TOOL_ALLOWLIST"] = ",".join(allow)
    builtin_gate = [t for t in approval if t in BUILTIN]
    mcp_gate = [t for t in approval if t not in BUILTIN]
    env["CHAI_INTERRUPT_TOOLS"] = ",".join(builtin_gate) or "write_file,edit_file,delete"
    env["CHAI_MCP_INTERRUPT"] = ",".join(mcp_gate)
    limits = d.get("limits") or {}
    if "max_steps" in limits:
        env["MICRO_MAX_STEPS"] = str(limits["max_steps"])
    if "max_tokens" in limits:
        env["CHAI_MAX_TOKENS"] = str(limits["max_tokens"])
    if "request_timeout_s" in limits:
        env["CHAI_REQUEST_TIMEOUT"] = str(limits["request_timeout_s"])
    prompt = d.get("system_prompt")
    if d.get("system_prompt_file"):
        if profile.root is None:
            raise ProfileError("system_prompt_file needs a profile folder")
        f = (profile.root / d["system_prompt_file"]).resolve()
        if profile.root.resolve() not in f.parents or not f.is_file():
            raise ProfileError("system_prompt_file must be a file inside the profile folder")
        prompt = f.read_text(encoding="utf-8")
    if prompt:
        out = Path(data_dir) / "profile" / f"{profile.id}.system.md"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(prompt, encoding="utf-8")
        env["MICRO_SYSTEM_PROMPT_FILE"] = str(out)
    servers = mcp_servers(profile, environ if subst is None else subst)
    env["CHAI_MCP_SERVERS"] = json.dumps(servers) if servers else ""
    prov = d.get("provider") or {}
    if prov.get("name") and not environ.get("CHAI_PROVIDER"):
        env["CHAI_PROVIDER"] = prov["name"]
        up = prov["name"].upper()
        if prov.get("model") and not environ.get(f"{up}_MODEL"):
            env[f"{up}_MODEL"] = prov["model"]
        if prov.get("base_url") and not environ.get(f"{up}_BASE_URL"):
            env[f"{up}_BASE_URL"] = prov["base_url"]
    if not profile.modules().get("skills"):
        env["CHAI_SKILL_SOURCES"] = ""
    reasoning = d.get("reasoning") or {}
    if reasoning:
        delivery = str(reasoning.get("delivery") or "").strip().lower()
        modes = [str(m).strip().lower() for m in (reasoning.get("modes") or []) if str(m).strip()]
        models = [str(m).strip() for m in (reasoning.get("models") or []) if str(m).strip() and str(m).strip() != "*"]
        if delivery and modes:
            if not environ.get("CHAI_REASONING_DELIVERY"):
                env["CHAI_REASONING_DELIVERY"] = delivery
            if not environ.get("CHAI_REASONING_MODES"):
                env["CHAI_REASONING_MODES"] = ",".join(modes)
            if models and not environ.get("CHAI_REASONING_MODELS"):
                env["CHAI_REASONING_MODELS"] = ",".join(models)
            default_mode = str(reasoning.get("default") or "").strip().lower()
            if default_mode and not environ.get("CHAI_REASONING_DEFAULT"):
                env["CHAI_REASONING_DEFAULT"] = default_mode
    return env


def logo_file(profile: Profile) -> Path | None:
    """The profile's logo (already checked to sit inside the profile folder), or None."""
    logo = (profile.data.get("ui") or {}).get("logo")
    if not logo or profile.root is None:
        return None
    f = (profile.root / logo).resolve()
    return f if f.is_file() and profile.root.resolve() in f.parents else None


def capabilities() -> dict:
    return {"modules": dict(RUNTIME_MODULES), "mcp_transports": ["stdio", "streamable_http", "sse", "page"],
            "unsupported": sorted(k for k, v in RUNTIME_MODULES.items() if not v) + ALWAYS_DENIED}


# ----------------------------------------------------------------------------- import / export
def export_zip(profile_dir: str | Path) -> bytes:
    root = Path(profile_dir)
    load(root)  # refuse exporting an invalid profile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(root.rglob("*")):
            if f.is_file() and not any(part.startswith(".") for part in f.relative_to(root).parts):
                z.write(f, f.relative_to(root).as_posix())
    return buf.getvalue()


def import_zip(blob: bytes, profiles_dir: str | Path, *, overwrite: bool = False) -> Profile:
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        names = z.namelist()
        if PROFILE_FILE not in names:
            raise ProfileError("archive has no profile.yaml at its root")
        for n in names:
            if n.startswith("/") or ".." in Path(n).parts or len(names) > 200:
                raise ProfileError(f"unsafe archive entry: {n}")
        profile = parse(z.read(PROFILE_FILE).decode("utf-8"))
        target = Path(profiles_dir) / profile.id
        if target.exists() and not overwrite:
            raise ProfileError(f"profile '{profile.id}' already exists")
        target.mkdir(parents=True, exist_ok=True)
        for n in names:
            if not n.endswith("/"):
                (target / n).parent.mkdir(parents=True, exist_ok=True)
                (target / n).write_bytes(z.read(n))
    return load(target)
