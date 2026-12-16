/**
 * MCP tab of the Compact settings sheet (WO-MA-R10-UAT-HF01 FIX-04).
 *
 * Works before the first chat: the backend probes each MCP server on its own (initialize + tools/list,
 * no model, no key) and this tab shows that management catalogue. It keeps three cases apart:
 * MCP turned off by the profile, a server that failed to connect (with the reason), and a connected server.
 * Server edits are offered only when the active profile allows settings edits; otherwise read-only.
 */
import { useEffect, useRef, useState } from "react";

import {
  getMcpView,
  listProfiles,
  probeMcp,
  removeMcpServer,
  saveMcpServer,
  type ActiveProfile,
  type McpDiagnosis,
  type McpView,
} from "./api";
import { t } from "./i18n";

const PENDING = new Set(["not_probed", "probing"]);

function stateLabel(state: string): string {
  switch (state) {
    case "ok":
      return t("연결됨");
    case "partial":
      return t("일부 연결 실패");
    case "failed":
      return t("연결 실패");
    case "empty":
      return t("등록된 서버 없음");
    default:
      return t("연결 확인 중…");
  }
}

// Plain-language next step for the failure codes seen so far (MCP-P0-DIAG-01). The code itself is always shown.
const ARTIFACT_CODES = new Set(["INVALID_ARTIFACT_HASH", "INVALID_MANIFEST_HASH", "ARTIFACT_NOT_INSTALLED", "CATALOG_PIN_MISMATCH"]);

export function diagnosisHint(d: McpDiagnosis): string {
  if (d.launch_error) return t("서버 프로그램(Node)이 시작되지 못했습니다. 보안 프로그램이나 실행 정책이 막았는지 담당자에게 확인하세요.");
  if (d.fatal && ARTIFACT_CODES.has(d.fatal))
    return t("MCPilot 모듈 파일이 없거나 바뀌었습니다. 압축을 C:\\MicroAgent 처럼 짧은 로컬 경로에 다시 풀고, 백신이 파일을 격리했는지 확인하세요.");
  if (d.fatal === "INVALID_ARTIFACT_PATH")
    return t("모듈 경로가 링크, 가상 드라이브나 동기화 폴더를 거칩니다. 일반 로컬 폴더에 압축을 다시 풀어 보세요.");
  if (d.still_running) return t("서버를 따로 실행하면 정상으로 떠 있습니다. 앱 연결 단계의 문제이니 이 화면을 캡처해 전달해 주세요.");
  return "";
}

export function DiagnosisView({ d }: { d: McpDiagnosis }) {
  const hint = diagnosisHint(d);
  const lines = [
    d.launch_error ? `launch_error: ${d.launch_error}` : null,
    d.exit_code !== null ? `exit_code: ${d.exit_code}` : null,
    d.fatal ? `fatal: ${d.fatal}` : null,
    d.still_running ? `still_running_after: ${d.wait_s}s` : null,
    d.runtime_version ? `node: ${d.runtime_version}` : null,
  ].filter(Boolean);
  return (
    <div data-testid="mcp-server-diagnosis" data-fatal={d.fatal ?? ""} data-exit={d.exit_code ?? ""}>
      {hint ? (
        <span className="note small" data-testid="mcp-server-hint">
          {hint}
        </span>
      ) : null}
      <details open>
        <summary className="small">{t("원인 정보 (단독 실행 결과)")}</summary>
        <pre className="small" style={{ whiteSpace: "pre-wrap", wordBreak: "break-all" }}>
          {[...lines, d.stderr_tail ? `stderr:\n${d.stderr_tail}` : "stderr: (empty)"].join("\n")}
        </pre>
      </details>
    </div>
  );
}

function commandLine(entry: McpView["registry"][string]): string {
  if (entry.transport !== "stdio") return entry.url ?? "";
  return [entry.command ?? "", ...(entry.args ?? [])].join(" ");
}

