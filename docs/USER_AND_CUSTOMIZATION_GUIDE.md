# Micro Agent 사용 및 커스터마이징 안내서

Micro Agent R1.0 (1.0.0-rc.3, 계약 버전 1.2.0) 기준입니다. 이 문서는 설치, 실행, 설정, 그리고 Agent Profile로 새 제품을 만드는 방법을 다룹니다. 구조와 업스트림 계보는 `ARCHITECTURE_AND_UPSTREAM.md`, 검증 결과와 PO UAT 절차는 `RELEASE_QA_AND_UAT_REPORT.md`를 보세요.

> [!NOTE]
> 현재 계약 버전은 [`packages/agent-contract/CONTRACT_VERSION`](../packages/agent-contract/CONTRACT_VERSION) `1.2.0`이며, Option 2 Zero-Patch `vendor/chai/` 소비(`CDEPilot0002#6`, `#7`) 및 `hd2-mcp` 동적 게이트웨이 프로필 동기화(`POST /v1/profiles/refresh`, `X-Office-Session`, [`docs/design/dynamic-mcp-gateway-profiles.md`](design/dynamic-mcp-gateway-profiles.md))가 반영되어 있습니다.

## 1. 배포본 종류

| 파일 | 용도 | 필요 환경 |
|---|---|---|
| `MicroAgent-<ver>-windows-x64-portable.zip` | Windows 데스크톱(포터블). 압축만 풀면 실행 | Windows 10/11 x64, WebView2 |
| `MicroAgent-<ver>-windows-x64-headless.zip` | Windows 헤드리스 백엔드와 CLI | Windows 10/11 x64 |
| `MicroAgent-<ver>-linux-x64-headless.tar.gz` | Linux 헤드리스 백엔드와 CLI | glibc 2.39 이상 x64 |
| `MicroAgent-<ver>-web.zip` | 웹 UI 정적 파일. 헤드리스 백엔드에 이미 들어 있음 | 정적 웹 서버 또는 백엔드 |
| `MicroAgent-<ver>-macos-arm64.zip` | macOS 데스크톱 앱(`Micro Agent.app`) | macOS 12 이상, Apple silicon(M1 이상) |
| `MicroAgent-<ver>-macos-x64.zip` | macOS 데스크톱 앱(`Micro Agent.app`) | macOS 12 이상, Intel Mac |
| `MicroAgent-<ver>-darwin-arm64-headless.tar.gz`, `-darwin-x64-headless.tar.gz` | macOS 헤드리스 백엔드와 CLI | macOS 12 이상 |
| `MicroAgent-<ver>-offline.zip` | 폐쇄망 설치용. 소스, 휠 묶음(Linux, Windows), npm 캐시, 웹 빌드, 빌드된 MCPilot0001 포함 | Python 3.13, Node 22 |
| `CHECKSUMS.sha256`, `RELEASE_MANIFEST.json` | 무결성 확인과 빌드 정보 | |

Windows 포터블, macOS 앱, 헤드리스 번들에는 MCP 도구 서버(MCPilot0001)와 그것을 돌리는 Node.js가 들어 있습니다. 따로 설치할 것이 없습니다.

받은 뒤 무결성을 먼저 확인합니다.

```
sha256sum -c CHECKSUMS.sha256
```

Windows PowerShell에서는 `Get-FileHash <파일> -Algorithm SHA256`의 값을 `CHECKSUMS.sha256`의 값과 비교합니다.

## 2. 실행

### 2.1 Windows 데스크톱 (포터블)

