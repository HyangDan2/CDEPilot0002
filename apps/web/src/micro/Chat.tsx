/**
 * Compact chat surface (Micro Agent). Messages, one-line tool rows, inline approvals and composer.
 * All run/stream/approval/cancel logic lives in the @hd2lab/chai-web adapter;
 * this file only renders the assistant-ui primitives it drives.
 */
import {
  ActionBarPrimitive,
  ComposerPrimitive,
  MessagePrimitive,
  ThreadPrimitive,
  type ToolCallMessagePartProps,
} from "@assistant-ui/react";
import { MarkdownTextPrimitive } from "@assistant-ui/react-markdown";
import { AlertTriangle, ChevronRight, Copy, Paperclip, Square, ArrowUp, X } from "lucide-react";
import { useEffect, useState, useSyncExternalStore, type ReactNode } from "react";
import remarkGfm from "remark-gfm";

import { approvalStore, DECISION_LABELS } from "@hd2lab/chai-web/approvals";
import type { RunObservation } from "@hd2lab/chai-web/adapter";
import type { AgentAttachment } from "@hd2lab/chai-web/client";
import { t } from "./i18n";

const REMARK = [remarkGfm];

const Text = () => (
  <MarkdownTextPrimitive
    className="md"
    remarkPlugins={REMARK}
    components={{
      a: ({ href, children }) => (
        <a href={href} target="_blank" rel="noreferrer noopener">
          {children}
        </a>
      ),
    }}
  />
);

type ToolPartX = ToolCallMessagePartProps & {
  result?: unknown;
  isError?: boolean;
  status?: { type?: string; reason?: string };
  approval?: { approved?: boolean; decision?: string };
};

function argHint(args: unknown): string {
  if (!args || typeof args !== "object") return "";
  const a = args as Record<string, unknown>;
  for (const k of ["path", "file_path", "pattern", "query", "text", "a", "value", "expression"]) {
    if (typeof a[k] === "string" || typeof a[k] === "number") return String(a[k]);
  }
  const s = JSON.stringify(a);
  return s === "{}" ? "" : s;
}

function ToolRow(props: ToolCallMessagePartProps) {
  const part = props as ToolPartX;
  const [open, setOpen] = useState(false);
  const waiting = part.approval !== undefined && part.approval.approved === undefined;
  const rejected = part.approval?.approved === false;
  const result = part.result === undefined ? "" : typeof part.result === "string" ? part.result : JSON.stringify(part.result);
  const state = waiting
    ? "waiting"
    : part.isError
      ? "error"
      : part.status?.type === "running" || (part.result === undefined && !part.isError)
        ? "running"
        : "done";
  const label = t({ waiting: "승인 대기", error: rejected ? "거절됨" : "실패", running: "실행 중", done: "완료" }[state]);
  const name = part.toolName === "write_todos" ? t("작업 계획") : part.toolName;
  return (
    <div className={`tool tool--${state}`} data-testid="tool-row" data-tool-name={part.toolName} data-state={state}>
      <button type="button" className="tool__head" onClick={() => setOpen((v) => !v)} aria-expanded={open}>
        <ChevronRight size={13} className={open ? "tool__chev tool__chev--open" : "tool__chev"} aria-hidden />
        <span className="tool__name">{name}</span>
        <span className="tool__hint">{argHint(part.args)}</span>
        <span className="tool__state">{label}</span>
      </button>
      {open ? (
        <div className="tool__detail">
          <pre className="tool__pre">{JSON.stringify(part.args ?? {}, null, 2)}</pre>
          {result ? <pre className="tool__pre tool__pre--result">{result.slice(0, 4000)}</pre> : null}
        </div>
      ) : null}
    </div>
  );
}

const AssistantMessage = () => (
  <MessagePrimitive.Root className="msg msg--assistant" data-testid="msg-assistant">
    <MessagePrimitive.Parts components={{ Text, tools: { Fallback: ToolRow } }} />
    <ActionBarPrimitive.Root className="msg__actions" hideWhenRunning autohide="not-last">
      <ActionBarPrimitive.Copy className="icon-btn" aria-label={t("복사")} title={t("복사")}>
        <Copy size={13} aria-hidden />
      </ActionBarPrimitive.Copy>
    </ActionBarPrimitive.Root>
  </MessagePrimitive.Root>
);

