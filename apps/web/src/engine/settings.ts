/**
 * 제품 설정 화면(P4-03)이 쓰는 GET /v1/settings 규격과 폼 <-> env 키 변환.
 *
 * 저장 단위는 항상 env 키다 — 백엔드의 주입 계약(WO §5 "기존 설정 구조 최대 활용")을 그대로
 * UI로 노출하는 것이고, provider용 Gateway나 별도 레지스트리를 만들지 않는다.
 * 시크릿은 읽을 수 없다(GET은 "set"만 준다) → 입력란은 write-only, "비워두면 변경 없음",
 * 삭제는 명시적 null(체크박스)로만 가능하다. 안 바꾼 필드는 보내지 않는다: 빈 값으로 보내면
 * settings.json뿐 아니라 프로세스 환경에서까지 키가 사라져 .env 폴백까지 잃는다.
 */

import { authHeaders, promptForToken } from "./auth";
import { apiUrl } from "../micro/basePath";

export type ProviderView = {
  name: string;
  kind: string;
  base_url: string;
  model: string;
  api_key: string; // "set" | "not set"
  max_input_tokens: number | null;
  ready: boolean;
};

export type SettingsView = {
  version?: string;
  product?: string;
  file: { path: string; exists: boolean; version: number | null; updated_at: string | null; error: string | null };
  stored_keys: string[];
  effective: Record<string, string>;
  providers: ProviderView[];
  active: string;
  official_provider: string;
  generation: { temperature: number; max_tokens: number; request_timeout: number };
  context: Record<string, number | null>;
  embedding: { base_url?: string; model?: string; declared_dim?: number | null; api_key?: string };
  mcp: { servers: string[]; interrupt: string | null; tool_prefix: boolean };
  workspace: string;
  data_dir: string;
};

export type SaveResult = {
  saved: boolean;
  updated_at: string;
  keys: string[];
  cleared: string[];
  active: string;
  providers: ProviderView[];
};

async function json<T>(path: string, init?: RequestInit): Promise<T> {
  const url = apiUrl(path);
  let res = await fetch(url, authHeaders(init));
  if (res.status === 401 && promptForToken()) res = await fetch(url, authHeaders(init));
  if (!res.ok) throw new Error(`HTTP ${res.status} ${(await res.text()).slice(0, 200)}`);
  return (await res.json()) as T;
}

export const getSettings = () => json<SettingsView>("/v1/settings");

export const putSettings = (env: Record<string, string | null>) =>
  json<SaveResult>("/v1/settings", {
    method: "PUT",
    headers: { "content-type": "application/json" },
    body: JSON.stringify({ env }),
  });

// ---------------------------------------------------------------- 폼 모델

export type ProviderForm = {
  /** env 접두어. 대문자화해서 `{NAME}_BASE_URL` 등으로 쓴다. 기존 항목은 이름 변경 금지(고아 키 방지). */
  name: string;
  kind: string;
  base_url: string;
  model: string;
  api_key: string; // 항상 빈 값으로 시작 — 값을 읽을 수 없다
  remove_key: boolean;
  context_tokens: string;
  isNew: boolean;
};

export type SettingsForm = {
  active: string;
  providers: ProviderForm[];
  temperature: string;
  max_tokens: string;
  request_timeout: string;
  summary_trigger: string;
  summary_keep: string;
  interrupt_tools: string;
  approval_decisions: string;
  embed_base_url: string;
  embed_model: string;
  embed_dim: string;
  embed_api_key: string;
  embed_remove_key: boolean;
  mcp_servers: string; // CHAI_MCP_SERVERS JSON 원문 (읽기 전용 노출은 불가하므로 저장할 때만 입력)
  mcp_interrupt: string;
  mcp_prefix: boolean;
  workspace: string;
  memory_sources: string;
  skill_sources: string;
  /** 서버 제품 접근 토큰(CHAI_ACCESS_TOKEN). 값은 읽을 수 없고 저장/삭제만 가능하다. */
  access_token: string;
  remove_access_token: boolean;
};

const str = (v: unknown) => (v === undefined || v === null ? "" : String(v));
const DEFAULT_PROVIDERS = ["nvidia", "ollama"];

export function formFromView(view: SettingsView): SettingsForm {
  return {
    active: view.active,
    providers: view.providers.map((p) => ({
      name: p.name,
      kind: p.kind || "openai",
      base_url: p.base_url ?? "",
      model: p.model ?? "",
      api_key: "",
      remove_key: false,
      context_tokens: p.max_input_tokens ? String(p.max_input_tokens) : "",
      isNew: false,
    })),
    temperature: str(view.generation.temperature),
    max_tokens: str(view.generation.max_tokens),
    request_timeout: str(view.generation.request_timeout),
    summary_trigger: str(view.effective.CHAI_SUMMARY_TRIGGER_TOKENS),
    summary_keep: str(view.effective.CHAI_SUMMARY_KEEP_MESSAGES),
    interrupt_tools: str(view.effective.CHAI_INTERRUPT_TOOLS),
    approval_decisions: str(view.effective.CHAI_APPROVAL_DECISIONS),
    embed_base_url: str(view.embedding?.base_url),
    embed_model: str(view.embedding?.model),
    embed_dim: str(view.embedding?.declared_dim),
    embed_api_key: "",
    embed_remove_key: false,
    mcp_servers: "",
    mcp_interrupt: str(view.mcp.interrupt),
    mcp_prefix: view.mcp.tool_prefix !== false,
    workspace: str(view.workspace),
    memory_sources: str(view.effective.CHAI_MEMORY_SOURCES),
    skill_sources: str(view.effective.CHAI_SKILL_SOURCES),
    access_token: "",
    remove_access_token: false,
  };
}

// ---------------------------------------------------------------- 폼 -> env 키