1. zip을 `C:\MicroAgent`처럼 짧은 로컬 경로에 풉니다. 설치 과정이나 관리자 권한이 필요 없습니다. 다운로드 폴더 깊은 곳, 네트워크 드라이브, 동기화 폴더(OneDrive 등)는 피하세요. MCP 모듈 파일 경로가 길어 일부 파일이 빠지면 MCP가 연결되지 않습니다.
2. `MicroAgent\MicroAgent.exe`를 실행합니다. 백엔드(sidecar)가 `127.0.0.1`의 빈 포트에서 함께 뜨고, 창을 닫으면 같이 종료됩니다.
3. 데이터(대화 기록, 설정, 가져온 프로필)는 실행 파일 옆 `data\` 폴더에 저장됩니다(`portable.flag`가 있을 때). 폴더째 옮기면 그대로 이어서 쓸 수 있습니다.

### 2.1a macOS 데스크톱

macOS 앱은 Apple Developer ID 서명과 공증(notarization)이 없는 빌드입니다(임시 서명만). 그래서 내려받은 앱은 처음 한 번 macOS가 실행을 막습니다.

1. zip을 풀고 `Micro Agent.app`을 응용 프로그램 폴더로 옮깁니다. Apple silicon은 `macos-arm64`, Intel Mac은 `macos-x64`입니다.
2. 터미널에서 다음을 실행합니다.
   ```
   xattr -dr com.apple.quarantine "/Applications/Micro Agent.app"
   ```
   또는 앱을 한 번 열려고 한 뒤 시스템 설정 > 개인정보 보호 및 보안에서 "그래도 열기"를 누릅니다.
3. 앱을 엽니다. 백엔드가 `127.0.0.1`의 빈 포트에서 함께 뜨고, 앱을 종료하면 같이 종료됩니다.
4. 데이터는 `~/Library/Application Support/com.cdepilot.microagent`에 저장됩니다. macOS에는 포터블 모드가 없습니다.

### 2.2 헤드리스 백엔드와 웹 UI

```
micro-agent serve                      # 127.0.0.1:8787, 웹 UI 포함
micro-agent serve --port 9000 --profile reference-mcp
micro-agent serve --host 0.0.0.0       # MICRO_API_TOKEN이 없으면 시작을 거부합니다
```

브라우저에서 `http://127.0.0.1:8787/`을 엽니다. 127.0.0.1이 아닌 주소로 열 때는 `MICRO_API_TOKEN`이 필수입니다. 토큰이 있으면 `/v1/*` 요청은 `Authorization: Bearer <토큰>`이 있어야 하고, 토큰 없이 `/healthz`를 호출하면 생존 여부(`{"status":"ok"}`)만 돌려줍니다.

### 2.3 헤드리스 CLI

| 명령 | 설명 |
|---|---|
| `micro-agent run "질문"` | 한 번 실행하고 답을 출력합니다. `-`를 주면 표준입력을 읽습니다 |
| `micro-agent run "..." --json` | 계약 이벤트(run.start, message.delta, tool.call, tool.result, run.end 등)를 한 줄씩 JSON으로 출력 |
| `micro-agent run "..." --attach 파일 --thread ID` | 첨부와 기존 대화 이어가기 |
| `micro-agent run "..." --approve-all` | 승인이 필요한 도구를 자동 승인(기본은 거부) |
| `micro-agent profile list` | 사용 가능한 프로필 |
| `micro-agent profile validate <id 또는 경로>` | 프로필 검증. 오류가 있으면 필드별 메시지를 출력 |
| `micro-agent profile export <id> --out x.zip` | 프로필 내보내기 |
| `micro-agent profile import x.zip [--overwrite]` | 프로필 가져오기(데이터 폴더의 `profiles/`) |
| `micro-agent info` | 제품 버전, 계약 버전, 엔진 계보, 기능 목록 |

### 2.4 주요 환경 변수

| 변수 | 의미 |
|---|---|
| `MICRO_DATA_DIR` | 데이터 폴더. 기본값: Windows `%LOCALAPPDATA%\MicroAgent`, Linux `~/.local/share/micro-agent`, 포터블은 실행 폴더의 `data` |
| `MICRO_PROFILE` | 시작할 프로필 id (기본 `general`) |
| `MICRO_PROFILE_DIR` | 추가 프로필 폴더(가장 먼저 검색) |
| `MICRO_API_TOKEN` | API 접근 토큰 |
| `MICRO_PORTABLE=1` | 포터블 모드 강제 |
| `CHAI_HOST_PORT`, `CHAI_HOST_BIND` | 포트와 바인드 주소 |
| `NVIDIA_API_KEY`, `NVIDIA_BASE_URL`, `NVIDIA_MODEL` | 기본 LLM Provider 연결 정보(설정 화면에서도 입력 가능) |
| `MCPILOT_HOME` | 번들에 든 MCPilot0001 대신 다른 빌드된 MCPilot0001 폴더를 쓸 때만 지정. 실행 파일 옆 `.env`에 적어도 됩니다 |
| `MICRO_NODE` | 번들 Node.js 대신 쓸 `node` 실행 파일 경로(보통 지정할 필요 없음) |

## 3. LLM Provider 설정

설정(톱니) 화면의 Provider 탭에서 Base URL, 모델, API Key를 입력합니다. OpenAI 호환 Chat Completions API라면 사내 엔드포인트도 쓸 수 있습니다.

