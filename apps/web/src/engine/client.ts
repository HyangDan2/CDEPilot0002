/**
 * Micro Agent Engine REST 보조 경로 (SSE 이외) — 세션 목록/복원, 산출물, 취소.
 * 백엔드: apps/backend/micro_backend/engine/app.py. 시크릿은 응답에 없다 (R10.4).
 */

import type { ThreadMessageLike } from "@assistant-ui/react";

import { authHeaders, promptForToken } from "./auth";
import { apiUrl } from "../micro/basePath";

type MessageContent = NonNullable<ThreadMessageLike["content"]>;

export type SessionInfo = {
  thread_id: string;
  title: string | null;
  provider: string | null;
  model: string | null;
  reasoning: string | null;
  turns: number;
  created_at: number;
  updated_at: number;
  workspace_id: string | null;
};

export type FileEntry = { path: string; encoding: string | null; chars: number };

type HistoryPart = {
  type: string;
  text?: string;
  toolCallId?: string;
  toolName?: string;
  args?: Record<string, unknown>;
  argsText?: string;
  result?: string;
  resultChars?: number;
  resultTruncated?: boolean;
  isError?: boolean;
};

type HistoryMessage = { role: "user" | "assistant" | "system"; parts: HistoryPart[] };

export type WorkspaceState = "general" | "unbound" | "active" | "unavailable";

type ThreadResponse = {
  thread_id: string;
  turns: number;
  messages: HistoryMessage[];
  files: string[];
  workspace: WorkspaceInfo | null;
  workspace_id?: string | null;
  workspace_state?: WorkspaceState;
  provider: string | null;
  reasoning: string | null;
  pending: PendingApproval[];
};

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const url = apiUrl(path);
  let res = await fetch(url, authHeaders(init));
  if (res.status === 401 && promptForToken()) res = await fetch(url, authHeaders(init));
  if (!res.ok) {
    const raw = (await res.text()).slice(0, 500);
    let detail = raw;
    try {
      const parsed = JSON.parse(raw) as { detail?: unknown };
      if (typeof parsed.detail === "string") detail = parsed.detail;
    } catch {
      // JSON이 아니면 원문을 그대로 쓴다.
    }
    throw new Error(`HTTP ${res.status} — ${detail}`);
  }
  return (await res.json()) as T;
}

function send<T>(path: string, method: string, body?: unknown): Promise<T> {
  return json<T>(path, {
    method,
    ...(body === undefined ? {} : { headers: { "content-type": "application/json" }, body: JSON.stringify(body) }),
  });
}

// ---------------------------------------------------------------- 워크스페이스 (S01-U01/U02)

export type WorkspaceInfo = {
  id: string;
  name: string;
  path: string;
  created_at: number;
  updated_at: number;
  last_opened_at: number;
  exists?: boolean;
  writable?: boolean;
};

export type WorkspaceEntry = {
  name: string;
  path: string;
  type: "dir" | "file";
  size: number | null;
  mtime: number;
};

export type WorkspaceFile = {
  path: string;
  encoding: "utf-8" | "base64";
  content: string;
  size: number;
  mtime: number;
};

export const listWorkspaces = () =>
  json<{ workspaces: WorkspaceInfo[]; active_id: string | null }>("/v1/workspaces");

export const addWorkspace = (path: string, name?: string) =>
  send<{ workspace: WorkspaceInfo; existed: boolean; workspaces: WorkspaceInfo[] }>("/v1/workspaces", "POST", {
    path,
    name,
  });

export const renameWorkspace = (id: string, name: string) =>
  send<{ workspace: WorkspaceInfo; workspaces: WorkspaceInfo[] }>(
    `/v1/workspaces/${encodeURIComponent(id)}`,
    "PATCH",
    { name },
  );

export const removeWorkspace = (id: string) =>
  send<{ removed: boolean; files_deleted: boolean; workspaces: WorkspaceInfo[] }>(
    `/v1/workspaces/${encodeURIComponent(id)}`,
    "DELETE",
  );

export const openWorkspace = (id: string) =>
  send<{ workspace: WorkspaceInfo }>(`/v1/workspaces/${encodeURIComponent(id)}/open`, "POST");

export const listWorkspaceDir = (id: string, path = "/") =>
  json<{ path: string; entries: WorkspaceEntry[] }>(
    `/v1/workspaces/${encodeURIComponent(id)}/ls?path=${encodeURIComponent(path)}`,
  );

export const readWorkspaceFile = (id: string, path: string) =>
  json<WorkspaceFile>(`/v1/workspaces/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`);

