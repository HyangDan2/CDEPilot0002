/**
 * CSRF token helper for HD2Lab nginx SSO (`GET /auth/session` -> `X-CSRF-Token`).
 * Best-effort: returns "" in standalone/dev mode where `/auth/session` is absent.
 */
const SAFE_METHODS = new Set(["GET", "HEAD"]);

let cachedToken: string | null = null;
let inflight: Promise<string> | null = null;
let baseFetch: typeof globalThis.fetch | null = null;

function rawFetch(): typeof globalThis.fetch {
  return baseFetch ?? globalThis.fetch.bind(globalThis);
}

/**
 * Fetch and cache the CSRF token from `GET /auth/session`.
 * Never throws; returns "" when `/auth/session` is unavailable or has no token.
 */
export async function getCsrfToken(forceRefresh = false): Promise<string> {
  if (!forceRefresh) {
    if (cachedToken !== null) return cachedToken;
    if (inflight) return inflight;
  } else {
    cachedToken = null;
  }

  const req = (async (): Promise<string> => {
    try {
      const res = await rawFetch()("/auth/session", {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
      });
      if (!res.ok) {
        cachedToken = "";
        return "";
      }
      const data = (await res.json()) as {
        csrf?: unknown;
        csrf_token?: unknown;
        csrfToken?: unknown;
      } | null;
      const token =
        typeof data?.csrf === "string" && data.csrf
          ? data.csrf
          : typeof data?.csrf_token === "string" && data.csrf_token
            ? data.csrf_token
            : typeof data?.csrfToken === "string" && data.csrfToken
              ? data.csrfToken
              : "";
      if (token) {
        cachedToken = token;
      }
      return token;
    } catch {
      cachedToken = "";
      return "";
    }
  })().finally(() => {
    if (inflight === req) inflight = null;
  });

  inflight = req;
  return req;
}

/**
 * Fetch wrapper that attaches `X-CSRF-Token` on non-GET/HEAD requests
 * and retries once on HTTP 403 after refreshing the token.
 */
export async function csrfFetch(input: RequestInfo | URL, init?: RequestInit): Promise<Response> {
  const fetchFn = rawFetch();
  const method = (init?.method ?? (input instanceof Request ? input.method : "GET")).toUpperCase();
  if (SAFE_METHODS.has(method)) {
    return fetchFn(input, init);
  }

  const headers = new Headers(init?.headers ?? (input instanceof Request ? input.headers : undefined));
  if (!headers.has("X-CSRF-Token")) {
    const token = await getCsrfToken();
    if (token) headers.set("X-CSRF-Token", token);
  }

  const retryInput = input instanceof Request && !input.bodyUsed ? input.clone() : input;
  const res = await fetchFn(input, { ...init, headers });

  if (res.status !== 403) {
    return res;
  }

  const refreshed = await getCsrfToken(true);
  if (!refreshed) {
    return res;
  }

  const retryHeaders = new Headers(headers);
  retryHeaders.set("X-CSRF-Token", refreshed);
  return fetchFn(retryInput, { ...init, headers: retryHeaders });
}

/**
 * Install `csrfFetch` as `globalThis.fetch` once so both `micro/api.ts` and
 * `@hd2lab/chai-web` (`/v1/runs`, `/v1/threads/{id}/resume`, `/v1/settings`, etc.)
 * automatically include `X-CSRF-Token`.
 */
export function installCsrfFetch(): void {
  if (baseFetch !== null || typeof globalThis.fetch !== "function") return;
  baseFetch = globalThis.fetch.bind(globalThis);
  globalThis.fetch = csrfFetch;
}