두 참조 프로필은 기본 주소(`https://integrate.api.nvidia.com/v1`)와 기본 모델(`nvidia/nemotron-3.5-super-vl-120b-a12b`)을 갖고 있어, NVIDIA 키만 넣어도 바로 쓸 수 있습니다. 우선순위는 환경변수 > 설정 화면 > `.env` > 프로필 기본값입니다. 실행 중에 설정 화면에서 주소나 모델을 지우면 재시작한 뒤에 프로필 기본값이 다시 적용됩니다.

- API Key는 데이터 폴더의 사용자 설정에만 저장되고, 프로필 파일이나 내보낸 zip에는 들어가지 않습니다.
- 화면과 API 응답에는 키가 가려진 형태로만 표시되고, 오류 메시지와 로그에서도 마스킹됩니다.
- Provider 연결 오류(주소 불가, 인증 실패, 시간 초과)는 대화창에 오류로 표시되며 대화는 계속 이어갈 수 있습니다.

## 4. MCP 서버 연결

reference-mcp 프로필은 번들에 든 MCPilot0001 계산기와 텍스트 도구를 바로 씁니다. 설정 화면에서 프로필을 reference-mcp로 바꾸고 앱을 다시 실행하면 됩니다. 다른 MCPilot0001 빌드를 쓰려면 `MCPILOT_HOME`을 환경변수나 실행 파일 옆 `.env`에 적습니다(우선순위: 환경변수 > 설정 화면 > `.env` > 번들).

설정의 MCP 탭은 채팅을 하지 않아도 열 수 있습니다. 앱이 시작되면 MCP 서버에 연결해 도구 목록을 먼저 읽어 두므로(Provider 키가 없어도 됩니다), 탭에서 바로 볼 수 있습니다.

- 위쪽 상태: 연결됨, 일부 연결 실패, 연결 실패, 등록된 서버 없음. 서버마다 연결 여부, 서버 이름·버전, 실패 이유, 도구와 입력 스키마가 나옵니다.
- **다시 확인** 버튼은 서버에 실제로 다시 연결해 목록을 새로 읽습니다.
- 프로필이 막은 도구에는 "프로필에서 막힘"이 붙습니다. 서버가 제공해도 에이전트는 그 도구를 쓰지 않습니다.
- 프로필에서 MCP가 꺼져 있으면(general) 탭은 꺼짐 안내만 보여 줍니다. 실패와 구분됩니다.
- 설정이 잠긴 프로필(reference-mcp)에서는 보기만 됩니다. 서버 추가·삭제는 잠기지 않은 프로필에서만 됩니다.

`MCPILOT_HOME`이나 `MICRO_NODE`가 존재하지 않는 경로를 가리키면(예전 설치에서 남은 환경변수 등) 번들 것을 대신 쓰고, MCP 탭과 프로필 경고에 무시한 값과 출처를 보여 줍니다. 쓸 수 있는 경로를 가리켜 번들 것 대신 쓰일 때도(1.0.0-rc.5부터) 그 값과 출처를 경고로 보여 줍니다.

서버 연결이 실패하면(1.0.0-rc.5부터) 앱이 같은 명령으로 서버를 한 번 더 단독 실행해 보고, MCP 탭의 실패 이유 옆에 원인을 붙입니다. 예: `McpError: Connection closed (server exit 78, Fatal: INVALID_ARTIFACT_HASH)`. 그 아래 "원인 정보"에 종료 코드, MCPilot의 `Fatal` 코드, 서버가 남긴 마지막 오류 출력(stderr), Node 버전, 실행 자체가 막힌 경우 그 오류가 나옵니다. 폐쇄망에서는 이 화면을 캡처해 전달하면 원인을 판정할 수 있습니다.

| 원인 정보 | 뜻과 조치 |
|---|---|
| `Fatal: INVALID_ARTIFACT_HASH`, `INVALID_MANIFEST_HASH`, `ARTIFACT_NOT_INSTALLED` | MCPilot 모듈 파일이 없거나 바뀜. 압축을 짧은 로컬 경로에 다시 풀고, 백신이 파일을 격리했는지 확인 |
| `Fatal: INVALID_ARTIFACT_PATH` | 모듈 경로가 링크, 가상 드라이브(subst), 동기화 폴더를 거침. 일반 로컬 폴더에 다시 풀기 |
| `server could not start: ...` | Node 실행 자체가 막힘(보안 프로그램, 실행 정책). 보안 담당자 확인. 정책을 임의로 바꾸지 않습니다 |
| `server starts and stays up when run alone` | 서버는 정상. 앱 연결 단계 문제이므로 화면 캡처를 전달 |

