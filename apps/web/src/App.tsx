/**
 * Micro Agent web shell: compact, monochrome, responsive.
 * Header (title, profile, provider state) · chat · history drawer · settings sheet.
 * Runtime per thread: useLocalRuntime + the internalized engine adapter, remounted by key on thread change.
 */
import { AssistantRuntimeProvider, useLocalRuntime, type ThreadMessageLike } from "@assistant-ui/react";
import { Download, History, Plus, RefreshCw, Settings as Cog, X } from "lucide-react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";

import { createAgentAdapter, type RunObservation } from "@hd2lab/chai-web/adapter";
import {
  fileUrl,
  listFiles,
  listSessions,
  loadThread,
  MAX_ATTACHMENTS,
  readAttachment,
  resumeThread,
  type AgentAttachment,
  type FileEntry,
  type PendingApproval,
  type SessionInfo,
} from "@hd2lab/chai-web/client";
import { DECISION_LABELS } from "@hd2lab/chai-web/approvals";
import { getHealth, type Health } from "@hd2lab/chai-web/sse";
import {
  bindPage,
  downloadUrl,
  embeddingPage,
  getCapabilities,
  getProfile,
  listProfiles,
  profileLogoUrl,
  refreshProfiles,
  type ActiveProfile,
  type Capabilities,
  type ProfileEntry,
} from "./micro/api";
import { getSelectedProfile, setSelectedProfile } from "./micro/basePath";
import { Chat } from "./micro/Chat";
import { Settings } from "./micro/Settings";
import { checkReadiness, type Readiness } from "./micro/readiness";
import { setLocale, t } from "./micro/i18n";
import { applyTheme, savedTheme } from "./micro/theme";

const THREAD_KEY = "micro.thread";

function newId(): string {
  const c = globalThis.crypto;
  if (c?.randomUUID) return c.randomUUID();
  const b = new Uint8Array(16);
  c.getRandomValues(b);
  return [...b].map((x) => x.toString(16).padStart(2, "0")).join("");
}

function storedThread(): string | null {
  try {
    return localStorage.getItem(THREAD_KEY);
  } catch {
    return null;
  }
}
function storeThread(id: string | null) {
  try {
    if (id) localStorage.setItem(THREAD_KEY, id);
    else localStorage.removeItem(THREAD_KEY);
  } catch {
    /* storage blocked */
  }
}

const baseName = (p: string) => p.replace(/\/+$/, "").split("/").pop() ?? p;

function formatProfileOption(p: ProfileEntry): string {
  if (p.source === "gateway") {
    return typeof p.tools_count === "number" ? `${p.name} (MCP · ${p.tools_count})` : `${p.name} (MCP)`;
  }
  return p.name;
}

function SessionView(props: {
  threadId: string;
  initialMessages: ThreadMessageLike[] | null;
  profile: ActiveProfile | null;
  attachments: AgentAttachment[];
  getAttachments: () => AgentAttachment[];
  getReasoning: () => string;
  reasoning: string;
  reasoningOptions: string[];
  onReasoningChange: (value: string) => void;
  onAttach: (files: FileList | null) => void;
  onRemoveAttachment: (name: string) => void;
  onRunStarted: () => void;
  observation: RunObservation | null;
  onObservation: (o: RunObservation) => void;
  files: FileEntry[];
}) {
  const adapter = useMemo(
    () =>
      createAgentAdapter({
        getThreadId: () => props.threadId,
        getProvider: () => undefined, // server default (settings); keeps one source of truth
        getWorkspaceId: () => null,
        getAttachments: props.getAttachments,
        getReasoning: props.getReasoning,
        onRunStarted: props.onRunStarted,
        onObservation: props.onObservation,
      }),
    // eslint-disable-next-line react-hooks/exhaustive-deps
    [props.threadId],
  );
  const runtime = useLocalRuntime(adapter, props.initialMessages ? { initialMessages: props.initialMessages } : undefined);
  const ui = props.profile?.ui ?? {};
  const mods = props.profile?.modules ?? {};
  const artifacts = props.files.filter((f) => !f.path.startsWith("/uploads/"));
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <Chat
        title={ui.title ?? props.profile?.name ?? "Micro Agent"}
        welcome={ui.welcome ?? ""}
        suggestions={ui.suggestions ?? []}
        canAttach={mods.attachments !== false}
        attachments={props.attachments}
        onAttach={props.onAttach}
        onRemoveAttachment={props.onRemoveAttachment}
        reasoning={props.reasoning}
        reasoningOptions={props.reasoningOptions}
        onReasoningChange={props.onReasoningChange}
        observation={props.observation}
        artifacts={
          artifacts.length ? (
            <div className="artifacts" data-testid="artifacts">
              <span className="artifacts__label">{t("산출물")}</span>
              {artifacts.map((f) => (
                <button
                  type="button"
                  key={f.path}
                  className="chip chip--file"
                  title={f.path}
                  onClick={() => void downloadUrl(fileUrl(props.threadId, f.path), baseName(f.path))}
                >
                  <Download size={11} aria-hidden /> {baseName(f.path)}
                </button>
              ))}
            </div>
          ) : null
        }
      />
    </AssistantRuntimeProvider>
  );
}

