import { authHeaders, promptForToken } from "./auth";
import { apiUrl } from "../micro/basePath";

/**
 * CHAI Host SSE 계약 클라이언트 — 7종 이벤트만 인정한다.
 * 계약: run.start · message.delta · tool.call · tool.approval.required · tool.result · run.end · run.error
 */

export const CONTRACT_EVENTS = [
  "run.start",
  "message.delta",
  "tool.call",
  "tool.approval.required",
  "tool.result",
  "run.end",
  "run.error",
] as const;

export type ContractEvent = (typeof CONTRACT_EVENTS)[number];

export type Usage = {
  input_tokens?: number;
  output_tokens?: number;
  total_tokens?: number;
};

export type ChaiEvent =
  | { type: "run.start"; run_id: string; thread_id: string; provider: string; kind: string; model: string; at: number }
  | { type: "message.delta"; run_id: string; thread_id: string; delta: string; node?: string }
  | { type: "tool.call"; run_id: string; thread_id: string; call_id: string; name: string; args: Record<string, unknown> }
  | {
      type: "tool.approval.required";
      run_id: string;
      thread_id: string;
      interrupt_id?: string;
      tools: { name?: string | null; args?: Record<string, unknown>; description?: string }[];
      allowed_decisions?: string[];
      raw_keys?: string[];
    }
  | { type: "tool.result"; run_id: string; thread_id: string; call_id: string; name: string; content_head: string; status?: string }
  | {
      type: "run.end";
      run_id: string;
      thread_id: string;
      status: string;
      finish_reason?: string;
      /** provider가 length로 끝났으면 true — 답변이 잘린 것이다 (Phase 3 관찰값). */
      truncated?: boolean;
      delta_count: number;
      usage?: Usage;
      elapsed_ms: number;
      approvals?: number;
    }
  | { type: "run.error"; run_id: string; thread_id: string; code: string; message: string; elapsed_ms: number; retryable?: boolean };

export type ReasoningCapability = {
  supported: boolean;
  options: string[];
  default: string;
  delivery: "effort" | "thinking" | null;
  model?: string | null;
  reason: string | null;
};

export type ProviderInfo = {
  name: string;
  kind: string;
  base_url: string;
  model: string;
  api_key: "set" | "not set";
  ready: boolean;
  max_input_tokens?: number | null;
  reasoning?: ReasoningCapability;
};

export type Health = {
  status: string;
  version: string;
  active_provider: string;
  providers: ProviderInfo[];
  embedding: { base_url: string; model: string; declared_dim: number | null; api_key: string } | null;
  max_tokens: number;
  checkpointer: string;
  backend: string;
  runtime: string;
  // P4-04 진단(접힘): graph는 첫 run에서 provider별로 조립되므로 "조립 전/후"를 구분해 보여준다.
  assembled_providers?: string[];
  mcp?: { servers: string[]; tools: string[]; interrupt?: string | null; assembled?: boolean };
  settings_file?: { path: string; exists: boolean; version?: number | null; updated_at?: string | null; error?: string | null };
};

function parseBlock(block: string): ChaiEvent | null {
  let data = "";
  for (const line of block.split("\n")) {
    if (line.startsWith("data:")) data += line.slice(5).trim();
  }
  if (!data) return null;
  const parsed = JSON.parse(data) as ChaiEvent;
  if (!CONTRACT_EVENTS.includes(parsed.type as ContractEvent)) {
    // 계약 밖 이벤트는 무시하되 조용히 넘기지 않는다 (diagnostic).
    console.warn("Unknown SSE event:", parsed.type);
    return null;
  }
  return parsed;
}

/** POST 후 SSE 블록을 순서대로 yield한다. abortSignal로 중단하면 fetch가 취소된다. */
export async function* streamSSE(
  path: string,
  body: Record<string, unknown>,
  signal: AbortSignal,
): AsyncGenerator<ChaiEvent, void, unknown> {
  const url = apiUrl(path);
  const request = (): Promise<Response> =>
    fetch(url, authHeaders({
      method: "POST",
      headers: { "Content-Type": "application/json", Accept: "text/event-stream" },
      body: JSON.stringify(body),
      signal,
    }));
  let res = await request();
  if (res.status === 401 && promptForToken()) res = await request();
  if (!res.ok) {
    const detail = (await res.text()).slice(0, 300);
    throw new Error(`HTTP ${res.status} ${detail}`);
  }
  if (!res.body) throw new Error("SSE response body 없음");
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut = buffer.indexOf("\n\n");
    while (cut >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      const event = parseBlock(block);
      if (event) yield event;
      cut = buffer.indexOf("\n\n");
    }
  }
}

export async function getHealth(): Promise<Health> {
  const url = apiUrl("/healthz");
  let res = await fetch(url, authHeaders());
  if (res.status === 401 && promptForToken()) res = await fetch(url, authHeaders());
  if (!res.ok) throw new Error(`healthz HTTP ${res.status}`);
  return (await res.json()) as Health;
}