번들에 든 MCPilot0001의 모듈 파일이 빠졌거나 바뀌었으면 시작할 때 "MCPILOT_HOME bundled runtime is incomplete" 경고가 MCP 탭에 나옵니다(빠진 파일과 가장 긴 경로 길이 포함). 서버 쪽 보안 검사(해시, 경로, 링크 검사)는 그대로이며, 이 경고는 원인을 먼저 알려 줄 뿐입니다.

- stdio 예: 명령 `node`, 인자 `["/opt/mcpilot0001/apps/server/dist/main.js", "--stdio", "--no-http"]`
- Streamable HTTP 예: URL `http://127.0.0.1:3000/mcp`
- MCP 도구 이름은 `<서버이름>_<도구이름>` 형식입니다(예: `mcpilot_calculator_add`). 프로필의 도구 허용 목록에 이 이름이나 `mcpilot_*` 같은 패턴이 있어야 실행됩니다.
- 프로필이 `allow_settings_edit: false`이면 설정 변경(Provider, MCP 서버 추가·삭제·오버라이드)이 서버에서 거부됩니다(HTTP 403).

## 5. 화면 기능

- **대화**: 스트리밍 답변, 여러 턴 문맥 유지, 여러 도구를 차례로 쓰는 작업. 도구 호출과 결과는 접힌 줄로 표시됩니다.
- **중지**: 실행 중 중지 버튼을 누르면 즉시 멈추고, 그 턴은 미완료로 표시됩니다. 다음 질문은 정상 진행됩니다.
- **승인**: 승인이 필요한 도구(예: 파일 쓰기)는 승인 막대가 뜹니다. 승인 대기는 프로그램을 다시 시작해도 남아 있습니다.
- **첨부**: 이미지(png, jpeg, webp, gif)와 텍스트(txt, md, csv, json)를 첨부하면 에이전트가 읽고 분석합니다. 두 참조 프로필 모두 텍스트 첨부를 `read_file`로 읽습니다. PDF와 Word는 받지 않습니다.
- **산출물(Artifact)**: 에이전트가 만든 파일은 파일 목록에서 내려받을 수 있습니다.
- **기록**: 대화 목록과 복원. 데이터 폴더에 저장되어 재시작 후에도 유지됩니다.
- **테마**: 흑백(라이트/다크/시스템), 데스크톱과 모바일 폭 모두 지원.

## 6. Agent Profile로 제품 만들기

엔진 코드는 고치지 않고 프로필 폴더 하나로 제품을 정의합니다. 폴더 구성은 다음과 같습니다.

```
my-agent/
  profile.yaml      # 필수
  system.md         # system_prompt_file로 지정한 경우
  logo.svg          # ui.logo로 지정한 경우 (svg 또는 png, 256KB 이하)
```

### 6.1 필드 설명 (스키마 `micro-agent-profile/v1`)

| 필드 | 설명 |
|---|---|
| `schema`, `id`, `name` | 필수. `id`는 영문 소문자, 숫자, `-` |
| `description` | 설명 |
| `system_prompt` 또는 `system_prompt_file` | 시스템 프롬프트(직접 또는 같은 폴더의 파일) |
| `provider.name`, `provider.model`, `provider.base_url` | 기본 Provider. **키는 넣을 수 없습니다** |
| `modules.*` | 기능 켜고 끄기: attachments, artifacts, sessions, mcp, workspace, memory, subagents, skills. 엔진이 지원하지 않는 기능을 켜면 검증 오류 |
| `modules.sessions` | 기본 `false`: 화면을 열 때마다 새 대화로 시작하고 대화를 저장하지 않습니다. `true`면 대화 기록을 디스크에 저장하고 이어서 엽니다 |
| `tools.allow` | 허용 도구 목록. `mcpilot_*` 같은 패턴, `!이름`으로 제외 가능. 목록에 없는 도구는 실행 단계에서 차단됩니다 |
| `tools.approval_required` | 실행 전에 사용자 승인이 필요한 도구 |
| `mcp.servers` | MCP 서버 프리셋. `${ENV}` 형태로 경로를 넣을 수 있고, 비밀값은 환경변수나 설정 화면으로만 전달 |
| `limits.max_steps` (8~400), `limits.max_tokens` (64~65536), `limits.request_timeout_s` (5~1800) | 실행 제한 |
| `security.shell` | 항상 `false`. `true`로 두면 프로필을 불러오지 않습니다(R1.0은 셸 실행을 지원하지 않음) |
| `security.filesystem` | `none` 또는 `workspace` |
| `security.allow_settings_edit` | 사용자가 설정을 바꿀 수 있는지 |
| `ui.title`, `ui.logo`, `ui.locale` (`ko-KR`/`en-US`), `ui.theme` (`mono-light`/`mono-dark`/`system`), `ui.density` (`compact`/`comfortable`), `ui.welcome`, `ui.suggestions` | 화면 이름, 로고, 언어, 테마, 첫 화면 문구와 추천 질문 |