const PROVIDER_SUFFIXES = ["_KIND", "_BASE_URL", "_MODEL", "_CONTEXT_TOKENS", "_API_KEY"];

/** provider 이름 -> env 접두어. 규약을 벗어나면 null(백엔드 ENV_KEY 규칙과 동일하게 짝맞춘다). */
export function providerPrefix(name: string): string | null {
  const upper = name.trim().toUpperCase().replace(/[^A-Z0-9_]/g, "");
  return /^[A-Z][A-Z0-9_]{1,20}$/.test(upper) ? upper : null;
}

/** 폼과 기준선(불러온 값)을 비교해 바뀐 키만 만든다. 삭제는 null. */
export function envFromForm(form: SettingsForm, baseline: SettingsForm): Record<string, string | null> {
  const env: Record<string, string | null> = {};
  const put = (key: string, next: string, prev: string) => {
    if (next.trim() === prev.trim()) return;
    env[key] = next.trim();
  };

  put("CHAI_PROVIDER", form.active, baseline.active);
  put("CHAI_TEMPERATURE", form.temperature, baseline.temperature);
  put("CHAI_MAX_TOKENS", form.max_tokens, baseline.max_tokens);
  put("CHAI_REQUEST_TIMEOUT", form.request_timeout, baseline.request_timeout);
  put("CHAI_SUMMARY_TRIGGER_TOKENS", form.summary_trigger, baseline.summary_trigger);
  put("CHAI_SUMMARY_KEEP_MESSAGES", form.summary_keep, baseline.summary_keep);
  put("CHAI_INTERRUPT_TOOLS", form.interrupt_tools, baseline.interrupt_tools);
  put("CHAI_APPROVAL_DECISIONS", form.approval_decisions, baseline.approval_decisions);
  put("EMBEDDING_BASE_URL", form.embed_base_url, baseline.embed_base_url);
  put("EMBEDDING_MODEL", form.embed_model, baseline.embed_model);
  put("EMBEDDING_DIM", form.embed_dim, baseline.embed_dim);
  put("CHAI_MCP_INTERRUPT", form.mcp_interrupt, baseline.mcp_interrupt);
  put("CHAI_WORKSPACE", form.workspace, baseline.workspace);
  if (form.access_token.trim()) env.CHAI_ACCESS_TOKEN = form.access_token.trim();
  else if (form.remove_access_token) env.CHAI_ACCESS_TOKEN = null;
  put("CHAI_MEMORY_SOURCES", form.memory_sources, baseline.memory_sources);
  put("CHAI_SKILL_SOURCES", form.skill_sources, baseline.skill_sources);
  if (form.mcp_prefix !== baseline.mcp_prefix) env.CHAI_MCP_TOOL_PREFIX = form.mcp_prefix ? "1" : "0";
  if (form.embed_api_key.trim()) env.EMBEDDING_API_KEY = form.embed_api_key.trim();
  else if (form.embed_remove_key) env.EMBEDDING_API_KEY = null;
  // MCP 서버는 JSON 덩어리 키 하나. 유효 JSON일 때만 보낸다(잘못된 JSON은 저장 전에 여기서 막는다).
  if (form.mcp_servers.trim() && form.mcp_servers !== baseline.mcp_servers) {
    JSON.parse(form.mcp_servers); // 실패하면 호출자(save)가 잡아 사용자에게 알린다
    env.CHAI_MCP_SERVERS = form.mcp_servers.trim();
  }

  const before = new Map(baseline.providers.map((p) => [p.name, p]));
  const after = new Map<string, ProviderForm>();
  for (const p of form.providers) {
    const prefix = providerPrefix(p.name);
    if (!prefix) continue;
    after.set(prefix, p);
    const prev = before.get(p.name);
    const key = (suffix: string) => `${prefix}${suffix}`;
    if (!prev) {
      if (p.base_url.trim()) env[key("_BASE_URL")] = p.base_url.trim();
      if (p.model.trim()) env[key("_MODEL")] = p.model.trim();
      if (p.kind && p.kind !== "openai") env[key("_KIND")] = p.kind;
      if (p.context_tokens.trim()) env[key("_CONTEXT_TOKENS")] = p.context_tokens.trim();
      if (p.api_key.trim()) env[key("_API_KEY")] = p.api_key.trim();
      continue;
    }
    put(key("_BASE_URL"), p.base_url, prev.base_url);
    put(key("_MODEL"), p.model, prev.model);
    put(key("_KIND"), p.kind, prev.kind);
    put(key("_CONTEXT_TOKENS"), p.context_tokens, prev.context_tokens);
    if (p.api_key.trim()) env[key("_API_KEY")] = p.api_key.trim();
    else if (p.remove_key) env[key("_API_KEY")] = null;
  }

  // 삭제된 provider: 그 접두어 키를 전부 지운다(API 키 포함 — 명시적 삭제만 가능).
  for (const old of baseline.providers) {
    const prefix = providerPrefix(old.name);
    if (!prefix || after.has(prefix)) continue;
    for (const suffix of PROVIDER_SUFFIXES) env[`${prefix}${suffix}`] = null;
  }

  // UI로 추가한 provider 목록은 값이 비어 있어도 노출된다(CHAI_EXTRA_PROVIDERS).
  const extras = [...after.keys()].filter((k) => !DEFAULT_PROVIDERS.includes(k.toLowerCase())).sort();
  const prevExtras = [...new Set(baseline.providers.map((p) => providerPrefix(p.name)))]
    .filter((k): k is string => Boolean(k) && !DEFAULT_PROVIDERS.includes((k ?? "").toLowerCase()))
    .sort();
  if (extras.join(",") !== prevExtras.join(",")) env.CHAI_EXTRA_PROVIDERS = extras.join(",");
  return env;
}
