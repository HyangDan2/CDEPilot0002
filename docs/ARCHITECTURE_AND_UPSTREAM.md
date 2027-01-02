# Micro Agent 아키텍처와 업스트림 계보

WO-MA-R10-0001 Rev.01 · 제품 버전 1.0.0-rc.2 · 계약 버전 1.2.0

이 문서는 엔진 선정 근거(ADR), 시스템 구조, 업스트림 계보와 패치, 공통 계약, 보안 모델, 업스트림 갱신 절차를 한곳에 둔다. 메타데이터의 원본은 `upstream/manifest.json`이며, 이 문서는 그 설명이다.

## 1. 엔진 선정 (ADR-001)

**결정:** CHAI 엔진을 단일 런타임으로 채택한다.
`HyangDan2/QBPilot0001` · branch `wo-chai-b03-uat-hf02` · commit `3b0f9347131b2cc2a5ccae7eeec48a43d59de036` · Draft release `v0.3.0-rc.3`.

### 1.1 후보와 Hard Filter

| 조건 | CHAI (QBPilot0001) | HDAI (AGPilot0017 조립) |
|---|---|---|
| 단일 프로세스로 독립 기동 | 통과: FastAPI 1개 (`chai_host`) | 실패: AGCore·AGTools·DTA·frontend 4개 프로세스/포트 |
| 다중 턴·다단계 에이전트 | 통과: Deep Agents `create_deep_agent` (계획·하위작업·요약) | 통과: AGCore 자체 LangGraph 루프 |
| MCP Client (stdio + Streamable HTTP) | 통과: `langchain-mcp-adapters` 공식 클라이언트 | 실패: AGCore `app/`에 MCP 클라이언트 없음 |
| Windows 데스크톱 래퍼 | 통과: Tauri 2 + frozen sidecar, windows-latest RC 워크플로 | 실패: macOS `.app` 조립만 존재 |
| 외부 게이트웨이 비의존 | 통과: provider 직접 호출 (OpenAI 호환) | 실패: AGCore가 AI Gateway(AGPilot0010) 경유로 묶임 |
| 검증 증거 | 통과: RC.3 Windows runner 증거, phase3 live NVIDIA 기록 | 부분 |

HDAI는 Hard Filter 3개 항목에서 탈락했다. AGPilot0010은 AI Gateway/Provider 인터페이스일 뿐 에이전트 엔진이 아니므로 후보가 아니다.

### 1.2 가중 평가 (통과 후보 기준, 참고로 HDAI도 채점)

| 기준 | 가중치 | CHAI | HDAI |
|---|---:|---:|---:|
| 독립 실행성·프로세스 단순성 | 20 | 5 | 2 |
| 에이전트 능력 (다단계·승인·복구) | 20 | 5 | 4 |
| MCP 상호운용 | 15 | 5 | 1 |
| 배포 (Web·Windows·Headless·폐쇄망) | 15 | 4 | 2 |
| 계보 보존·갱신 용이성 (패키지 의존) | 15 | 5 | 3 |
| 보안 통제 지점 (승인 게이트·비밀 마스킹) | 10 | 4 | 3 |
| 검증 증거 | 5 | 4 | 3 |
| **가중 합계 (100점 환산)** | 100 | **96** | **50** |

### 1.3 Standalone PoC (관측)

선정 전, 업스트림 그대로의 `chai_host`(3b0f934)를 결정적 mock LLM으로 기동했다. `/healthz` 정상, `POST /v1/runs`가 `run.start → tool.call → tool.result → message.delta → run.end(completed)` 순서로 약 0.8초에 끝났다. 이 결과는 mock이며 Live PASS가 아니다.

### 1.4 포팅 범위

