/**
 * Product-only endpoints served by the Micro Agent gateway (apps/backend/micro_backend/app.py).
 * Everything else goes through the @hd2lab/chai-web client package.
 */
import { authHeaders, promptForToken } from "@hd2lab/chai-web/auth";
import { apiUrl } from "./basePath";
import { csrfFetch } from "./csrf";

async function call(path: string, init?: RequestInit): Promise<Response> {
  const url = apiUrl(path);
  let res = await csrfFetch(url, authHeaders(init));
  if (res.status === 401 && promptForToken()) res = await csrfFetch(url, authHeaders(init));
  return res;
}

async function parseJson<T>(res: Response): Promise<T> {
  const text = await res.text();
  if (!res.ok) {
    let detail = text.slice(0, 300);
    try {
      detail = (JSON.parse(text) as { detail?: string }).detail ?? detail;
    } catch {
      /* plain text error */
    }
    throw new Error(`HTTP ${res.status} ${detail}`);
  }
  return JSON.parse(text) as T;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  return parseJson<T>(await call(path, init));
}

/** The page this chat window is embedded in (`#page=<id>`), if any. It serves the tools of the conversation. */
export const embeddingPage = (): string | null => new URLSearchParams(location.hash.slice(1)).get("page");

export const bindPage = (pageId: string, threadId: string) =>
  json<{ connected: boolean }>("/v1/page/bind", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ page_id: pageId, thread_id: threadId }),
  });

export type Modules = Record<string, boolean>;

export type ProfileUi = {
  title?: string;
  welcome?: string;
  density?: "compact" | "comfortable";
  theme?: "mono-light" | "mono-dark" | "system";
  suggestions?: string[];
  locale?: "ko-KR" | "en-US";
  logo?: string;
};

export type ActiveProfile = {
  schema: string;
  id: string;
  name: string;
  description?: string;
  modules?: Modules;
  tools?: { allow?: string[]; approval_required?: string[] };
  security?: { shell?: boolean; filesystem?: string; allow_settings_edit?: boolean };
  ui?: ProfileUi;
};

export type ProfileEntry = {
  id: string;
  name: string;
  description?: string;
  source: "user" | "bundled" | "gateway";
  valid: boolean;
  mounted?: boolean;
  revision?: number;
  tools_count?: number;
  error?: string;
};

export type ProfilesResponse = {
  active: string;
  warnings: string[];
  profiles: ProfileEntry[];
};

export type Capabilities = {
  contract_version: string;
  product_version: string;
  engine: { name: string; source_commit_sha: string; version: string };
  modules: Modules;
  mcp_transports: string[];
  unsupported: string[];
  active_profile: string;
  profile_modules: Modules;
};

export const getCapabilities = () => json<Capabilities>("/v1/capabilities");
export const getProfile = () => json<ActiveProfile>("/v1/profile");
export const listProfiles = () => json<ProfilesResponse>("/v1/profiles");

export async function refreshProfiles(): Promise<ProfilesResponse> {
  const res = await call("/v1/profiles/refresh", { method: "POST" });
  if (res.status === 404 || res.status === 405) return listProfiles();
  return parseJson<ProfilesResponse>(res);
}

export const selectProfile = (id: string) =>
  json<{ selected: string; restart_required: boolean }>("/v1/profile/select", {
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ id }),
  });

export async function importProfile(file: File): Promise<{ imported: string; warnings: string[] }> {
  return json("/v1/profile/import", {
    method: "POST",
    headers: { "content-type": "application/zip" },
    body: await file.arrayBuffer(),
  });
}

/** Downloads through fetch so the optional API token is sent; a plain link would drop it. */
export async function exportProfile(id: string): Promise<void> {
  const res = await call(`/v1/profile/export/${encodeURIComponent(id)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const blob = await res.blob();
  const url = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = url;
  a.download = `${id}.profile.zip`;
  a.click();
  setTimeout(() => URL.revokeObjectURL(url), 1000);
}

/** Artifact download with the token attached (thread files are behind /v1). */
export async function downloadUrl(url: string, name: string): Promise<void> {
  const res = await call(url);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const blob = await res.blob();
  const href = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = href;
  a.download = name;
  a.click();
  setTimeout(() => URL.revokeObjectURL(href), 1000);
}

/** Profile logo as an object URL (token-aware); null when the profile has none. */
export async function profileLogoUrl(): Promise<string | null> {
  const res = await call("/v1/profile/logo");
  if (!res.ok) return null;
  return URL.createObjectURL(await res.blob());
}

// ---------------------------------------------------------------- MCP management (WO-MA-R10-UAT-HF01 FIX-04)
// Chat-independent: the backend probes MCP servers itself (engine patch MA-P06); no run or provider key needed.

export type McpProbeServer = {
  connected: boolean;
  error: string | null;
  server_info: { name: string; version: string } | null;
  protocol_version: string | null;
  list_changed: boolean | null;
  tools: string[];
  schemas: Record<string, unknown>;
  output_schemas: Record<string, unknown>;
  descriptions: Record<string, string>;
  agent_allowed: Record<string, boolean>;
  duration_ms: number;
  // Engine patch MA-P08: how the server process ended when it was started alone after a failed probe.
  diagnosis?: McpDiagnosis | null;
};

export type McpDiagnosis = {
  exit_code: number | null;
  fatal: string | null;
  stderr_tail: string;
  still_running: boolean;
  launch_error: string | null;
  runtime_version: string | null;
  wait_s: number;
};

export type McpProbe = {
  state: "not_probed" | "probing" | "ok" | "partial" | "failed" | "empty";
  checked_at: string | null;
  stale: boolean;
  servers: Record<string, McpProbeServer>;
};

export type McpRegistryEntry = {
  transport: "stdio" | "sse" | "streamable_http";
  command?: string | null;
  args: string[];
  url?: string | null;
  policy: { default?: string; blocked?: boolean; approval?: boolean };
};

export type McpView = {
  registry: Record<string, McpRegistryEntry>;
  effective: string[];
  view: Record<string, { state: string; source: string; approval: boolean }>;
  tools: string[];
  status: Record<string, { connected: boolean; error: string | null; tools: string[] }>;
  probe: McpProbe;
  allowlist: string[] | null;
};

export const getMcpView = () => json<McpView>("/v1/mcp");
export const probeMcp = () => json<McpView>("/v1/mcp/probe", { method: "POST" });
export const saveMcpServer = (name: string, body: Record<string, unknown>) =>
  json<McpView>(`/v1/mcp/servers/${encodeURIComponent(name)}`, {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify(body),
  });
export const removeMcpServer = (name: string) =>
  json<McpView>(`/v1/mcp/servers/${encodeURIComponent(name)}`, { method: "DELETE" });
