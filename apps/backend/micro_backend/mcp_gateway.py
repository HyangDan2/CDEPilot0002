"""Dynamic MCP Gateway profile discovery and in-memory Profile synthesis.

Queries ``hd2-mcp`` (``MCPilot0001``) ``/v1/agent/profiles`` and
``/v1/agent/profiles/{profileId}/manifest`` and synthesizes ``micro_profile.Profile``
instances in memory so ``ProfileMux`` can mount, hot-reload, and unmount them
without restarting the backend process.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass
from typing import Any

log = logging.getLogger("micro_backend.mcp_gateway")

_MCP_PROFILE_SUFFIX_RE = re.compile(r"/mcp/p/[^/]+/?$")

_OFFICE_ARTIFACT_SYSTEM_PROMPT = (
    "You are an office document assistant operating on multi-artifact sessions.\n"
    "- Always call `office_artifact_list` first to see all artifacts and their roles (`source`, `target`, `output`).\n"
    "- For large XLSX (up to 100k+ cells) or long DOCX (50+ pages), ALWAYS call `office_artifact_read` with "
    '`mode: "summary"` first, then use `find`, `range`, or `offset` for targeted details.\n'
    "- Use ONLY verified facts and numbers from the artifacts (never invent missing values; avoid double-counting "
    "subtotal/total rows).\n"
    "- Preserve exact source measurement units (e.g., 원, 천원, 억원, %, 건) unless the user explicitly asks to "
    "convert units; never guess or re-scale raw numbers into a different unit (such as 억원/만원) in prose when "
    "the unit is absent or ambiguous.\n"
    "- Always set `chart.unit` when creating charts with `office_artifact_create`, and always inspect `charts` "
    "returned by `office_artifact_read` on PPTX artifacts.\n"
    "- Use `office_artifact_create` to create cross-format outputs (`pptx`, `xlsx`, `docx`) in one structured call, "
    "or `office_artifact_applyChanges` to edit an existing `target` artifact.\n"
    "- Reply concisely in the user's language."
)


@dataclass
class GatewayProfileEntry:
    """A discovered remote gateway profile together with its sync metadata."""

    profile: Any  # micro_profile.Profile
    revision: int
    tools_count: int
    source: str = "gateway"


def resolve_gateway_url(environ: dict[str, str] | None = None) -> str:
    """Resolve the hd2-mcp gateway base URL from env.

    Prefers ``HD2_MCP_GATEWAY_URL``. When unset, gracefully derives the base URL
    from ``HD2_MCP_TODO_URL`` by stripping ``/mcp/p/<id>`` so existing deployments
    continue working with zero configuration changes.
    """
    env = os.environ if environ is None else environ
    explicit = (env.get("HD2_MCP_GATEWAY_URL") or "").strip().rstrip("/")
    if explicit:
        return explicit
    todo_url = (env.get("HD2_MCP_TODO_URL") or "").strip()
    if todo_url and "/mcp/p/" in todo_url:
        return _MCP_PROFILE_SUFFIX_RE.sub("", todo_url).rstrip("/")
    return ""


def resolve_auth_header(environ: dict[str, str] | None = None) -> str:
    """Return the configured ``HD2_MCP_AUTH_HEADER`` value, or empty string."""
    env = os.environ if environ is None else environ
    return (env.get("HD2_MCP_AUTH_HEADER") or "").strip()


def synthesize_profile(
    manifest: dict[str, Any],
    gateway_base: str,
    auth_header: str = "",
    summary: dict[str, Any] | None = None,
) -> GatewayProfileEntry:
    """Build an in-memory ``micro_profile.Profile`` from a gateway manifest."""
    import micro_profile as mp

    summary = summary or {}
    profile_id = str(manifest.get("profileId") or summary.get("profileId") or "").strip()
    if not profile_id:
        raise ValueError("gateway manifest missing profileId")

    name = str(manifest.get("name") or summary.get("name") or profile_id).strip()
    description = str(manifest.get("description") or summary.get("description") or "").strip()
    revision = int(manifest.get("revision") if manifest.get("revision") is not None else (summary.get("revision") or 0))

    raw_tools = manifest.get("tools") or []
    allow: list[str] = []
    approval_required: list[str] = []
    tool_count = 0
    has_office_artifacts = False
    for tool in raw_tools:
        if not isinstance(tool, dict):
            continue
        tname = str(tool.get("exposedName") or tool.get("name") or "").strip()
        if not tname:
            continue
        tool_count += 1
        if tname.startswith("office_artifact_"):
            has_office_artifacts = True
        # chai-host namespaces MCP tools as "{server_name}_{tool_name}".
        prefixed = f"{profile_id}_{tname}"
        allow.append(prefixed)
        if tname != prefixed:
            allow.append(tname)
        approval = tool.get("defaultApproval")
        if approval is None:
            approval = tool.get("approval")
        needs_approval = (
            str(approval).strip().lower() == "ask"
            if approval is not None
            else str(tool.get("effect") or "").strip().lower() == "write"
        )
        if needs_approval:
            approval_required.append(prefixed)
            if tname != prefixed:
                approval_required.append(tname)

    base = gateway_base.rstrip("/")
    server_cfg: dict[str, Any] = {
        "transport": "streamable_http",
        "url": f"{base}/mcp/p/{profile_id}",
    }
    if auth_header:
        server_cfg["headers"] = {"Authorization": auth_header}

    welcome = description or f"{name} 도구를 사용해 무엇을 도와드릴까요?"
    data: dict[str, Any] = {
        "schema": "micro-agent-profile/v1",
        "id": profile_id,
        "name": name,
        "description": description,
        "modules": {
            "attachments": False,
            "artifacts": False,
            "sessions": False,
            "mcp": True,
            "workspace": False,
            "memory": False,
            "subagents": False,
            "skills": False,
        },
        "mcp": {"servers": {profile_id: server_cfg}},
        "tools": {
            "allow": allow,
            "approval_required": approval_required,
        },
        "security": {
            "shell": False,
            "filesystem": "none",
            "allow_settings_edit": False,
        },
        "ui": {
            "title": name,
            "locale": "ko-KR",
            "density": "compact",
            "theme": "system",
            "welcome": welcome,
        },
    }
    if has_office_artifacts:
        data["system_prompt"] = _OFFICE_ARTIFACT_SYSTEM_PROMPT
    return GatewayProfileEntry(
        profile=mp.Profile(data=data, root=None),
        revision=revision,
        tools_count=tool_count,
    )


def fetch_gateway_profiles(
    gateway_url: str | None = None,
    auth_header: str | None = None,
    timeout: float = 3.0,
) -> list[GatewayProfileEntry]:
    """Fetch enabled profiles and their manifests from the hd2-mcp gateway.

    Returns an empty list cleanly (logging a warning) if the gateway URL is unset
    or unreachable so local profiles such as ``office`` keep working.
    """
    base = (gateway_url if gateway_url is not None else resolve_gateway_url()).strip().rstrip("/")
    if not base:
        return []
    auth = (auth_header if auth_header is not None else resolve_auth_header()).strip()
    headers = {"Authorization": auth} if auth else {}

    try:
        import httpx

        with httpx.Client(timeout=timeout) as client:
            resp = client.get(f"{base}/v1/agent/profiles", headers=headers)
            resp.raise_for_status()
            payload = resp.json()

            raw_profiles = payload.get("profiles") if isinstance(payload, dict) else None
            if not isinstance(raw_profiles, list):
                log.warning("mcp gateway %s returned unexpected /v1/agent/profiles payload", base)
                return []

            entries: list[GatewayProfileEntry] = []
            for item in raw_profiles:
                if not isinstance(item, dict):
                    continue
                if item.get("enabled") is False:
                    continue
                pid = str(item.get("profileId") or item.get("id") or "").strip()
                if not pid:
                    continue
                try:
                    mresp = client.get(f"{base}/v1/agent/profiles/{pid}/manifest", headers=headers)
                    mresp.raise_for_status()
                    manifest = mresp.json()
                    if not isinstance(manifest, dict):
                        raise ValueError("manifest payload is not a JSON object")
                    entries.append(synthesize_profile(manifest, base, auth, summary=item))
                except Exception as exc:  # noqa: BLE001 - skip individual broken manifest cleanly
                    log.warning("failed to fetch/synthesize gateway profile '%s' from %s: %s", pid, base, exc)
            return entries
    except Exception as exc:  # noqa: BLE001 - graceful degradation when gateway is offline
        log.warning("mcp gateway unreachable at %s: %s", base, exc)
        return []
