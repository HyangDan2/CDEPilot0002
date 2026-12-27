/**
 * 데스크톱 셸(Tauri) IPC 브리지 (WO-CHAI-B01-PHASE4 §3/§4, HF02-A).
 *
 * 계약은 Tauri v2 `window.__TAURI__.core.invoke(cmd, args)`다. 셸이 없으면 모든 함수가 null을
 * 반환하고 호출자는 브라우저 경로(<input type=file>, <a download>)로 폴백한다.
 * IPC 예외는 null로 숨기지 않는다 — 사용자 취소(명령이 null 반환)와 실제 오류를 구분한다.
 */

import { recordIpcDiagnostic } from "./ipcDiagnostics";

type Invoke = <T>(cmd: string, args?: Record<string, unknown>) => Promise<T>;
type TauriGlobal = { __TAURI__?: { core?: { invoke?: Invoke } } };

function invokeFn(): Invoke | undefined {
  const tauri = (globalThis as TauriGlobal).__TAURI__;
  const invoke = tauri?.core?.invoke;
  return typeof invoke === "function" ? invoke.bind(tauri?.core) : undefined;
}

/** 데스크톱 셸 안에서 열리고 있는가 (제품명·첨부/저장 경로 분기에 쓴다). */
export const isDesktop = (): boolean => Boolean(invokeFn());

function field(obj: unknown, ...keys: string[]): unknown {
  if (!obj || typeof obj !== "object") return undefined;
  const rec = obj as Record<string, unknown>;
  for (const key of keys) {
    if (rec[key] !== undefined && rec[key] !== null) return rec[key];
  }
  return undefined;
}

export class DesktopIpcError extends Error {
  readonly command: string;
  readonly code: string;
  readonly stage: string;
  readonly origin: string;
  readonly backendStatus: string;
  readonly dialogEntry: boolean;

  constructor(command: string, cause: unknown) {
    const payload = cause as { code?: unknown; message?: unknown } | null;
    const detail =
      typeof payload?.message === "string"
        ? payload.message
        : cause instanceof Error
          ? cause.message
          : typeof cause === "string"
            ? cause
            : JSON.stringify(cause);
    const text = `${detail} ${cause instanceof Error ? cause.name : ""}`;
    const acl = /not allowed|capability|permission|acl/i.test(text);
    const rawCode = field(cause, "code");
    const code = typeof rawCode === "string" ? rawCode : acl ? "permission_denied" : "ipc_error";
    const rawStage = field(cause, "stage");
    const rawOrigin = field(cause, "origin");
    const rawBackend = field(cause, "backend_status", "backendStatus");
    const rawDialog = field(cause, "dialog_entry", "dialogEntry");
    super(`${command} IPC 실패: ${detail}`);
    this.name = "DesktopIpcError";
    this.command = command;
    this.code = code;
    this.stage = typeof rawStage === "string" ? rawStage : acl ? "tauri_acl" : "native_invoke";
    this.origin =
      typeof rawOrigin === "string"
        ? rawOrigin
        : (() => {
            try {
              return globalThis.location?.origin ?? "unknown";
            } catch {
              return "unknown";
            }
          })();
    this.backendStatus = typeof rawBackend === "string" ? rawBackend : "unknown";
    this.dialogEntry = rawDialog === true || rawDialog === "true";
  }
}

/** IPC 권한/오리진 거부와 백엔드 장애를 화면에서 구분하기 위한 판별자. */
export function isIpcPermissionError(error: unknown): boolean {
  if (error instanceof DesktopIpcError) {
    if (error.stage === "tauri_acl") return true;
    if (error.code.startsWith("ipc_origin") || error.code === "not_allowed" || error.code === "permission_denied") {
      return true;
    }
  }
  const text = error instanceof Error ? error.message : String(error);
  return /not allowed|capability|permission|acl|ipc_origin_denied/i.test(text);
}

export function isBackendUnavailableError(error: unknown): boolean {
  return error instanceof DesktopIpcError && error.code === "backend_unavailable";
}

export type BackendStatus = { alive: boolean; port: number; healthy: boolean; log_tail: string[] };
export type BackendInfo = {
  port: number;
  origin: string;
  data_dir: string;
  web_dir: string;
  sidecar: string;
  alive?: boolean;
  healthy?: boolean;
  log_tail?: string[];
};
export type PickedFile = {
  name: string;
  mime: string;
  data: string;
  bytes: number;
  encoding: "base64" | "utf-8";
};
export type PickOutcome = { status: "cancelled" } | { status: "picked"; file: PickedFile };

async function call<T>(cmd: string, args?: Record<string, unknown>): Promise<T | null> {
  const invoke = invokeFn();
  if (!invoke) return null;
  try {
    return await invoke<T>(cmd, args);
  } catch (e) {
    const error = new DesktopIpcError(cmd, e);
    recordIpcDiagnostic({
      command: cmd,
      code: error.code,
      stage: error.stage,
      origin: error.origin,
      backend_status: error.backendStatus,
      dialog_entry: error.dialogEntry,
    });
    throw error;
  }
}

export const backendStatus = () => call<BackendStatus>("chai_backend_status");
export const backendInfo = () => call<BackendInfo>("chai_backend_info");
export type RestartOutcome = { port: number; origin: string; origin_changed: boolean; navigated: boolean };
/** V02: 셸이 새 Sidecar를 건강 확인 후 실제 신규 Origin으로 WebView를 이동한다. */
export const restartBackend = () => call<RestartOutcome>("chai_restart_backend");
/** 사용자가 폴더 선택을 취소하면 null. IPC 오류는 DesktopIpcError로 던진다. */
export const pickFolder = () => call<string | null>("chai_pick_folder");
/** 사용자가 파일 선택을 취소하면 status:"cancelled". 실패는 DesktopIpcError(code)로 던진다. */
export const pickAttachment = () => call<PickOutcome>("chai_pick_attachment");
/** 사용자가 저장을 취소하면 null. IPC 오류는 DesktopIpcError로 던진다. */
export const saveArtifact = (name: string, data: string) =>
  call<string | null>("chai_save_attachment", { name, data });
export const openDataDir = () => call<null>("chai_open_data_dir");
