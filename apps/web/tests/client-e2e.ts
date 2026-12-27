/**
 * UI client E2E (GATE 01 "Mock UI E2E", QA-11 contract side): drives the SAME modules the web UI uses
 * (createAgentAdapter, approvalStore, client/api helpers) against a running backend over HTTP/SSE.
 * No browser: rendering is out of scope here (PKG-09 / UAT-12). Usage:
 *   node client-e2e.mjs <base-url> <mock|real>
 * Prints one JSON line per check and exits 1 on the first failure.
 */
import { createAgentAdapter, type RunObservation } from "@hd2lab/chai-web/adapter";
import { approvalStore } from "@hd2lab/chai-web/approvals";
import { listFiles, listSessions, loadThread } from "@hd2lab/chai-web/client";
import { getCapabilities, getProfile } from "../src/micro/api";

const [base, kind] = process.argv.slice(2);
const store = new Map<string, string>();
(globalThis as any).sessionStorage = {
  getItem: (k: string) => store.get(k) ?? null, setItem: (k: string, v: string) => store.set(k, v),
  removeItem: (k: string) => store.delete(k),
};
const realFetch = globalThis.fetch;
globalThis.fetch = ((input: any, init?: any) =>
  realFetch(typeof input === "string" && input.startsWith("/") ? base + input : input, init)) as typeof fetch;

const P = kind === "real"
  ? { tool: 'CALL calc {"expression": "6*7"}', approve: 'CALL write_file {"file_path": "/ui.md", "content": "ui"}',
      file: "/ui.md", slow: "SLOW 80" }
  : { tool: "CALL calc", approve: "APPROVE write", file: "/report.md", slow: "SLOW" };

function check(name: string, ok: boolean, detail: unknown = "") {
  console.log(JSON.stringify({ check: name, ok, detail }));
  if (!ok) process.exit(1);
}

async function drive(text: string, threadId: string, abortAfterMs?: number) {
  const observations: RunObservation[] = [];
  const adapter = createAgentAdapter({
    getThreadId: () => threadId, getProvider: () => undefined, getWorkspaceId: () => null,
    onObservation: (o) => observations.push(o),
  });
  const ctrl = new AbortController();
  if (abortAfterMs) setTimeout(() => ctrl.abort(), abortAfterMs);
  let last: any;
  const messages = [{ id: "u1", role: "user", content: [{ type: "text", text }], createdAt: new Date(),
                      attachments: [], metadata: { custom: {} } }];
  for await (const snap of adapter.run({ messages, abortSignal: ctrl.signal } as any)) last = snap;
  return { last, obs: observations[observations.length - 1] };
}

const textOf = (snap: any) => snap.content.filter((p: any) => p.type === "text").map((p: any) => p.text).join("");
const tid = (s: string) => `ui-${kind}-${s}-${Date.now()}`;

const caps = await getCapabilities();
const prof = await getProfile();
check("capabilities_and_profile", !!caps.modules && !!prof.id, { profile: prof.id });

const t1 = tid("chat");
const a = await drive("hello compact ui", t1);
check("chat_streams_text", a.last.status.type === "complete" && textOf(a.last).includes("hello compact ui"),
      { status: a.last.status, deltas: a.obs.deltas });

const b = await drive(P.tool, tid("tool"));
const tool = b.last.content.find((p: any) => p.type === "tool-call");
check("tool_row_has_result", !!tool && tool.toolName === "calc" && String(tool.result).includes("42") && !tool.isError,
      { name: tool?.toolName, status: b.obs.tools });

const t3 = tid("approve");
const off = approvalStore.subscribe(() => {
  for (const info of approvalStore.list()) approvalStore.resolve(info.key, "approve");
});
const c = await drive(P.approve, t3);
off();
const files = (await listFiles(t3)).map((f) => f.path);
check("approval_bar_then_artifact", c.last.status.type === "complete" && files.includes(P.file), { files });

const t4 = tid("cancel");
const d = await drive(P.slow, t4, 1500);
check("cancel_marks_incomplete", d.last.status.type === "incomplete" && d.obs.phase === "cancelled", d.last.status);

if (kind === "real") {
  // the bundled profile saves no conversations (modules.sessions: false)
  const refused = await listSessions(50).then(() => false, () => true);
  check("history_is_off", refused);
} else {
  const sessions = (await listSessions(50)).map((s: any) => s.thread_id);
  check("history_lists_sessions", sessions.includes(t1) && sessions.includes(t3), { count: sessions.length });
}

const restored = await loadThread(t1);
check("history_restores_thread", restored.messages.length >= 2 && restored.pending.length === 0,
      { messages: restored.messages.length });
console.log(JSON.stringify({ check: "done", ok: true }));
