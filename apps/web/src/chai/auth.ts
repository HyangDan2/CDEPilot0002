/**
 * 서버 제품(CH2AI) 접근 토큰 (WO §4 인증·데이터 접근 경계).
 *
 * 백엔드가 CHAI_ACCESS_TOKEN으로 보호 모드로 뜨면 모든 /v1·/healthz 호출은 Bearer 토큰을 요구한다.
 * 토큰은 sessionStorage에만 담는다(설치·빌드 산출물에 쓰지 않고, 탭을 닫으면 사라진다).
 * 데스크톱(CHAI)에서는 백엔드가 셸이 띄운 127.0.0.1 전용이므로 토큰을 쓰지 않는다.
 */

const KEY = "chai.accessToken";

export const getToken = (): string => {
  try {
    return sessionStorage.getItem(KEY) ?? "";
  } catch {
    return "";
  }
};

export function setToken(token: string): void {
  try {
    if (token) sessionStorage.setItem(KEY, token);
    else sessionStorage.removeItem(KEY);
  } catch {
    /* storage 금지 환경에서는 인증 없이 진행(로컬 개발) */
  }
};

export function requestedProfile(): string {
  try {
    const hash = typeof location !== "undefined" ? location.hash.slice(1) : "";
    const fromHash = new URLSearchParams(hash).get("profile")?.trim();
    if (fromHash) return fromHash;
    const search = typeof location !== "undefined" ? location.search : "";
    return new URLSearchParams(search).get("profile")?.trim() ?? "";
  } catch {
    return "";
  }
}

/** init에 Authorization 및 X-Micro-Profile 헤더를 얹는다. */
export function authHeaders(init?: RequestInit): RequestInit {
  const token = getToken();
  const profile = requestedProfile();
  if (!token && !profile) return init ?? {};
  const headers = new Headers(init?.headers);
  if (token) headers.set("authorization", `Bearer ${token}`);
  if (profile && !headers.has("x-micro-profile")) headers.set("x-micro-profile", profile);
  return { ...init, headers };
}

/** 401이면 한 번 입력받고 저장한다. 입력 없으면 null(호출자는 실패를 그대로 노출한다). */
export function promptForToken(): string | null {
  const ask = (globalThis as { prompt?: (m: string) => string | null }).prompt;
  if (typeof ask !== "function") return null;
  const value = ask("이 Micro Agent 서버는 접근 토큰이 필요합니다. 토큰을 입력하세요." /* MW-P02 */)?.trim() ?? "";
  if (!value) return null;
  setToken(value);
  return value;
}

export const isUnauthorized = (status: number) => status === 401;