const UserMessage = () => (
  <MessagePrimitive.Root className="msg msg--user" data-testid="msg-user">
    <div className="msg__bubble">
      <MessagePrimitive.Parts />
    </div>
  </MessagePrimitive.Root>
);

/** A list of steps inside the arguments (e.g. `changes`), one line per step, so the user sees all of them. */
function stepLines(args: unknown): string[] {
  const list = Object.values((args ?? {}) as Record<string, unknown>).find(
    (v): v is Record<string, unknown>[] => Array.isArray(v) && v.length > 0 && v.every((x) => x && typeof x === "object"),
  );
  const flat = (v: unknown): string =>
    v && typeof v === "object" && !Array.isArray(v)
      ? Object.entries(v).map(([k, x]) => `${k}: ${flat(x)}`).join(", ")
      : typeof v === "string" ? v : JSON.stringify(v);
  return (list ?? []).map((step) => Object.values(step).map(flat).join(" · "));
}

/** Collect field paths whose value is explicitly empty/blank (null, undefined, or whitespace-only string). */
function emptyValuePaths(value: unknown, path = "", out: string[] = []): string[] {
  if (value === null || value === undefined || (typeof value === "string" && value.trim() === "")) {
    if (path) out.push(path);
    return out;
  }
  if (Array.isArray(value)) {
    value.forEach((item, idx) => emptyValuePaths(item, `${path}[${idx + 1}]`, out));
    return out;
  }
  if (typeof value === "object") {
    for (const [k, v] of Object.entries(value as Record<string, unknown>)) {
      emptyValuePaths(v, path ? `${path}.${k}` : k, out);
    }
  }
  return out;
}

const MAIL_TITLES: Record<string, string> = {
  mail_send_self: "본인 메일 발송을 승인할까요?",
  mail_send: "외부 메일 발송을 승인할까요?",
  mail_schedule_once: "메일 예약 발송을 승인할까요?",
  mail_schedule_cancel: "메일 예약 취소를 승인할까요?",
};

function MailApprovalCard({
  toolName,
  rawArgs,
  actions,
}: {
  toolName: string;
  rawArgs: unknown;
  actions: ReactNode;
}) {
  const args = (rawArgs && typeof rawArgs === "object" ? rawArgs : {}) as Record<string, unknown>;
  const toStr = typeof args.to === "string" ? args.to.trim() : "";
  const isExternal =
    toolName === "mail_send" || (toolName === "mail_schedule_once" && Boolean(toStr) && args.self !== true);
  const isSelf = !isExternal && (toolName === "mail_send_self" || args.self === true || toolName === "mail_schedule_once");
  const title = MAIL_TITLES[toolName] ?? t("{tool} 실행을 승인할까요?", { tool: toolName });
  const recipient = toStr || "본인 계정 이메일";
  const sendAt = typeof args.send_at_kst === "string" && args.send_at_kst.trim() ? args.send_at_kst.trim() : "즉시 발송";
  const subject = typeof args.subject === "string" && args.subject.trim() ? args.subject.trim() : "-";
  const body =
    typeof args.body_text === "string" && args.body_text.trim()
      ? args.body_text
      : typeof args.body_html === "string"
        ? args.body_html
        : "";

  return (
    <div className="approval approval--mail" data-testid="approval-mail-card">
      <div className="approval__mail-head">
        <span className="approval__mail-title">{title}</span>
        {isExternal ? (
          <span className="approval__mail-badge approval__mail-badge--external">외부 수신자</span>
        ) : isSelf ? (
          <span className="approval__mail-badge approval__mail-badge--self">본인 메일</span>
        ) : null}
      </div>
      {isExternal ? (
        <div className="approval__mail-banner" role="note" data-testid="approval-mail-external-warning">
          ⚠ 외부 수신자 메일입니다. 수신 주소와 본문 내용을 확인한 뒤 승인하세요.
        </div>
      ) : null}
      <dl className="approval__mail-meta">
        <div>
          <dt>받는 사람</dt>
          <dd>{recipient}</dd>
        </div>
        <div>
          <dt>발송 시각</dt>
          <dd>{sendAt}</dd>
        </div>
        <div>
          <dt>제목</dt>
          <dd>{subject}</dd>
        </div>
      </dl>
      {body ? (
        <details className="approval__mail-body">
          <summary>본문 미리보기 펼치기</summary>
          <pre>{body}</pre>
        </details>
      ) : null}
      {actions}
    </div>
  );
}

