/**
 * Subpath helper for serving the web bundle under a reverse-proxy prefix (e.g. /admin/micro-agent/).
 * Uses Vite's BASE_URL (configured via VITE_BASE_PATH, defaulting to "/").
 */
function normalizeBase(raw: string | undefined): string {
  const value = (raw ?? "/").trim();
  if (!value || value === "/") return "/";
  const withLead = value.startsWith("/") ? value : `/${value}`;
  return withLead.endsWith("/") ? withLead : `${withLead}/`;
}

export const BASE_PATH = normalizeBase(import.meta.env?.BASE_URL);

const PROFILE_STORAGE_KEY = "micro.profile";
let selectedProfileState: string | null | undefined;

function isEmbeddedPage(): boolean {
  if (typeof location === "undefined") return false;
  return Boolean(new URLSearchParams(location.hash.slice(1)).get("page"));
}

/**
 * Active profile ID selected in the browser tab.
 * Initialized from `?profile=<id>`, or `sessionStorage` when not embedded in `#page=...`.
 */
export function getSelectedProfile(): string | null {
  if (selectedProfileState !== undefined) return selectedProfileState;
  if (typeof location === "undefined") {
    selectedProfileState = null;
    return null;
  }
  const fromQuery = new URLSearchParams(location.search).get("profile")?.trim() || null;
  if (fromQuery) {
    selectedProfileState = fromQuery;
    return selectedProfileState;
  }
  if (!isEmbeddedPage()) {
    try {
      const fromStorage = sessionStorage.getItem(PROFILE_STORAGE_KEY)?.trim() || null;
      if (fromStorage) {
        selectedProfileState = fromStorage;
        return selectedProfileState;
      }
    } catch {
      /* storage blocked */
    }
  }
  selectedProfileState = null;
  return null;
}

/**
 * Persist the selected profile in memory, `sessionStorage` (when not embedded in `#page=`),
 * and the URL `?profile=<id>` query parameter via `history.replaceState`.
 */
export function setSelectedProfile(id: string | null): void {
  const next = id && id.trim() ? id.trim() : null;
  selectedProfileState = next;
  if (!isEmbeddedPage()) {
    try {
      if (next) sessionStorage.setItem(PROFILE_STORAGE_KEY, next);
      else sessionStorage.removeItem(PROFILE_STORAGE_KEY);
    } catch {
      /* storage blocked */
    }
  }
  if (typeof window !== "undefined") {
    const url = new URL(window.location.href);
    if (next) url.searchParams.set("profile", next);
    else url.searchParams.delete("profile");
    window.history.replaceState(window.history.state, "", `${url.pathname}${url.search}${url.hash}`);
  }
}

/** Active office session ID from `?session=<id>` query parameter, if present. */
export function getSelectedSession(): string | null {
  if (typeof location === "undefined") return null;
  return new URLSearchParams(location.search).get("session")?.trim() || null;
}

/** Prefix an absolute root-relative API path (e.g. "/v1/runs") with BASE_PATH and active profile/session query params. */
export function apiUrl(path: string): string {
  let resolved = path;
  if (path.startsWith("/") && BASE_PATH !== "/") {
    const prefix = BASE_PATH.slice(0, -1);
    resolved = path === "/" ? BASE_PATH : `${prefix}${path}`;
  }
  if (path.startsWith("/v1/")) {
    const qIdx = path.indexOf("?");
    const existingParams = qIdx !== -1 ? new URLSearchParams(path.slice(qIdx + 1)) : null;

    const profile = getSelectedProfile();
    if (profile && !existingParams?.has("profile")) {
      const sep = resolved.includes("?") ? "&" : "?";
      resolved = `${resolved}${sep}profile=${encodeURIComponent(profile)}`;
    }

    const session = getSelectedSession();
    if (session && !existingParams?.has("session")) {
      const sep = resolved.includes("?") ? "&" : "?";
      resolved = `${resolved}${sep}session=${encodeURIComponent(session)}`;
    }
  }
  return resolved;
}