export function McpTab(props: { profile: ActiveProfile | null; enabled: boolean; editable: boolean }) {
  const [view, setView] = useState<McpView | null>(null);
  const [warnings, setWarnings] = useState<string[]>([]);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const polls = useRef(0);

  const load = async () => {
    try {
      const v = await getMcpView();
      setView(v);
      setError("");
      // The first probe runs in the background at backend start; follow it until it reports.
      if (PENDING.has(v.probe.state) && polls.current < 60) {
        polls.current += 1;
        window.setTimeout(() => void load(), 1000);
      }
    } catch (e) {
      setError((e as Error).message);
    }
  };

  useEffect(() => {
    if (!props.enabled) return;
    void load();
    listProfiles()
      .then((r) => setWarnings(r.warnings.filter((w) => /mcp|MCPILOT|MICRO_NODE/i.test(w))))
      .catch(() => setWarnings([]));
  }, [props.enabled]);

  const recheck = async () => {
    setBusy(true);
    try {
      setView(await probeMcp());
      setError("");
    } catch (e) {
      setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (!props.enabled) {
    return (
      <div className="form" data-testid="mcp-panel">
        <p className="note" data-testid="mcp-disabled">
          {t("'{id}' 프로필은 MCP를 쓰지 않습니다 (꺼짐). 연결 실패가 아닙니다. 프로필 탭에서 MCP를 쓰는 프로필로 바꿀 수 있습니다.", {
            id: props.profile?.id ?? "-",
          })}
        </p>
      </div>
    );
  }
  if (error && !view) return <p className="err" data-testid="mcp-error">{error}</p>;
  if (!view) return <p className="muted">{t("불러오는 중…")}</p>;

  const probe = view.probe;
  const names = Object.keys(view.registry).sort();
  return (
    <div className="form" data-testid="mcp-panel">
      <div className="list__item">
        <div className="list__main">
          <strong data-testid="mcp-state" data-state={probe.state}>
            MCP · {stateLabel(probe.state)}
          </strong>
          <span className="muted small">
            {probe.checked_at
              ? t("마지막 확인 {at}", { at: new Date(probe.checked_at).toLocaleTimeString() })
              : t("아직 확인 전")}
            {probe.stale ? ` · ${t("설정이 바뀌어 다시 확인이 필요합니다")}` : ""}
          </span>
        </div>
        <div className="list__actions">
          <button type="button" className="btn" disabled={busy || PENDING.has(probe.state)} onClick={() => void recheck()} data-testid="mcp-recheck">
            {busy ? t("확인 중…") : t("다시 확인")}
          </button>
        </div>
      </div>
      {error ? <p className="err">{error}</p> : null}
      {warnings.map((w) => (
        <p className="note" key={w} data-testid="mcp-warning">
          {w}
        </p>
      ))}
      {!props.editable ? (
        <p className="note muted small" data-testid="mcp-locked">
          {t("이 프로필은 MCP 서버 설정을 잠가 두었습니다. 상태 확인만 할 수 있습니다.")}
        </p>
      ) : null}
      <ul className="list" data-testid="mcp-servers">
        {names.map((name) => {
          const reg = view.registry[name];
          const info = probe.servers[name];
          const off = view.view[name]?.state === "disabled";
          return (
            <li key={name} className="list__item" style={{ display: "grid" }} data-testid={`mcp-server-${name}`}>
              <div className="list__main">
                <strong>
                  {name}{" "}
                  <span className="badge" data-testid="mcp-server-state">
                    {off ? t("꺼짐") : !info ? t("확인 전") : info.connected ? t("연결됨") : t("연결 실패")}
                  </span>
                </strong>
                <span className="muted small" style={{ wordBreak: "break-all" }}>
                  {reg.transport} · {commandLine(reg)}
                </span>
                {info?.server_info ? (
                  <span className="muted small">
                    {info.server_info.name} {info.server_info.version} · MCP {info.protocol_version} · {info.duration_ms} ms
                  </span>
                ) : null}
                {info?.error ? (
                  <span className="err small" data-testid="mcp-server-error">
                    {info.error}
                  </span>
                ) : null}
                {info?.diagnosis ? <DiagnosisView d={info.diagnosis} /> : null}
              </div>
              {info && info.tools.length ? (
                <ul className="list" data-testid="mcp-tools">
                  {info.tools.map((tool) => (
                    <li key={tool} className="list__main" data-testid="mcp-tool">
                      <details>
                        <summary>
                          <code>{tool}</code>
                          {info.agent_allowed[tool] === false ? <span className="badge">{t("프로필에서 막힘")}</span> : null}
                          {info.descriptions[tool] ? <span className="muted small"> — {info.descriptions[tool]}</span> : null}
                        </summary>
                        <pre className="small" style={{ whiteSpace: "pre-wrap" }}>
                          {`input: ${JSON.stringify(info.schemas[tool] ?? null, null, 1)}\noutput: ${JSON.stringify(info.output_schemas[tool] ?? null, null, 1)}`}
                        </pre>
                      </details>
                    </li>
                  ))}
                </ul>
              ) : null}
              {props.editable ? (
                <div className="list__actions">
                  <button
                    type="button"
                    className="btn btn--ghost"
                    disabled={busy}
                    onClick={async () => {
                      setBusy(true);
                      try {
                        await removeMcpServer(name);
                        setView(await probeMcp());
                      } catch (e) {
                        setError((e as Error).message);
                      } finally {
                        setBusy(false);
                      }
                    }}
                  >
                    {t("삭제")}
                  </button>
                </div>
              ) : null}
            </li>
          );
        })}
      </ul>
      <p className="muted small" data-testid="mcp-agent-catalog">
        {view.tools.length
          ? t("마지막 대화에서 에이전트에 연결된 MCP 도구: {n}개", { n: view.tools.length })
          : t("에이전트 연결은 대화를 시작할 때 이루어집니다. 위 목록은 대화 없이 확인한 결과입니다.")}
      </p>
      {props.editable ? <AddServer busy={busy} setBusy={setBusy} onDone={setView} onError={setError} /> : null}
    </div>
  );
}

function AddServer(props: {
  busy: boolean;
  setBusy: (b: boolean) => void;
  onDone: (v: McpView) => void;
  onError: (e: string) => void;
}) {
  const [name, setName] = useState("");
  const [transport, setTransport] = useState<"stdio" | "streamable_http">("stdio");
  const [command, setCommand] = useState("");
  const [args, setArgs] = useState("");
  const [url, setUrl] = useState("");
  const submit = async () => {
    props.setBusy(true);
    try {
      const body =
        transport === "stdio"
          ? { transport, command, args: args.split("\n").map((a) => a.trim()).filter(Boolean) }
          : { transport, url };
      await saveMcpServer(name.trim(), body);
      props.onDone(await probeMcp());
      setName("");
    } catch (e) {
      props.onError((e as Error).message);
    } finally {
      props.setBusy(false);
    }
  };
  return (
    <details data-testid="mcp-add">
      <summary className="small">{t("MCP 서버 추가")}</summary>
      <div className="form">
        <label className="field">
          <span>{t("이름")}</span>
          <input value={name} onChange={(e) => setName(e.target.value)} />
        </label>
        <label className="field">
          <span>{t("방식")}</span>
          <select value={transport} onChange={(e) => setTransport(e.target.value as "stdio" | "streamable_http")}>
            <option value="stdio">stdio</option>
            <option value="streamable_http">Streamable HTTP</option>
          </select>
        </label>
        {transport === "stdio" ? (
          <>
            <label className="field">
              <span>{t("실행 명령")}</span>
              <input value={command} onChange={(e) => setCommand(e.target.value)} />
            </label>
            <label className="field">
              <span>{t("인자 (한 줄에 하나)")}</span>
              <textarea rows={3} value={args} onChange={(e) => setArgs(e.target.value)} />
            </label>
          </>
        ) : (
          <label className="field">
            <span>URL</span>
            <input value={url} onChange={(e) => setUrl(e.target.value)} />
          </label>
        )}
        <button type="button" className="btn" disabled={props.busy || !name.trim()} onClick={() => void submit()}>
          {t("저장하고 확인")}
        </button>
      </div>
    </details>
  );
}