export const writeWorkspaceFile = (id: string, path: string, content: string, encoding: "utf-8" | "base64" = "utf-8") =>
  send<{ entry: WorkspaceEntry }>(
    `/v1/workspaces/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`,
    "PUT",
    { content, encoding },
  );

export const mkdirWorkspace = (id: string, path: string) =>
  send<{ entry: WorkspaceEntry }>(`/v1/workspaces/${encodeURIComponent(id)}/mkdir`, "POST", { path });

export const renameWorkspaceEntry = (id: string, source: string, target: string) =>
  send<{ entry: WorkspaceEntry }>(`/v1/workspaces/${encodeURIComponent(id)}/rename`, "POST", { source, target });

export const deleteWorkspaceEntry = (id: string, path: string) =>
  send<{ deleted: boolean }>(`/v1/workspaces/${encodeURIComponent(id)}/file?path=${encodeURIComponent(path)}`, "DELETE");

export const uploadWorkspaceFile = (id: string, path: string, name: string, data: string) =>
  send<{ entry: WorkspaceEntry }>(`/v1/workspaces/${encodeURIComponent(id)}/upload`, "POST", { path, name, data });

export const workspaceDownloadUrl = (id: string, path: string) =>
  apiUrl(`/v1/workspaces/${encodeURIComponent(id)}/download?path=${encodeURIComponent(path)}`);

export const listSessions = (limit = 30, workspaceId?: string | null, general = false) =>
  json<{ sessions: SessionInfo[] }>(
    `/v1/sessions?limit=${limit}` +
      (general ? "&general=true" : workspaceId ? `&workspace_id=${encodeURIComponent(workspaceId)}&include_unbound=true` : ""),
  ).then((r) => r.sessions);

/** parts -> assistant-ui content (ThreadMessageLike). 계약 밖 part type은 버리지 않고 텍스트로 남긴다. */
export function toThreadMessages(messages: HistoryMessage[]): ThreadMessageLike[] {
  return messages.map((m) => ({
    role: m.role,
    // 백엔드가 돌려준 args는 임의 JSON이다 — assistant-ui의 ReadonlyJSONValue 규격과 동일하므로 단언한다.
    content: m.parts.map((p) => {
      if (p.type === "text") return { type: "text", text: p.text ?? "" };
      if (p.type === "tool-call") {
        return {
          type: "tool-call",
          toolCallId: p.toolCallId,
          toolName: p.toolName ?? "tool",
          args: p.args ?? {},
          argsText: p.argsText ?? "",
          result: p.result,
          resultChars: p.resultChars,
          resultTruncated: p.resultTruncated,
          isError: p.isError,
        };
      }
      return { type: "text", text: `[${p.type}]` };
    }) as MessageContent,
  }));
}

export type PendingApproval = {
  tools: { name?: string | null; args?: Record<string, unknown>; description?: string }[];
  allowed_decisions?: string[];
};

/** 복원된 대화의 미완료 도구 호출에 대기 승인 표시를 붙인다 — 카드가 '실행 중'이 아니라 '승인 대기'로 보여야 한다. */
function withPendingApprovals(messages: ThreadMessageLike[], pending: PendingApproval[], threadId: string): void {
  pending.forEach((item, index) => {
    const tool = item.tools?.[0];
    if (!tool?.name) return;
    const decisions = item.allowed_decisions?.length ? item.allowed_decisions : ["approve", "reject"];
    let target: Record<string, unknown> | null = null;
    let fallback: Record<string, unknown> | null = null;
    for (let i = messages.length - 1; i >= 0 && !target; i--) {
      const content = messages[i].content;
      if (!Array.isArray(content)) continue;
      for (let j = content.length - 1; j >= 0; j--) {
        const part = content[j] as unknown as Record<string, unknown>;
        if (part.type !== "tool-call" || part.toolName !== tool.name || part.result !== undefined || part.approval) continue;
        fallback ??= part;
        if (JSON.stringify(part.args ?? {}) === JSON.stringify(tool.args ?? {})) {
          target = part;
          break;
        }
      }
    }
    const part = target ?? fallback;
    if (!part) return;
    part.approval = {
      id: `restored:${threadId}:${index}`,
      prompt: `도구 실행 승인: ${tool.name}`,
      allowedDecisions: decisions,
    };
  });
}

