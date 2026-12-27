/**
 * assistant-ui ChatModelAdapter <-> Micro Agent Engine SSE 7종 매핑.
 * 백엔드가 LangGraph 상태를 SQLite checkpointer에 유지하므로 프런트는 message + thread_id만 보낸다.
 */

import type { ChatModelAdapter, ThreadAssistantMessagePart, MessageStatus, ThreadMessage } from "@assistant-ui/react";

import { approvalStore, type ApprovalInfo, type ApprovalTool, type Decision } from "./approvals";
import { cancelRun, type AgentAttachment } from "./client";
import { recordIpcDiagnostic } from "./ipcDiagnostics";
import { streamSSE, type ChaiEvent, type Usage } from "./sse";

type TextPart = { type: "text"; text: string };
type ToolPart = {
  type: "tool-call";
  toolCallId: string;
  toolName: string;
  args: Record<string, unknown>;
  argsText: string;
  result?: string;
  isError?: boolean;
  status?: { type?: string };
  approval?: { id: string; prompt: string; approved?: boolean; decision?: Decision; allowedDecisions: Decision[] };
};
type Part = TextPart | ToolPart;

export type RunPhase = "thinking" | "responding" | "tool" | "delegating" | "approval" | "complete" | "error" | "cancelled";

export type RunObservation = {
  runId?: string;
  threadId?: string;
  provider?: string;
  model?: string;
  /** FIX-04: 실제 Runtime/SSE 이벤트에서만 파생한 실행 단계. 첫 SSE 전에는 adapter가 thinking으로 표시한다. */
  phase?: RunPhase;
  startedAt?: number;
  deltas?: number;
  usage?: Usage;
  elapsedMs?: number;
  status?: string;
  finishReason?: string;
  truncated?: boolean;
  error?: string;
  approvals?: number;
  /** 백엔드 tool.call/tool.result/tool.approval 이벤트에서 쌓은 실제 활동 목록(우측 '활동' 탭). */
  tools?: { callId: string; name: string; status: string }[];
  eventCounts: Record<string, number>;
};

export type AgentAdapterOptions = {
  getThreadId: () => string;
  getProvider: () => string | undefined;
  /** 세션 생성 시 바인딩할 워크스페이스. 이미 바인딩된 스레드면 백엔드가 그 바인딩을 유지한다. */
  getWorkspaceId?: () => string | null;
  getAttachments?: () => AgentAttachment[];
  /** Workspace 실제 경로 참조. 파일 내용을 복사하지 않고 경로만 요청에 덧붙인다. */
  getReferences?: () => string[];
  getPinnedSkills?: () => string[];
  /** FIX-06: run 시작 시 고정된 세션 추론 수준. default는 모델 파라미터를 보내지 않는다. */
  getReasoning?: () => string;
  /** 첨부/스킬이 요청에 실렸으면 즉시 UI 상태를 비우기 위한 콜백 */
  onRunStarted?: () => void;
  onObservation: (o: RunObservation) => void;
};

function lastUserText(messages: readonly ThreadMessage[]): string {
  for (let i = messages.length - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role !== "user") continue;
    const text = m.content
      .filter((p) => p.type === "text")
      .map((p) => (p as { text: string }).text)
      .join("\n")
      .trim();
    if (text) return text;
  }
  return "";
}

function waitDecision(info: ApprovalInfo): Promise<Decision> {
  return new Promise<Decision>((resolve) => {
    approvalStore.open(info, (decision) => resolve(decision));
  });
}

