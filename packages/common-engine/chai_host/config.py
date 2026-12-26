"""환경변수/.env -> provider 설정 주입 (키는 값이 아니라 존재 여부만 출력한다).

주입 우선순위: 실제 환경변수 > apps/host/.env > 루트 .env > 기본값.
변수 규칙 (provider 이름 P = NVIDIA / OLLAMA):
  CHAI_PROVIDER            활성 provider (기본 nvidia)
  {P}_BASE_URL / {P}_API_KEY / {P}_MODEL / {P}_KIND / {P}_CONTEXT_TOKENS
  LLM_BASE_URL / LLM_API_KEY / LLM_MODEL   (CHAI-DTA 직결 계약 호환 폴백)
  EMBEDDING_BASE_URL / EMBEDDING_MODEL / EMBEDDING_DIM / EMBEDDING_API_KEY
Phase 2 주입:
  CHAI_INTERRUPT_TOOLS     승인 게이트 도구 (기본 write_file,edit_file)
  CHAI_APPROVAL_DECISIONS  허용 결정 (기본 approve,reject)
  CHAI_MEMORY_SOURCES      store에서 읽는 메모리 파일 (기본 /memories/preferences.md)
  CHAI_SKILL_SOURCES       SKILL.md를 읽는 스킬 경로 (기본 /skills/)
  CHAI_SUMMARY_TRIGGER_TOKENS / CHAI_SUMMARY_KEEP_MESSAGES  compaction 임계(기본 8000/4, 0=모델 기준)
  CHAI_MCP_SERVERS(stdio JSON) / CHAI_MCP_INTERRUPT("*" 또는 도구명 목록) / CHAI_MCP_TOOL_PREFIX(기본 1)
Phase 3 주입:
  CHAI_TEMPERATURE(기본 0.2)        생성 온도 — 평가 조건 기록
  CHAI_OFFICIAL_ONLY(기본 off)      on이면 ollama chat 요청을 거부하고 공식 provider로만 실행
Phase 3 모델 정책 (WO-CHAI-B01-PHASE3 §2):
  활성 provider는 고정한다. 준비되지 않았다고 다른 provider로 조용히 바뀌지 않는다 (자동 fallback 금지).
  ollama chat는 연결 코드만 남기고 공식 평가/실행 경로에서 제외한다. ollama embedding은 유지한다.
금칙: 키를 응답·로그·예외 문자열에 싣지 않는다 (COMPOSITION_PROTOCOL R10.4).
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from dotenv import load_dotenv

from . import user_settings

if TYPE_CHECKING:
    from .embeddings import EmbeddingClient

HOST_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = Path(__file__).resolve().parents[3]
KNOWN_PROVIDERS = ("nvidia", "ollama")
VALID_KINDS = ("openai", "ollama")
# Phase 3 §2: 공식 지능 평가 provider는 NVIDIA cloud 하나로 고정한다 (자동 fallback 금지).
OFFICIAL_PROVIDER = "nvidia"
CHAT_EXCLUDED_PROVIDERS = ("ollama",)  # chat 경로만 제외 — embedding은 별도 유지
# provider 접두어로 오해하면 안 되는 env 접두어: 임베딩은 독립 설정, LLM_*는 CHAI-DTA 직결 호환 폴백.
NON_PROVIDER_ENV_PREFIXES = frozenset({"EMBEDDING", "LLM", "CHAI"})
PROVIDER_ENV_PREFIX = re.compile(r"^[A-Z][A-Z0-9_]{1,20}$")


def default_data_dir() -> Path:
    """세션·store·설정 파일이 사는 로컬 사용자 데이터 디렉터리.

    개발 체크아웃은 <repo>/.var/chai-host. frozen 바이너리(데스크톱 사이드카, 서버 번들)에서는
    __file__이 번들 안을 가리키므로 repo 상대 경로를 만들지 않는다 — 사용자 앱 데이터로 간다(WO §3).
    """
    if getattr(sys, "frozen", False):
        if sys.platform == "darwin":
            return Path.home() / "Library" / "Application Support" / "CHAI"
        if os.name == "nt":
            return Path(os.environ.get("APPDATA", str(Path.home()))) / "CHAI"
        return Path(os.environ.get("XDG_DATA_HOME", str(Path.home() / ".local" / "share"))) / "CHAI"
    return REPO_ROOT / ".var" / "chai-host"


def provider_names() -> tuple[str, ...]:
    """env 주입 계약으로 해석되는 provider 이름 목록.

    기본은 nvidia/ollama. 제품 UI(P4-03)로 provider를 추가하면 `{P}_BASE_URL`/`_MODEL`/`_API_KEY`
    키가 생기므로, 그 접두어를 그대로 provider로 해석한다 — 별도 provider 레지스트리를 만들지 않는다.
    EMBEDDING_/LLM_은 provider가 아니다(임베딩은 독립 설정, LLM_*는 CHAI-DTA 호환 폴백).
    CHAI_EXTRA_PROVIDERS(쉼표)는 값이 비어도 목록에 남긴다: 추가는 했으나 아직 미준비 상태를 UI에 보여준다.
    """
    found = set(KNOWN_PROVIDERS)
    for key, value in os.environ.items():
        for suffix in ("_BASE_URL", "_MODEL", "_API_KEY"):
            if not key.endswith(suffix) or not (value or "").strip():
                continue
            prefix = key[: -len(suffix)]
            if PROVIDER_ENV_PREFIX.match(prefix) and prefix not in NON_PROVIDER_ENV_PREFIXES:
                found.add(prefix.lower())
    extras = tuple(e.strip().lower() for e in os.environ.get("CHAI_EXTRA_PROVIDERS", "").split(",") if e.strip())
    found.update(extras)
    return tuple(sorted(found))

# 메모리 라우팅 (agent.py의 CompositeBackend와 동일 규칙. store 키는 경로 접두어를 벗긴다):
#   /memories/preferences.md  ->  namespace ("chai","memories"), key "/preferences.md"
#   /workspace-memory/MEMORY.md -> namespace ("chai","workspaces",<id>,"memories"), key "/MEMORY.md"
# /memories/는 User/Profile Memory(공통 선호·장기 기억)이고 워크스페이스와 무관하게 공유된다.
# /workspace-memory/는 Workspace Memory(워크스페이스 고유 지식)로, 워크스페이스 id별 네임스페이스에
# 분리 저장된다 — 다른 워크스페이스나 워크스페이스 없는 세션에서는 라우트/소스/recall 대상에 없다.
MEMORY_NAMESPACE = ("chai", "memories")
MEMORY_ROUTE = "/memories/"
WORKSPACE_MEMORY_ROUTE = "/workspace-memory/"
WORKSPACE_MEMORY_SOURCES = ["/workspace-memory/MEMORY.md"]
SKILLS_NAMESPACE = ("chai", "skills")
SKILLS_ROUTE = "/skills/"


def workspace_memory_namespace(workspace_id: str) -> tuple[str, ...]:
    """Workspace Memory의 단일 네임스페이스. 워크스페이스 id가 곧 격리 경계다."""
    return ("chai", "workspaces", workspace_id, "memories")


def memory_namespaces(workspace_id: str | None = None) -> tuple[tuple[str, ...], ...]:
    """한 세션/조회가 접근할 수 있는 메모리 네임스페이스 집합 (User + 선택적 Workspace)."""
    return (MEMORY_NAMESPACE,) + ((workspace_memory_namespace(workspace_id),) if workspace_id else ())


def workspace_memory_sources() -> list[str]:
    return list(WORKSPACE_MEMORY_SOURCES)
# B0.2(S01-U02): 등록된 워크스페이스 루트는 이 가상 경로로 노출된다. 같은 루트를 UI 파일 API가
# 직접 다루므로 에이전트와 UI가 동일한 실제 파일을 본다 (별도 복사본 없음).
WORKSPACE_ROUTE = "/workspace/"

def store_key_for_route(path: str, route: str) -> str:
    """가상 경로 -> store 키 (CompositeBackend가 라우트 접두어를 벗기는 것과 동일)."""
    norm = "/" + path.lstrip("/")
    if norm.startswith(route):
        return "/" + norm[len(route):]
    return norm


def store_key_for(path: str) -> str:
    """User Memory 파일 경로 -> LangGraph store 키."""
    return store_key_for_route(path, MEMORY_ROUTE)


def memory_path_for_namespace(key: str, namespace: str) -> str:
    """store 키 -> 에이전트가 보는 경로. namespace로 User/Workspace 라우트를 고른다."""
    route = MEMORY_ROUTE if namespace == "/".join(MEMORY_NAMESPACE) else WORKSPACE_MEMORY_ROUTE
    norm = "/" + key.lstrip("/")
    return route + norm.lstrip("/")


def memory_path_for(key: str) -> str:
    """User Memory store 키 -> /memories/ 경로 (표시용)."""
    return memory_path_for_namespace(key, "/".join(MEMORY_NAMESPACE))


def _env_file_candidates() -> list[Path]:
    """.env를 찾는 순서: 명시 지정 → 실행 파일 옆 → 사용자 데이터 폴더 → 개발 체크아웃.

    frozen(데스크톱 사이드카·서버 번들)에서는 __file__이 번들 안을 가리키므로
    HOST_DIR/REPO_ROOT가 존재하지 않는 경로가 된다. 그 경우에도 설정 파일 찾기가 살아있게 하는 것이 목적.
    병합 순서일 뿐 우선순위가 아니다 — load_dotenv(override=False)이므로 실제 환경변수가 항상 이긴다.
    """
    out: list[Path] = []
    explicit = os.environ.get("CHAI_DOTENV_FILE", "").strip()
    if explicit:
        out.append(Path(explicit).expanduser())
    if getattr(sys, "frozen", False):
        out.append(Path(sys.executable).resolve().parent / ".env")
    product_data = os.environ.get("CHAI_DATA_DIR", "").strip()
    if product_data:
        out.append(Path(product_data).expanduser() / ".env")
    out.append(default_data_dir() / ".env")
    out.append(HOST_DIR / ".env")
    out.append(REPO_ROOT / ".env")
    seen: list[Path] = []
    for path in out:
        if path not in seen:
            seen.append(path)
    return seen


def _load_env_files() -> list[str]:
    """apps/host/.env 먼저, 그 다음 루트 .env. 이미 있는 환경변수는 덮지 않는다."""
    loaded: list[str] = []
    for candidate in _env_file_candidates():
        if candidate.is_file():
            load_dotenv(candidate, override=False)
            loaded.append(str(candidate))
    return loaded


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    kind: str            # openai(OpenAI 호환 wire) | ollama(native)
    base_url: str
    model: str
    api_key: str = ""
    max_input_tokens: int | None = None   # 모델 컨텍스트 창 (미설정 시 라이브러리가 모른다)
    # FIX-06: 모델이 실제로 지원하는 추론 제어만 노출한다. 미지원이면 이유를 함께 돌려준다.
    reasoning: dict | None = None

    @property
    def ready(self) -> bool:
        return bool(self.base_url and self.model)

    def public(self) -> dict:
        """시크릿을 제외한 관찰 가능한 형태. /healthz 응답에 쓴다."""
        return {
            "name": self.name,
            "kind": self.kind,
            "base_url": self.base_url,
            "model": self.model,
            "api_key": "set" if self.api_key else "not set",
            "max_input_tokens": self.max_input_tokens,
            "reasoning": self.reasoning or {"supported": False, "options": [], "default": "default",
                                            "delivery": None, "model": self.model,
                                            "reason": "provider가 추론 제어를 노출하지 않습니다"},
            "ready": self.ready,
        }


@dataclass(frozen=True)
class Settings:
    provider: str
    providers: dict[str, ProviderProfile]
    embedding: dict | None
    data_dir: Path
    max_tokens: int
    request_timeout: float
    host: str
    port: int
    env_files: list[str]
    interrupt_tools: dict[str, dict]
    memory_sources: list[str]
    skill_sources: list[str]
    summary_trigger_tokens: int | None
    summary_keep_messages: int
    mcp_servers: dict | None = None
    mcp_interrupt: str = ""
    mcp_tool_prefix: bool = True
    recall_min_score: float = 0.2
    embedding_client: "EmbeddingClient | None" = None
    temperature: float = 0.2
    summary_trigger_source: str = "default"
    provider_policy: dict = field(default_factory=dict)
    official_only: bool = False
    # 제품 UI가 저장한 설정 파일의 관찰 정보. 값(시크릿)은 여기 넣지 않고 적용된 키 이름만 남긴다.
    settings_file: dict = field(default_factory=dict)
    # [CDEPilot0002 patch MA-P01] Agent Profile이 주입하는 런타임 경계 (MICRO_* env, settings.json으로 변경 불가).
    system_prompt: str = ""
    tool_allowlist: tuple[str, ...] | None = None
    max_steps: int = 40

    def get(self, name: str | None) -> ProviderProfile:
        """요청 provider를 그대로 해석한다. 미준비라고 다른 provider로 조용히 바뀌지 않는다 (자동 fallback 금지)."""
        key = (name or self.provider).strip().lower()
        if self.official_only and key in CHAT_EXCLUDED_PROVIDERS:
            raise UnknownProvider(
                f"{key}: CHAI_OFFICIAL_ONLY=1 — 공식 평가/실행 경로는 {OFFICIAL_PROVIDER} chat 고정 "
                "(ollama chat은 정책상 제외, embedding은 별도 서버로 유지)")
        if key not in self.providers:
            raise UnknownProvider(f"{key} (선택 가능: {', '.join(sorted(self.providers)) or '없음'})")
        if not self.providers[key].ready:
            raise UnknownProvider(f"{key}: base_url/model 미설정 — 폴백하지 않는다. .env를 확인하세요")
        return self.providers[key]


class UnknownProvider(ValueError):
    pass


def _kind_for(name: str, base_url: str) -> str:
    explicit = os.environ.get(f"{name.upper()}_KIND", "").strip().lower()
    if explicit in VALID_KINDS:
        return explicit
    host = base_url.lower()
    if ":11434" in host and not host.rstrip("/").endswith("/v1"):
        return "ollama"
    return "openai"


def _context_tokens(name: str) -> int | None:
    """모델 컨텍스트 창: {P}_CONTEXT_TOKENS -> CHAI_CONTEXT_TOKENS -> None.
    값이 있어야 Deep Agents SummarizationMiddleware가 입력 예산을 계산해 압축을 선제 발동한다."""
    for key in (f"{name.upper()}_CONTEXT_TOKENS", "CHAI_CONTEXT_TOKENS"):
        raw = os.environ.get(key, "").strip()
        if raw.isdigit() and int(raw) > 0:
            return int(raw)
    return None


REASONING_MODES = ("default", "off", "low", "medium", "high")
REASONING_DELIVERIES = ("effort", "thinking")


def _reasoning(name: str, kind: str, model: str) -> dict:
    """FIX-06/V04 capability: Provider·Model 실제 지원 계약이 확인된 경우에만 추론 제어를 노출한다.

    기본값은 미지원이다 — 근거 없이 `reasoning_effort`를 보내면 서버가 400으로 거절할 수 있고,
    지원 여부를 추측해 버튼만 보여주는 것은 금지돼 있다. `{P}_REASONING_MODELS`에 현재 모델이
    포함되고, `{P}_REASONING_MODES`와 `{P}_REASONING_DELIVERY`가 공식 문서와 일치하게 설정된
    경우에만 켠다. thinking은 Boolean on/off 계약이므로 low/medium을 별도 수준으로 노출하지 않는다.
    """
    upper = name.upper()
    raw_modes = (os.environ.get(f"{upper}_REASONING_MODES")
                 or os.environ.get("CHAI_REASONING_MODES", ""))
    modes = [m.strip().lower() for m in raw_modes.split(",") if m.strip().lower() in REASONING_MODES]
    delivery = (os.environ.get(f"{upper}_REASONING_DELIVERY")
                or os.environ.get("CHAI_REASONING_DELIVERY", "")).strip().lower()
    raw_models = (os.environ.get(f"{upper}_REASONING_MODELS")
                  or os.environ.get("CHAI_REASONING_MODELS", ""))
    models = [m.strip() for m in raw_models.split(",") if m.strip()]
    base = {"supported": False, "options": [], "default": "default", "delivery": None,
            "model": model or None}
    if kind != "openai":
        return {**base, "reason": ("이 모델/Provider는 세션 추론 제어를 지원하지 않습니다 "
                                   f"({name}/{kind}, model={model or '-'}).")}
    if not model or not models or (model not in models and "*" not in models):
        return {**base, "reason": ("현재 모델의 추론 제어 지원 계약이 선언되지 않았습니다 "
                                   f"({name}, model={model or '-'}). 공식 문서에서 지원을 확인한 뒤 "
                                   f"{upper}_REASONING_MODELS에 모델 id를, "
                                   f"{upper}_REASONING_MODES/{upper}_REASONING_DELIVERY를 설정하세요.")}
    if delivery not in REASONING_DELIVERIES or not modes:
        return {**base, "reason": ("이 모델/Provider는 세션 추론 제어를 지원하지 않습니다 "
                                   f"({name}/{kind}, model={model}). 관리자가 {upper}_REASONING_MODES와 "
                                   f"{upper}_REASONING_DELIVERY를 설정해야 노출됩니다.")}
    if delivery == "thinking":
        if "high" not in modes:
            return {**base, "delivery": None,
                    "reason": ("thinking 방식은 Boolean on/off만 지원합니다 — "
                               f"{upper}_REASONING_MODES=default,high 로 설정하세요 "
                               f"({name}, model={model}).")}
        ordered = ["default", "high"]
    else:
        ordered = ["default"] + [m for m in REASONING_MODES if m != "default" and m in modes]
        if len(ordered) == 1:
            return {**base, "reason": (f"{upper}_REASONING_MODES에 default 외 지원 수준이 없습니다 "
                                       f"({name}, model={model}).")}
    raw_default = (os.environ.get(f"{upper}_REASONING_DEFAULT")
                   or os.environ.get("CHAI_REASONING_DEFAULT", "")).strip().lower()
    default_mode = raw_default if raw_default in ordered else "default"
    return {"supported": True, "options": ordered, "default": default_mode,
            "delivery": delivery, "model": model, "reason": None}


def _provider(name: str) -> ProviderProfile:
    upper = name.upper()
    base = os.environ.get(f"{upper}_BASE_URL", "").strip()
    key = os.environ.get(f"{upper}_API_KEY", "").strip()
    model = os.environ.get(f"{upper}_MODEL", "").strip()
    if not base and name == "nvidia":
        base = os.environ.get("LLM_BASE_URL", "").strip()
        key = key or os.environ.get("LLM_API_KEY", "").strip()
        model = model or os.environ.get("LLM_MODEL", "").strip()
    elif not base and name == "ollama":
        base = os.environ.get("OLLAMA_BASE_URL", "").strip()
    kind = _kind_for(name, base)
    return ProviderProfile(name=name, kind=kind, base_url=base.rstrip("/"),
                           model=model, api_key=key, max_input_tokens=_context_tokens(name),
                           reasoning=_reasoning(name, kind, model))


def _provider_policy(active: str, providers: dict[str, "ProviderProfile"], official_only: bool) -> dict:
    """Phase 3 §2 조건을 관찰 가능한 형태로 남긴다 (평가 보고스가 '어떤 모델로 돌았나'를 config에서 읽는다)."""
    profile = providers.get(active)
    return {
        "official_evaluation_provider": OFFICIAL_PROVIDER,
        "active_provider": active,
        "automatic_fallback": "none",
        "chat_excluded_providers": list(CHAT_EXCLUDED_PROVIDERS),
        "chat_exclusion_enforced": official_only,
        "ollama_embedding": "retained (derived index only)",
        "provider_ready": bool(profile.ready) if profile else False,
        "note": "ollama chat은 연결 코드만 유지 — 공식 평가/라이브 회귀/도구 호출/압축/스킬 학습 경로에서 제외",
    }


def load_settings() -> Settings:
    # 우선순위: 실제 환경변수 > settings.json(제품 UI 저장) > .env > 기본값.
    # 파일 값을 os.environ에 setdefault로 넣은 뒤 .env를 읽으므로, 이미 있는 환경변수는 어떤 경로로도 덮이지 않는다.
    data_dir = Path(os.environ.get("CHAI_DATA_DIR", str(default_data_dir()))).expanduser()
    data_dir.mkdir(parents=True, exist_ok=True)
    saved = user_settings.load(data_dir)
    applied = user_settings.apply_to_environ(saved["env"])
    loaded = _load_env_files()
    providers = {p.name: p for p in (_provider(n) for n in provider_names()) if p.base_url or p.model}
    # Phase 3 §2 — 활성 provider는 환경변수 값이 없으면 공식 provider로 고정한다.
    # 활성 provider가 준비되지 않아도 목록의 다른 provider로 바꾸지 않는다: 요청 시 명확히 실패한다.
    active = os.environ.get("CHAI_PROVIDER", OFFICIAL_PROVIDER).strip().lower()

    emb_base = os.environ.get("EMBEDDING_BASE_URL", "").strip()
    emb_model = os.environ.get("EMBEDDING_MODEL", "").strip()
    emb_dim = os.environ.get("EMBEDDING_DIM", "").strip()
    embedding = None
    if emb_base or emb_model:
        embedding = {
            "base_url": emb_base.rstrip("/"),
            "model": emb_model,
            "declared_dim": int(emb_dim) if emb_dim.isdigit() else None,
            "api_key": "set" if os.environ.get("EMBEDDING_API_KEY", "").strip() else "not set",
        }

    data_dir.mkdir(parents=True, exist_ok=True)

    def _num(name: str, default: float) -> float:
        raw = os.environ.get(name, "").strip()
        try:
            return float(raw) if raw else default
        except ValueError:
            return default

    emb_key = os.environ.get("EMBEDDING_API_KEY", "").strip()
    client = None
    if embedding:
        from .embeddings import EmbeddingClient

        client = EmbeddingClient(base_url=embedding["base_url"], model=embedding["model"],
                                 dim=embedding["declared_dim"], api_key=emb_key,
                                 timeout=_num("EMBEDDING_TIMEOUT", 45.0), retries=1)

    # 승인 게이트: 도구 이름 목록 -> HumanInTheLoopMiddleware interrupt_on 설정.
    # 파일을 바꾸는 내장 도구(쓰기·편집·삭제)는 모두 게이트를 지난다 (B0.2 S01-U02).
    gate_names = [t.strip() for t in os.environ.get("CHAI_INTERRUPT_TOOLS", "write_file,edit_file,delete").split(",") if t.strip()]
    decisions = os.environ.get("CHAI_APPROVAL_DECISIONS", "approve,reject")
    allowed = [d.strip() for d in decisions.split(",") if d.strip()] or ["approve", "reject"]
    interrupt_tools = {name: {"allowed_decisions": allowed} for name in gate_names}

    memory_sources = [s.strip() for s in os.environ.get("CHAI_MEMORY_SOURCES", "/memories/preferences.md").split(",") if s.strip()]
    # 스킬은 store의 별도 네임스페이스(/skills/ 라우트)에 사는 절차 파일. skills=로 Deep Agents에 넘긴다.
    skill_sources = [s.strip() for s in os.environ.get("CHAI_SKILL_SOURCES", SKILLS_ROUTE).split(",") if s.strip()]

    from .mcp import parse_servers

    try:
        mcp_servers = parse_servers(os.environ.get("CHAI_MCP_SERVERS", "")) or None
    except ValueError as exc:
        raise UnknownProvider(str(exc)) from exc  # 설정 오류는 기동 시점에 명확히 드러낸다

    summary_trigger_raw = os.environ.get("CHAI_SUMMARY_TRIGGER_TOKENS", "").strip()
    official_only = os.environ.get("CHAI_OFFICIAL_ONLY", "").strip() in ("1", "true", "yes")
    micro = _micro_profile_env()

    return Settings(
        provider=active,
        providers=providers,
        embedding=embedding,
        data_dir=data_dir,
        max_tokens=int(_num("CHAI_MAX_TOKENS", 1024)),
        request_timeout=_num("CHAI_REQUEST_TIMEOUT", 120.0),
        host=os.environ.get("CHAI_HOST_BIND", "127.0.0.1"),
        port=int(_num("CHAI_HOST_PORT", 8787)),
        env_files=loaded,
        interrupt_tools=interrupt_tools,
        memory_sources=memory_sources,
        skill_sources=skill_sources,
        summary_trigger_tokens=int(_num("CHAI_SUMMARY_TRIGGER_TOKENS", 8000)) or None,
        summary_keep_messages=int(_num("CHAI_SUMMARY_KEEP_MESSAGES", 4)),
        mcp_servers=mcp_servers,
        mcp_interrupt=os.environ.get("CHAI_MCP_INTERRUPT", "").strip(),
        mcp_tool_prefix=os.environ.get("CHAI_MCP_TOOL_PREFIX", "1").strip() not in ("0", "false", "no"),
        recall_min_score=max(0.0, min(1.0, _num("CHAI_RECALL_MIN_SCORE", 0.2))),
        embedding_client=client,
        temperature=_num("CHAI_TEMPERATURE", 0.2),
        # 압축 임계값이 운영 기본값(8000)과 다르면 증거에서 시험용으로 구별 표기한다 (Phase 3 §3).
        summary_trigger_source=("env CHAI_SUMMARY_TRIGGER_TOKENS=" + summary_trigger_raw
                                if summary_trigger_raw and summary_trigger_raw != "8000" else "production-default"),
        provider_policy=_provider_policy(active, providers, official_only),
        official_only=official_only,
        settings_file={"path": saved["path"], "exists": saved["exists"], "version": saved["version"],
                       "updated_at": saved.get("updated_at"), "error": saved.get("error"),
                       "applied_keys": sorted(applied), "stored_keys": sorted(saved["env"])},
        **micro,
    )


def _micro_profile_env() -> dict:
    """[CDEPilot0002 patch MA-P01] MICRO_* env -> Settings 경계 필드.

    MICRO_SYSTEM_PROMPT_FILE  시스템 프롬프트 파일(UTF-8). 없으면 upstream BASE_PROMPT.
    MICRO_TOOL_ALLOWLIST      쉼표 구분 fnmatch 패턴. 미설정이면 제한 없음(upstream 동작).
    MICRO_MAX_STEPS           LangGraph recursion_limit (기본 40 = upstream stream_run 기본값).
    """
    prompt = ""
    prompt_file = os.environ.get("MICRO_SYSTEM_PROMPT_FILE", "").strip()
    if prompt_file:
        path = Path(prompt_file).expanduser()
        if not path.is_file():
            raise UnknownProvider(f"MICRO_SYSTEM_PROMPT_FILE not found: {path.name}")
        prompt = path.read_text(encoding="utf-8").strip()
    raw_allow = os.environ.get("MICRO_TOOL_ALLOWLIST")
    allow = None if raw_allow is None else tuple(t.strip() for t in raw_allow.split(",") if t.strip())
    raw_steps = os.environ.get("MICRO_MAX_STEPS", "").strip()
    steps = int(raw_steps) if raw_steps.isdigit() and int(raw_steps) > 0 else 40
    return {"system_prompt": prompt, "tool_allowlist": allow, "max_steps": steps}


def redact(text: str, secrets: list[str]) -> str:
    """예외/응답 문자열에 키가 섞이지 않도록 치환한다."""
    out = text
    for secret in secrets:
        if secret and len(secret) >= 4:
            out = out.replace(secret, "***")
    return out
