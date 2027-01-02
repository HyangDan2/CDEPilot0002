/**
 * Settings sheet: provider (connection + generation) and Agent Profile (switch, import, export, theme).
 * Provider edits go through the internalized engine settings model (formFromView/envFromForm);
 * the API key is write-only and is never read back.
 */
import { X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import { isDesktop } from "@hd2lab/chai-web/desktop";
import type { Readiness } from "./readiness";
import {
  envFromForm,
  formFromView,
  getSettings,
  putSettings,
  type ProviderForm,
  type SettingsForm,
  type SettingsView,
} from "@hd2lab/chai-web/settings";
import {
  exportProfile,
  importProfile,
  listProfiles,
  refreshProfiles,
  selectProfile,
  type ActiveProfile,
  type Capabilities,
  type ProfileEntry,
} from "./api";
import { McpTab } from "./Mcp";
import { applyTheme, savedTheme, type ThemeChoice } from "./theme";
import { t, t as tr } from "./i18n";

type Tab = "provider" | "mcp" | "profile" | "about";

export function Settings(props: {
  readiness?: Readiness | null;
  profile: ActiveProfile | null;
  caps: Capabilities | null;
  onClose: () => void;
  onSaved: () => void;
  onNotice: (msg: string) => void;
  onSwitchProfile: (id: string) => void;
  onProfilesUpdated?: (profiles: ProfileEntry[]) => void;
}) {
  const [tab, setTab] = useState<Tab>("provider");
  const editable = props.profile?.security?.allow_settings_edit !== false;
  return (
    <div className="sheet" role="dialog" aria-label={t("설정")} data-testid="settings">
      <div className="sheet__backdrop" onClick={props.onClose} />
      <div className="sheet__panel">
        <header className="sheet__head">
          <nav className="tabs" role="tablist">
            {(["provider", "mcp", "profile", "about"] as Tab[]).map((t) => (
              <button key={t} type="button" role="tab" aria-selected={tab === t} className="tab" onClick={() => setTab(t)} data-testid={`tab-${t}`}>
                {t === "provider" ? tr("모델") : t === "mcp" ? "MCP" : t === "profile" ? tr("프로필") : tr("정보")}
              </button>
            ))}
          </nav>
          <button type="button" className="icon-btn" onClick={props.onClose} aria-label={t("닫기")}>
            <X size={15} aria-hidden />
          </button>
        </header>
        <div className="sheet__body">
          {tab === "provider" ? <ProviderTab editable={editable} onSaved={props.onSaved} onNotice={props.onNotice} /> : null}
          {tab === "mcp" ? (
            <McpTab
              profile={props.profile}
              enabled={Boolean(props.caps?.profile_modules?.mcp ?? props.profile?.modules?.mcp)}
              editable={editable}
            />
          ) : null}
          {tab === "profile" ? (
            <ProfileTab
              active={props.profile?.id ?? ""}
              onNotice={props.onNotice}
              onSwitchProfile={props.onSwitchProfile}
              onProfilesUpdated={props.onProfilesUpdated}
            />
          ) : null}
          {tab === "about" ? <About caps={props.caps} readiness={props.readiness ?? null} /> : null}
        </div>
      </div>
    </div>
  );
}

function ProviderTab(props: { editable: boolean; onSaved: () => void; onNotice: (m: string) => void }) {
  const [view, setView] = useState<SettingsView | null>(null);
  const [form, setForm] = useState<SettingsForm | null>(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const baseline = useMemo(() => (view ? formFromView(view) : null), [view]);

  const load = () =>
    getSettings()
      .then((v) => {
        setView(v);
        setForm(formFromView(v));
      })
      .catch((e: Error) => setError(e.message));
  useEffect(() => {
    void load();
  }, []);

  if (error) return <p className="err">{error}</p>;
  if (!view || !form || !baseline) return <p className="muted">{t("불러오는 중…")}</p>;

  const active = form.providers.find((p) => p.name === form.active);
  const status = view.providers.find((p) => p.name === form.active);
  const setProv = (patch: Partial<ProviderForm>) =>
    setForm({ ...form, providers: form.providers.map((p) => (p.name === form.active ? { ...p, ...patch } : p)) });

  const save = async () => {
    setBusy(true);
    try {
      const env = envFromForm(form, baseline);
      if (Object.keys(env).length === 0) {
        props.onNotice(t("바뀐 값이 없습니다"));
        return;
      }
      await putSettings(env);
      await load();
      props.onSaved();
      props.onNotice(t("설정을 저장했습니다"));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  const ro = !props.editable;
  return (
    <form
      className="form"
      onSubmit={(e) => {
        e.preventDefault();
        void save();
      }}
    >
      {ro ? <p className="note">{t("이 프로필은 설정 변경을 막아 두었습니다. 값만 볼 수 있습니다.")}</p> : null}
      <label className="field">
        <span>Provider</span>
        <select value={form.active} disabled={ro} onChange={(e) => setForm({ ...form, active: e.target.value })} data-testid="provider-select">
          {form.providers.map((p) => (
            <option key={p.name} value={p.name}>
              {p.name}
            </option>
          ))}
        </select>
      </label>
      <div
        className={`mode-banner ${form.active === "gateway" ? "mode-banner--gateway" : "mode-banner--direct"}`}
        data-testid="connection-mode-banner"
      >
        <strong className="mode-banner__title">
          {form.active === "gateway" ? t("AI Gateway 연결 (서버 플로우 컨트롤)") : t("직접 엔드포인트 연결")}
        </strong>
        <span className="mode-banner__desc">
          {form.active === "gateway"
            ? t("모델 라우팅, 추론(Thinking/Reasoning) 정책, Fallback 및 토큰 한도는 AI Gateway 서버에서 중앙 제어됩니다.")
            : t("지정된 Base URL·Model·API Key로 직접 호출하며, 생성·추론 파라미터를 이 에이전트에서 직접 제어합니다.")}
        </span>
      </div>
      <p className="status-line">
        <span className={status?.ready ? "dot dot--on" : "dot"} aria-hidden />
        {status?.ready ? t("연결 준비됨") : t("API 키 또는 주소가 필요합니다")} · {t("키")} {status?.api_key === "set" ? t("저장됨") : t("없음")}
      </p>
      {active ? (
        <>
          <label className="field">
            <span>Base URL</span>
            <input value={active.base_url} disabled={ro} onChange={(e) => setProv({ base_url: e.target.value })} spellCheck={false} />
          </label>
          <label className="field">
            <span>Model</span>
            <input value={active.model} disabled={ro} onChange={(e) => setProv({ model: e.target.value })} spellCheck={false} />
          </label>
          <label className="field">
            <span>API Key</span>
            <input
              type="password"
              autoComplete="off"
              value={active.api_key}
              disabled={ro}
              placeholder={status?.api_key === "set" ? t("저장됨 (바꿀 때만 입력)") : t("입력")}
              onChange={(e) => setProv({ api_key: e.target.value, remove_key: false })}
              data-testid="provider-key"
            />
          </label>
        </>
      ) : null}
      <div className="grid2">
        <label className="field">
          <span>Temperature</span>
          <input inputMode="decimal" value={form.temperature} disabled={ro} onChange={(e) => setForm({ ...form, temperature: e.target.value })} />
        </label>
        <label className="field">
          <span>Max tokens</span>
          <input inputMode="numeric" value={form.max_tokens} disabled={ro} onChange={(e) => setForm({ ...form, max_tokens: e.target.value })} />
        </label>
      </div>
      {ro ? null : (
        <button type="submit" className="btn btn--primary" disabled={busy} data-testid="settings-save">
          {busy ? t("저장 중…") : t("저장")}
        </button>
      )}
    </form>
  );
}

function ProfileTab(props: {
  active: string;
  onNotice: (m: string) => void;
  onSwitchProfile: (id: string) => void;
  onProfilesUpdated?: (profiles: ProfileEntry[]) => void;
}) {
  const [items, setItems] = useState<ProfileEntry[]>([]);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [pending, setPending] = useState<string | null>(null);
  const [error, setError] = useState("");
  const [refreshing, setRefreshing] = useState(false);
  const [theme, setTheme] = useState<ThemeChoice>(savedTheme() ?? "system");

  const applyList = (r: { profiles: ProfileEntry[]; warnings: string[] }) => {
    setItems(r.profiles);
    setWarnings(r.warnings ?? []);
    props.onProfilesUpdated?.(r.profiles);
  };

  const load = () =>
    listProfiles()
      .then(applyList)
      .catch((e: Error) => setError(e.message));
  useEffect(() => {
    void load();
  }, []);

  const refresh = async () => {
    setRefreshing(true);
    setError("");
    try {
      const r = await refreshProfiles();
      applyList(r);
      props.onNotice(t("프로필 목록을 새로고침했습니다"));
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setRefreshing(false);
    }
  };

  const choose = async (p: ProfileEntry) => {
    if (p.mounted) {
      props.onSwitchProfile(p.id);
      return;
    }
    try {
      const r = await selectProfile(p.id);
      if (!r.restart_required) {
        props.onSwitchProfile(p.id);
        return;
      }
      // The selection is already saved. The desktop shell only lets its recovery page restart the backend
      // (upstream IPC origin rule), so the switch applies on the next app start.
      setPending(r.selected);
    } catch (e) {
      setError((e as Error).message);
    }
  };

  const sourceLabel = (source: ProfileEntry["source"]) =>
    source === "gateway" ? t("MCP 게이트웨이") : source === "user" ? t("가져온 프로필") : t("기본 제공");

  return (
    <div className="form">
      {error ? <p className="err">{error}</p> : null}
      {pending ? (
        <p className="note" data-testid="profile-restart">
          {isDesktop()
            ? t("다음 시작부터 '{id}' 프로필을 씁니다. 앱을 종료했다가 다시 실행하면 적용됩니다.", { id: pending })
            : t("다음 시작부터 '{id}' 프로필을 씁니다. 서버를 다시 시작하면 적용됩니다.", { id: pending })}
        </p>
      ) : null}
      {warnings.map((w) => (
        <p className="note" key={w}>
          {w}
        </p>
      ))}
      <div className="profile-toolbar">
        <button
          type="button"
          className="btn"
          disabled={refreshing}
          onClick={() => void refresh()}
          data-testid="settings-profile-refresh"
        >
          {refreshing ? t("새로고침 중…") : t("목록 새로고침")}
        </button>
      </div>
      <ul className="list" data-testid="profile-list">
        {items.map((p) => (
          <li key={p.id} className="list__item">
            <div className="list__main">
              <div className="list__title">
                <strong>{p.name}</strong>
                {p.source === "gateway" ? <span className="badge">{t("MCP 게이트웨이")}</span> : null}
              </div>
              <span className="muted">
                {p.id} · {sourceLabel(p.source)}
                {typeof p.tools_count === "number" ? ` · ${t("도구 {n}개", { n: p.tools_count })}` : ""}
                {typeof p.revision === "number" ? ` · rev ${p.revision}` : ""}
                {p.valid ? "" : ` · ${t("오류")}`}
              </span>
              {p.description ? <span className="muted small">{p.description}</span> : null}
              {p.error ? <span className="err small">{p.error}</span> : null}
            </div>
            <div className="list__actions">
              {p.id === props.active ? (
                <span className="badge">{t("사용 중")}</span>
              ) : (
                <button type="button" className="btn" disabled={!p.valid} onClick={() => void choose(p)}>
                  {t("사용")}
                </button>
              )}
              <button
                type="button"
                className="btn btn--ghost"
                onClick={() => exportProfile(p.id).catch((e: Error) => setError(e.message))}
              >
                {t("내보내기")}
              </button>
            </div>
          </li>
        ))}
      </ul>
      <label className="btn btn--ghost file-btn">
        {t("프로필 가져오기 (.zip)")}
        <input
          type="file"
          accept=".zip,application/zip"
          hidden
          onChange={async (e) => {
            const f = e.target.files?.[0];
            e.target.value = "";
            if (!f) return;
            try {
              const r = await importProfile(f);
              props.onNotice(t("'{id}' 프로필을 가져왔습니다", { id: r.imported }));
              void load();
            } catch (err) {
              setError((err as Error).message);
            }
          }}
        />
      </label>
      <label className="field">
        <span>{t("테마")}</span>
        <select
          value={theme}
          onChange={(e) => {
            const t = e.target.value as ThemeChoice;
            setTheme(t);
            applyTheme(t, true);
          }}
        >
          <option value="system">{t("시스템")}</option>
          <option value="mono-light">{t("밝게")}</option>
          <option value="mono-dark">{t("어둡게")}</option>
        </select>
      </label>
    </div>
  );
}

function About({ caps, readiness }: { caps: Capabilities | null; readiness: Readiness | null }) {
  if (!caps) return <p className="muted">{t("불러오는 중…")}</p>;
  const on = Object.entries(caps.profile_modules).filter(([, v]) => v).map(([k]) => k);
  return (
    <dl className="about">
      <dt>{t("제품")}</dt>
      <dd>Micro Agent {caps.product_version}</dd>
      <dt>{t("엔진")}</dt>
      <dd>
        {caps.engine.name} {caps.engine.version} ({caps.engine.source_commit_sha.slice(0, 7)})
      </dd>
      <dt>{t("계약")}</dt>
      <dd>{caps.contract_version}</dd>
      <dt>{t("프로필")}</dt>
      <dd>{caps.active_profile}</dd>
      <dt>{t("켜진 모듈")}</dt>
      <dd>{on.join(", ") || t("없음")}</dd>
      <dt>MCP</dt>
      <dd>{caps.mcp_transports.join(", ")}</dd>
      <dt>{t("상태")}</dt>
      <dd data-testid="about-readiness">
        {readiness
          ? `${readiness.state} · IPC ${readiness.ipc}${readiness.failure ? ` · ${readiness.failure.kind}: ${readiness.failure.code}` : ""}`
          : t("확인 중…")}
      </dd>
    </dl>
  );
}
