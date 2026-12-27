/**
 * tool.approval.required 대기열.
 * 어댑터가 승인을 기다리고, ApprovalCard가 같은 store를 구독한다 (단일 진실 소스).
 * 결정 값은 백엔드가 보낸 allowed_decisions를 그대로 쓴다 — 프런트가 임의 문자열을 지어내면
 * LangGraph HumanInTheLoop가 거부한다.
 */

export type Decision = string; // "approve" | "reject" | (env로 추가된 값)

export type ApprovalTool = { name?: string | null; args?: Record<string, unknown>; description?: string };

export type ApprovalInfo = {
  key: string;
  threadId: string;
  tools: ApprovalTool[];
  allowedDecisions: Decision[];
};

type Entry = { info: ApprovalInfo; settle: (d: Decision) => void };

const entries = new Map<string, Entry>();
const listeners = new Set<() => void>();
// useSyncExternalStore용 스냅샷 캐시: 구독자에게 매번 같은 참조를 돌려줘야 한다.
let snapshot: ApprovalInfo[] = [];

function emit() {
  snapshot = [...entries.values()].map((e) => e.info);
  for (const fn of listeners) fn();
}

export const approvalStore = {
  subscribe(fn: () => void): () => void {
    listeners.add(fn);
    return () => listeners.delete(fn);
  },
  list(): ApprovalInfo[] {
    return snapshot;
  },
  open(info: ApprovalInfo, settle: (d: Decision) => void): void {
    entries.set(info.key, { info, settle });
    emit();
  },
  resolve(key: string, decision: Decision): void {
    const entry = entries.get(key);
    if (!entry) return;
    entries.delete(key);
    emit();
    entry.settle(decision);
  },
  clear(): void {
    entries.clear();
    emit();
  },
};

export const DECISION_LABELS: Record<string, string> = { approve: "승인", reject: "거절", edit: "수정 후 승인" };