/** Live approvals for the running turn (approvalStore is fed by the adapter on tool.approval.required). */
export function ApprovalBar() {
  const items = useSyncExternalStore(approvalStore.subscribe, approvalStore.list, approvalStore.list);
  if (items.length === 0) return null;
  return (
    <div className="approvals" data-testid="approval-bar">
      {items.map((item) => {
        const tool = item.tools[0];
        const actions = (
          <span className="approval__actions">
            {item.allowedDecisions.map((d) => (
              <button
                key={d}
                type="button"
                className={d === "approve" ? "btn btn--primary" : "btn"}
                onClick={() => approvalStore.resolve(item.key, d)}
                data-testid={`approval-${d}`}
              >
                {DECISION_LABELS[d] ? t(DECISION_LABELS[d]) : d}
              </button>
            ))}
          </span>
        );
        if (tool?.name?.startsWith("mail_")) {
          return <MailApprovalCard key={item.key} toolName={tool.name} rawArgs={tool.args} actions={actions} />;
        }
        const steps = stepLines(tool?.args);
        const empties = emptyValuePaths(tool?.args);
        return (
          <div className="approval" key={item.key}>
            <span className="approval__text">
              {t("{tool} 실행을 승인할까요?", { tool: tool?.name ?? t("도구") })}
              {steps.length === 0 ? <span className="approval__args">{argHint(tool?.args)}</span> : null}
            </span>
            {steps.length > 0 ? (
              <ol className="approval__steps" data-testid="approval-steps" tabIndex={0}>
                {steps.map((s, i) => (
                  <li key={i}>{s}</li>
                ))}
              </ol>
            ) : null}
            {empties.length > 0 ? (
              <div className="approval__warning" role="note" data-testid="approval-empty-warning">
                <AlertTriangle size={14} aria-hidden className="approval__warning-icon" />
                <span>
                  {t("빈 값이 포함되어 있습니다 ({n}건)", { n: empties.length })}{": "}
                  <code className="approval__warning-paths">
                    {empties.slice(0, 5).join(", ")}
                    {empties.length > 5 ? t(" 외 {n}건", { n: empties.length - 5 }) : ""}
                  </code>
                  {" — "}
                  {t("계속 승인하거나 거절할 수 있습니다.")}
                </span>
              </div>
            ) : null}
            {actions}
          </div>
        );
      })}
    </div>
  );
}

function Suggestions({ items }: { items: string[] }) {
  if (!items.length) return null;
  return (
    <div className="suggest">
      {items.map((s) => (
        <ThreadPrimitive.Suggestion key={s} prompt={s} send className="chip" data-testid="suggestion">
          {s}
        </ThreadPrimitive.Suggestion>
      ))}
    </div>
  );
}

const PHASE: Record<string, string> = {
  thinking: "생각 중",
  responding: "답변 중",
  tool: "도구 실행 중",
  delegating: "하위 작업 중",
  approval: "승인 대기",
};

export function RunLine({ obs }: { obs: RunObservation | null }) {
  if (!obs) return null;
  if (obs.phase === "error")
    return (
      <div className="runline runline--error" data-testid="run-error" role="alert">
        {obs.error ?? t("실행 오류")}
      </div>
    );
  if (obs.phase === "cancelled") return <div className="runline">{t("중단됨")}</div>;
  const label = obs.phase && PHASE[obs.phase] ? t(PHASE[obs.phase]) : undefined;
  if (!label) return null;
  return (
    <div className="runline" data-testid="run-phase">
      <span className="dot dot--pulse" aria-hidden /> {label}
    </div>
  );
}

const REASONING_LABELS: Record<string, string> = {
  default: "기본",
  off: "끔",
  low: "낮음",
  medium: "보통",
  high: "높음",
};

function detectMobileInput(): boolean {
  if (typeof window === "undefined") return false;
  return Boolean(window.matchMedia?.("(pointer: coarse)").matches || window.innerWidth <= 640);
}