export default function App() {
  const [profile, setProfile] = useState<ActiveProfile | null>(null);
  const [logo, setLogo] = useState<string | null>(null);
  const [caps, setCaps] = useState<Capabilities | null>(null);
  const [health, setHealth] = useState<Health | null>(null);
  const [bootError, setBootError] = useState("");
  const [threadId, setThreadId] = useState<string>(newId);
  const [initial, setInitial] = useState<ThreadMessageLike[] | null>(null);
  const [pending, setPending] = useState<PendingApproval[]>([]);
  const [ready, setReady] = useState(false);
  const [mount, setMount] = useState(0);
  const [sessions, setSessions] = useState<SessionInfo[]>([]);
  const [drawer, setDrawer] = useState(false);
  const [settings, setSettings] = useState(false);
  const [files, setFiles] = useState<FileEntry[]>([]);
  const [attachments, setAttachments] = useState<AgentAttachment[]>([]);
  const attachRef = useRef<AgentAttachment[]>([]);
  attachRef.current = attachments;
  const [reasoning, setReasoning] = useState<string>("default");
  const reasoningRef = useRef<string>("default");
  reasoningRef.current = reasoning;
  const getReasoning = useCallback(() => reasoningRef.current, []);
  const [obs, setObs] = useState<RunObservation | null>(null);
  const [notice, setNotice] = useState("");
  const [readiness, setReadiness] = useState<Readiness | null>(null);
  const [profiles, setProfiles] = useState<ProfileEntry[]>([]);
  const [refreshingProfiles, setRefreshingProfiles] = useState(false);

  const mods = profile?.modules ?? {};
  const flash = useCallback((m: string) => {
    setNotice(m);
    setTimeout(() => setNotice((cur) => (cur === m ? "" : cur)), 3500);
  }, []);

  const refreshHealth = useCallback(() => getHealth().then(setHealth).catch(() => setHealth(null)), []);

  const applyActiveProfile = useCallback((p: ActiveProfile, c: Capabilities) => {
    setLocale(p.ui?.locale);
    setProfile(p);
    if (p.ui?.logo) {
      void profileLogoUrl().then((url) => {
        if (!url) return setLogo(null);
        setLogo(url);
        const icon = document.querySelector<HTMLLinkElement>("link[rel~='icon']");
        if (icon) icon.href = url;
      });
    } else {
      setLogo(null);
    }
    setCaps(c);
    if (!savedTheme() && p.ui?.theme) applyTheme(p.ui.theme);
    document.title = p.ui?.title ?? p.name ?? "Micro Agent";
    document.documentElement.dataset.density = p.ui?.density ?? "compact";
  }, []);

  // Boot: profile, capabilities, profiles list, health. Theme: saved choice wins over the profile default.
  useEffect(() => {
    Promise.all([getProfile(), getCapabilities()])
      .then(([p, c]) => applyActiveProfile(p, c))
      .catch((e: Error) => setBootError(e.message));
    listProfiles()
      .then((r) => setProfiles(r.profiles))
      .catch(() => undefined);
    void refreshHealth();
    // FIX-02: confirm the native bridge once, independent of chat, and keep the failing layer.
    void checkReadiness().then(setReadiness);
  }, [applyActiveProfile, refreshHealth]);

  const refreshSessions = useCallback(() => {
    if (mods.sessions === false) return;
    listSessions(30).then(setSessions).catch(() => undefined);
  }, [mods.sessions]);

  const refreshFiles = useCallback(
    (id: string) => {
      if (mods.artifacts === false) return setFiles([]);
      listFiles(id).then(setFiles).catch(() => setFiles([]));
    },
    [mods.artifacts],
  );

  const openThread = useCallback(
    async (id: string, restore = true) => {
      setReady(false);
      setObs(null);
      setAttachments([]);
      storeThread(mods.sessions === false ? null : id);
      setThreadId(id);
      const page = embeddingPage();
      if (page) await bindPage(page, id).catch((e: Error) => setBootError(e.message));
      if (!restore) {
        setInitial(null);
        setPending([]);
        setFiles([]);
        setMount((n) => n + 1);
        setReady(true);
        return;
      }
      try {
        const loaded = await loadThread(id);
        setInitial(loaded.messages.length ? loaded.messages : null);
        setPending(loaded.pending);
      } catch {
        setInitial(null); // unknown thread: start fresh under the same id
        setPending([]);
      }
      refreshFiles(id);
      setMount((n) => n + 1);
      setReady(true);
    },
    [refreshFiles, mods.sessions],
  );

  useEffect(() => {
    if (!profile) return;
    // sessions off: every page load is a new conversation, whatever an earlier version stored
    const saved = mods.sessions === false ? null : storedThread();
    void openThread(saved ?? threadId, saved !== null);
    refreshSessions();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [profile]);

  const newChat = () => {
    setDrawer(false);
    void openThread(newId(), false);
  };

  const switchProfile = useCallback(
    async (nextId: string) => {
      if (!nextId || nextId === profile?.id) return;
      setSelectedProfile(nextId);
      setReady(false);
      setBootError("");
      setDrawer(false);
      const nextThread = newId();
      storeThread(null);
      setThreadId(nextThread);
      setAttachments([]);
      setInitial(null);
      setPending([]);
      setFiles([]);
      setObs(null);
      setMount((n) => n + 1);
      try {
        const [p, c, list] = await Promise.all([
          getProfile(),
          getCapabilities(),
          listProfiles().catch(() => null),
        ]);
        if (list) setProfiles(list.profiles);
        applyActiveProfile(p, c);
        void refreshHealth();
        flash(t("{name} 프로필로 전환했습니다", { name: p.ui?.title ?? p.name ?? nextId }));
      } catch (e) {
        setBootError((e as Error).message);
      }
    },
    [applyActiveProfile, flash, profile?.id, refreshHealth],
  );

  const handleRefreshProfiles = useCallback(async () => {
    setRefreshingProfiles(true);
    try {
      const r = await refreshProfiles();
      setProfiles(r.profiles);
      flash(t("프로필 목록을 새로고침했습니다"));
    } catch (e) {
      flash((e as Error).message);
    } finally {
      setRefreshingProfiles(false);
    }
  }, [flash]);

  // The embedding page came back under a new id (the backend restarted): its old conversation is gone.
  useEffect(() => {
    const rebind = () => {
      setBootError("");
      void openThread(newId(), false);
    };
    window.addEventListener("hashchange", rebind);
    return () => window.removeEventListener("hashchange", rebind);
  }, [openThread]);

  // When a run settles, pick up artifacts/session titles and notify host frame if embedded.
  const onObservation = useCallback(
    (o: RunObservation) => {
      setObs(o);
      if (o.phase === "complete" || o.phase === "error" || o.phase === "cancelled") {
        refreshFiles(threadId);
        refreshSessions();
        if (typeof window !== "undefined" && window.parent && window.parent !== window) {
          try {
            window.parent.postMessage(
              { schema: "hd2lab.agent.v1", type: "agent:turn-end", profile: profile?.id ?? "", status: o.phase },
              window.location.origin,
            );
          } catch {
            /* ignore cross-origin parent */
          }
        }
      }
    },
    [threadId, refreshFiles, refreshSessions, profile?.id],
  );

  const onAttach = async (list: FileList | null) => {
    if (!list) return;
    const next = [...attachRef.current];
    for (const f of Array.from(list)) {
      if (next.length >= MAX_ATTACHMENTS) {
        flash(t("첨부는 {n}개까지입니다", { n: MAX_ATTACHMENTS }));
        break;
      }
      try {
        const a = await readAttachment(f);
        if (!next.some((x) => x.name === a.name)) next.push(a);
      } catch (e) {
        flash((e as Error).message);
      }
    }
    setAttachments(next);
  };

  const decidePending = async (decision: string) => {
    try {
      await resumeThread(threadId, decision);
      if (decision === "approve" && typeof window !== "undefined" && window.parent && window.parent !== window) {
        try {
          window.parent.postMessage(
            { schema: "hd2lab.agent.v1", type: "agent:tool-result", profile: profile?.id ?? "", decision },
            window.location.origin,
          );
        } catch {
          /* ignore */
        }
      }
    } catch (e) {
      flash((e as Error).message);
    }
    await openThread(threadId);
  };

  const active = health?.providers.find((p) => p.name === health.active_provider);
  const reasoningCap = active?.reasoning;
  const reasoningOptions = reasoningCap?.supported && reasoningCap.options.length > 1 ? reasoningCap.options : [];
  const title = profile?.ui?.title ?? profile?.name ?? "Micro Agent";
  const embedded = Boolean(embeddingPage());
  const switcherProfiles = useMemo(() => {
    const mountedValid = profiles.filter((p) => p.valid && p.mounted === true);
    if (mountedValid.length > 0) return mountedValid;
    const activeFromList = profiles.find((p) => p.id === profile?.id && p.valid);
    if (activeFromList) return [activeFromList];
    if (profile) {
      return [{ id: profile.id, name: profile.name, source: "bundled" as const, valid: true, mounted: true }];
    }
    return [];
  }, [profiles, profile]);

  useEffect(() => {
    if (!reasoningCap?.supported || reasoningCap.options.length <= 1) {
      setReasoning("default");
    } else if (!reasoningCap.options.includes(reasoningRef.current)) {
      setReasoning(reasoningCap.default || "default");
    }
  }, [reasoningCap]);

  return (
    <div className="app">
      <header className="bar">
        {mods.sessions !== false ? (
          <button type="button" className="icon-btn" onClick={() => setDrawer(true)} aria-label={t("대화 기록")} title={t("대화 기록")} data-testid="open-history">
            <History size={16} aria-hidden />
          </button>
        ) : null}
        <div className="bar__title">
          {logo ? <img className="bar__logo" src={logo} alt="" width={18} height={18} data-testid="profile-logo" /> : null}
          <strong>{title}</strong>
          {!embedded ? (
            <div className="bar__profile">
              <select
                className="bar__profile-select"
                data-testid="profile-switcher"
                aria-label={t("프로필 전환")}
                value={profile?.id ?? getSelectedProfile() ?? ""}
                onChange={(e) => void switchProfile(e.target.value)}
              >
                {switcherProfiles.map((p) => (
                  <option key={p.id} value={p.id}>
                    {formatProfileOption(p)}
                  </option>
                ))}
              </select>
              <button
                type="button"
                className="icon-btn"
                data-testid="profile-refresh"
                aria-label={t("프로필 목록 새로고침")}
                title={t("프로필 목록 새로고침")}
                disabled={refreshingProfiles}
                onClick={() => void handleRefreshProfiles()}
              >
                <RefreshCw size={14} className={refreshingProfiles ? "spin" : undefined} aria-hidden />
              </button>
            </div>
          ) : profile ? (
            <span className="badge" data-testid="profile-badge" title={profile.description ?? ""}>
              {profile.id}
            </span>
          ) : null}
        </div>
        <span
          className="bar__provider"
          title={active ? `${active.name} · ${active.model}` : t("provider 상태 확인 불가")}
          data-testid="provider-state"
          data-ready={active?.ready ? "true" : "false"}
        >
          <span className={active?.ready ? "dot dot--on" : "dot"} aria-hidden />
          <span className="bar__model">{active ? active.model || active.name : t("오프라인")}</span>
        </span>
        <button type="button" className="icon-btn" onClick={newChat} aria-label={t("새 대화")} title={t("새 대화")} data-testid="new-chat">
          <Plus size={16} aria-hidden />
        </button>
        <button type="button" className="icon-btn" onClick={() => setSettings(true)} aria-label={t("설정")} title={t("설정")} data-testid="open-settings">
          <Cog size={16} aria-hidden />
        </button>
      </header>

      <span hidden data-testid="readiness" data-state={readiness?.state ?? "BACKEND_READY"} data-ipc={readiness?.ipc ?? "checking"} />
      {readiness?.failure ? (
        <div className="banner banner--error" role="alert" data-testid="readiness-failure" data-kind={readiness.failure.kind}>
          {t(
            readiness.failure.kind === "tauri_acl"
              ? "데스크톱 기능 권한이 거부되었습니다 (ACL): {m}"
              : readiness.failure.kind === "origin_guard"
                ? "이 화면은 이전 백엔드에 연결된 화면입니다. 앱을 다시 시작해 주세요: {m}"
                : readiness.failure.kind === "backend_unavailable" || readiness.failure.kind === "http"
                  ? "백엔드가 응답하지 않습니다: {m}"
                  : "데스크톱 기능 호출에 실패했습니다: {m}",
            { m: `${readiness.failure.code} (${readiness.failure.stage})` },
          )}
        </div>
      ) : null}
      {bootError ? (
        <div className="banner banner--error" role="alert">
          {t("백엔드에 연결하지 못했습니다: {e}", { e: bootError })}
        </div>
      ) : null}
      {active && !active.ready ? (
        <div className="banner" data-testid="provider-missing">
          {t("모델 연결이 아직 설정되지 않았습니다.")}{" "}
          <button type="button" className="link" onClick={() => setSettings(true)}>
            {t("설정 열기")}
          </button>
        </div>
      ) : null}
      {pending.length ? (
        <div className="banner" data-testid="pending-approval">
          {t("이 대화는 {tool} 승인을 기다리고 있습니다.", { tool: pending[0].tools?.[0]?.name ?? t("도구") })}
          {(pending[0].allowed_decisions?.length ? pending[0].allowed_decisions : ["approve", "reject"]).map((d) => (
            <button key={d} type="button" className={d === "approve" ? "btn btn--primary" : "btn"} onClick={() => void decidePending(d)}>
              {DECISION_LABELS[d] ? t(DECISION_LABELS[d]) : d}
            </button>
          ))}
        </div>
      ) : null}
      {notice ? (
        <div className="toast" role="status">
          {notice}
        </div>
      ) : null}

      <main className="main">
        {ready && profile ? (
          <SessionView
            key={`${threadId}:${mount}`}
            threadId={threadId}
            initialMessages={initial}
            profile={profile}
            attachments={attachments}
            getAttachments={() => attachRef.current}
            getReasoning={getReasoning}
            reasoning={reasoning}
            reasoningOptions={reasoningOptions}
            onReasoningChange={setReasoning}
            onAttach={(f) => void onAttach(f)}
            onRemoveAttachment={(n) => setAttachments((a) => a.filter((x) => x.name !== n))}
            onRunStarted={() => setAttachments([])}
            observation={obs}
            onObservation={onObservation}
            files={files}
          />
        ) : (
          <div className="empty muted">{bootError ? "" : t("불러오는 중…")}</div>
        )}
      </main>

      {drawer ? (
        <div className="sheet sheet--left" role="dialog" aria-label={t("대화 기록")} data-testid="history">
          <div className="sheet__backdrop" onClick={() => setDrawer(false)} />
          <div className="sheet__panel">
            <header className="sheet__head">
              <strong>{t("대화 기록")}</strong>
              <button type="button" className="icon-btn" onClick={() => setDrawer(false)} aria-label={t("닫기")}>
                <X size={15} aria-hidden />
              </button>
            </header>
            <div className="sheet__body">
              <button type="button" className="btn btn--primary wide" onClick={newChat}>
                {t("새 대화")}
              </button>
              <ul className="sessions">
                {sessions.map((s) => (
                  <li key={s.thread_id}>
                    <button
                      type="button"
                      className={s.thread_id === threadId ? "session session--on" : "session"}
                      onClick={() => {
                        setDrawer(false);
                        void openThread(s.thread_id);
                      }}
                    >
                      <span className="session__title">{s.title || t("제목 없음")}</span>
                      <span className="muted small">
                        {new Date(s.updated_at * (s.updated_at < 1e12 ? 1000 : 1)).toLocaleString()} · {t("{n}턴", { n: s.turns })}
                      </span>
                    </button>
                  </li>
                ))}
                {sessions.length === 0 ? <li className="muted small">{t("저장된 대화가 없습니다")}</li> : null}
              </ul>
            </div>
          </div>
        </div>
      ) : null}

      {settings ? (
        <Settings
          profile={profile}
          caps={caps}
          readiness={readiness}
          onClose={() => setSettings(false)}
          onSaved={() => void refreshHealth()}
          onNotice={flash}
          onSwitchProfile={(id) => void switchProfile(id)}
          onProfilesUpdated={setProfiles}
        />
      ) : null}
    </div>
  );
}