| 포함 | 제외 (제품 범위 밖) |
|---|---|
| `apps/host/chai_host` 15개 파일 (엔진 호스트) | CHAI 웹 UI 전체 (Compact UI는 새로 작성, 계약만 공유) |
| Deep Agents / LangGraph / MCP 어댑터 (PyPI 고정 버전 의존) | CHAI 문서·벤치마크·평가 하네스 (mock LLM만 시험용으로 파생) |
| Tauri 셸 사이드카 수명주기 패턴 | CH2AI 서버 제품, Ollama chat 경로 (코드만 유지) |
| MCPilot0001 stdio/HTTP 서버와 calculator, text-utility 모듈 (rc.3부터, 3.2) | MCPilot0001 대시보드, 문서, 시험, external-reference 모듈 |

## 2. 시스템 구조

```
            ┌───────────── apps/web (Compact UI, React) ─────────────┐
 Browser ──►│  계약 v1 클라이언트 (SSE)                               │
 Tauri  ──►└───────────────────────┬────────────────────────────────┘
                                   │ HTTP JSON + SSE (same origin)
┌──────────────────────────────────▼──────────────────────────────────┐
│ apps/backend/micro_backend   (어댑터: 수명주기·구성·전송만)          │
│  Gateway: /v1/capabilities, /v1/profile*, 모듈 가드, API 토큰         │
│  Profile → env 컴파일 (packages/profile-manager)                     │
├──────────────────────────────────────────────────────────────────────┤
│ packages/common-engine/chai_host   (업스트림 vendored + MA-P01..07)  │
│  FastAPI host → deepagents.create_deep_agent (LangGraph)             │
│  SQLite checkpointer/store · HITL 승인 · MCP(stdio/HTTP) · 첨부/파일  │
└──────────────────────────────────────────────────────────────────────┘
```

- **단일 런타임 (AC-04):** 실행 경로는 `chai_host` 하나다. 에이전트 루프·도구 디스패치·컨텍스트 관리는 Deep Agents/LangGraph가 한다. mock LLM과 mock backend는 `tests/fixtures`에만 있고 배포물에 들어가지 않는다.
- **어댑터 목록 (AC-03):** `micro_backend`(구성·수명주기·게이트웨이), `apps/web`(UI, 이벤트 렌더링), `apps/desktop/src-tauri`(창·사이드카 수명주기). 어느 것도 계획이나 도구 선택을 하지 않는다.
- **MCP 런타임 (rc.3):** 번들에 MCPilot0001 서버(`runtime/mcpilot`)와 Node.js(`runtime/node`)가 들어 있다. reference-mcp 프로필은 `${MICRO_NODE} ${MCPILOT_HOME}/apps/server/dist/main.js --stdio --no-http`로 실행하고, 두 값은 `micro_backend`가 번들 위치로 채운다(환경변수 > 설정 > `.env` > 번들 순). 사용자는 앱만 실행하면 된다.
- **실행 형태:** `micro-agent serve`(웹·데스크톱 사이드카·헤드리스 서버), `micro-agent run`(헤드리스 1회 실행), `micro-agent profile`, `micro-agent info`.

## 3. 업스트림 계보와 패치

| 항목 | 값 |
|---|---|
| 원본 사본 | `upstream/pristine/chai_host` (업스트림 바이트 그대로, blob SHA를 manifest에 고정) |
| 제품 사본 | `packages/common-engine/chai_host` |
| 차이 | `upstream/patches/common-engine.patch` (자동 생성) |
| 검증 | `python scripts/sync-upstream/lineage.py verify` (blob SHA 일치, 상태 일치, 패치 재현) |
| 로컬 추가 | `micro_policy.py` (도구 허용목록 미들웨어, LangChain 공식 확장점) |

