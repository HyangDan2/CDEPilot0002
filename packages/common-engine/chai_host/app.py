"""FastAPI + SSE 서비스 엔드포인트.

  GET   /healthz                        설정·provider 관찰값 (키 값 없음)
  GET   /v1/providers                   전환 가능한 provider 목록
  GET   /v1/settings                    제품 설정 관찰값 (시크릿은 set/not set만)
  PUT   /v1/settings                    제품 설정 저장 -> env 반영 -> 그래프 캐시 무효화 (재기동 불요)
  GET   /                               CHAI_WEB_DIR의 production 프런트 (P4-02 통합 접근)
  POST  /v1/runs                        SSE 스트림 (7종 이벤트), attachments 허용
  POST  /v1/threads/{id}/resume         도구 승인 재개 (Command(resume=...))
  POST  /v1/threads/{id}/cancel         진행 중 run 취소(그래프 작업 취소)
  GET   /v1/threads/{id}                체크포인트의 대화 상태 (복원용 parts 포함)
  GET   /v1/threads/{id}/files          state 파일 목록 (아티팩트)
  GET   /v1/threads/{id}/files/{path}   아티팩트 다운로드
  GET   /v1/sessions                    세션 메타 목록 (본문은 checkpointer 소유, workspace 필터)
  GET   /v1/workspaces                  등록된 워크스페이스 목록 (최근 사용 순) + 활성 id
  POST  /v1/workspaces                  폴더 등록 (이미 등록된 경로면 기존 항목 반환)
  PATCH /v1/workspaces/{id}             이름 변경 (폴더 이름은 바꾸지 않는다)
  DELETE /v1/workspaces/{id}            등록 해제 — 실제 파일은 삭제하지 않는다
  POST  /v1/workspaces/{id}/open        최근 사용 시각 갱신 + 활성 워크스페이스 지정
  GET   /v1/workspaces/{id}/ls          실제 폴더 목록 (경계 밖 거부)
  GET   /v1/workspaces/{id}/file        파일 읽기(텍스트/이미지 base64) — 미리보기용
  PUT   /v1/workspaces/{id}/file        파일 쓰기/생성 (원자적 교체)
  GET   /v1/workspaces/{id}/download    원본 다운로드
  POST  /v1/workspaces/{id}/mkdir       폴더 생성
  POST  /v1/workspaces/{id}/rename      이름 변경(이동)
  POST  /v1/workspaces/{id}/upload      base64 업로드
  DELETE /v1/workspaces/{id}/file       파일/폴더 삭제
  GET   /v1/memory                      store 메모리 원문 (단일 소유)
  POST  /v1/memory/reindex              파생 임베딩 인덱스 재구축
  GET   /v1/memory/search?q=            임베딩 유사도 검색
  POST  /v1/embeddings                  임베딩 probe (texts -> vectors)

기동: python -m chai_host  (또는 uvicorn chai_host.app:app --port 8787)
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hmac
import json
import logging
import os
import signal
import threading
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import __version__
from . import user_settings
from . import workspaces as workspace_files
from .agent import HostRuntime
from .config import (MEMORY_NAMESPACE, MEMORY_ROUTE, REPO_ROOT, SKILLS_NAMESPACE, SKILLS_ROUTE, UnknownProvider,
                     WORKSPACE_MEMORY_ROUTE, load_settings, memory_namespaces, memory_path_for_namespace,
                     provider_names, store_key_for_route, workspace_memory_namespace, workspace_memory_sources)
from .embeddings import EmbeddingError
from .events import _interrupt_payload, format_sse, history_of, stream_run
from .mcp import load_mcp_tools_status
from .mcp_scope import McpScopeError, policy_of, schema_hash
from .workspaces import WorkspaceError

log = logging.getLogger("chai.host.app")
MAX_MESSAGE_CHARS = 32_000
MAX_TEXT_BYTES = 200_000
MAX_ATTACHMENTS = 10
# Host·Desktop·Browser 공통 첨부 계약 (FIX-02). 이미지는 base64, 텍스트는 UTF-8 원문.
MAX_IMAGE_BYTES = 600_000  # base64 800_000자 = Attachment.data 상한과 정확히 일치
MAX_ATTACHMENT_DATA_CHARS = 800_000  # 이미지 base64(600_000B)와 텍스트(200_000B) 중 큰 값
SUPPORTED_IMAGE_TYPES = ("image/png", "image/jpeg", "image/webp", "image/gif")
SUPPORTED_TEXT_TYPES = ("text/plain", "text/markdown", "text/csv", "application/json")
# 파일 확장자 기반 서버 브라우저 경로도 같은 표를 쓴다.
TEXT_MIME_BY_EXT = {"txt": "text/plain", "md": "text/markdown", "markdown": "text/markdown",
                    "csv": "text/csv", "json": "application/json"}
IMAGE_MIME_BY_EXT = {"png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg",
                     "webp": "image/webp", "gif": "image/gif"}


def attachment_disposition(filename: str) -> str:
    """HTTP 헤더는 latin-1만 담을 수 있다 — 한글 파일명은 RFC 5987 filename*로 보낸다."""
    clean = str(filename).replace('"', "").replace("\\", "")[:120] or "download"
    fallback = clean.encode("ascii", "replace").decode("ascii").replace("?", "_")
    return f'attachment; filename="{fallback}"; filename*=UTF-8\'\'{quote(clean, safe="")}'


class Attachment(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    mime: str = Field(default="text/plain", max_length=100)
    data: str = Field(min_length=1, max_length=MAX_ATTACHMENT_DATA_CHARS)  # 이미지=base64, 텍스트=평문
    # Desktop IPC는 encoding을 함께 보낸다(계약 문서화용). 실제 판정은 mime과 바이트로 한다.
    encoding: str | None = Field(default=None, pattern="^(base64|utf-8)$")


class RunRequest(BaseModel):
    message: str = Field(min_length=1, max_length=MAX_MESSAGE_CHARS)
    thread_id: str | None = None
    provider: str | None = None
    workspace_id: str | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=MAX_ATTACHMENTS)
    # 세션 단위 추론 제어. None이면 세션에 저장된 값을 쓰고, 없으면 provider 기본값이다.
    reasoning: str | None = Field(default=None, pattern="^(default|low|medium|high)$")
    # Deep Agents SkillsMiddleware의 pinned_skills: 이름으로 SKILL.md 본문 확정 주입 (R04 네이티브 경로)
    pinned_skills: list[str] = Field(default_factory=list, max_length=8)


class WorkspaceRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)
    name: str | None = Field(default=None, max_length=80)


class WorkspaceRename(BaseModel):
    name: str = Field(min_length=1, max_length=80)


class WriteRequest(BaseModel):
    content: str = Field(max_length=4_000_000)
    encoding: str = Field(default="utf-8", pattern="^(utf-8|base64)$")


class DirRequest(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class RenameRequest(BaseModel):
    source: str = Field(min_length=1, max_length=4096)
    target: str = Field(min_length=1, max_length=4096)


class UploadRequest(BaseModel):
    path: str = Field(default="/", max_length=4096)
    name: str = Field(min_length=1, max_length=200)
    data: str = Field(min_length=1, max_length=12_000_000)


class ResumeRequest(BaseModel):
    decisions: list[dict] = Field(default_factory=list)
    provider: str | None = None
    workspace_id: str | None = None


class TextsRequest(BaseModel):
    texts: list[str] = Field(min_length=1, max_length=32)


class SettingsRequest(BaseModel):
    """제품 UI가 보내는 env 키/값(WO §5). 시크릿은 새 값일 때만 보낸다 — 'keep'이면 기존 유지."""

    env: dict[str, str | None] = Field(default_factory=dict, max_length=64)


class McpServerRequest(BaseModel):
    transport: str = Field(default="stdio", pattern="^(stdio|sse|streamable_http)$")
    command: str | None = Field(default=None, max_length=4096)
    args: list[str] = Field(default_factory=list, max_length=64)
    env: dict[str, str] = Field(default_factory=dict, max_length=64)
    url: str | None = Field(default=None, max_length=4096)
    headers: dict[str, str] = Field(default_factory=dict, max_length=32)
    policy: dict = Field(default_factory=dict)


class McpOverrideRequest(BaseModel):
    scope: str = Field(pattern="^(workspace|session)$")
    scope_id: str = Field(min_length=1, max_length=128)
    server: str = Field(min_length=1, max_length=64)
    state: str = Field(pattern="^(inherit|enabled|disabled)$")


class RunHandle:
    """queue로 SSE를 공급하고, cancel로 그래프 작업을 취소한다."""

    def __init__(self, thread_id: str, run_id: str):
        self.thread_id = thread_id
        self.run_id = run_id
        self.queue: asyncio.Queue[dict | None] = asyncio.Queue()
        self.task: asyncio.Task | None = None

    def cancel(self) -> None:
        if self.task is not None and not self.task.done():
            self.task.cancel()


def start_parent_watchdog(product: str) -> None:
    """데스크톱 사이드카 전용 안전장치.

    셸이 정상 종료하면 셸이 SIGTERM을 보내지만, 셸이 강제 종료되면 사이드카만 고아로 남아
    포트를 점유한다. 부모 PID가 바뀌면(보통 launchd=1) 스스로 SIGTERM을 쏘아
    lifespan 종료(SQLite close)를 거치게 한다.
    서버 제품 CH2AI는 launchd/nohup이 부모이므로 감시자를 켜지 않는다.
    """
    if (product or "").strip().upper() != "CHAI":
        return
    parent = os.getppid()

    def watch() -> None:
        while True:
            time.sleep(1.0)
            if os.getppid() != parent:
                log.info("데스크톱 셸 종료 감지(ppid %s -> %s): 사이드카 정상 종료", parent, os.getppid())
                os.kill(os.getpid(), signal.SIGTERM)
                return

    threading.Thread(target=watch, name="chai-parent-watch", daemon=True).start()


@asynccontextmanager
async def lifespan(app: FastAPI):
    runtime = HostRuntime(app.state.settings)
    await runtime.startup()
    app.state.runtime = runtime
    app.state.runs: dict[str, RunHandle] = {}
    start_parent_watchdog(os.environ.get("CHAI_PRODUCT", ""))
    log.info("host started: active=%s providers=%s gated=%s", runtime.settings.provider,
             ",".join(sorted(runtime.settings.providers)), sorted(runtime.settings.interrupt_tools))
    # [CDEPilot0002 patch MA-P06] first MCP probe in the background, so status/tools exist before any chat.
    probe_task = None
    if runtime.settings.mcp_servers:
        async def first_probe() -> None:
            try:
                await runtime.probe_mcp()
            except Exception as exc:  # noqa: BLE001 - probe failure is reported in /v1/mcp, never fatal
                log.warning("initial MCP probe failed: %s: %s", type(exc).__name__, str(exc)[:200])
        probe_task = asyncio.create_task(first_probe())
    try:
        yield
    finally:
        if probe_task is not None and not probe_task.done():
            probe_task.cancel()
            with contextlib.suppress(BaseException):
                await probe_task
        for handle in list(app.state.runs.values()):
            handle.cancel()
        await runtime.shutdown()


def _sniff_image_head(data: bytes) -> str | None:
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if data.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if data.startswith(b"GIF87a") or data.startswith(b"GIF89a"):
        return "image/gif"
    if len(data) >= 12 and data.startswith(b"RIFF") and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def validate_attachments(attachments: list[Attachment]) -> None:
    """첨부를 Host 경계에서 검증한다 (FIX-02).

    Desktop 네이티브 선택과 서버 브라우저 `<input type=file>`이 같은 계약을 따른다:
    이미지=base64(실제 매직 바이트가 mime과 일치), 텍스트=UTF-8 원문, 그 외 바이너리는 명시 거부.
    조용히 텍스트로 저장하거나 base64를 텍스트로 해석하지 않는다.
    """
    if len(attachments) > MAX_ATTACHMENTS:
        raise HTTPException(status_code=400, detail=f"첨부는 최대 {MAX_ATTACHMENTS}개까지 가능합니다")
    for att in attachments:
        mime = att.mime.lower().split(";")[0].strip()
        if mime in SUPPORTED_IMAGE_TYPES:
            payload = att.data
            if payload.startswith("data:"):
                payload = payload.split(",", 1)[-1]
            try:
                raw = base64.b64decode(payload, validate=True)
            except Exception as exc:  # noqa: BLE001 — 원인 유형을 그대로 알린다
                raise HTTPException(status_code=400,
                                    detail=f"{att.name}: 이미지 base64가 올바르지 않습니다 ({exc})") from exc
            if len(raw) > MAX_IMAGE_BYTES:
                raise HTTPException(status_code=413,
                                    detail=f"{att.name}: 이미지는 {MAX_IMAGE_BYTES}바이트까지 가능합니다")
            actual = _sniff_image_head(raw)
            if actual != mime:
                raise HTTPException(
                    status_code=415,
                    detail=f"{att.name}: 선언된 형식({mime})과 실제 이미지 형식({actual or 'unknown'})이 다릅니다",
                )
        elif mime in SUPPORTED_TEXT_TYPES:
            if len(att.data.encode("utf-8")) > MAX_TEXT_BYTES:
                raise HTTPException(status_code=413,
                                    detail=f"{att.name}: 텍스트는 {MAX_TEXT_BYTES}바이트까지 가능합니다")
            if "\x00" in att.data:
                raise HTTPException(status_code=415, detail=f"{att.name}: 텍스트가 아닌 바이너리입니다")
        else:
            raise HTTPException(
                status_code=415,
                detail=f"{att.name}: 지원하지 않는 형식입니다 ({mime}). "
                       f"이미지({', '.join(SUPPORTED_IMAGE_TYPES)})와 텍스트({', '.join(SUPPORTED_TEXT_TYPES)})만 가능합니다",
            )


def build_inputs(message: str, attachments: list[Attachment],
                 pinned_skills: list[str] | None = None) -> dict[str, Any]:
    """첨부를 content block/state 파일로 바꾼다. vision은 image_url 블록, 텍스트는 /uploads/."""
    blocks: list[dict] = []
    files: dict[str, dict] = {}
    notes: list[str] = []
    for att in attachments:
        mime = att.mime.lower().split(";")[0].strip()
        safe = att.name.replace("\\", "_").replace("/", "_").strip().lstrip(".") or "attachment"
        if mime.startswith("image/"):
            url = att.data if att.data.startswith("data:") else f"data:{mime};base64,{att.data}"
            blocks.append({"type": "image_url", "image_url": {"url": url}})
            notes.append(f"이미지 첨부: {safe}")
        else:
            if len(att.data.encode("utf-8")) > MAX_TEXT_BYTES:
                raise HTTPException(status_code=413, detail=f"{safe}이 텍스트 첨부 상한을 넘었습니다")
            files[f"/uploads/{safe}"] = {"content": att.data, "encoding": "utf-8"}
            notes.append(f"텍스트 첨부 /uploads/{safe} (read_file로 읽을 수 있습니다)")
    text = message + (("\n\n" + "\n".join(notes)) if notes else "")
    inputs: dict[str, Any] = {"messages": [{"role": "user", "content": [{"type": "text", "text": text}, *blocks]}]}
    if files:
        inputs["files"] = files
    if pinned_skills:
        inputs["pinned_skills"] = [sk.strip() for sk in pinned_skills if sk.strip()][:8]
    return inputs


def create_app() -> FastAPI:
    settings = load_settings()
    app = FastAPI(title="CHAI B0.1 Agent Host", version=__version__, lifespan=lifespan)
    app.state.settings = settings

    # 기본은 로컬 origin(Vite dev 5173 등)만 허용. CH2AI를 다른 호스트에 배포할 때만
    # CHAI_CORS_ORIGIN_REGEX로 좁게 넓힌다 — '*' 와일드카드나 LAN 대역 전체 허용은 정책상 금지(R10.4).
    cors_regex = os.environ.get("CHAI_CORS_ORIGIN_REGEX", "").strip() or r"http://(localhost|127\.0\.0\.1)(:\d+)?"
    app.add_middleware(
        CORSMiddleware,
        allow_origin_regex=cors_regex,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["*"],
    )

    # P4-02 접근 경계(WO §4): CHAI_ACCESS_TOKEN을 설정하면 API·진단 경로가 Bearer 토큰을 요구한다.
    # 토큰이 없는 로컬(데스크톱·개발)은 127.0.0.1 전용 귀속이므로 통과시킨다.
    # 한계: 단일 공유 시크릿이며 사용자별 스레드 격리는 하지 않는다 — 대시는 운영자 1인/VPN 내부 기준
    # (KNOWN_ISSUES에 기록, 인증·격리 검증 전 외부 공개 금지).
    PROTECTED = ("/v1/", "/healthz")

    @app.middleware("http")
    async def access_guard(request: Request, call_next):
        token = (os.environ.get("CHAI_ACCESS_TOKEN") or "").strip()
        path = request.url.path
        if token and any(path.startswith(p) for p in PROTECTED):
            provided = (request.headers.get("authorization") or "").strip()
            if not hmac.compare_digest(provided, f"Bearer {token}"):
                return Response(content='{"detail":"access token required"}', status_code=401,
                                media_type="application/json")
        return await call_next(request)

    def resolve(request: RunRequest | ResumeRequest):
        try:
            return settings.get(request.provider)
        except UnknownProvider as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def secrets() -> list[str]:
        keys = [p.api_key for p in settings.providers.values()]
        keys.append(getattr(settings.embedding_client, "api_key", "") or "")
        return keys

    def validate_reasoning(profile, value: str | None) -> str:
        """FIX-06/V03: capability에 없는 값은 조용히 무시하지 않고 명시적으로 거부한다.
        None은 호출자가 세션 저장값을 해석하는 용도이며, 여기서는 명시 값만 판정한다."""
        selected = (value or "default").strip().lower() or "default"
        capability = profile.reasoning or {}
        if selected == "default":
            return selected
        if not capability.get("supported") or selected not in (capability.get("options") or []):
            raise HTTPException(
                status_code=400,
                detail=f"{profile.name}: 추론 값 '{selected}'을 지원하지 않습니다. "
                       + (capability.get("reason") or "지원되는 값: default"),
            )
        return selected

    async def graph_for(provider: str | None, workspace: dict | None = None, thread_id: str | None = None,
                        reasoning: str = "default"):
        profile = settings.get(provider) if provider else settings.get(settings.provider)
        root = workspace["path"] if workspace else None
        return profile, await app.state.runtime.agent(profile, root, workspace["id"] if workspace else None,
                                                      thread_id, reasoning)

    async def graph_for_restore(provider: str | None, meta_provider: str | None = None,
                                workspace: dict | None = None, thread_id: str | None = None,
                                reasoning: str = "default"):
        """복원(읽기)용 그래프 해석.

        대화 본문은 checkpointer가 소유하므로 provider가 없거나 미설정이어도 기록은 읽어야 한다.
        요청/세션/활성/준비된 순서로 해석하고, 쓸 수 있는 provider가 하나도 없을 때만 503으로
        구체 사유를 돌려준다 — 500이나 빈 대화로 대체하지 않는다. 실행(resolve)은 기존처럼 엄격하다.
        """
        root = workspace["path"] if workspace else None
        tried: list[str] = []

        def restore_reasoning(profile) -> str:
            if reasoning == "default":
                return reasoning
            cap = profile.reasoning or {}
            return reasoning if reasoning in (cap.get("options") or []) else "default"

        first = next((n for n in (provider, meta_provider, settings.provider) if n), None)
        for name in (provider, meta_provider, settings.provider):
            if not name:
                continue
            try:
                profile = settings.get(name)
            except UnknownProvider as exc:
                tried.append(str(exc))
                continue
            if first and name != first:
                log.warning("restore provider fallback: requested=%s used=%s", first, profile.name)
            return profile, await app.state.runtime.agent(profile, root, workspace["id"] if workspace else None,
                                                          thread_id, restore_reasoning(profile))
        for profile in settings.providers.values():
            if profile.ready:
                log.warning("restore provider fallback: no configured provider usable, using %s", profile.name)
                return profile, await app.state.runtime.agent(profile, root,
                                                              workspace["id"] if workspace else None, thread_id,
                                                              restore_reasoning(profile))
        raise HTTPException(status_code=503,
                            detail="세션 복원에 사용할 provider가 없습니다: " + "; ".join(tried[:3]))

    async def workspace_or_error(workspace_id: str) -> dict:
        workspace = await app.state.runtime.workspaces.get(workspace_id)
        if workspace is None:
            raise HTTPException(status_code=404, detail="등록되지 않은 워크스페이스입니다")
        if not Path(workspace["path"]).is_dir():
            raise HTTPException(status_code=410, detail=f"워크스페이스 폴더가 없습니다: {workspace['path']}")
        return workspace

    async def bound_workspace_or_error(bound_id: str) -> dict:
        workspace = await app.state.runtime.workspaces.get(bound_id)
        if workspace is None:
            raise HTTPException(
                status_code=409,
                detail=f"바인딩된 워크스페이스를 찾을 수 없습니다 (복구 필요): {bound_id}",
                headers={"X-Chai-Workspace-State": "unregistered"},
            )
        if not Path(workspace["path"]).is_dir():
            raise HTTPException(
                status_code=409,
                detail=f"바인딩된 워크스페이스 폴더가 없습니다 (복구 필요): {workspace['path']}",
                headers={"X-Chai-Workspace-State": "missing-folder"},
            )
        return workspace

    async def bind_workspace(thread_id: str, requested: str | None, *, provided: bool,
                             allow_active_fallback: bool) -> dict | None:
        """FIX-02: 세션 바인딩 SSoT.

        - 명시적 null = 일반 대화(workspace_id NULL), 명시적 id = 해당 워크스페이스.
        - 생략(필드 미제공) = 기존 세션은 저장된 바인딩 유지, 신규 세션은 레거시 API만 active 폴백.
        - 이미 확정된 바인딩은 요청 값이 달라도 바꾸지 않고 409로 명시 거부한다.
        - 기존 NULL 세션(구버전 일반 대화 포함)은 일반 대화로 유지하며 자동 재바인딩하지 않는다.
        """
        runtime = app.state.runtime
        existing = await runtime.sessions.get(thread_id)
        if existing is not None:
            bound_id = existing.get("workspace_id")
            if bound_id is None:
                if provided and requested is not None:
                    raise HTTPException(
                        status_code=409,
                        detail="이 세션은 일반 대화(workspace 없음)로 확정되어 다른 워크스페이스를 바인딩할 수 없습니다",
                    )
                return None
            if provided and requested != bound_id:
                raise HTTPException(
                    status_code=409,
                    detail=f"이 세션은 다른 워크스페이스({bound_id})에 바인딩되어 있습니다",
                )
            return await bound_workspace_or_error(bound_id)
        if provided:
            if requested is None:
                return None
            return await workspace_or_error(requested)
        if not allow_active_fallback:
            return None
        target = await runtime.workspaces.active_id()
        if not target:
            return None
        return await workspace_or_error(target)

    def fs(call, *args):
        """파일 연산은 이벤트 루프를 막지 않도록 스레드에서 실행하고 경계 오류는 400으로 돌린다."""
        try:
            return call(*args)
        except WorkspaceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.get("/healthz")
    def healthz():
        # Phase 3 결함: 여기서 새 HostRuntime을 만들어 describe()하면 조립 이전 인스턴스의
        # mcp_tool_names([])가 그대로 나가 "MCP 도구가 없다"로 오독됐다(실제로는 로드됨).
        # 기동 이후엔 실제로 graph을 조립한 런타임의 관찰 값을 우선한다.
        live = getattr(app.state, "runtime", None)
        return {"status": "ok", "version": __version__, "env_files": settings.env_files,
                "settings_file": settings.settings_file,
                **(live.describe() if live is not None else HostRuntime(settings).describe())}

    @app.get("/v1/providers")
    def providers():
        return {"active": settings.provider,
                "providers": [p.public() for p in settings.providers.values()],
                "embedding": settings.embedding}

    @app.get("/v1/tools")
    async def tools(thread_id: str | None = None, workspace_id: str | None = None):
        """FIX-07/V05: Slash 메뉴가 쓰는 실제 활성 Registry. 조립 전에는 기본 네이티브 도구만 노출한다.
        thread/workspace Scope가 주어지면 전역 마지막 조립값이 아니라 그 Scope의 활성 Catalog를 쓴다."""
        live = getattr(app.state, "runtime", None)
        names = list(getattr(live, "tool_names", []) or [])
        native_names = list(getattr(live, "native_tool_names", []) or names)
        if thread_id or workspace_id:
            state = await mcp_state(workspace_id, thread_id)
            mcp = set(state.get("tools") or [])
        else:
            mcp = set(getattr(live, "mcp_tool_names", []) or [])
        native = [n for n in native_names if n not in mcp]
        return {"native": native, "mcp": sorted(mcp), "assembled": bool(names)}

    def product_env_view() -> dict[str, str]:
        """지금 프로세스에 유효한 제품 env. 시크릿은 값 대신 'set'만 노출한다(R10.4)."""
        prefixes = tuple(f"{name.upper()}_" for name in provider_names()) + ("CHAI_", "EMBEDDING_", "LLM_")
        out: dict[str, str] = {}
        for key in sorted(os.environ):
            if not user_settings.ENV_KEY.match(key) or key in user_settings.DENIED_KEYS:
                continue
            if not key.startswith(prefixes):
                continue
            value = os.environ[key]
            out[key] = "set" if user_settings.is_secret(key) and value else value
        return out

    @app.get("/v1/settings")
    def settings_view():
        """제품 설정 화면(P4-03)이 읽는 관찰값: 저장 파일 + 유효 env + provider/embedding/MCP 요약."""
        saved = user_settings.load(settings.data_dir)
        return {
            "version": __version__,
            "product": os.environ.get("CHAI_PRODUCT", "CHAI"),
            "file": {"path": saved["path"], "exists": saved["exists"], "version": saved.get("version"),
                     "updated_at": saved.get("updated_at"), "error": saved.get("error")},
            "stored_keys": sorted(saved["env"]),
            "effective": product_env_view(),
            "providers": [p.public() for p in settings.providers.values()],
            "active": settings.provider,
            "official_provider": settings.provider_policy.get("official_evaluation_provider"),
            "generation": {"temperature": settings.temperature, "max_tokens": settings.max_tokens,
                           "request_timeout": settings.request_timeout},
            "context": {name: p.max_input_tokens for name, p in settings.providers.items()},
            "embedding": settings.embedding,
            "mcp": {"servers": sorted((settings.mcp_servers or {})), "interrupt": settings.mcp_interrupt,
                    "tool_prefix": settings.mcp_tool_prefix},
            "workspace": os.environ.get("CHAI_WORKSPACE", ""),
            "data_dir": str(settings.data_dir),
        }

    @app.put("/v1/settings")
    async def settings_save(request: SettingsRequest):
        """설정 저장 -> 파일(0600) -> 프로세스 env 동기화 -> 그래프 캐시 무효화. 재기동 없이 반영된다."""
        nonlocal settings
        if app.state.runs:
            raise HTTPException(status_code=409,
                                detail="실행 중인 세션이 있어 설정을 바꿀 수 없습니다. 다음 실행 경계에서 다시 시도하세요.")
        try:
            result = user_settings.save(settings.data_dir, request.env)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        for key in result["cleared"]:
            os.environ.pop(key, None)
        user_settings.sync_to_environ(result["env"])
        settings = load_settings()
        app.state.settings = settings
        runtime = getattr(app.state, "runtime", None)
        if runtime is not None:
            runtime.settings = settings
            runtime.invalidate_agents()  # 다음 run이 새 provider/모델/임계/MCP 도구로 조립된다
        # 키 값은 로그에 남기지 않는다 — 몇 개 키가 바뀌었만 기록한다.
        log.info("settings saved: keys=%d cleared=%d agents_invalidated=%s",
                 len(result["env"]), len(result["cleared"]), runtime is not None)
        return {"saved": True, "updated_at": result["updated_at"], "keys": sorted(result["env"]),
                "cleared": result["cleared"], "active": settings.provider,
                "providers": [p.public() for p in settings.providers.values()]}

    # ---------------------------------------------------------------- Dynamic MCP (D02)
    # 정의·키의 단일 원본은 settings(CHAI_MCP_SERVERS)이다. Override는 상태만 저장한다.
    def registry_view(registry: dict) -> dict:
        out = {}
        for name, cfg in sorted(registry.items()):
            out[name] = {"transport": cfg.get("transport", "stdio"), "command": cfg.get("command"),
                         "args": list(cfg.get("args") or []), "cwd": cfg.get("cwd"),
                         "url": cfg.get("url"), "env_keys": sorted((cfg.get("env") or {})),
                         "header_keys": sorted((cfg.get("headers") or {})),
                         "policy": cfg.get("policy") or {}}
        return out

    def save_registry(registry: dict) -> None:
        nonlocal settings
        text = json.dumps(registry or {}, ensure_ascii=False)
        user_settings.save(settings.data_dir, {"CHAI_MCP_SERVERS": text})
        user_settings.sync_to_environ({"CHAI_MCP_SERVERS": text})
        settings = load_settings()
        app.state.settings = settings
        runtime = app.state.runtime
        runtime.settings = settings
        runtime.invalidate_agents()  # 다음 run 조립부터 반영 — 실행 중 그래프는 건드리지 않는다

    async def scoped_workspace(workspace_id: str | None, thread_id: str | None) -> str | None:
        """FIX-03: 세션 바인딩이 존재하면 SSoT이며, 다른 워크스페이스 요청은 409로 거부한다."""
        if thread_id:
            meta = await app.state.runtime.sessions.get(thread_id)
            if meta is not None:
                bound = meta.get("workspace_id")
                if workspace_id is not None and workspace_id != bound:
                    raise HTTPException(
                        status_code=409,
                        detail="요청한 워크스페이스가 세션 바인딩과 다릅니다",
                    )
                return bound
        return workspace_id

    async def mcp_state(workspace_id: str | None, thread_id: str | None) -> dict:
        workspace_id = await scoped_workspace(workspace_id, thread_id)
        plan = await app.state.runtime.mcp_plan(workspace_id, thread_id)
        catalog = await app.state.runtime.mcp_overrides.catalog_for(thread_id) if thread_id else {}
        return {"registry": registry_view(plan["registry"]), "overrides": {"workspace": plan["workspace"],
                                                                         "session": plan["session"]},
                "effective": sorted(plan["effective"]), "view": plan["view"],
                "tools": sorted(catalog) if thread_id else app.state.runtime.mcp_tool_names,
                "catalog": catalog, "status": app.state.runtime.mcp_status,
                "conflicts": app.state.runtime.mcp_conflicts,
                "interrupt": settings.mcp_interrupt or None,
                # [MA-P06] management catalogue (probe, no chat needed) vs agent catalogue (tools/status above,
                # bound at the last assembly). agent_allowed per tool shows the profile allowlist difference.
                "probe": {**app.state.runtime.mcp_probe_meta,
                          "stale": app.state.runtime.mcp_probe_meta.get("registry_sig")
                          not in (None, app.state.runtime.mcp_registry_sig()),
                          "servers": app.state.runtime.mcp_probe},
                "allowlist": settings.tool_allowlist}

    mutation_lock = asyncio.Lock()

    async def assert_scope_idle(scope: str, scope_id: str) -> None:
        if scope == "session":
            thread_ids = [scope_id]
        else:
            thread_ids = await app.state.runtime.sessions.thread_ids(scope_id)
        running = [tid for tid in thread_ids if tid in app.state.runs]
        if running:
            raise HTTPException(status_code=409,
                                detail=f"실행 중인 세션이 있어 Tool 구성을 바꿀 수 없습니다: {', '.join(running[:3])}")

    def assert_any_idle() -> None:
        if app.state.runs:
            raise HTTPException(status_code=409,
                                detail="실행 중인 세션이 있어 MCP Registry를 바꿀 수 없습니다. "
                                       "다음 실행 경계에서 다시 시도하세요.")

    @app.get("/v1/mcp")
    async def mcp_view(workspace_id: str | None = None, thread_id: str | None = None):
        return await mcp_state(workspace_id, thread_id)

    @app.put("/v1/mcp/servers/{name}")
    async def mcp_put_server(name: str, request: McpServerRequest):
        if not name.replace("-", "").replace("_", "").isalnum() or len(name) > 40:
            raise HTTPException(status_code=400, detail="서버 이름은 영숫자·-·_ 만 씁니다")
        policy = {k: v for k, v in (request.policy or {}).items() if k in ("default", "blocked", "approval")}
        if policy.get("default") not in (None, "enabled", "disabled"):
            raise HTTPException(status_code=400, detail="policy.default는 enabled|disabled 여야 합니다")
        if request.transport == "stdio":
            if not request.command:
                raise HTTPException(status_code=400, detail="stdio 서버는 command가 필요합니다")
            if request.url:
                raise HTTPException(status_code=400, detail="stdio 서버에는 url을 쓸 수 없습니다")
        else:
            if not request.url or not request.url.startswith(("http://", "https://")):
                raise HTTPException(status_code=400, detail="원격 MCP는 http(s) URL이 필요합니다")
            if request.command:
                raise HTTPException(status_code=400, detail="원격 MCP에는 command를 쓸 수 없습니다")
        async with mutation_lock:
            assert_any_idle()
            cfg: dict = {"transport": request.transport, "policy": policy}
            if request.transport == "stdio":
                cfg.update({"command": request.command, "args": list(request.args)})
                if request.env:
                    cfg["env"] = dict(request.env)
            else:
                cfg["url"] = request.url
                if request.headers:
                    cfg["headers"] = dict(request.headers)
            registry = dict(settings.mcp_servers or {})
            registry[name] = cfg
            save_registry(registry)
        return {"server": name, "saved": True, "applied": "next-run",
                **await mcp_state(None, None)}

    @app.delete("/v1/mcp/servers/{name}")
    async def mcp_delete_server(name: str):
        async with mutation_lock:
            assert_any_idle()
            registry = dict(settings.mcp_servers or {})
            if name not in registry:
                raise HTTPException(status_code=404, detail="등록되지 않은 MCP 서버입니다")
            registry.pop(name)
            save_registry(registry)
            await app.state.runtime.mcp_overrides.delete_server_overrides(name)
        return {"server": name, "removed": True, "applied": "next-run", **await mcp_state(None, None)}

    @app.put("/v1/mcp/overrides")
    async def mcp_put_override(request: McpOverrideRequest):
        registry = settings.mcp_servers or {}
        if request.server not in registry:
            raise HTTPException(status_code=404, detail="등록되지 않은 MCP 서버입니다")
        if request.scope == "workspace":
            if await app.state.runtime.workspaces.get(request.scope_id) is None:
                raise HTTPException(status_code=404, detail="등록되지 않은 워크스페이스입니다")
        elif await app.state.runtime.sessions.get(request.scope_id) is None:
            raise HTTPException(status_code=404, detail="없는 세션입니다")
        async with mutation_lock:
            await assert_scope_idle(request.scope, request.scope_id)
            try:
                await app.state.runtime.mcp_overrides.set(request.scope, request.scope_id, request.server,
                                                         request.state)
            except McpScopeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            app.state.runtime.invalidate_agents()
        return {"scope": request.scope, "scope_id": request.scope_id, "server": request.server,
                "state": request.state, "applied": "next-run"}

    @app.delete("/v1/mcp/overrides")
    async def mcp_delete_override(scope: str, scope_id: str, server: str | None = None):
        async with mutation_lock:
            await assert_scope_idle(scope, scope_id)
            try:
                removed = await app.state.runtime.mcp_overrides.delete(scope, scope_id, server)
            except McpScopeError as exc:
                raise HTTPException(status_code=400, detail=str(exc)) from exc
            app.state.runtime.invalidate_agents()
        return {"scope": scope, "scope_id": scope_id, "server": server, "removed": removed,
                "applied": "next-run"}

    @app.post("/v1/mcp/refresh")
    async def mcp_refresh(probe: bool = True):
        """도구 카탈로그 갱신 — 실행 중 그래프 계약은 그대로 두고 다음 run 경계에서 다시 조립한다.

        [MA-P06] 이제 실제 연결 확인(initialize + tools/list)도 함께 수행해 결과를 돌려준다(probe=false로 끌 수 있다).
        """
        async with mutation_lock:
            running = len(app.state.runs)
            app.state.runtime.invalidate_agents()
        out = {"refreshed": True, "applied": "next-run", "running_unchanged": running,
               "servers": sorted(settings.mcp_servers or {})}
        if probe:
            out["probe"] = await app.state.runtime.probe_mcp()
        return out

    @app.post("/v1/mcp/probe")
    async def mcp_probe(workspace_id: str | None = None, thread_id: str | None = None):
        """[MA-P06] 채팅·LLM·API Key 없이 MCP 서버 연결과 도구 목록(입출력 Schema)을 확인한다. 실행 중 그래프는 그대로 둔다."""
        workspace_id = await scoped_workspace(workspace_id, thread_id)
        await app.state.runtime.probe_mcp(workspace_id, thread_id)
        return await mcp_state(workspace_id, thread_id)

    @app.get("/v1/sessions")
    async def list_sessions(limit: int = 50, workspace_id: str | None = None, include_unbound: bool = False,
                            general: bool = False):
        sessions = await app.state.runtime.sessions.list(limit, workspace_id=workspace_id,
                                                         include_unbound=include_unbound, general=general)
        return {"sessions": sessions, "workspace_id": workspace_id, "general": general}

    # ---------------------------------------------------------------- 워크스페이스 (U01)
    @app.get("/v1/workspaces")
    async def list_workspaces():
        store = app.state.runtime.workspaces
        return {"workspaces": await store.list(), "active_id": await store.active_id()}

    @app.post("/v1/workspaces")
    async def add_workspace(request: WorkspaceRequest):
        try:
            workspace, existed = await app.state.runtime.workspaces.add(request.path, request.name)
        except WorkspaceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"workspace": workspace, "existed": existed,
                "workspaces": await app.state.runtime.workspaces.list()}

    @app.patch("/v1/workspaces/{workspace_id}")
    async def rename_workspace(workspace_id: str, request: WorkspaceRename):
        try:
            workspace = await app.state.runtime.workspaces.rename(workspace_id, request.name)
        except WorkspaceError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        return {"workspace": workspace, "workspaces": await app.state.runtime.workspaces.list()}

    @app.delete("/v1/workspaces/{workspace_id}")
    async def remove_workspace(workspace_id: str):
        """등록 해제만 한다 — 실제 폴더/파일은 삭제하지 않는다(files_deleted=false)."""
        try:
            result = await app.state.runtime.workspaces.remove(workspace_id)
        except WorkspaceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        await app.state.runtime.mcp_overrides.purge_scope("workspace", workspace_id)
        return {**result, "workspaces": await app.state.runtime.workspaces.list()}

    @app.post("/v1/workspaces/{workspace_id}/open")
    async def open_workspace(workspace_id: str):
        try:
            workspace = await app.state.runtime.workspaces.touch(workspace_id)
        except WorkspaceError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return {"workspace": workspace}

    # ---------------------------------------------------------------- 실제 파일 (U02)
    @app.get("/v1/workspaces/{workspace_id}/ls")
    async def workspace_ls(workspace_id: str, path: str = "/"):
        workspace = await workspace_or_error(workspace_id)
        result = await asyncio.to_thread(fs, workspace_files.list_dir, workspace["path"], path)
        return {"workspace_id": workspace_id, **result}

    @app.get("/v1/workspaces/{workspace_id}/file")
    async def workspace_read(workspace_id: str, path: str):
        workspace = await workspace_or_error(workspace_id)
        result = await asyncio.to_thread(fs, workspace_files.read_file, workspace["path"], path)
        return {"workspace_id": workspace_id, **result}

    @app.put("/v1/workspaces/{workspace_id}/file")
    async def workspace_write(workspace_id: str, request: WriteRequest, path: str):
        workspace = await workspace_or_error(workspace_id)
        entry = await asyncio.to_thread(fs, workspace_files.write_file, workspace["path"], path,
                                        request.content, request.encoding)
        return {"workspace_id": workspace_id, "entry": entry}

    @app.get("/v1/workspaces/{workspace_id}/download")
    async def workspace_download(workspace_id: str, path: str):
        workspace = await workspace_or_error(workspace_id)
        payload = await asyncio.to_thread(fs, workspace_files.read_file, workspace["path"], path)
        body = (base64.b64decode(payload["content"]) if payload["encoding"] == "base64"
                else payload["content"].encode("utf-8"))
        filename = Path(payload["path"]).name
        return Response(content=body, media_type="application/octet-stream",
                        headers={"Content-Disposition": attachment_disposition(filename)})

    @app.post("/v1/workspaces/{workspace_id}/mkdir")
    async def workspace_mkdir(workspace_id: str, request: DirRequest):
        workspace = await workspace_or_error(workspace_id)
        entry = await asyncio.to_thread(fs, workspace_files.mkdir, workspace["path"], request.path)
        return {"workspace_id": workspace_id, "entry": entry}

    @app.post("/v1/workspaces/{workspace_id}/rename")
    async def workspace_rename(workspace_id: str, request: RenameRequest):
        workspace = await workspace_or_error(workspace_id)
        entry = await asyncio.to_thread(fs, workspace_files.rename, workspace["path"],
                                        request.source, request.target)
        return {"workspace_id": workspace_id, "entry": entry}

    @app.post("/v1/workspaces/{workspace_id}/upload")
    async def workspace_upload(workspace_id: str, request: UploadRequest):
        workspace = await workspace_or_error(workspace_id)
        entry = await asyncio.to_thread(fs, workspace_files.upload, workspace["path"], request.path,
                                        request.name, request.data)
        return {"workspace_id": workspace_id, "entry": entry}

    @app.delete("/v1/workspaces/{workspace_id}/file")
    async def workspace_delete(workspace_id: str, path: str):
        workspace = await workspace_or_error(workspace_id)
        result = await asyncio.to_thread(fs, workspace_files.delete, workspace["path"], path)
        return {"workspace_id": workspace_id, **result}

    @app.get("/v1/threads/{thread_id}")
    async def get_thread(thread_id: str, provider: str | None = None):
        meta = await app.state.runtime.sessions.get(thread_id)
        bound_id = (meta or {}).get("workspace_id")
        workspace = None
        if bound_id:
            workspace = await app.state.runtime.workspaces.get(bound_id)
            if workspace is None:
                workspace_state = "unavailable"
            else:
                workspace = {**workspace, "exists": Path(workspace["path"]).is_dir()}
                workspace_state = "active" if workspace["exists"] else "unavailable"
        else:
            workspace_state = "general" if meta is not None else "unbound"
        stored_reasoning = (meta or {}).get("reasoning") or "default"
        profile, graph = await graph_for_restore(provider, meta.get("provider") if meta else None, workspace,
                                                 thread_id, stored_reasoning)
        # V03: 현재 Provider/Model 계약에 없는 저장값은 복원 응답에서도 default로 정규화한다.
        options = (profile.reasoning or {}).get("options") or []
        effective_reasoning = stored_reasoning if stored_reasoning == "default" or stored_reasoning in options else "default"
        state = await read_state(graph, thread_id)
        values = state.values or {}
        messages = history_of(values.get("messages") or [])
        return {
            "thread_id": thread_id,
            "turns": len(messages),
            "messages": messages,
            "files": sorted(files_of(values)),
            "workspace": workspace,
            "workspace_id": bound_id,
            "workspace_state": workspace_state,
            "provider": meta.get("provider") if meta else None,
            "reasoning": effective_reasoning,
            "pending": _pending(state),
        }

    async def read_state(graph, thread_id: str):
        """체크포인트 역직렬화 실패를 500이 아닌 구체 오류로 돌려준다(빈 대화 대체 금지)."""
        try:
            return await graph.aget_state({"configurable": {"thread_id": thread_id}})
        except HTTPException:
            raise
        except Exception as exc:  # noqa: BLE001 — 원인 유형을 사용자에게 그대로 보여준다
            log.exception("thread state restore failed: thread=%s", thread_id)
            raise HTTPException(status_code=422,
                                detail=f"세션 상태를 읽지 못했습니다 ({type(exc).__name__}): {str(exc)[:300]}") from exc

    def files_of(values: dict) -> list[str]:
        files = values.get("files") or {}
        return sorted(files.keys()) if isinstance(files, dict) else []

    def _pending(state) -> list[dict]:
        """interrupt 대기 중이면 SSE와 같은 축약 payload로 노출한다(프런트가 승인 트레이를 복원)."""
        out: list[dict] = []
        for task in getattr(state, "tasks", []) or []:
            for intr in getattr(task, "interrupts", []) or []:
                out.append(_interrupt_payload(getattr(intr, "value", intr)))
        return out

    @app.get("/v1/threads/{thread_id}/files")
    async def list_files(thread_id: str, provider: str | None = None):
        meta = await app.state.runtime.sessions.get(thread_id)
        _profile, graph = await graph_for_restore(provider, meta.get("provider") if meta else None,
                                                  thread_id=thread_id)
        state = await read_state(graph, thread_id)
        out = []
        files = (state.values or {}).get("files") or {}
        for path, data in sorted(files.items() if isinstance(files, dict) else []):
            payload = data if isinstance(data, dict) else {}
            out.append({"path": path, "encoding": payload.get("encoding"),
                        "chars": len(str(payload.get("content", "")))})
        return {"thread_id": thread_id, "files": out}

    @app.get("/v1/threads/{thread_id}/files/{file_path:path}")
    async def get_file(thread_id: str, file_path: str, provider: str | None = None):
        meta = await app.state.runtime.sessions.get(thread_id)
        _profile, graph = await graph_for_restore(provider, meta.get("provider") if meta else None,
                                                  thread_id=thread_id)
        state = await read_state(graph, thread_id)
        key = f"/{file_path.lstrip('/')}"
        files = (state.values or {}).get("files") or {}
        entry = files.get(key) if isinstance(files, dict) else None
        if entry is None:
            raise HTTPException(status_code=404, detail=f"{key} 가 이 thread에 없습니다")
        payload = entry if isinstance(entry, dict) else {}
        content = str(payload.get("content", ""))
        body = base64.b64decode(content) if payload.get("encoding") == "base64" else content.encode()
        filename = Path(key).name
        return Response(content=body, media_type="text/plain; charset=utf-8",
                        headers={"Content-Disposition": attachment_disposition(filename)})

    async def sse_response(profile, inputs, thread_id: str, label: str, workspace: dict | None = None,
                           title: str | None = None, reasoning: str = "default"):
        graph = await app.state.runtime.agent(profile, workspace["path"] if workspace else None,
                                              workspace["id"] if workspace else None, thread_id, reasoning)
        run_id = uuid.uuid4().hex
        handle = RunHandle(thread_id, run_id)
        previous = app.state.runs.get(thread_id)
        if previous is not None:
            previous.cancel()
        app.state.runs[thread_id] = handle
        await app.state.runtime.sessions.touch(thread_id, title=title, provider=profile.name, model=profile.model,
                                               workspace_id=workspace["id"] if workspace else None,
                                               reasoning=(None if reasoning == "default" else reasoning)
                                               if label == "run" else None,
                                               clear_reasoning=(label == "run" and reasoning == "default"))
        log.info("%s thread=%s run=%s provider=%s model=%s workspace=%s", label, thread_id, run_id,
                 profile.name, profile.model, workspace["id"] if workspace else "-")

        async def record_approval(payload: dict) -> None:
            # 승인 시점의 Tool Identity를 Thread에 귀속해 저장한다(Host 전역 마지막 관측값 금지).
            for tool in payload.get("tools") or []:
                name = tool.get("name")
                if name:
                    await app.state.runtime.mcp_overrides.record_context(
                        thread_id, name, tool.get("args") or {})

        async def pump():
            try:
                async for event in stream_run(graph, inputs=inputs, profile=profile, thread_id=thread_id,
                                              run_id=run_id, secrets=secrets(), on_approval=record_approval,
                                              recursion_limit=settings.max_steps):  # [MA-P03]
                    await handle.queue.put(event)
                    if event["type"] == "run.end" and label == "run":
                        await app.state.runtime.sessions.increment(thread_id)
            except asyncio.CancelledError:
                await handle.queue.put({"type": "run.error", "run_id": run_id, "thread_id": thread_id,
                                        "code": "Cancelled", "message": "run cancelled",
                                        "elapsed_ms": 0, "retryable": True})
                raise
            finally:
                await handle.queue.put(None)
                if app.state.runs.get(thread_id) is handle:
                    app.state.runs.pop(thread_id, None)

        handle.task = asyncio.create_task(pump())

        async def body():
            try:
                while True:
                    event = await handle.queue.get()
                    if event is None:
                        break
                    yield f"id: {event['run_id']}\n" + format_sse(event)
            finally:
                handle.cancel()   # 중단 버튼/연결 끊김 → 그래프 작업도 취소

        headers = {"Cache-Control": "no-cache", "Connection": "keep-alive", "X-Accel-Buffering": "no",
                   "X-Chai-Thread": thread_id, "X-Chai-Run": run_id}
        return StreamingResponse(body(), media_type="text/event-stream", headers=headers)

    @app.post("/v1/runs")
    async def run(request: RunRequest):
        profile = resolve(request)
        thread_id = request.thread_id or uuid.uuid4().hex
        workspace = await bind_workspace(
            thread_id, request.workspace_id,
            provided="workspace_id" in request.model_fields_set,
            allow_active_fallback=True,
        )
        validate_attachments(request.attachments)
        meta = await app.state.runtime.sessions.get(thread_id)
        stored_reasoning = (meta or {}).get("reasoning") if meta else None
        # V03: 필드 미제공(None)은 세션 저장값 유지, 명시적 "default"는 이전 값을 제거·초기화한다.
        # 저장값은 다른 Provider/Model로 바뀐 뒤 그 계약에 없으면 요청을 막지 않고 default로 해석한다.
        if request.reasoning is not None:
            reasoning = validate_reasoning(profile, request.reasoning)
        else:
            try:
                reasoning = validate_reasoning(profile, stored_reasoning)
            except HTTPException:
                reasoning = "default"
        inputs = build_inputs(request.message, request.attachments, request.pinned_skills)
        return await sse_response(profile, inputs, thread_id, "run", workspace=workspace,
                                  title=request.message[:60], reasoning=reasoning)

    @app.post("/v1/threads/{thread_id}/resume")
    async def resume(thread_id: str, request: ResumeRequest):
        """interrupt 후 재개. LangGraph Command(resume=...)로 동일 스레드를 계속한다."""
        from langgraph.types import Command

        profile = resolve(request)
        decisions = request.decisions or []
        inputs = Command(resume={"decisions": decisions})
        workspace = await bind_workspace(
            thread_id, request.workspace_id,
            provided="workspace_id" in request.model_fields_set,
            allow_active_fallback=False,
        )
        # 승인 Identity는 Thread에 귀속된 Checkpoint + Catalog/Context로만 판단한다.
        # 전역 마지막 조립값은 다른 Session이 덮어쓸 수 있으므로 보안 근거로 쓰지 않는다.
        meta = await app.state.runtime.sessions.get(thread_id)
        try:
            reasoning = validate_reasoning(profile, (meta or {}).get("reasoning"))
        except HTTPException:
            reasoning = "default"
        reject_only = bool(decisions) and all((d or {}).get("type") == "reject" for d in decisions)
        _restore_profile, graph = await graph_for_restore(request.provider, (meta or {}).get("provider"), workspace,
                                                          thread_id, reasoning)
        state = await read_state(graph, thread_id)
        if not reject_only:
            plan = await app.state.runtime.mcp_plan(workspace["id"] if workspace else None, thread_id)
            registry = plan["registry"]
            catalog = await app.state.runtime.mcp_overrides.catalog_for(thread_id)
            pending_tools = [tool for pending in _pending(state) for tool in pending.get("tools") or []]
            candidates = []
            for tool in pending_tools:
                name = tool.get("name") or ""
                looks_mcp = name in catalog or any(name.startswith(f"{server}_") for server in registry)
                if looks_mcp:
                    candidates.append(tool)
            if candidates:
                live_tools, live_status = await load_mcp_tools_status(
                    plan["effective"], tool_name_prefix=settings.mcp_tool_prefix)
                current = {name: {"server": server,
                                   "schema_hash": schema_hash(info.get("schemas", {}).get(name)),
                                   "approval": bool(policy_of(plan["effective"].get(server, {})).get("approval"))}
                            for server, info in live_status.items() for name in info.get("tools", [])}
                stale = []
                for tool in candidates:
                    name = tool.get("name") or ""
                    prior = await app.state.runtime.mcp_overrides.context_for(
                        thread_id, name, tool.get("args") or {})
                    if prior is None:
                        stale.append(f"{name} (승인 Identity 없음)")
                        continue
                    now = current.get(name)
                    if now is None:
                        stale.append(f"{name} ({prior['server']} 연결 해제)")
                    elif now["server"] != prior["server"]:
                        stale.append(f"{name} (서버 교체: {prior['server']} -> {now['server']})")
                    elif now["schema_hash"] != prior["schema_hash"]:
                        stale.append(f"{name} (Tool Schema 변경)")
                    elif not now["approval"]:
                        stale.append(f"{name} (Approval 정책 변경)")
                if stale:
                    raise HTTPException(
                        status_code=409,
                        detail="기존 승인을 재사용할 수 없습니다: " + ", ".join(stale[:3]) +
                               ". 거절하거나 실행을 취소한 뒤 다시 요청하세요.")
        await app.state.runtime.mcp_overrides.purge_context(thread_id)
        return await sse_response(profile, inputs, thread_id, "resume", workspace=workspace,
                                  reasoning=reasoning)

    @app.post("/v1/threads/{thread_id}/cancel")
    async def cancel(thread_id: str):
        handle = app.state.runs.get(thread_id)
        if handle is None:
            return {"thread_id": thread_id, "cancelled": False, "reason": "진행 중 run이 없습니다"}
        handle.cancel()
        log.info("cancel thread=%s run=%s", thread_id, handle.run_id)
        return {"thread_id": thread_id, "run_id": handle.run_id, "cancelled": True}

    @app.get("/v1/skills")
    async def skills():
        """store의 스킬 네임스페이스(/skills/ 라우트)에 저장된 SKILL.md 목록 — UAT 확인용."""
        items = await app.state.runtime.store.asearch(SKILLS_NAMESPACE, limit=50)
        out = []
        for item in items:
            text = str((item.value or {}).get("content", "")) if isinstance(item.value, dict) else ""
            name = next((line.split(":", 1)[1].strip() for line in text.splitlines()
                         if line.strip().startswith("name:")), "")
            out.append({"key": item.key, "path": SKILLS_ROUTE + item.key.lstrip("/"), "skill_name": name,
                        "chars": len(text), "head": text[:160]})
        return {"namespace": "/".join(SKILLS_NAMESPACE), "sources": settings.skill_sources, "skills": out}

    async def memory_scope_view(namespace: tuple[str, ...], sources: list[str]) -> dict:
        """한 Scope(User 또는 특정 Workspace)의 원문/키/인덱스 상태. Scope 밖 항목은 섞지 않는다."""
        store = app.state.runtime.store
        route = MEMORY_ROUTE if namespace == MEMORY_NAMESPACE else WORKSPACE_MEMORY_ROUTE
        source_rows = []
        for source in sources:
            # StoreBackend는 라우트 접두어를 벗긴 키로 저장한다 (/memories/x.md -> /x.md).
            key = store_key_for_route(source, route)
            item = await store.aget(namespace, key)
            content = str((item.value or {}).get("content", "")) if item else ""
            source_rows.append({"path": source, "store_key": key,
                                "exists": item is not None, "chars": len(content), "head": content[:200]})
        items = await store.asearch(namespace, limit=50)
        ns_text = "/".join(namespace)
        return {"sources": source_rows,
                "keys": [{"key": i.key, "path": memory_path_for_namespace(i.key, ns_text),
                          "chars": len(str((i.value or {}).get("content", "")))} for i in items],
                "indexed": app.state.runtime.recall.stats((namespace,))}

    @app.get("/v1/memory")
    async def memory(workspace_id: str | None = None):
        """User Memory는 항상, Workspace Memory는 workspace_id를 명시했을 때만 그 Scope만 보여준다."""
        out = {"namespace": "/".join(MEMORY_NAMESPACE),
               **await memory_scope_view(MEMORY_NAMESPACE, settings.memory_sources)}
        if workspace_id:
            await workspace_or_error(workspace_id)
            namespace = workspace_memory_namespace(workspace_id)
            out["workspace"] = {"workspace_id": workspace_id, "namespace": "/".join(namespace),
                                **await memory_scope_view(namespace, workspace_memory_sources())}
        return out

    @app.post("/v1/memory/reindex")
    async def reindex(workspace_id: str | None = None):
        client = settings.embedding_client
        if client is None:
            raise HTTPException(status_code=400, detail="EMBEDDING_BASE_URL/MODEL 미설정")
        if workspace_id:
            await workspace_or_error(workspace_id)
        started = time.monotonic()
        try:
            result = await app.state.runtime.recall.reindex(app.state.runtime.store, client,
                                                            memory_namespaces(workspace_id))
        except EmbeddingError as exc:
            raise HTTPException(status_code=503, detail=str(exc)[:200]) from exc
        result["elapsed_ms"] = round((time.monotonic() - started) * 1000)
        result["workspace_id"] = workspace_id
        return result

    @app.get("/v1/memory/search")
    async def memory_search(q: str, k: int = 3, workspace_id: str | None = None):
        client = settings.embedding_client
        if client is None:
            raise HTTPException(status_code=400, detail="EMBEDDING_BASE_URL/MODEL 미설정")
        if workspace_id:
            await workspace_or_error(workspace_id)
        scopes = memory_namespaces(workspace_id)
        ns_by_path = {"/".join(ns): ns for ns in scopes}
        try:
            await app.state.runtime.recall.sync(app.state.runtime.store, client, scopes)
            hits = await asyncio.to_thread(app.state.runtime.recall.search, client, q,
                                           max(1, min(k, 10)), settings.recall_min_score, scopes)
        except EmbeddingError as exc:
            raise HTTPException(status_code=503, detail=str(exc)[:200]) from exc
        valid = []
        for hit in hits:
            namespace = ns_by_path.get(hit["namespace"])
            if namespace is None:
                continue
            item = await app.state.runtime.store.aget(namespace, hit["key"])
            if item is None:
                continue
            content = str((item.value or {}).get("content", "")) if isinstance(item.value, dict) else ""
            if hit["text"] and hit["text"] not in content:
                continue
            valid.append(hit)
        return {"query": q, "hits": valid, "min_score": settings.recall_min_score,
                "workspace_id": workspace_id, "indexed": app.state.runtime.recall.stats(scopes)}

    @app.delete("/v1/memory/{key:path}")
    async def memory_delete(key: str, reindex: bool = False, scope: str = "user",
                            workspace_id: str | None = None):
        """원본(Store) 삭제 + 파생 Index 즉시 제거. Index가 남아도 원본 검증으로 재출현하지 않는다.

        scope=workspace는 workspace_id가 필수다 — 같은 키가 User/Workspace 양쪽에 있어도
        다른 Scope를 지우지 않는다.
        """
        if scope not in ("user", "workspace"):
            raise HTTPException(status_code=400, detail="scope는 user|workspace 여야 합니다")
        if scope == "workspace":
            if not workspace_id:
                raise HTTPException(status_code=400, detail="workspace Scope 삭제에는 workspace_id가 필요합니다")
            await workspace_or_error(workspace_id)
            namespace = workspace_memory_namespace(workspace_id)
        else:
            namespace = MEMORY_NAMESPACE
        clean = "/" + key.lstrip("/")
        item = await app.state.runtime.store.aget(namespace, clean)
        if item is None:
            raise HTTPException(status_code=404, detail="메모리를 찾지 못했습니다")
        await app.state.runtime.store.adelete(namespace, clean)
        removed = await asyncio.to_thread(app.state.runtime.recall.drop, clean, (namespace,))
        if reindex and settings.embedding_client is not None:
            await app.state.runtime.recall.reindex(app.state.runtime.store, settings.embedding_client,
                                                   (namespace,))
        return {"key": clean, "scope": scope, "workspace_id": workspace_id,
                "deleted": True, "index_rows_removed": removed}

    @app.post("/v1/embeddings")
    async def embeddings(request: TextsRequest):
        client = settings.embedding_client
        if client is None:
            raise HTTPException(status_code=400, detail="EMBEDDING_BASE_URL/MODEL 미설정")
        try:
            vectors = await asyncio.to_thread(client.embed, request.texts[:8])
        except EmbeddingError as exc:
            raise HTTPException(status_code=503, detail=str(exc)[:200]) from exc
        return {"model": client.model, "count": len(vectors), "dim": len(vectors[0]) if vectors else 0,
                "head": [[round(x, 5) for x in v[:8]] for v in vectors],
                "note": "앞 8차원만 반환한다"}

    # P4-02 프런트/API 통합 접근 — production 빌드를 같은 오리진에서 서빙한다.
    # 별도 정적 서버나 게이트웨이를 두지 않는다(WO §2). 데스크톱 셸도 이 URL로 웹뷰를 옮긴다.
    web_dir = Path(os.environ.get("CHAI_WEB_DIR", str(REPO_ROOT / "apps" / "web" / "dist"))).expanduser()
    if web_dir.is_dir():
        app.mount("/", StaticFiles(directory=web_dir, html=True), name="web")
        log.info("web bundle: %s (동일 오리진 /v1 API)", web_dir)
    else:
        # 없는 경로를 mounts에 넣으면 기동이 죽는다. API 전용으로 뜨고 사유를 로그에 남긴다.
        log.warning("web bundle 없음: %s — API 전용 기동 (개발은 Vite dev server)", web_dir)

    return app


app = create_app()
