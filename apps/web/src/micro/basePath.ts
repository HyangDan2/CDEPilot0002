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

/** Prefix an absolute root-relative API path (e.g. "/v1/runs") with BASE_PATH. */
export function apiUrl(path: string): string {
  if (!path.startsWith("/") || BASE_PATH === "/") return path;
  const prefix = BASE_PATH.slice(0, -1);
  return path === "/" ? BASE_PATH : `${prefix}${path}`;
}
