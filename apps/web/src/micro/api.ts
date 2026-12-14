/**
 * Product-only endpoints served by the Micro Agent gateway (apps/backend/micro_backend/app.py).
 * Everything else goes through the vendored CHAI web adapter in ../chai.
 */
import { authHeaders, promptForToken } from "../chai/auth";

async function call(path: string, init?: RequestInit): Promise<Response> {
  let res = await fetch(path, authHeaders(init));
  if (res.status === 401 && promptForToken()) res = await fetch(path, authHeaders(init));
  return res;
}

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await call(path, init);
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
  source: "user" | "bundled";
  valid: boolean;
  error?: string;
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
export const listProfiles = () =>
  json<{ active: string; warnings: string[]; profiles: ProfileEntry[] }>("/v1/profiles");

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
