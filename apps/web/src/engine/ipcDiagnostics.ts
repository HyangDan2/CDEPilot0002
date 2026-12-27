/**
 * FIX-01(HF02): 첨부 IPC 실패 경계 관찰용 안전 진단 링 버퍼.
 * 기록 허용 필드: command, code, stage, origin, backend_status, dialog_entry 뿐이다.
 * 파일 이름·내용·경로·토큰·응답 본문은 기록하지 않는다.
 */

export type IpcDiagnostic = {
  at: number;
  command: string;
  code: string;
  stage: string;
  origin: string;
  backend_status: string;
  dialog_entry: boolean;
};

const MAX = 20;
const entries: IpcDiagnostic[] = [];

function safeOrigin(raw: unknown): string {
  if (typeof raw === "string" && raw.trim()) {
    const text = raw.trim();
    try {
      const url = new URL(text);
      return `${url.protocol}//${url.host}`;
    } catch {
      return text.replace(/[^a-zA-Z0-9:._-]/g, "").slice(0, 80) || "unknown";
    }
  }
  try {
    return globalThis.location?.origin || "unknown";
  } catch {
    return "unknown";
  }
}

function valueOf(obj: unknown, key: string): unknown {
  if (!obj || typeof obj !== "object") return undefined;
  return (obj as Record<string, unknown>)[key];
}

export function recordIpcDiagnostic(input: {
  command: string;
  code?: unknown;
  stage?: unknown;
  origin?: unknown;
  backend_status?: unknown;
  dialog_entry?: unknown;
}): IpcDiagnostic {
  const entry: IpcDiagnostic = {
    at: Date.now(),
    command: String(input.command || "unknown").slice(0, 64),
    code: String(input.code ?? "ipc_error").slice(0, 64),
    stage: String(input.stage ?? "native_invoke").slice(0, 64),
    origin: safeOrigin(input.origin),
    backend_status: String(input.backend_status ?? "unknown").slice(0, 64),
    dialog_entry: Boolean(input.dialog_entry),
  };
  entries.push(entry);
  if (entries.length > MAX) entries.splice(0, entries.length - MAX);
  return entry;
}

/** DesktopIpcError 또는 invoke payload에서 안전 필드만 추출한다. */
export function recordIpcError(command: string, error: unknown, fallback?: { stage?: string }): IpcDiagnostic {
  const code = valueOf(error, "code");
  const stage = valueOf(error, "stage") ?? fallback?.stage ?? "native_invoke";
  const origin = valueOf(error, "origin") ?? (error as { origin?: unknown })?.origin;
  const backend = valueOf(error, "backendStatus") ?? valueOf(error, "backend_status");
  const dialog = valueOf(error, "dialogEntry") ?? valueOf(error, "dialog_entry");
  return recordIpcDiagnostic({
    command,
    code,
    stage,
    origin,
    backend_status: backend,
    dialog_entry: dialog,
  });
}

export function listIpcDiagnostics(): IpcDiagnostic[] {
  return [...entries];
}

export function clearIpcDiagnostics(): void {
  entries.length = 0;
}
