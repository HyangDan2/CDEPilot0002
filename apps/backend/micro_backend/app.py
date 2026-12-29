"""Compose the product backend: Agent Profile -> engine configuration -> FastAPI app + gateway.

The gateway is a thin ASGI wrapper (adapter): it answers the product-only endpoints
(/v1/capabilities, /v1/profile*), enforces module switches and the optional API token,
and passes everything else to the internalized engine app unchanged.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import logging
import os
import time
from pathlib import Path

from . import __version__, mcp_gateway, paths

log = logging.getLogger("micro_backend")

ACTIVE_FILE = "active-profile"
# route prefix -> profile module that must be on
MODULE_ROUTES = [
    ("/v1/workspaces", "workspace"),
    ("/v1/mcp", "mcp"),
    ("/v1/memory", "memory"),
    ("/v1/skills", "skills"),
    ("/v1/sessions", "sessions"),
]


def find_profile(ref: str | None, data: Path):
    import micro_profile as mp

    ref = (ref or "").strip() or _read_active(data) or os.environ.get("MICRO_PROFILE", "").strip() or "general"
    candidate = Path(ref).expanduser()
    if candidate.exists():
        return mp.load(candidate)
    for d in paths.profiles_dirs(data):
        if (d / ref / mp.PROFILE_FILE).is_file():
            return mp.load(d / ref)
    raise mp.ProfileError(f"unknown profile: {ref}")


def list_profiles(data: Path) -> list[dict]:
    import micro_profile as mp

    seen, out = set(), []
    for d in paths.profiles_dirs(data):
        if not d.is_dir():
            continue
        for sub in sorted(d.iterdir()):
            if sub.name in seen or not (sub / mp.PROFILE_FILE).is_file():
                continue
            seen.add(sub.name)
            try:
                p = mp.load(sub)
                out.append({"id": p.id, "name": p.data.get("name"), "description": p.data.get("description", ""),
                            "source": "user" if d == data / "profiles" else "bundled", "valid": True})
            except mp.ProfileError as exc:
                out.append({"id": sub.name, "name": sub.name, "source": "user", "valid": False, "error": str(exc)[:300]})
    return out


def _read_active(data: Path) -> str | None:
    f = data / ACTIVE_FILE
    return f.read_text(encoding="utf-8").strip() or None if f.is_file() else None


def _user_values() -> dict[str, str]:
    """Non-empty values the user saved in Settings (settings.json) or an .env file; Settings wins over .env."""
    from chai_host import config as chai_config, user_settings
    from dotenv import dotenv_values

    out: dict[str, str] = {}
    for f in chai_config._env_file_candidates():
        if f.is_file():
            for k, v in dotenv_values(f).items():
                if (v or "").strip():
                    out.setdefault(k, v)  # engine merge order: the first .env that sets a key wins
    saved = user_settings.load(Path(os.environ["CHAI_DATA_DIR"]))["env"]
    out.update({k: v for k, v in saved.items() if str(v).strip()})
    return out


def _overridden_provider_defaults(profile, env: dict[str, str], user: dict[str, str]) -> list[str]:
    """Profile provider/reasoning values are defaults, so they rank below Settings (settings.json) and .env.

    to_env already lets real environment variables win; this drops a profile default whose key the user
    saved in Settings or an .env file, so the engine's own precedence (env > settings.json > .env) applies.
    """
    keys = [
        k for k in ("CHAI_REASONING_DELIVERY", "CHAI_REASONING_MODES", "CHAI_REASONING_MODELS", "CHAI_REASONING_DEFAULT")
        if k in env and k in user
    ]
    prov = profile.data.get("provider") or {}
    if not prov.get("name"):
        return keys
    up = prov["name"].upper()
    return keys + [k for k in (f"{up}_MODEL", f"{up}_BASE_URL") if k in env and k in user]


def _runtime_value_ok(key: str, value: str) -> bool:
    import shutil

    if key == "MCPILOT_HOME":
        return (Path(value) / "apps" / "server" / "dist" / "main.js").is_file()
    return Path(value).is_file() or shutil.which(value) is not None  # MICRO_NODE


def _check_runtime_overrides(subst: dict, bundled: dict, user: dict, profile) -> None:
    """HF01 FIX-05: an override of the shipped MCP runtime that points at nothing must not break bundled MCP.

    A stale MCPILOT_HOME or MICRO_NODE (an environment variable left from an older setup, Settings or .env)
    used to win over the bundled runtime and the server died with "connection closed". When the override is
    unusable and the bundle has a working copy, the bundled copy is used and the profile carries a visible
    warning naming the ignored value and where it came from. A working override still wins.
    """
    for key in ("MCPILOT_HOME", "MICRO_NODE"):
        value = subst.get(key)
        if not value or value == bundled.get(key):
            continue
        source = "environment variable" if os.environ.get(key, "").strip() else "Settings/.env"
        if _runtime_value_ok(key, value):
            # rc.5 (MCP-P0-DIAG-01 P2-A): a working-looking override still wins, but it is no longer silent,
            # because a stale but complete copy (old MCPilot, wrong Node) fails later with "connection closed".
            if bundled.get(key):
                profile.warnings.append(f"{key} from {source} ('{value}') is used instead of the bundled runtime; "
                                        f"remove it if MCP fails to connect")
            continue
        if bundled.get(key):
            subst[key] = bundled[key]
            profile.warnings.append(f"{key} from {source} ('{value}') is not usable; using the bundled runtime")
        else:
            profile.warnings.append(f"{key} from {source} ('{value}') is not usable and no bundled runtime exists")


def _check_bundled_mcpilot(home: str, bundled: dict, profile) -> None:
    """rc.5 (MCP-P0-DIAG-01 P3): the shipped MCPilot runtime is checked for missing or changed module files.

    A copy extracted into a deep folder, or one where antivirus quarantined files, loses module files and the
    server exits with Fatal INVALID_ARTIFACT_HASH. Only existence and the module manifest hashes are checked;
    the server keeps every one of its own checks (nothing here relaxes or replaces them).
    """
    import hashlib

    if not home or home != bundled.get("MCPILOT_HOME"):
        return
    assets = Path(home) / "apps" / "server" / "dist" / "platform-assets"
    problems: list[str] = []
    try:
        catalog = json.loads((assets / "catalog.json").read_text(encoding="utf-8"))
        entries = catalog.get("entries") or []
    except (OSError, ValueError) as exc:
        problems.append(f"catalog.json unreadable ({type(exc).__name__})")
        entries = []
    for entry in entries:
        mid = entry.get("moduleId", "?")
        man_path = assets / str(entry.get("manifest", ""))
        tree = assets / str(entry.get("tree", ""))
        try:
            raw = man_path.read_bytes()
        except OSError:
            problems.append(f"{mid}: manifest missing")
            continue
        if hashlib.sha256(raw).hexdigest() != entry.get("manifestSha256"):
            problems.append(f"{mid}: manifest changed")
            continue
        try:
            manifest = json.loads(raw)
        except ValueError:
            problems.append(f"{mid}: manifest unreadable")
            continue
        if not tree.is_dir():
            problems.append(f"{mid}: module folder missing")
            continue
        for rel in ((manifest.get("entryPoint") or {}).get("path"), (manifest.get("license") or {}).get("file")):
            if rel and not (tree / rel).is_file():
                problems.append(f"{mid}: {rel} missing")
    if problems:
        longest = max((len(str(f)) for f in assets.rglob("*")), default=0) if assets.is_dir() else 0
        profile.warnings.append(
            "MCPILOT_HOME bundled runtime is incomplete (" + "; ".join(problems[:6])
            + (f"; +{len(problems) - 6} more" if len(problems) > 6 else "")
            + f"; longest path {longest} chars). Extract the zip again to a short local path such as C:\\MicroAgent "
            "and check whether antivirus quarantined files")


def _sync_gateway_limits(env: dict[str, str], profile=None) -> None:
    """Sync context/output token budgets from AI Gateway (`GET /internal/{route}/limits`, fallback `/v1/models`).

    Applies to any provider routed through AI Gateway (default `gateway` or dedicated route providers like `hd2todo`).
    Best-effort only: any socket/network/timeout error is logged at debug level and startup continues safely.
    """
    prof_prov = ((profile.data.get("provider") or {}).get("name") if profile is not None else "") or ""
    active = (prof_prov or os.environ.get("CHAI_PROVIDER") or env.get("CHAI_PROVIDER") or "gateway").strip().lower()
    prefix = active.upper()

    uds_path = (
        os.environ.get(f"{prefix}_SOCKET")
        or os.environ.get("AI_GATEWAY_SOCKET")
        or env.get(f"{prefix}_SOCKET")
        or ""
    ).strip()
    base_url = (os.environ.get(f"{prefix}_BASE_URL") or env.get(f"{prefix}_BASE_URL") or "").strip().rstrip("/")
    route = (os.environ.get(f"{prefix}_MODEL") or env.get(f"{prefix}_MODEL") or "").strip()
    if not route or not (uds_path or (active == "gateway" and base_url)):
        return

    api_key = (os.environ.get(f"{prefix}_API_KEY") or env.get(f"{prefix}_API_KEY") or "").strip()
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}

    ctx_len: int | None = None
    max_out: int | None = None
    try:
        import httpx

        client_kwargs: dict = {"timeout": 2.0}
        if uds_path:
            client_kwargs["transport"] = httpx.HTTPTransport(uds=uds_path)
        with httpx.Client(**client_kwargs) as client:
            if uds_path:
                lim_resp = client.get(f"http://gateway/internal/{route}/limits", headers=headers)
                if lim_resp.status_code == 200:
                    lim = lim_resp.json()
                    if isinstance(lim, dict):
                        c = lim.get("context_tokens") or lim.get("context_length")
                        m = lim.get("max_output_tokens")
                        if isinstance(c, int) and not isinstance(c, bool) and c > 0:
                            ctx_len = c
                        if isinstance(m, int) and not isinstance(m, bool) and m > 0:
                            max_out = m
            if ctx_len is None or max_out is None:
                if base_url:
                    models_url = f"{base_url}/models" if base_url.endswith("/v1") else f"{base_url}/v1/models"
                else:
                    models_url = "http://gateway/v1/models"
                resp = client.get(models_url, headers=headers)
                resp.raise_for_status()
                payload = resp.json()
                entries = payload.get("data") if isinstance(payload, dict) else None
                match = next((e for e in (entries or []) if isinstance(e, dict) and e.get("id") == route), None)
                if match:
                    c = match.get("context_length") or match.get("context_tokens")
                    m = match.get("max_output_tokens")
                    if ctx_len is None and isinstance(c, int) and not isinstance(c, bool) and c > 0:
                        ctx_len = c
                    if max_out is None and isinstance(m, int) and not isinstance(m, bool) and m > 0:
                        max_out = m
    except Exception as exc:  # noqa: BLE001 - best-effort sync; offline/test boot falls back safely
        log.debug("gateway limits sync skipped for route=%s: %s", route, exc)
        return

    ctx_key = f"{prefix}_CONTEXT_TOKENS"
    if ctx_len is not None and not os.environ.get(ctx_key, "").strip():
        os.environ[ctx_key] = str(ctx_len)
        env[ctx_key] = str(ctx_len)
    if max_out is not None:
        os.environ["CHAI_MAX_TOKENS"] = str(max_out)
        env["CHAI_MAX_TOKENS"] = str(max_out)
    if ctx_len is not None or max_out is not None:
        log.info("synced AI Gateway limits for route=%s (provider=%s): context_tokens=%s max_output_tokens=%s",
                 route, active, ctx_len, max_out)


def _configure_loaded_profile(profile, data: Path, web_dir: str | None = None, *, root: Path | None = None) -> dict:
    """Apply an already-loaded or synthesized Profile to os.environ before engine import."""
    root = root or paths.ensure_import_paths()
    os.environ["CHAI_DATA_DIR"] = str(data)
    import micro_profile as mp

    user = _user_values()
    # ${VAR} in profile MCP fields: environment > Settings > .env > the runtime shipped with the bundle.
    # An empty variable counts as unset, so it cannot blank out a default.
    bundled = paths.bundled_runtime()
    subst = {**bundled, **user, **{k: v for k, v in os.environ.items() if v.strip()}}
    _check_runtime_overrides(subst, bundled, user, profile)
    _check_bundled_mcpilot(subst.get("MCPILOT_HOME", ""), bundled, profile)
    env = mp.to_env(profile, data, subst=subst)
    for key in _overridden_provider_defaults(profile, env, user):
        env.pop(key)
    _sync_gateway_limits(env, profile)
    os.environ.update(env)
    if web_dir is not None:
        os.environ["CHAI_WEB_DIR"] = web_dir
    elif not os.environ.get("CHAI_WEB_DIR"):
        os.environ["CHAI_WEB_DIR"] = str(root / "apps" / "web" / "dist")
    for w in profile.warnings:
        log.warning("profile %s: %s", profile.id, w)
    return {"root": root, "data": data, "profile": profile, "env": env}


def configure(profile_ref: str | None = None, data_dir: str | None = None, web_dir: str | None = None) -> dict:
    """Apply the active profile to the process environment before the engine is imported."""
    root = paths.ensure_import_paths()
    data = paths.data_dir(data_dir)
    os.environ["CHAI_DATA_DIR"] = str(data)
    profile = find_profile(profile_ref, data)
    return _configure_loaded_profile(profile, data, web_dir, root=root)


class Gateway:
    def __init__(self, inner, *, ctx: dict, scheduler=None):
        self.inner = inner
        self.ctx = ctx
        self.profile = ctx["profile"]
        self.token = os.environ.get("MICRO_API_TOKEN", "").strip()
        # pages served from another origin than this backend (comma-separated, e.g. https://office.example)
        self.page_origins = frozenset(
            o.strip().rstrip("/") for o in os.environ.get("MICRO_PAGE_ORIGINS", "").split(",") if o.strip())
        # optional reverse-proxy subpath prefix when the proxy forwards requests unstripped (e.g. /admin/micro-agent)
        raw_base = os.environ.get("MICRO_BASE_PATH", "").strip().rstrip("/")
        self.base_path = ("/" + raw_base.lstrip("/")) if raw_base and raw_base != "/" else ""
        if scheduler is None:
            from .scheduler import SchedulerEngine

            scheduler = SchedulerEngine(data_dir=ctx.get("data"), asgi_app=self)
        self.scheduler = scheduler

    # ------------------------------------------------------------------ helpers
    async def _send(self, send, status: int, body, ctype="application/json", headers=()):
        raw = body if isinstance(body, bytes) else json.dumps(body, ensure_ascii=False).encode()
        await send({"type": "http.response.start", "status": status,
                    "headers": [(b"content-type", ctype.encode()), (b"content-length", str(len(raw)).encode()),
                                *headers]})
        await send({"type": "http.response.body", "body": raw})

    def capabilities(self) -> dict:
        import micro_profile as mp
        from contract import CONTRACT_VERSION

        engine_info = {"name": "chai-host", "source_commit_sha": "unknown", "version": __version__}
        manifest_path = paths.resources_root() / "vendor" / "manifest.json"
        if manifest_path.is_file():
            try:
                manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
                py_art = (manifest.get("artifacts") or {}).get("chai_host") or {}
                engine_info = {
                    "name": "chai-host",
                    "source_commit_sha": str(manifest.get("source_commit_sha") or "bridge"),
                    "version": str(py_art.get("version") or __version__),
                }
            except (OSError, ValueError):
                pass
        caps = mp.capabilities()
        return {"contract_version": CONTRACT_VERSION, "product_version": __version__,
                "engine": engine_info,
                "modules": caps["modules"], "mcp_transports": caps["mcp_transports"],
                "unsupported": caps["unsupported"], "active_profile": self.profile.id,
                "profile_modules": self.profile.modules()}

    def _pages_enabled(self) -> bool:
        servers = ((self.profile.data.get("mcp") or {}).get("servers") or {}).values()
        return bool(self.profile.modules().get("mcp")) and any(s.get("transport") == "page" for s in servers)

    def _authorized(self, scope) -> bool:
        if not self.token:
            return True
        for k, v in scope.get("headers") or []:
            if k == b"authorization":
                return hmac.compare_digest(v.decode(errors="ignore"), f"Bearer {self.token}")
        return False

    async def _read_body(self, receive) -> bytes:
        chunks = []
        while True:
            msg = await receive()
            chunks.append(msg.get("body", b""))
            if not msg.get("more_body"):
                return b"".join(chunks)

    def _strip_base(self, scope: dict) -> dict:
        if not self.base_path:
            return scope
        path = scope.get("path", "")
        if path == self.base_path or path.startswith(self.base_path + "/"):
            stripped = path[len(self.base_path):] or "/"
            root_path = (scope.get("root_path") or "").rstrip("/") + self.base_path
            return {**scope, "path": stripped, "root_path": root_path}
        return scope

    def _sso_actor(self, scope) -> dict[str, str]:
        user = role = account_role = ""
        for k, v in scope.get("headers") or []:
            kl = k.lower()
            if kl == b"x-hd2lab-user":
                user = v.decode(errors="ignore").strip()
            elif kl == b"x-hd2lab-role":
                role = v.decode(errors="ignore").strip().lower()
            elif kl == b"x-hd2lab-account-role":
                account_role = v.decode(errors="ignore").strip().lower()
        return {"user": user, "role": role, "accountRole": account_role}

    def _office_session(self, scope) -> str | None:
        for k, v in scope.get("headers") or []:
            if k.lower() == b"x-office-session":
                val = v.decode(errors="ignore").strip()
                if val:
                    return val
        from urllib.parse import parse_qs

        qs = parse_qs((scope.get("query_string") or b"").decode(errors="ignore"))
        q_session = (qs.get("session") or [""])[0].strip()
        return q_session or None

    def _role_allowed(self, actor: dict[str, str]) -> bool:
        sec = self.profile.data.get("security") or {}
        allowed = [str(r).strip().lower() for r in (sec.get("allowed_roles") or []) if str(r).strip()]
        if not allowed:
            return True
        return bool(actor["user"]) and (actor["role"] in allowed or actor["accountRole"] in allowed)

    # ------------------------------------------------------------------ ASGI
    async def _run_lifespan(self, scope, receive, send):
        async def _recv():
            ev = await receive()
            if ev.get("type") == "lifespan.shutdown":
                await self.scheduler.stop()
            return ev

        async def _send(msg):
            if msg.get("type") == "lifespan.startup.complete":
                self.scheduler.start()
            await send(msg)

        await self.inner(scope, _recv, _send)

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._run_lifespan(scope, receive, send)
        if scope["type"] == "websocket":
            scope = self._strip_base(scope)
            if scope["path"] == "/v1/page/ws" and self._pages_enabled():
                return await self.ctx["pages"].serve(scope, receive, send, self.page_origins)  # one-time ticket inside
            await receive()
            return await send({"type": "websocket.close", "code": 1008})
        if scope["type"] != "http":
            return await self.inner(scope, receive, send)
        scope = self._strip_base(scope)
        path, method = scope["path"], scope["method"]
        if path == "/healthz" and not self._authorized(scope):
            # liveness only: settings paths, provider list and tool registry stay behind the token
            return await self._send(send, 200, {"status": "ok"})
        if path.startswith("/v1/") and not self._authorized(scope):
            return await self._send(send, 401, {"detail": "missing or invalid API token"},
                                    headers=[(b"www-authenticate", b"Bearer")])
        actor = self._sso_actor(scope)
        if path.startswith("/v1/") and not self._role_allowed(actor):
            return await self._send(send, 403, {"detail": "insufficient role for this profile", "profile": self.profile.id})
        from .mcp_sessions import CURRENT_OFFICE_SESSION, SSO_ACTOR

        actor_tok = SSO_ACTOR.set(actor if actor["user"] else None)
        session_tok = CURRENT_OFFICE_SESSION.set(self._office_session(scope))
        try:
            return await self._dispatch_http(scope, receive, send, path, method, actor)
        finally:
            CURRENT_OFFICE_SESSION.reset(session_tok)
            SSO_ACTOR.reset(actor_tok)

    async def _handle_schedules(self, receive, send, path: str, method: str, actor: dict[str, str]):
        if not actor["user"]:
            return await self._send(send, 401, {"detail": "authenticated user (X-HD2Lab-User) required"})
        pid = self.profile.id
        user = actor["user"]
        role = actor["role"] or actor["accountRole"]

        if path == "/v1/schedules":
            if method == "GET":
                return await self._send(send, 200, {
                    "schedules": self.scheduler.store.list_schedules(pid, user),
                    "recent_runs": self.scheduler.store.list_recent_runs(pid, user),
                })
            if method == "POST":
                try:
                    body = json.loads(await self._read_body(receive) or b"{}")
                    if not isinstance(body, dict):
                        raise ValueError("request body must be a JSON object")
                    created = self.scheduler.store.create_schedule(pid, user, role, body)
                except (ValueError, TypeError) as exc:
                    return await self._send(send, 400, {"detail": str(exc)[:300]})
                return await self._send(send, 201, created)

        rest = path[len("/v1/schedules/"):]
        if rest.endswith("/run-now") and method == "POST":
            sid = rest[:-len("/run-now")].strip("/")
            if not sid or "/" in sid:
                return await self._send(send, 404, {"detail": "schedule not found"})
            run = await self.scheduler.run_schedule_now(sid, pid, user, role)
            if run is None:
                return await self._send(send, 404, {"detail": "schedule not found"})
            return await self._send(send, 200, {"run": run})

        if "/" in rest or not rest:
            return await self._send(send, 404, {"detail": "schedule not found"})

        if method == "PATCH":
            try:
                body = json.loads(await self._read_body(receive) or b"{}")
                if not isinstance(body, dict):
                    raise ValueError("request body must be a JSON object")
                updated = self.scheduler.store.update_schedule(rest, pid, user, body)
            except (ValueError, TypeError) as exc:
                return await self._send(send, 400, {"detail": str(exc)[:300]})
            if updated is None:
                return await self._send(send, 404, {"detail": "schedule not found"})
            return await self._send(send, 200, updated)

        if method == "DELETE":
            if not self.scheduler.store.delete_schedule(rest, pid, user):
                return await self._send(send, 404, {"detail": "schedule not found"})
            return await self._send(send, 200, {"deleted": True, "id": rest})

        return await self._send(send, 405, {"detail": "method not allowed"})

    async def _dispatch_http(self, scope, receive, send, path: str, method: str, actor: dict[str, str]):
        mods = self.profile.modules()
        sec = self.profile.data.get("security") or {}

        if path == "/v1/schedules" or path.startswith("/v1/schedules/"):
            return await self._handle_schedules(receive, send, path, method, actor)

        if path == "/v1/capabilities" and method == "GET":
            return await self._send(send, 200, self.capabilities())
        if path == "/v1/profile" and method == "GET":
            return await self._send(send, 200, self.profile.data)
        if path == "/v1/profile/logo" and method == "GET":
            import micro_profile as mp

            f = mp.logo_file(self.profile)
            if f is None:
                return await self._send(send, 404, {"detail": "the active profile has no logo"})
            ctype = "image/svg+xml" if f.suffix.lower() == ".svg" else "image/png"
            return await self._send(send, 200, f.read_bytes(), ctype,
                                    headers=[(b"x-content-type-options", b"nosniff"),
                                             (b"content-security-policy", b"default-src 'none'; style-src 'unsafe-inline'")])
        if path in ("/v1/page", "/v1/page/bind") and method == "POST":
            if not self._pages_enabled():
                return await self._send(send, 403, {"detail": "the active profile has no page MCP server"})
            from .page_mcp import handle_http

            return await self._send(send, *await handle_http(self.ctx["pages"], path, await self._read_body(receive)))
        if path == "/v1/profiles" and method == "GET":
            return await self._send(send, 200, {"active": self.profile.id, "warnings": self.profile.warnings,
                                                "profiles": list_profiles(self.ctx["data"])})
        if path == "/v1/profile/select" and method == "POST":
            return await self._select(receive, send)
        if path == "/v1/profile/import" and method == "POST":
            return await self._import(receive, send)
        if path.startswith("/v1/profile/export/") and method == "GET":
            return await self._export(path.rsplit("/", 1)[-1], send)

        for prefix, module in MODULE_ROUTES:
            if (path == prefix or path.startswith(prefix + "/")) and not mods.get(module, False):
                return await self._send(send, 403, {"detail": f"module '{module}' is disabled by the active profile",
                                                    "profile": self.profile.id})
        if "/files" in path and path.startswith("/v1/threads/") and not mods.get("artifacts"):
            return await self._send(send, 403, {"detail": "module 'artifacts' is disabled by the active profile"})
        locked = sec.get("allow_settings_edit") is False
        if locked and method in ("PUT", "POST", "DELETE") and (
                path == "/v1/settings" or path.startswith(("/v1/mcp/servers", "/v1/mcp/overrides"))):
            # AC-07: a locked profile also fixes its MCP registry (refresh stays allowed: it changes nothing).
            return await self._send(send, 403, {"detail": "settings are locked by the active profile"})
        return await self.inner(scope, receive, send)

    async def _select(self, receive, send):
        import micro_profile as mp

        try:
            ref = json.loads(await self._read_body(receive) or b"{}").get("id", "")
            p = find_profile(ref, self.ctx["data"])
        except (ValueError, mp.ProfileError) as exc:
            return await self._send(send, 400, {"detail": str(exc)[:400]})
        (self.ctx["data"] / ACTIVE_FILE).write_text(p.id, encoding="utf-8")
        return await self._send(send, 200, {"selected": p.id, "restart_required": p.id != self.profile.id})

    async def _import(self, receive, send):
        import micro_profile as mp

        blob = await self._read_body(receive)
        if len(blob) > 2_000_000:
            return await self._send(send, 413, {"detail": "profile archive too large"})
        try:
            p = mp.import_zip(blob, self.ctx["data"] / "profiles")
        except Exception as exc:  # noqa: BLE001 - reported to the caller, nothing is written on failure paths
            return await self._send(send, 400, {"detail": f"{type(exc).__name__}: {str(exc)[:300]}"})
        return await self._send(send, 200, {"imported": p.id, "warnings": p.warnings})

    async def _export(self, pid: str, send):
        import micro_profile as mp

        try:
            p = find_profile(pid, self.ctx["data"])
            blob = mp.export_zip(p.root)
        except mp.ProfileError as exc:
            return await self._send(send, 404, {"detail": str(exc)[:300]})
        return await self._send(send, 200, blob, "application/zip",
                                headers=[(b"content-disposition", f'attachment; filename="{p.id}.profile.zip"'.encode())])


def _build_gateway_for_profile(profile, base_env: dict[str, str], base_data: Path, web_dir: str | None) -> Gateway:
    """Construct an isolated Gateway instance for an in-memory or loaded Profile."""
    saved_env = dict(os.environ)
    try:
        os.environ.clear()
        os.environ.update(base_env)
        ctx = _configure_loaded_profile(profile, base_data, web_dir)
        prof_prov = (profile.data.get("provider") or {}).get("name")
        if prof_prov:
            os.environ["CHAI_PROVIDER"] = str(prof_prov).strip().lower()
        from chai_host import app as engine  # imported only after the profile env is applied
        from .page_mcp import PageHub
        from .runtime import MicroRuntime

        hub = ctx["pages"] = PageHub()
        save = bool(profile.modules().get("sessions", False))
        inner = engine.create_app(
            runtime_factory=lambda settings, _hub=hub, _save=save: MicroRuntime(settings, _hub, save_conversations=_save)
        )
        return Gateway(inner, ctx=ctx)
    finally:
        os.environ.clear()
        os.environ.update(saved_env)


def build(profile_ref: str | None = None, data_dir: str | None = None, web_dir: str | None = None):
    base_data = paths.data_dir(data_dir)
    os.environ["CHAI_DATA_DIR"] = str(base_data)
    base_env = dict(os.environ)
    ctx = configure(profile_ref, str(base_data), web_dir)
    from chai_host import app as engine  # imported only after the profile env is applied

    from .page_mcp import PageHub
    from .runtime import MicroRuntime

    hub = ctx["pages"] = PageHub()
    save = bool(ctx["profile"].modules().get("sessions", False))
    inner = engine.create_app(runtime_factory=lambda settings: MicroRuntime(settings, hub, save_conversations=save))
    gw = Gateway(inner, ctx=ctx)
    if mcp_gateway.resolve_gateway_url(base_env):
        mux = ProfileMux({ctx["profile"].id: gw}, ctx["profile"].id, base_env=base_env, base_data=base_data,
                         web_dir=web_dir)
        mux.sync_gateway_profiles_sync()
        return mux, {"profiles": list(mux.gateways), "default": ctx["profile"].id,
                     "profile": ctx["profile"], "data": base_data}
    return gw, ctx


class ProfileMux:
    """ASGI multiplexer serving multiple isolated Agent Profiles in one shared process."""

    def __init__(self, gateways: dict[str, Gateway], default_profile: str, *,
                 base_env: dict[str, str] | None = None, base_data: Path | None = None,
                 web_dir: str | None = None, sync_ttl_s: float = 30.0,
                 gateway_fetcher=None, gateway_builder=None):
        self.gateways = dict(gateways)
        self.default_profile = default_profile
        self.static_ids: set[str] = set(gateways.keys())
        self.base_env = dict(os.environ if base_env is None else base_env)
        self.base_data = base_data or paths.data_dir()
        self.web_dir = web_dir
        self.sync_ttl_s = sync_ttl_s
        self._gateway_fetcher = gateway_fetcher
        self._gateway_builder = gateway_builder or _build_gateway_for_profile
        self._static_sources: dict[str, str] = {}
        user_dir = (self.base_data / "profiles").resolve()
        for pid, gw in self.gateways.items():
            root = getattr(gw.profile, "root", None)
            is_user = root is not None and (root.resolve() == user_dir or user_dir in root.resolve().parents)
            self._static_sources[pid] = "user" if is_user else "bundled"
        self.gateway_entries: dict[str, mcp_gateway.GatewayProfileEntry] = {}
        self._last_sync_at: float = 0.0
        self._sync_lock: asyncio.Lock | None = None
        self._lifespan_started: bool = False
        self._sub_lifespans: dict[str, tuple[asyncio.Queue, asyncio.Task]] = {}
        from .scheduler import SchedulerEngine

        self.scheduler = SchedulerEngine(data_dir=self.base_data, asgi_app=self)
        for gw in self.gateways.values():
            gw.scheduler = self.scheduler

    def _fetch_entries(self) -> list[mcp_gateway.GatewayProfileEntry]:
        if self._gateway_fetcher is not None:
            return list(self._gateway_fetcher() or [])
        base = mcp_gateway.resolve_gateway_url(self.base_env)
        if not base:
            return []
        auth = mcp_gateway.resolve_auth_header(self.base_env)
        return mcp_gateway.fetch_gateway_profiles(base, auth)

    def sync_gateway_profiles_sync(self) -> None:
        """Synchronously discover and mount/update/unmount gateway profiles (used at startup)."""
        entries = self._fetch_entries()
        self._last_sync_at = time.monotonic()
        incoming = {e.profile.id: e for e in entries if e.profile.id not in self.static_ids}

        for pid in list(self.gateway_entries):
            if pid not in incoming:
                self.gateway_entries.pop(pid, None)
                self.gateways.pop(pid, None)

        for pid, entry in incoming.items():
            cur = self.gateway_entries.get(pid)
            if cur is not None and cur.revision == entry.revision and pid in self.gateways:
                continue
            try:
                gw = self._gateway_builder(entry.profile, self.base_env, self.base_data, self.web_dir)
                gw.scheduler = self.scheduler
                self.gateways[pid] = gw
                self.gateway_entries[pid] = entry
            except Exception as exc:  # noqa: BLE001 - keep existing profiles healthy if one gateway profile fails
                log.warning("failed to mount gateway profile '%s': %s", pid, exc)

    async def _start_sub_lifespan(self, pid: str, gw: Gateway) -> None:
        q: asyncio.Queue = asyncio.Queue()
        started = asyncio.Event()

        async def _sub_send(msg: dict):
            if msg.get("type") in ("lifespan.startup.complete", "lifespan.startup.failed"):
                started.set()

        task = asyncio.create_task(gw.inner({"type": "lifespan", "asgi": {"version": "3.0"}}, q.get, _sub_send))
        await q.put({"type": "lifespan.startup"})
        done, _ = await asyncio.wait({task, asyncio.create_task(started.wait())}, timeout=5.0,
                                     return_when=asyncio.FIRST_COMPLETED)
        for t in done:
            if t is task and task.exception() is not None:
                log.debug("lifespan startup for dynamic profile '%s' ended: %s", pid, task.exception())
        self._sub_lifespans[pid] = (q, task)

    async def _stop_sub_lifespan(self, pid: str) -> None:
        pair = self._sub_lifespans.pop(pid, None)
        if not pair:
            return
        q, task = pair
        try:
            await q.put({"type": "lifespan.shutdown"})
            await asyncio.wait_for(task, timeout=3.0)
        except Exception:  # noqa: BLE001
            task.cancel()

    async def sync_gateway_profiles(self, force: bool = False) -> None:
        """Refresh dynamic gateway profiles when TTL expires or force=True, hot-swapping revisions."""
        if self._sync_lock is None:
            self._sync_lock = asyncio.Lock()
        async with self._sync_lock:
            if not force and (time.monotonic() - self._last_sync_at) < self.sync_ttl_s:
                return
            entries = await asyncio.to_thread(self._fetch_entries)
            self._last_sync_at = time.monotonic()
            incoming = {e.profile.id: e for e in entries if e.profile.id not in self.static_ids}

            for pid in list(self.gateway_entries):
                if pid not in incoming:
                    self.gateway_entries.pop(pid, None)
                    self.gateways.pop(pid, None)
                    if self._lifespan_started:
                        await self._stop_sub_lifespan(pid)

            for pid, entry in incoming.items():
                cur = self.gateway_entries.get(pid)
                if cur is not None and cur.revision == entry.revision and pid in self.gateways:
                    continue
                try:
                    gw = self._gateway_builder(entry.profile, self.base_env, self.base_data, self.web_dir)
                    gw.scheduler = self.scheduler
                except Exception as exc:  # noqa: BLE001
                    log.warning("failed to build gateway profile '%s': %s", pid, exc)
                    continue
                if self._lifespan_started:
                    await self._stop_sub_lifespan(pid)
                    await self._start_sub_lifespan(pid, gw)
                self.gateways[pid] = gw
                self.gateway_entries[pid] = entry

    def _pick_profile(self, scope: dict) -> str:
        from urllib.parse import parse_qs

        for k, v in scope.get("headers") or []:
            if k.lower() == b"x-micro-profile":
                cand = v.decode(errors="ignore").strip()
                if cand:
                    return cand
        qs = parse_qs((scope.get("query_string") or b"").decode(errors="ignore"))
        q_prof = (qs.get("profile") or [""])[0].strip()
        if q_prof:
            return q_prof
        return self.default_profile

    def _caller_role_allowed(self, scope: dict, profile) -> bool:
        sec = profile.data.get("security") or {}
        allowed = [str(r).strip().lower() for r in (sec.get("allowed_roles") or []) if str(r).strip()]
        if not allowed:
            return True
        auth_roles: list[str] = []
        hd_role = hd_acct_role = ""
        for k, v in scope.get("headers") or []:
            kl = k.lower()
            val = v.decode(errors="ignore").strip().lower()
            if kl == b"x-auth-role" and val:
                auth_roles.extend(r.strip() for r in val.split(",") if r.strip())
            elif kl == b"x-hd2lab-role":
                hd_role = val
            elif kl == b"x-hd2lab-account-role":
                hd_acct_role = val
        if auth_roles:
            return any(r in allowed for r in auth_roles)
        if hd_role or hd_acct_role:
            return hd_role in allowed or hd_acct_role in allowed
        return False

    def _profiles_payload(self, scope: dict, active_gw: Gateway) -> dict:
        out: list[dict] = []
        seen: set[str] = set()

        for pid in list(self.static_ids):
            gw = self.gateways.get(pid)
            if gw is None:
                continue
            p = gw.profile
            seen.add(p.id)
            if not self._caller_role_allowed(scope, p):
                continue
            out.append({
                "id": p.id,
                "name": p.data.get("name") or p.id,
                "description": p.data.get("description", ""),
                "source": self._static_sources.get(pid, "bundled"),
                "valid": True,
                "mounted": True,
            })

        for pid, entry in list(self.gateway_entries.items()):
            gw = self.gateways.get(pid)
            if gw is None:
                continue
            p = gw.profile
            seen.add(p.id)
            if not self._caller_role_allowed(scope, p):
                continue
            out.append({
                "id": p.id,
                "name": p.data.get("name") or p.id,
                "description": p.data.get("description", ""),
                "source": "gateway",
                "valid": True,
                "mounted": True,
                "revision": entry.revision,
                "tools_count": entry.tools_count,
            })

        for item in list_profiles(self.base_data):
            if item["id"] in seen:
                continue
            seen.add(item["id"])
            out.append({**item, "mounted": False})

        return {
            "active": active_gw.profile.id,
            "warnings": list(active_gw.profile.warnings),
            "profiles": out,
        }

    async def _run_lifespan(self, scope, receive, send):
        in_queues = {pid: asyncio.Queue() for pid in self.gateways}
        started_events = {pid: asyncio.Event() for pid in self.gateways}
        shutdown_events = {pid: asyncio.Event() for pid in self.gateways}
        errors: list[str] = []

        async def _sub_send(pid: str, msg: dict):
            mtype = msg.get("type")
            if mtype == "lifespan.startup.complete":
                started_events[pid].set()
            elif mtype == "lifespan.startup.failed":
                errors.append(f"{pid}: {msg.get('message', 'startup failed')}")
                started_events[pid].set()
            elif mtype in ("lifespan.shutdown.complete", "lifespan.shutdown.failed"):
                shutdown_events[pid].set()

        tasks = {
            pid: asyncio.create_task(gw.inner(scope, in_queues[pid].get, lambda m, _p=pid: _sub_send(_p, m)))
            for pid, gw in self.gateways.items()
        }
        for pid in tasks:
            self._sub_lifespans[pid] = (in_queues[pid], tasks[pid])
        while True:
            event = await receive()
            etype = event.get("type")
            if etype == "lifespan.startup":
                for q in in_queues.values():
                    await q.put(event)
                await asyncio.gather(*(ev.wait() for ev in started_events.values()))
                if errors:
                    await send({"type": "lifespan.startup.failed", "message": "; ".join(errors)})
                    return
                self._lifespan_started = True
                self.scheduler.start()
                await send({"type": "lifespan.startup.complete"})
            elif etype == "lifespan.shutdown":
                self._lifespan_started = False
                await self.scheduler.stop()
                for pid in list(self._sub_lifespans):
                    if pid in in_queues:
                        await in_queues[pid].put(event)
                    else:
                        await self._stop_sub_lifespan(pid)
                await asyncio.gather(*(ev.wait() for ev in shutdown_events.values()))
                await asyncio.gather(*tasks.values(), return_exceptions=True)
                self._sub_lifespans.clear()
                await send({"type": "lifespan.shutdown.complete"})
                return

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            return await self._run_lifespan(scope, receive, send)

        pid = self._pick_profile(scope)
        if scope["type"] == "http":
            from urllib.parse import parse_qs

            ref_gw = self.gateways.get(pid) or self.gateways.get(self.default_profile) or next(iter(self.gateways.values()))
            stripped = ref_gw._strip_base(scope)
            path, method = stripped["path"], stripped["method"]
            if (path == "/v1/profiles" and method == "GET") or (path == "/v1/profiles/refresh" and method == "POST"):
                if not ref_gw._authorized(stripped):
                    return await ref_gw._send(send, 401, {"detail": "missing or invalid API token"},
                                              headers=[(b"www-authenticate", b"Bearer")])
                qs = parse_qs((stripped.get("query_string") or b"").decode(errors="ignore"))
                force_refresh = method == "POST" or (qs.get("refresh") or [""])[0].strip().lower() in ("1", "true", "yes")
                await self.sync_gateway_profiles(force=force_refresh)
                active_gw = self.gateways.get(pid) or self.gateways.get(self.default_profile) or next(iter(self.gateways.values()))
                return await active_gw._send(send, 200, self._profiles_payload(stripped, active_gw))

        gw = self.gateways.get(pid)
        if gw is None and scope["type"] == "http" and (time.monotonic() - self._last_sync_at) >= self.sync_ttl_s:
            await self.sync_gateway_profiles(force=False)
            gw = self.gateways.get(pid)
        if gw is None:
            if scope["type"] == "websocket":
                await receive()
                return await send({"type": "websocket.close", "code": 1008})
            raw = json.dumps({"detail": f"unknown profile: {pid}"}, ensure_ascii=False).encode()
            await send({"type": "http.response.start", "status": 404,
                        "headers": [(b"content-type", b"application/json"), (b"content-length", str(len(raw)).encode())]})
            return await send({"type": "http.response.body", "body": raw})
        return await gw(scope, receive, send)


def build_multi(profile_refs: list[str], default_profile: str | None = None,
                data_dir: str | None = None, web_dir: str | None = None):
    """Build a shared multi-profile ASGI app over the internalized engine."""
    refs = [r.strip() for r in profile_refs if r and r.strip()]
    if not refs:
        refs = ["general"]
    if len(refs) == 1:
        return build(refs[0], data_dir, web_dir)

    paths.ensure_import_paths()
    base_data = paths.data_dir(data_dir)
    os.environ["CHAI_DATA_DIR"] = str(base_data)
    base_env = dict(os.environ)
    gateways: dict[str, Gateway] = {}
    ctxs: dict[str, dict] = {}
    from chai_host import app as engine
    from .page_mcp import PageHub
    from .runtime import MicroRuntime

    try:
        for ref in refs:
            os.environ.clear()
            os.environ.update(base_env)
            ctx = configure(ref, str(base_data), web_dir)
            prof_prov = (ctx["profile"].data.get("provider") or {}).get("name")
            if prof_prov:
                os.environ["CHAI_PROVIDER"] = str(prof_prov).strip().lower()
            pid = ctx["profile"].id
            hub = ctx["pages"] = PageHub()
            save = bool(ctx["profile"].modules().get("sessions", False))
            inner = engine.create_app(
                runtime_factory=lambda settings, _hub=hub, _save=save: MicroRuntime(settings, _hub, save_conversations=_save)
            )
            gateways[pid] = Gateway(inner, ctx=ctx)
            ctxs[pid] = ctx
    finally:
        os.environ.clear()
        os.environ.update(base_env)

    default_id = (default_profile or "").strip()
    if default_id not in gateways:
        default_id = next(iter(gateways))
    mux = ProfileMux(gateways, default_id, base_env=base_env, base_data=base_data, web_dir=web_dir)
    if mcp_gateway.resolve_gateway_url(base_env):
        mux.sync_gateway_profiles_sync()
    return mux, {"profiles": list(mux.gateways), "default": default_id,
                 "profile": ctxs[default_id]["profile"], "data": base_data}
