"""사용자 설정(제품 UI에서 편집) — 단일 JSON 파일, 우선순위는 env > 이 파일 > .env > 기본값.

WO-CHAI-B01-PHASE4 §5: provider 추가/수정/삭제, 모델 ID, base URL, API key 안전 저장, 모델별
context window, temperature/max tokens, embedding 독립 설정, MCP 서버, workspace 경로.
여기서는 새 설정 언어를 만들지 않고 **기존 env 주입 계약 키를 그대로** 저장한다
(config.py의 `{P}_BASE_URL` 규칙과 동일). 게이트웨이·설정 프레임워크를 도입하지 않는다(WO §1).

시크릿 취급(COMPOSITION_PROTOCOL R10.4):
  - 값은 파일(0600)과 프로세스 환경에만 존재한다. GET 응답·로그·에러 문자열에는 항상 마스킹한다.
  - 파일은 데이터 디렉터리 안에 둔다(CHAI_DATA_DIR). 데스크톱은 앱 데이터 디렉터리, 서버는 배포 디렉터리.
"""

from __future__ import annotations

import json
import os
import re
import time
from pathlib import Path
from typing import Any

FILE_NAME = "settings.json"
SCHEMA_VERSION = 1
ENV_KEY = re.compile(r"^[A-Z][A-Z0-9_]{2,47}$")
# UI로 바꾸면 안 되는 키: 데이터 위치(세션 소유), 공식 평가 정책, 실행 자체를 무너뜨리는 값들, 파일 경로 주입.
DENIED_KEYS = {"CHAI_DATA_DIR", "CHAI_SETTINGS_FILE", "CHAI_OFFICIAL_ONLY", "CHAI_DOTENV_FILE",
               "PATH", "HOME", "PYTHONPATH"}
# [CDEPilot0002 patch MA-P02] 런타임 권한 경계(Agent Profile·승인 게이트)는 설정 UI로 바꿀 수 없다.
DENIED_KEYS |= {"MICRO_SYSTEM_PROMPT_FILE", "MICRO_TOOL_ALLOWLIST", "MICRO_MAX_STEPS", "MICRO_PROFILE",
                "MICRO_PROFILE_DIR", "MICRO_MODULES", "CHAI_INTERRUPT_TOOLS", "CHAI_APPROVAL_DECISIONS"}
SECRET_SUFFIXES = ("_API_KEY", "_TOKEN", "_SECRET")
# provider 이름은 env 접두어가 된다: NVIDIA / OLLAMA / CUSTOM1 ...
PROVIDER_NAME = re.compile(r"^[A-Za-z][A-Za-z0-9_-]{1,20}$")


def is_secret(key: str) -> bool:
    return key.endswith(SECRET_SUFFIXES)


def path_for(data_dir: Path) -> Path:
    return Path(data_dir) / FILE_NAME


def env_prefix(name: str) -> str:
    """provider 표시 이름 -> env 접두어 (config.py의 {P}_*_BASE_URL 규칙과 동일)."""
    if not PROVIDER_NAME.match(name):
        raise ValueError(f"provider 이름 규칙 위반: {name!r} (문자로 시작, {PROVIDER_NAME.pattern})")
    return name.upper().replace("-", "_")


def load(data_dir: Path) -> dict[str, Any]:
    """{"version":1,"updated_at":...,"env":{KEY: value}}. 없거나 망가졌으면 빈 설정."""
    path = path_for(data_dir)
    if not path.is_file():
        return {"version": SCHEMA_VERSION, "updated_at": None, "env": {}, "path": str(path), "exists": False}
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        # 설정 파일이 깨져도 기동은 살아야 한다. 원만 남기고 빈 설정으로 진행한다.
        return {"version": SCHEMA_VERSION, "updated_at": None, "env": {}, "path": str(path),
                "exists": True, "error": f"{type(exc).__name__}: {exc}"[:180]}
    env = raw.get("env") if isinstance(raw.get("env"), dict) else {}
    return {"version": raw.get("version"), "updated_at": raw.get("updated_at"),
            "env": {str(k): "" if v is None else str(v) for k, v in env.items()},
            "path": str(path), "exists": True}