export async function loadThread(
  threadId: string,
): Promise<{
  messages: ThreadMessageLike[];
  files: string[];
  pending: PendingApproval[];
  workspace: WorkspaceInfo | null;
  workspaceId: string | null;
  workspaceState: WorkspaceState;
  provider: string | null;
  reasoning: string;
}> {
  const r = await json<ThreadResponse>(`/v1/threads/${encodeURIComponent(threadId)}`);
  const messages = toThreadMessages(r.messages);
  const pending = r.pending ?? [];
  withPendingApprovals(messages, pending, threadId);
  const workspace = r.workspace ?? null;
  const workspaceId = r.workspace_id ?? workspace?.id ?? null;
  const workspaceState: WorkspaceState =
    r.workspace_state ?? (workspaceId ? (workspace?.exists === false ? "unavailable" : "active") : "general");
  return {
    messages,
    files: r.files,
    pending,
    workspace,
    workspaceId,
    workspaceState,
    provider: r.provider ?? null,
    reasoning: r.reasoning ?? "default",
  };
}

/** 승인 대기 세션을 트레이에서 재개할 때 쓴다. SSE 본문은 끝까지 읽어 그래프가 멈추지 않게 한다. */
export async function resumeThread(
  threadId: string,
  decision: string,
  provider?: string | null,
  workspaceId: string | null = null,
): Promise<void> {
  const res = await fetch(apiUrl(`/v1/threads/${encodeURIComponent(threadId)}/resume`), authHeaders({
    method: "POST",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({
      decisions: [{ type: decision }],
      workspace_id: workspaceId,
      ...(provider ? { provider } : {}),
    }),
  }));
  if (!res.ok) throw new Error(`HTTP ${res.status} ${(await res.text()).slice(0, 200)}`);
  await res.text();
}

export const listFiles = (threadId: string) =>
  json<{ files: FileEntry[] }>(`/v1/threads/${encodeURIComponent(threadId)}/files`).then((r) => r.files);

export const cancelRun = (threadId: string) =>
  json<{ cancelled: boolean; reason?: string }>(`/v1/threads/${encodeURIComponent(threadId)}/cancel`, { method: "POST" });

export const fileUrl = (threadId: string, path: string) =>
  apiUrl(`/v1/threads/${encodeURIComponent(threadId)}/files/${path.replace(/^\//, "")}`);

export type MemoryInfo = {
  namespace: string;
  sources: { path: string; store_key: string; exists: boolean; chars: number; head: string }[];
  keys: { key: string; path: string; chars: number }[];
  indexed: { chunks: number; indexed_at: number | null };
};

export const loadMemory = () => json<MemoryInfo>("/v1/memory");

export type SkillInfo = { key: string; path: string; skill_name: string; chars: number; head: string };

export const loadSkills = () => json<{ namespace: string; sources: string[]; skills: SkillInfo[] }>("/v1/skills");

/** FIX-07/V05: Slash 도구 발견은 실제 활성 Registry만 읽는다(가짜 명령 금지). */
export type ToolRegistry = { native: string[]; mcp: string[]; assembled: boolean };

export const loadToolRegistry = (threadId?: string | null, workspaceId?: string | null) => {
  const q = new URLSearchParams();
  if (threadId) q.set("thread_id", threadId);
  if (workspaceId) q.set("workspace_id", workspaceId);
  const suffix = q.toString() ? `?${q}` : "";
  return json<ToolRegistry>(`/v1/tools${suffix}`);
};

/** 첨부 -> RunRequest.attachments 규격 (이미지는 base64, 텍스트는 UTF-8 원문). */
export type AgentAttachment = { name: string; mime: string; data: string };

/** Host와 같은 상한 (FIX-02). Desktop 네이티브 경로와 브라우저 경로가 동일 계약을 쓴다. */
export const MAX_ATTACHMENTS = 10;
export const MAX_TEXT_ATTACHMENT_BYTES = 200_000;
export const MAX_IMAGE_ATTACHMENT_BYTES = 600_000;

const IMAGE_MIME_BY_EXT: Record<string, string> = {
  png: "image/png",
  jpg: "image/jpeg",
  jpeg: "image/jpeg",
  webp: "image/webp",
  gif: "image/gif",
};
const TEXT_MIME_BY_EXT: Record<string, string> = {
  txt: "text/plain",
  md: "text/markdown",
  markdown: "text/markdown",
  csv: "text/csv",
  json: "application/json",
};

function extOf(name: string): string {
  const at = name.lastIndexOf(".");
  return at >= 0 ? name.slice(at + 1).toLowerCase() : "";
}

function sniffImageType(bytes: Uint8Array): string | null {
  if (bytes.length >= 8 && bytes[0] === 0x89 && bytes[1] === 0x50 && bytes[2] === 0x4e && bytes[3] === 0x47) {
    return "image/png";
  }
  if (bytes.length >= 3 && bytes[0] === 0xff && bytes[1] === 0xd8 && bytes[2] === 0xff) return "image/jpeg";
  if (bytes.length >= 6) {
    const head = String.fromCharCode(...bytes.subarray(0, 6));
    if (head === "GIF87a" || head === "GIF89a") return "image/gif";
  }
  if (bytes.length >= 12) {
    const riff = String.fromCharCode(...bytes.subarray(0, 4));
    const webp = String.fromCharCode(...bytes.subarray(8, 12));
    if (riff === "RIFF" && webp === "WEBP") return "image/webp";
  }
  return null;
}