검증은 시작할 때와 가져오기할 때 자동으로 돌고, 잘못된 프로필은 어떤 필드가 왜 틀렸는지 알려 주며 시작하지 않습니다. 직접 확인하려면 `micro-agent profile validate ./my-agent`를 실행하세요. `provider`에 키·토큰 같은 항목을 넣거나, MCP 서버의 `env`·`headers`에 비밀값을 `${ENV_NAME}` 참조가 아닌 실제 값으로 넣으면 검증에서 거부됩니다.

### 6.2 참조 프로필 두 가지

- **general** (일반 에이전트): 첨부 분석과 파일 생성. 파일 쓰기는 승인 필요. 한국어 UI.
- **reference-mcp** (도메인 MCP 에이전트): MCPilot0001의 계산기와 텍스트 도구, 첨부 읽기(`read_file`)만 사용. 설정 잠금, 영어 UI. MCPilot0001과 Node.js가 번들에 들어 있어 따로 준비할 것이 없습니다.

### 6.3 새 도메인 제품을 만드는 순서

1. `profiles/reference-mcp`를 복사해 `id`, `name`, `ui.title`, `ui.logo`, `system.md`를 바꿉니다.
2. `mcp.servers`에 도메인 MCP 서버를 넣고, `tools.allow`를 그 서버 도구로 좁힙니다.
3. `micro-agent profile validate ./my-agent`로 검증합니다.
4. 배포처에서 `micro-agent profile import my-agent.zip` 후 `MICRO_PROFILE=my-agent`로 실행하거나, `MICRO_PROFILE_DIR`로 폴더를 지정합니다.
5. 설정 화면의 프로필 탭에서 가져오기와 내보내기도 할 수 있습니다.

### 6.4 데스크톱 실행 파일 아이콘과 이름

프로필의 로고는 앱 화면 머리글과 웹 파비콘에 쓰입니다. Windows 실행 파일 자체의 아이콘을 바꾸려면 소스에서 다시 빌드해야 합니다.

1. 1024×1024 PNG를 `apps/desktop/build/icon-1024.png`에 둡니다.
2. `npm --prefix apps/desktop run icons`로 아이콘 세트를 만듭니다.
3. 창 제목과 제품 이름은 `apps/desktop/src-tauri/tauri.conf.json`의 `productName`, `title`에서 바꿉니다.
4. `release-rc` 워크플로나 아래 7장 절차로 다시 빌드합니다.

## 7. 폐쇄망 설치 (offline bundle)

1. 인터넷이 되는 곳에서 `MicroAgent-<ver>-offline.zip`과 `CHECKSUMS.sha256`을 받아 해시를 확인한 뒤 반입합니다.
2. 대상 장비에 Python 3.13과 Node 22를 준비합니다. Node 22는 reference-mcp의 MCP 도구(빌드된 MCPilot0001이 `source/runtime/mcpilot`에 들어 있음)와 웹 UI 재빌드에 쓰입니다.
3. 압축을 풀고 `source` 폴더에서 가상환경을 만든 뒤 백엔드 의존성을 설치합니다.
   - Linux: `pip install --no-index --find-links ../wheelhouse/manylinux_x86_64 -r apps/backend/requirements.txt`
   - Windows: `pip install --no-index --find-links ..\wheelhouse\win_amd64 -r apps\backend\requirements.txt`
4. 미리 빌드된 웹 UI(`web/`)를 `source/apps/web/dist/`로 복사합니다. 직접 다시 빌드하려면 `source/apps/web`에서 `npm ci --offline --cache ../../../npm-cache` 후 `npm run build`.
5. `source/apps/backend`에서 `python -m micro_backend serve`로 실행하고 `http://127.0.0.1:8787/`을 엽니다. 묶음 안의 `README`에 같은 절차가 있습니다.
6. 설정 화면에서 사내 LLM 엔드포인트(OpenAI 호환)의 Base URL, 모델, 키를 입력합니다.