export function createAgentAdapter(opts: AgentAdapterOptions): ChatModelAdapter {
  return {
    async *run({ messages, abortSignal }) {
      const userText = lastUserText(messages);
      const parts: Part[] = [];
      const obs: RunObservation = { eventCounts: {}, phase: "thinking", startedAt: Date.now() };
      // 첫 SSE(run.start) 전에도 '생각 중'을 보여준다 — 빈 화면에서 멈춘 것처럼 보이지 않게.
      opts.onObservation({ ...obs });

      const snapshot = (status: MessageStatus) => ({
        content: parts as unknown as readonly ThreadAssistantMessagePart[],
        status,
      });

      const pushText = (chunk: string) => {
        const last = parts[parts.length - 1];
        if (last && last.type === "text") last.text += chunk;
        else parts.push({ type: "text", text: chunk });
      };

      const toolPart = (callId: string, name: string): ToolPart => {
        const existing = parts.find((p): p is ToolPart => p.type === "tool-call" && p.toolCallId === callId);
        if (existing) return existing;
        const created: ToolPart = {
          type: "tool-call",
          toolCallId: callId || `call-${parts.length}`,
          toolName: name || "unknown",
          args: {},
          argsText: "",
          status: { type: "running" },
        };
        parts.push(created);
        return created;
      };

      // Native write_todos는 전체 목록을 매번 교체한다 — 한 run에서는 마지막 스냅샷 하나만 보여준다.
      let planPart: ToolPart | undefined;
      const planCallIds = new Set<string>();
      const upsertPlan = (callId: string, args: Record<string, unknown>): ToolPart => {
        if (callId) planCallIds.add(callId);
        if (!planPart) {
          planPart = toolPart(`plan-${callId || parts.length}`, "write_todos");
          planPart.toolName = "write_todos";
        }
        planPart.args = args;
        planPart.argsText = JSON.stringify(args);
        planPart.status = { type: "running" };
        planPart.result = undefined;
        return planPart;
      };

      /** 백엔드 이벤트만으로 활동 목록을 만든다 — 예상·mock 상태는 넣지 않는다. */
      const markTool = (callId: string, name: string, status: string) => {
        const list = [...(obs.tools ?? [])];
        const at = list.findIndex((t) => t.callId === callId);
        if (at >= 0) list[at] = { ...list[at], name: name || list[at].name, status };
        else list.push({ callId, name: name || "unknown", status });
        obs.tools = list;
      };

      async function* consume(src: AsyncGenerator<ChaiEvent>) {
        for await (const ev of src) {
          obs.eventCounts[ev.type] = (obs.eventCounts[ev.type] ?? 0) + 1;
          switch (ev.type) {            case "run.start":
              obs.runId = ev.run_id;
              obs.threadId = ev.thread_id;
              obs.provider = ev.provider;
              obs.model = ev.model;
              opts.onObservation({ ...obs });
              yield snapshot({ type: "running" });
              break;
            case "message.delta":
              obs.phase = "responding";
              pushText(ev.delta);
              yield snapshot({ type: "running" });
              break;
            case "tool.call": {
              if (ev.name === "write_todos") {
                const part = upsertPlan(ev.call_id, ev.args);
                markTool(part.toolCallId, ev.name, "계획 갱신");
                opts.onObservation({ ...obs });
                yield snapshot({ type: "running" });
                break;
              }
              obs.phase = ev.name === "task" ? "delegating" : "tool";
              const part = toolPart(ev.call_id, ev.name);
              part.args = ev.args;
              part.argsText = JSON.stringify(ev.args);
              part.status = { type: "running" };
              markTool(part.toolCallId, ev.name, "실행");
              opts.onObservation({ ...obs });
              yield snapshot({ type: "running" });
              break;
            }
            case "tool.result": {
              if (planPart && (planCallIds.has(ev.call_id) || ev.name === "write_todos")) {
                planPart.result = ev.content_head;
                planPart.isError = (ev.status ?? "success") !== "success";
                planPart.status = { type: planPart.isError ? "incomplete" : "complete" };
                markTool(planPart.toolCallId, "write_todos", planPart.isError ? "오류" : "완료");
                opts.onObservation({ ...obs });
                yield snapshot({ type: "running" });
                break;
              }
              obs.phase = "thinking";
              const part = toolPart(ev.call_id, ev.name);
              part.result = ev.content_head;
              part.isError = (ev.status ?? "success") !== "success";
              part.status = { type: part.isError ? "incomplete" : "complete" };
              markTool(part.toolCallId, ev.name, part.isError ? "오류" : "완료");
              opts.onObservation({ ...obs });
              yield snapshot({ type: "running" });
              break;
            }
            case "tool.approval.required": {
              obs.phase = "approval";
              const key = ev.interrupt_id ?? `apr-${Date.now()}`;
              const name = ev.tools[0]?.name ?? "tool";
              const allowed = ev.allowed_decisions?.length ? ev.allowed_decisions : ["approve", "reject"];
              // 같은 호출의 tool.call이 먼저 왔다면 그 카드에 승인 상태를 붙인다 —
              // interrupt_id로 새 파트를 만들면 동일 호출이 화면에 두 번 보인다.
              const pending = [...parts].reverse().find(
                (p): p is ToolPart =>
                  p.type === "tool-call" && p.toolName === name && !p.approval && p.result === undefined,
              );
              const part = pending ?? toolPart(key, name);
              part.args = ev.tools[0]?.args ?? part.args;
              part.argsText = JSON.stringify(part.args);
              part.approval = { id: key, prompt: `도구 실행 승인: ${name}`, allowedDecisions: allowed };
              obs.approvals = (obs.approvals ?? 0) + 1;
              markTool(part.toolCallId, name, "승인 대기");
              // 승인 대기는 run이 멈춰 있는 상태다 — 이벤트 패널에 먼저 반영해야 계약이 눈에 보인다.
              opts.onObservation({ ...obs });
              yield snapshot({ type: "requires-action", reason: "interrupt" });
              const decision = await waitDecision({
                key, threadId: ev.thread_id, tools: ev.tools as ApprovalTool[], allowedDecisions: allowed,
              });
              obs.phase = "thinking";
              part.approval.approved = decision === "approve";
              part.approval.decision = decision;
              markTool(key, name, decision === "approve" ? "승인됨" : "거절됨");
              opts.onObservation({ ...obs });
              yield snapshot({ type: "running" });
              return { kind: "resume" as const, decisions: [{ type: decision }] };
            }
            case "run.end":
              obs.deltas = ev.delta_count;
              obs.usage = ev.usage;
              obs.elapsedMs = ev.elapsed_ms;
              obs.status = ev.status;
              obs.finishReason = ev.finish_reason;
              obs.truncated = ev.truncated;
              obs.phase = "complete";
              opts.onObservation({ ...obs });
              yield snapshot({ type: "complete", reason: "stop" });
              return { kind: "done" as const };
            case "run.error":
              obs.error = ev.message;
              obs.status = "error";
              obs.phase = "error";
              opts.onObservation({ ...obs });
              pushText(`[run.error] ${ev.code}: ${ev.message}`);
              yield snapshot({ type: "incomplete", reason: "error", error: ev.message });
              return { kind: "done" as const };
          }
        }
        // SSE가 run.end 없이 끊긴 경우
        return { kind: "done" as const };
      }

      const threadId = opts.getThreadId();
      const attachments = opts.getAttachments?.() ?? [];
      const references = opts.getReferences?.() ?? [];
      const pinned = opts.getPinnedSkills?.() ?? [];
      const reasoning = opts.getReasoning?.() ?? "default";
      // FIX-02(HF02): 프런트는 세션 바인딩을 항상 명시적으로 보낸다(null=일반 대화, 생략 금지).
      const workspaceId = opts.getWorkspaceId ? opts.getWorkspaceId() : null;
      const message = references.length
        ? `${userText}\n\n[참조 파일 — 워크스페이스 실제 경로]\n${references.map((p) => `- ${p}`).join("\n")}`
        : userText;
      // 중단 버튼 = 클라이언트 abort + 백엔드 graph 취소. 둘 다 해야 run이 실제로 멈춘다.
      const onAbort = () => {
        void cancelRun(threadId).catch(() => undefined);
      };
      if (abortSignal.aborted) onAbort();
      else abortSignal.addEventListener("abort", onAbort, { once: true });
      opts.onRunStarted?.();
      try {
        let outcome = yield* consume(
          streamSSE(
            "/v1/runs",
            {
              message,
              thread_id: threadId,
              provider: opts.getProvider(),
              workspace_id: workspaceId,
              ...(attachments.length ? { attachments } : {}),
              ...(pinned.length ? { pinned_skills: pinned } : {}),
              // V03: 선택값(default 포함)을 항상 명시 전달한다 — Host가 미제공과 명시적 default를 구분한다.
              reasoning,
            },
            abortSignal,
          ),
        );
        while (outcome.kind === "resume") {
          outcome = yield* consume(
            streamSSE(
              `/v1/threads/${threadId}/resume`,
              { decisions: outcome.decisions, provider: opts.getProvider(), workspace_id: workspaceId },
              abortSignal,
            ),
          );
        }
        if (!obs.status) {
          // run.end 없이 스트림이 끝난 경우에도 '완료'로 오독하지 않는다.
          obs.status = "incomplete";
          obs.phase = "error";
          obs.error = obs.error ?? "스트림이 run.end 없이 종료되었습니다";
          opts.onObservation({ ...obs });
        }
      } catch (err) {
        if (abortSignal.aborted) {
          // 중단은 계약 밖이 아니다: 상태를 관찰값으로 남긴다 (패널이 "cancelled"를 보여준다).
          obs.status = "cancelled";
          obs.phase = "cancelled";
          obs.error = "run cancelled by user";
          opts.onObservation({ ...obs });
          yield snapshot({ type: "incomplete", reason: "cancelled" });
          return;
        }
        const message = err instanceof Error ? err.message : String(err);
        if (attachments.length || references.length) {
          recordIpcDiagnostic({
            command: "v1_runs",
            code: "host_delivery_failed",
            stage: "host_delivery",
            origin: globalThis.location?.origin,
            backend_status: "unknown",
            dialog_entry: false,
          });
        }
        // 전송 실패도 '실제 백엔드 상태'다. 이전 run의 completed가 화면에 남아 있으면
        // 사용자는 죽은 provider를 골라도 성공한 것처럼 본다(UAT-12에서 확인된 오독).
        obs.status = "error";
        obs.phase = "error";
        obs.error = message;
        opts.onObservation({ ...obs });
        pushText(`[전송 실패] ${message}`);
        yield snapshot({ type: "incomplete", reason: "error", error: message });
      } finally {
        abortSignal.removeEventListener("abort", onAbort);
      }
    },
  };
}