| 패치 | 파일 | 목적 |
|---|---|---|
| MA-P01 | config.py | 프로필 env(`MICRO_SYSTEM_PROMPT_FILE`, `MICRO_TOOL_ALLOWLIST`, `MICRO_MAX_STEPS`) 읽기 |
| MA-P02 | user_settings.py | 설정 UI가 프로필·승인 게이트 키를 덮어쓰지 못하게 차단 |
| MA-P03 | app.py | run의 `recursion_limit` = 프로필 `max_steps` |
| MA-P04 | agent.py | 허용목록을 모델 노출·실행·승인 게이트에 모두 적용 |
| MA-P05 | agent.py | 프로필 시스템 프롬프트가 있으면 업스트림 BASE_PROMPT 대체 |
| MA-P06 | mcp.py, agent.py, app.py | (HF01) 채팅과 무관한 MCP 확인: 공식 어댑터 세션으로 initialize와 tools/list(페이지 넘김)만 하고 LLM·키는 쓰지 않음. 서버 정보, listChanged, 입력·출력 스키마를 관리용 카탈로그로 보관(에이전트 카탈로그와 분리). 기동 직후 1회, `POST /v1/mcp/probe`, `/v1/mcp/refresh`가 실제로 다시 확인. stdio 명령·진입 파일이 없으면 경로를 이름으로 보고 |
| MA-P07 | user_settings.py | (HF01) 비어 있는 환경변수가 설정 화면에 저장한 값을 가리지 않음(빈 `NVIDIA_API_KEY` 때문에 저장된 키가 무시되고 401이 나던 문제) |

패치는 모두 추가형(기존 동작 유지, env 미설정 시 업스트림과 동일)이다.

### 3.2 MCPilot0001 반입 (rc.3)

| 항목 | 값 |
|---|---|
| 원본 | `HyangDan2/MCPilot0001` @ `9ba90647319e67d7449a2e151d1a296af944173a` (0.1.0-alpha, WO-MCP-02-CLOSE 동결), MIT |
| 제품 사본 | `packages/mcpilot` (44개 파일, 원본은 `upstream/pristine/mcpilot`, blob SHA를 manifest에 고정). 패치 1건 MM-P01: Windows에서 로더의 POSIX 권한 비트 검사를 생략(Node.js가 Windows 파일을 0o666으로 보고해 모든 모듈이 거부됐음), `upstream/patches/mcpilot.patch` |
| 범위 | `apps/server`, `packages/{contracts,sdk,core,platform,transports}`, `examples/{calculator,text-utility}`(+ external-reference 소스는 계보용), manifest 스키마 2개, LICENSE |
| 빌드 | `packages/mcpilot-build/build.mjs`: esbuild로 서버와 의존성을 `main.js` 한 파일로 묶고, 업스트림 `package-modules.mjs`와 같은 방식으로 모듈 카탈로그를 만든다. npm 의존성은 `packages/mcpilot-build/package-lock.json`에 고정 |
| Node.js | `scripts/release/fetch-node.py`: v22.24.0 공식 배포본을 받아 고정 SHA-256으로 확인한 뒤 `runtime/node`에 넣는다 |
| 라이선스 | `runtime/mcpilot/LICENSE`, `THIRD_PARTY_NOTICES.txt`(묶인 npm 78개: MIT, ISC, BSD-3-Clause, BlueOak-1.0.0), `runtime/node/LICENSE` |

MCPilot0001은 엔진이 아니라 MCP 도구 서버다. 에이전트 루프는 그대로 `chai_host` 하나이고(AC-04), MCPilot은 MCP 표준 stdio로만 연결된다.

### 3.1 업스트림 갱신 절차 (QA-15)

1. 새 업스트림 커밋의 `apps/host/chai_host`를 임시 폴더에 받는다.
2. `python scripts/sync-upstream/lineage.py rehearse <폴더>` 로 패치 적용을 리허설한다 (CLEAN/CONFLICT 출력, 저장소는 바꾸지 않음).
3. CLEAN이면 `upstream/pristine`을 교체하고 manifest의 commit·blob SHA를 갱신한 뒤, 리허설 결과를 `packages/common-engine`에 반영하고 `lineage.py diff` → `verify` → `pytest`.
4. CONFLICT면 충돌 hunk만 수동 해결하고 같은 순서로 검증한다. 롤백은 직전 manifest 커밋으로 되돌린다.

