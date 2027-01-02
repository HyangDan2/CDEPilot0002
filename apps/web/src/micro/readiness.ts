/**
 * App readiness (WO-MA-R10-UAT-HF01 FIX-02).
 *
 * The shell's splash page covers SHELL_INITIALIZING and BACKEND_STARTING; this page is served by the backend,
 * so it starts at BACKEND_READY. On the desktop it then calls one real native command (chai_backend_info) to
 * reach IPC_READY. MCP, profiles and settings are plain HTTP and never wait for a first chat or for IPC.
 *
 * Failures keep their layer so the screen can say which one broke:
 *  - tauri_acl:           the capability (ACL) refused the command for this window/origin,
 *  - origin_guard:        the shell's own origin check refused it (stale page after a backend restart),
 *  - backend_unavailable: the shell has no live backend child,
 *  - native_invoke:       any other native error,
 *  - http:                the backend did not answer over HTTP.
 * Nothing here retries in a loop, sleeps, or restarts the backend; recovery stays on the shell's own page.
 */

import { apiUrl } from "./basePath";
import { backendInfo, DesktopIpcError, isDesktop } from "@hd2lab/chai-web/desktop";

export type ReadinessState =
  | "SHELL_INITIALIZING"
  | "BACKEND_STARTING"
  | "BACKEND_READY"
  | "IPC_READY"
  | "BACKEND_UNAVAILABLE"
  | "RECOVERY_REQUIRED";

export type FailureKind = "tauri_acl" | "origin_guard" | "backend_unavailable" | "native_invoke" | "http";

export type Readiness = {
  state: ReadinessState;
  mode: "desktop" | "browser";
  origin: string;
  ipc: "ready" | "not_applicable" | "failed" | "checking";
  failure?: { kind: FailureKind; command?: string; code: string; stage: string; message: string };
  checked_at: string;
};

const now = () => new Date().toISOString();
const here = () => {
  try {
    return globalThis.location?.origin ?? "unknown";
  } catch {
    return "unknown";
  }
};

export function classifyIpcFailure(error: unknown): { kind: FailureKind; code: string; stage: string; message: string } {
  const message = error instanceof Error ? error.message : String(error);
  if (error instanceof DesktopIpcError) {
    if (error.stage === "tauri_acl" || error.code === "permission_denied") {
      return { kind: "tauri_acl", code: error.code, stage: error.stage, message };
    }
    if (error.code === "backend_unavailable") return { kind: "backend_unavailable", code: error.code, stage: error.stage, message };
    if (error.code.startsWith("ipc_origin") || error.stage === "origin_guard") {
      return { kind: "origin_guard", code: error.code, stage: error.stage, message };
    }
    return { kind: "native_invoke", code: error.code, stage: error.stage, message };
  }
  return { kind: "native_invoke", code: "ipc_error", stage: "native_invoke", message };
}

export async function checkReadiness(): Promise<Readiness> {
  const mode = isDesktop() ? "desktop" : "browser";
  const origin = here();
  try {
    const r = await fetch(apiUrl("/healthz"), { cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
  } catch (e) {
    return {
      state: "BACKEND_UNAVAILABLE",
      mode,
      origin,
      ipc: mode === "desktop" ? "checking" : "not_applicable",
      failure: { kind: "http", code: "healthz_failed", stage: "http", message: e instanceof Error ? e.message : String(e) },
      checked_at: now(),
    };
  }
  if (mode === "browser") return { state: "BACKEND_READY", mode, origin, ipc: "not_applicable", checked_at: now() };
  try {
    const info = await backendInfo();
    if (info && info.origin && info.origin !== origin) {
      // The shell now manages another backend origin: this page is stale and must go through recovery.
      return {
        state: "RECOVERY_REQUIRED",
        mode,
        origin,
        ipc: "failed",
        failure: { kind: "origin_guard", command: "chai_backend_info", code: "origin_changed", stage: "origin_guard",
                   message: `shell backend origin is ${info.origin}` },
        checked_at: now(),
      };
    }
    return { state: "IPC_READY", mode, origin, ipc: "ready", checked_at: now() };
  } catch (e) {
    const f = classifyIpcFailure(e);
    const state: ReadinessState =
      f.kind === "backend_unavailable" ? "BACKEND_UNAVAILABLE" : f.kind === "origin_guard" ? "RECOVERY_REQUIRED" : "BACKEND_READY";
    return { state, mode, origin, ipc: "failed", failure: { ...f, command: "chai_backend_info" }, checked_at: now() };
  }
}