function base64Of(bytes: Uint8Array): string {
  let bin = "";
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return btoa(bin);
}

/** 첨부를 읽기 전에 mime을 확장자 기준으로 확정한다 — 브라우저의 빈 type/오분류를 그대로 믿지 않는다. */
export async function readAttachment(file: File): Promise<AgentAttachment> {
  const ext = extOf(file.name);
  const declared = file.type.toLowerCase().split(";")[0].trim();
  const imageMime = IMAGE_MIME_BY_EXT[ext];
  const textMime = TEXT_MIME_BY_EXT[ext] ?? (declared.startsWith("text/") ? declared : "");
  if (imageMime) {
    if (file.size > MAX_IMAGE_ATTACHMENT_BYTES) {
      throw new Error(`${file.name}이 이미지 상한(${MAX_IMAGE_ATTACHMENT_BYTES}B)을 넘습니다`);
    }
    const bytes = new Uint8Array(await file.arrayBuffer());
    if (sniffImageType(bytes) !== imageMime) {
      throw new Error(`${file.name}의 실제 이미지 형식이 확장자와 다릅니다`);
    }
    return { name: file.name, mime: imageMime, data: base64Of(bytes) };
  }
  if (textMime) {
    if (file.size > MAX_TEXT_ATTACHMENT_BYTES) {
      throw new Error(`${file.name}이 텍스트 상한(${MAX_TEXT_ATTACHMENT_BYTES}B)을 넘습니다`);
    }
    let data: string;
    try {
      data = new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer());
    } catch {
      throw new Error(`${file.name}이 UTF-8 텍스트가 아닙니다`);
    }
    if (data.includes("\u0000")) throw new Error(`${file.name}은 텍스트가 아닙니다`);
    return { name: file.name, mime: textMime, data };
  }
  throw new Error(`${file.name}: 지원하지 않는 형식입니다 (이미지·TXT·MD·CSV·JSON만 가능)`);
}

// ---------------------------------------------------------------- Dynamic MCP 관리 (HF01 FIX-05A/B)

export type McpServerView = {
  transport: "stdio" | "sse" | "streamable_http";
  command?: string | null;
  args: string[];
  url?: string | null;
  env_keys: string[];
  header_keys: string[];
  policy: { default?: "enabled" | "disabled"; blocked?: boolean; approval?: boolean };
};

export type McpState = {
  registry: Record<string, McpServerView>;
  overrides: { workspace: Record<string, string>; session: Record<string, string> };
  effective: string[];
  view: Record<string, { state: string; source: string; approval: boolean }>;
  tools: string[];
  catalog: Record<string, { server: string; schema_hash: string; approval: boolean }>;
  status: Record<string, { connected: boolean; error: string | null; tools: string[] }>;
  conflicts: { name: string; action: string; kept: string }[];
};

export const getMcp = (threadId?: string | null, workspaceId?: string | null) => {
  const q = new URLSearchParams();
  if (threadId) q.set("thread_id", threadId);
  if (workspaceId) q.set("workspace_id", workspaceId);
  const suffix = q.toString() ? `?${q}` : "";
  return json<McpState>(`/v1/mcp${suffix}`);
};

export const putMcpServer = (name: string, body: Record<string, unknown>) =>
  send<McpState & { saved: boolean }>(`/v1/mcp/servers/${encodeURIComponent(name)}`, "PUT", body);

export const deleteMcpServer = (name: string) =>
  send<McpState & { removed: boolean }>(`/v1/mcp/servers/${encodeURIComponent(name)}`, "DELETE");

export const putMcpOverride = (body: {
  scope: "workspace" | "session";
  scope_id: string;
  server: string;
  state: "inherit" | "enabled" | "disabled";
}) => send<{ applied: string }>("/v1/mcp/overrides", "PUT", body);

export const deleteMcpOverride = (scope: string, scopeId: string, server?: string) => {
  const q = new URLSearchParams({ scope, scope_id: scopeId });
  if (server) q.set("server", server);
  return send<{ removed: number }>(`/v1/mcp/overrides?${q}`, "DELETE");
};

export const refreshMcp = () => send<{ refreshed: boolean; applied: string }>("/v1/mcp/refresh", "POST");