def apply_to_environ(env: dict[str, str]) -> list[str]:
    """파일 값을 환경변수에 넣되 **이미 실재하는 환경변수는 덮지 않는다** (env > 파일 > .env)."""
    applied: list[str] = []
    for key, value in env.items():
        if not ENV_KEY.match(key) or key in DENIED_KEYS:
            continue
        # [CDEPilot0002 patch MA-P07] 비어 있는 환경변수는 값이 없는 것으로 본다. 빈 NVIDIA_API_KEY 하나가
        # 설정에 저장한 키를 조용히 가려 401이 나던 문제(HF01 Windows 진단 s5b)를 막는다.
        if os.environ.get(key, "").strip():
            continue
        os.environ[key] = value
        applied.append(key)
    return applied


def save(data_dir: Path, incoming: dict[str, Any]) -> dict[str, Any]:
    """병합 저장. 시크릿 키에 마스킹 자리표시자(keep)가 오면 기존 값을 유지한다 — UI가 값을 되돌려주지 않는다.

    값 규약: `null` = **명시적 삭제**(시크릿도 지운다 — provider 삭제에 필요), `""` = 시크릿이면
    '변경 없음', 일반 키면 삭제, 그 외 문자열 = 저장.
    """
    path = path_for(data_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    current = load(data_dir)["env"]
    merged = dict(current)
    cleared: list[str] = []
    for key, value in (incoming or {}).items():
        key = str(key).strip().upper()
        if not ENV_KEY.match(key):
            raise ValueError(f"env 키 규칙 위반: {key!r}")
        if key in DENIED_KEYS:
            raise ValueError(f"{key}는 제품 UI로 변경할 수 없습니다(데이터 위치·평가 정책)")
        if value is None:
            merged.pop(key, None)
            cleared.append(key)
            continue
        text = str(value)
        if is_secret(key) and text in ("", "keep", "set"):
            continue  # 빈 값이나 자리표시자로 기존 키를 지우지 않는다
        if text == "":
            merged.pop(key, None)
            cleared.append(key)
        else:
            merged[key] = text
    payload = {"version": SCHEMA_VERSION, "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
               "env": merged}
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    os.chmod(tmp, 0o600)
    tmp.replace(path)
    os.chmod(path, 0o600)
    return {"path": str(path), "updated_at": payload["updated_at"], "keys": sorted(merged),
            "cleared": sorted(cleared), "env": merged}


def sync_to_environ(env: dict[str, str]) -> list[str]:
    """저장 직후 프로세스 환경을 파일과 맞춘다(override).

    기동 시 우선순위는 env > 파일 > .env 이지만, **UI에서 방금 편집한 값**은 사람이 명시적으로
    바꾼 것이므로 이 단계에서 환경을 갱신한다. 재기동 후에도 같은 값이 유지되는 이유는 파일에
    이미 저장됐기 때문이다. 지운 키는 호출자가 pop한다(cleared).
    """
    synced: list[str] = []
    for key, value in env.items():
        if not ENV_KEY.match(key) or key in DENIED_KEYS:
            continue
        os.environ[key] = value
        synced.append(key)
    return synced


def public_view(env: dict[str, str]) -> dict[str, Any]:
    """GET 응답용. 시크릿은 값 대신 'set'만 노출한다(길이·접미사도 노출하지 않는다)."""
    visible: dict[str, Any] = {}
    for key, value in sorted(env.items()):
        visible[key] = "set" if is_secret(key) and value else value
    return {"env": visible, "secret_keys": [k for k in sorted(env) if is_secret(k) and env[k]]}


def providers_from(env: dict[str, str]) -> list[dict[str, Any]]:
    """저장된 env 키로 정의되는 provider 목록(UI 표시용, base_url/model/키 존재 여부)."""
    names = {k[: -len("_BASE_URL")] for k in env if k.endswith("_BASE_URL")}
    names |= {k[: -len("_MODEL")] for k in env if k.endswith("_MODEL")}
    out = []
    for prefix in sorted(names):
        out.append({
            "name": prefix.lower(),
            "env_prefix": prefix,
            "base_url": env.get(f"{prefix}_BASE_URL", ""),
            "model": env.get(f"{prefix}_MODEL", ""),
            "kind": env.get(f"{prefix}_KIND", ""),
            "context_tokens": env.get(f"{prefix}_CONTEXT_TOKENS", ""),
            "api_key": "set" if env.get(f"{prefix}_API_KEY") else "not set",
        })
    return out