## 4. 공통 계약 (SSoT)

`packages/agent-contract/` · `CONTRACT_VERSION` 1.2.0

| 버전 | 시점 | 변경 |
|---|---|---|
| 1.0.0 | Phase 00 동결 | 최초 계약 |
| 1.1.0 | Phase 03 | 추가형만: `AgentProfile.ui.locale`(ko-KR/en-US), `AgentProfile.ui.logo`(프로필 폴더 내 svg/png, 256KB 이하), `GET /v1/profile/logo`. 1.0.0 프로필과 이벤트는 그대로 유효(QA-18 단위 테스트) |
| 1.2.0 | 2026-12-25 / Option 2 | 추가형: `McpServer.transport: page`(`POST /v1/page`, `POST /v1/page/bind`, `WS /v1/page/ws`), `hd2-mcp` 동적 게이트웨이 프로필 동기화(`POST /v1/profiles/refresh`, `X-Office-Session`, [`dynamic-mcp-gateway-profiles.md`](design/dynamic-mcp-gateway-profiles.md)), Option 2 Zero-Patch `vendor/chai/` 소비(`CDEPilot0002#6`, `#7`) |

- `agent-contract.schema.json`: Message, Session, Attachment, Artifact, AgentRun, StreamEvent(7종), ToolCall/ToolResult, ApprovalRequest, ResumeRequest, Cancellation, Error, Capability, ProviderSettings, McpServer, AgentProfile.
- `endpoints.json`: 엔드포인트와 요청·응답 타입, 모듈 소속.
- 형상은 선정 엔진의 실제 와이어 포맷을 그대로 따른다(변환 계층 없음).
- `tests/integration/test_contract.py`가 같은 9개 검사를 mock backend와 실제 backend에 모두 돌린다.

| 이벤트 | 필수 필드 |
|---|---|
| run.start | run_id, thread_id, provider |
| message.delta | delta |
| tool.call | call_id, name, args |
| tool.result | call_id, name, content_head, status |
| tool.approval.required | tools[], allowed_decisions |
| run.end | status (completed / interrupted) |
| run.error | code, message (취소는 code=Cancelled) |

## 5. 보안 모델 (AC-08, 런타임 강제)

| 통제 | 구현 위치 |
|---|---|
| 도구 허용목록 | MA-P04 + `micro_policy`: 모델에 안 보이고, 호출돼도 거부, 승인 게이트에서도 제외 |
| 셸 실행 | `execute`는 항상 거부. `security.shell: true` 프로필은 로드 거부 |
| 파일시스템 범위 | 기본은 대화 상태 내부 가상 파일만. 실제 디스크는 `workspace` 모듈(기본 끔)일 때만 |
| 파괴적 작업 승인 | `write_file`·`edit_file`·`delete` 기본 승인 필요, 프로필로 MCP 도구 추가 가능 |
| MCP 구성 | 프로필에 정의, 모듈이 꺼지면 `/v1/mcp*` 403 |
| 비밀 보호 | 프로필에 비밀 금지(`${ENV}` 참조만), 설정 파일 0600·응답 마스킹(업스트림), 오류 메시지 비밀 치환(업스트림) |
| 실행 한도 | `max_steps`(recursion_limit), `max_tokens`, `request_timeout_s` |
| 네트워크 노출 | 기본 127.0.0.1. 다른 주소로 열려면 `MICRO_API_TOKEN` 필수 (없으면 기동 거부) |
| 설정 잠금 | `security.allow_settings_edit: false`면 설정 변경과 MCP 서버 추가·삭제·오버라이드가 Gateway에서 403 |
| 상태 확인 | 토큰 없이 `/healthz`를 부르면 생존 여부만 응답(설정·Provider 정보 없음) |