웹 UI는 외부 CDN이나 폰트를 불러오지 않으므로 인터넷 없이 동작합니다.

## 8. 문제 해결

| 증상 | 확인할 것 |
|---|---|
| 답이 오지 않고 Provider 오류 | Base URL, 모델 이름, 키. `micro-agent run "hello"`로 CLI에서 재현 |
| 화면 위 빨간 줄 "데스크톱 기능 권한이 거부되었습니다 (ACL)" 등 | 앱이 시작할 때 데스크톱 기능 연결을 한 번 확인한 결과입니다. 설정 > 정보의 "상태"에 단계(`IPC_READY`, `BACKEND_UNAVAILABLE`, `RECOVERY_REQUIRED`)와 실패 종류(`tauri_acl`, `origin_guard`, `backend_unavailable`)가 나옵니다. 채팅과 MCP는 이 연결 없이도 동작합니다 |
| MCP "연결 실패", "Connection closed" | MCP 탭 서버 항목의 괄호 안 원인과 "원인 정보"(4장 표 참고) |
| MCP 도구가 안 보임 | MCP 탭의 서버 상태, 새로고침, 프로필 `tools.allow`에 `<서버>_*`가 있는지. "mcp server ... skipped" 경고가 뜨면 `MCPILOT_HOME`이나 `MICRO_NODE`가 가리키는 경로 확인(지정하지 않으면 번들 것을 씀) |
| 데스크톱에서 프로필을 바꿨는데 그대로 | 선택은 저장됐습니다. 앱을 완전히 종료했다가 다시 실행하면 적용됩니다 |
| "허용되지 않은 도구" 오류 | 프로필 `tools.allow`에 그 도구를 추가 |
| 설정 저장이 403 | 프로필이 `allow_settings_edit: false`. 다른 프로필로 실행 |
| 프로필이 시작되지 않음 | `micro-agent profile validate`의 오류 메시지 |
| 데스크톱 창이 비어 있음 | WebView2 런타임 설치 여부 |
| macOS: "확인되지 않은 개발자" 또는 "손상되었기 때문에 열 수 없습니다" | 서명·공증이 없는 빌드라서입니다. 2.1a의 `xattr -dr com.apple.quarantine` 명령을 실행 |
| macOS: 앱이 바로 꺼짐 | 앱 경로 중간에 심볼릭 링크가 있으면 실행되지 않습니다(Tauri 보안 검사). 응용 프로그램 폴더처럼 링크가 없는 위치로 옮겨 실행 |

## 열린 화면의 MCP Server에 연결하기 (`transport: page`)

웹 앱이 자기 페이지 안에서 MCP Server를 실행하고, 화면에 열린 문서를 도구로 제공할 수 있다. 연결은 페이지가 열지만
MCP 역할은 그대로다. 페이지가 Server, Micro Agent 백엔드가 Client다.

```yaml
modules: {mcp: true}
tools:
  allow: ["office_*"]
mcp:
  servers:
    office: {transport: page}
```

1. 페이지가 `POST /v1/page`로 `page_id`와 1회용 `ticket`(60초)을 받는다. 다시 연결할 때는 같은 `page_id`를 보낸다.
2. 페이지가 `WS /v1/page/ws`를 서브프로토콜 `mcp`, `ticket.<ticket>`로 연다. 메시지는 텍스트 프레임 하나에 JSON-RPC 하나, 최대 1 MiB다.
3. 채팅 화면이 첫 메시지 전에 `POST /v1/page/bind`로 대화를 페이지에 묶는다. 묶인 대화만 그 페이지의 도구를 본다.

- 도구 이름이 `<서버 이름>_`으로 시작하지 않으면 앞에 붙인다.
- `readOnlyHint: true`인 도구만 자동 실행한다. 나머지는 표시가 없어도 승인을 받는다.
- 연결이 호출 중에 끊기면 모델에 `CONNECTION_LOST`를 알리고 다시 실행하지 않는다.
- 페이지 주소가 백엔드와 다르면 `MICRO_PAGE_ORIGINS`에 허용할 주소를 쉼표로 적는다.

stdio와 원격 MCP Server도 대화마다 세션 하나를 유지한다. 30분 동안 쓰지 않으면 닫는다.