function useIsMobileInput(): boolean {
  const [isMobile, setIsMobile] = useState<boolean>(detectMobileInput);
  useEffect(() => {
    const update = () => setIsMobile(detectMobileInput());
    const mq = window.matchMedia?.("(pointer: coarse)");
    mq?.addEventListener?.("change", update);
    window.addEventListener("resize", update);
    return () => {
      mq?.removeEventListener?.("change", update);
      window.removeEventListener("resize", update);
    };
  }, []);
  return isMobile;
}

export function Chat(props: {
  title: string;
  welcome: string;
  suggestions: string[];
  canAttach: boolean;
  attachments: AgentAttachment[];
  onAttach: (files: FileList | null) => void;
  onRemoveAttachment: (name: string) => void;
  reasoning: string;
  reasoningOptions: string[];
  onReasoningChange: (value: string) => void;
  observation: RunObservation | null;
  artifacts: ReactNode;
}) {
  const isMobile = useIsMobileInput();
  return (
    <ThreadPrimitive.Root className="thread">
      <ThreadPrimitive.Viewport className="thread__viewport">
        <ThreadPrimitive.Empty>
          <div className="empty">
            <h2>{props.title}</h2>
            {props.welcome ? <p>{props.welcome}</p> : null}
            <Suggestions items={props.suggestions} />
          </div>
        </ThreadPrimitive.Empty>
        <ThreadPrimitive.Messages components={{ AssistantMessage, UserMessage }} />
        {props.artifacts}
      </ThreadPrimitive.Viewport>
      <div className="dock">
        <ApprovalBar />
        <RunLine obs={props.observation} />
        <ComposerPrimitive.Root className="composer">
          {props.attachments.length ? (
            <div className="composer__files">
              {props.attachments.map((a) => (
                <span className="chip chip--file" key={a.name}>
                  {a.name}
                  <button type="button" aria-label={t("{name} 빼기", { name: a.name })} onClick={() => props.onRemoveAttachment(a.name)}>
                    <X size={11} aria-hidden />
                  </button>
                </span>
              ))}
            </div>
          ) : null}
          <div className="composer__row">
            {props.canAttach ? (
              <label className="icon-btn" title={t("파일 첨부")} aria-label={t("파일 첨부")}>
                <Paperclip size={15} aria-hidden />
                <input
                  type="file"
                  multiple
                  hidden
                  accept="image/*,.txt,.md,.markdown,.csv,.json,.log,.yaml,.yml"
                  data-testid="attach-input"
                  onChange={(e) => {
                    props.onAttach(e.target.files);
                    e.target.value = "";
                  }}
                />
              </label>
            ) : null}
            <ComposerPrimitive.Input
              className="composer__input"
              rows={1}
              maxRows={8}
              submitMode={isMobile ? "none" : "enter"}
              placeholder={isMobile ? t("메시지 입력 (↑ 버튼으로 전송)") : t("메시지 입력 (Shift+Enter 줄바꿈)")}
              autoFocus={!isMobile}
              data-testid="composer-input"
            />
            <ThreadPrimitive.If running>
              <ComposerPrimitive.Cancel className="icon-btn icon-btn--solid" aria-label={t("중단")} title={t("중단")} data-testid="composer-cancel">
                <Square size={13} aria-hidden />
              </ComposerPrimitive.Cancel>
            </ThreadPrimitive.If>
            <ThreadPrimitive.If running={false}>
              <ComposerPrimitive.Send className="icon-btn icon-btn--solid" aria-label={t("전송")} title={t("전송")} data-testid="composer-send">
                <ArrowUp size={15} aria-hidden />
              </ComposerPrimitive.Send>
            </ThreadPrimitive.If>
          </div>
          {props.reasoningOptions.length > 1 ? (
            <div className="composer__foot">
              <label className="composer__reasoning">
                <span className="composer__reasoning-label">{t("추론")}</span>
                <select
                  className="composer__select"
                  aria-label={t("추론")}
                  data-testid="reasoning-select"
                  value={props.reasoning}
                  onChange={(e) => props.onReasoningChange(e.target.value)}
                >
                  {props.reasoningOptions.map((opt) => (
                    <option key={opt} value={opt}>
                      {REASONING_LABELS[opt] ? t(REASONING_LABELS[opt]) : opt}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          ) : null}
        </ComposerPrimitive.Root>
      </div>
    </ThreadPrimitive.Root>
  );
}

