# Micro Agent R1.0 릴리스 QA 및 UAT 보고서

WO-MA-R10-0001 Rev.01 · WO-MA-R10-UAT-HF01 · 제품 1.0.0-rc.4 · 계약 1.1.0 · 엔진 CHAI (QBPilot0001 @ `3b0f9347131b`) · MCP 서버 MCPilot0001 @ `9ba90647319e` (번들 포함)

> [!NOTE]
> 아래 1~14장은 R1.0 rc.4/rc.5 시점(계약 1.1.0)의 역사적 QA/UAT 기록입니다. 현재 [`packages/agent-contract/CONTRACT_VERSION`](../packages/agent-contract/CONTRACT_VERSION)은 `1.2.0`(추가형 `transport: page`, `hd2-mcp` 동적 게이트웨이 프로필 동기화 `POST /v1/profiles/refresh` / `X-Office-Session`, Option 2 Zero-Patch `vendor/chai/` 소비 `CDEPilot0002#6`·`#7`)이며, 게이트웨이 동기화 설계는 [`docs/design/dynamic-mcp-gateway-profiles.md`](design/dynamic-mcp-gateway-profiles.md)를 참고하세요.

**최종 상태: READY FOR PO UAT (rc.3 재시험).** 필수 엔지니어링 게이트가 모두 통과했습니다. 실제 NVIDIA Provider로 한 필수 Live 검증(Gate 02, QA-03)은 CI run 49500668490에서 통과했고(여러 턴 기억 PASS, 다단계 도구 작업 3/3, 번들 MCPilot 도구 호출 PASS), 엔지니어링 QA 기준 Critical·High 결함은 없습니다. 실화면 항목 PKG-09~11은 PO UAT로 이관했으며 PASS로 세지 않았습니다. PO UAT 승인 전까지 정식 릴리스로 승격하지 않습니다.

Live 검증 첫 실행에서 결함 하나가 나와 고쳤고, 그래서 RC 번호를 rc.2로 올렸습니다(9장). rc.1 Draft는 이 수정 전 번들이라 쓰지 않습니다.

**PO UAT 1차 리뷰(2026-12-15): rc.2 불합격, rc.3 필요.** UAT 14개 중 9개는 PO 확인 PASS이고 UAT-01은 실행·화면까지 확인했습니다. UAT-10(프로필 전환 IPC 오류, High), UAT-07(reference-mcp 텍스트 첨부), UAT-12(화면 디자인)가 통과하지 못했고, UAT-06(MCPilot 연동)은 환경 미준비로 유효한 시험이 아니어서 재시험이 필요합니다(11장).

**rc.3(2026-12-15):** 1차 리뷰의 결함 3건을 고치고, MCPilot0001과 Node.js를 번들에 넣어 앱만 실행하면 MCP가 동작하게 했습니다(`MCPILOT_HOME`, Node.js 설치 불필요). UAT-06, 07, 10은 PO 재시험이 필요하고, UAT-12 화면 재설계는 PO 승인 전이라 넣지 않았습니다(11.6).

**HF01(rc.4, 2026-12-15): READY FOR PO UAT.** rc.3에서 PO가 본 MCP 오류의 원인 3가지를 실제 Windows 번들로 재현하고 고쳤습니다. IPC 오류는 러너에서 재현하지 못했고 창 안쪽을 관찰할 수 없어 ENGINEERING VERIFIED / NATIVE UAT NOT VERIFIED입니다. CHAI IPC 수정 이식(FIX-01)은 업스트림에 검증된 수정이 없어 BLOCKED입니다(12장).

판정 원칙: Mock 결과는 Live PASS로 올리지 않았고, CI 빌드 성공은 실제 GUI PASS로 세지 않았으며, Deferred는 PASS로 집계하지 않았습니다.

## 1. 게이트 결과

| Gate | 결과 | 근거 |
|---|---|---|
| Gate 00 업스트림 선정·계약 동결 | PASS | CHAI 선정(가중 96 대 50), Hard Filter 통과, 계약 1.0.0 동결, 독립 기동 PoC |
| Gate 01 엔진 포팅·Compact UI | PASS | 엔진 단독 실행, Mock UI E2E, 계약 정합성(mock·실제 백엔드 동일 검사), 계보 검증, 신규 Agent Loop 0 |
| Gate 02 Live 런타임 통합 | PASS | E2E-01~12 PASS(결정적 mock LLM), 필수 Live 실행 PASS(NVIDIA, CI run 49500668490), MCPilot0001 상호운용 PASS(CI, Live 모델 포함, 번들 런타임) |
| Gate 03 프로필 플랫폼 | PASS | 프로필만으로 2종 구성, 제품별 엔진 수정 0, 검증·런타임 권한·비밀 분리 PASS |
| Gate 04 독립 배포 | PASS | PKG-01~08 PASS, PKG-09~11 DEFERRED TO PO UAT(6장) |
| Gate 05 교차 QA | PASS | 3장. QA-11 실화면은 Deferred. Critical 0, High 0 |

## 2. 테스트 실행 결과

최종 후보 코드(beta `efc3489`, 1.0.0-rc.3)에서 실행한 결과입니다. 패키징 결과는 같은 패키징 코드로 돈 release-rc 실행입니다.

| 묶음 | 결과 | 비고 |
|---|---|---|
| pytest 전체, 로컬 (Live 키 없음) | 77 passed, 3 skipped | skipped 3건은 Live 테스트(이 환경에는 키가 없음) |
| pytest 전체, CI (Live 키 있음) | 80 passed, 0 skipped | run 49500668490. rc.3부터 MCPilot0001을 저장소에 넣어 CI에서도 MCP 테스트가 돕니다 |
| Unit (프로필, 정책, 계약 호환, 아키텍처 가드) | 28 PASS | `tests/unit` |
| Live E2E (`tests/e2e/test_live.py`) | 3 PASS | 4장의 Live 표, `qa-evidence/qa03-live-ci.json` |
| Contract (mock 백엔드와 실제 백엔드에 같은 검사) | 20 PASS | `tests/integration/test_contract.py` |
| Product E2E E2E-01~12 (+09b, 12b) | 14 PASS | 실제 백엔드, 결정적 mock LLM |
| 프로필 런타임·MCPilot 상호운용 | 12 PASS | stdio와 Streamable HTTP, 키만 있을 때 Provider 기본값, 번들 런타임(MCPILOT_HOME 없음), `.env` 우선순위, Windows 권한 비트(MM-P01) |
| UI 클라이언트 E2E (웹 클라이언트 모듈을 mock·실제 백엔드에 구동) | 2 PASS | Mock UI E2E |
| 웹 번들 제공 | 1 PASS | |
| 웹 `tsc --noEmit`, `npm run build` | PASS | |
| 업스트림 자체 검사 (QA-01) | 30/31, 원본과 동일 | 3장 QA-01 |
| CI `ci.yml` (Linux) run 49500668490 | success | 계보 검증 + MCPilot 빌드 + pytest(Live 포함) + 웹 빌드 |
| `release-rc.yml` run 49500974730 (beta `efc3489`, rc.3) | Windows, Linux, Draft 모두 success | PKG 증거(번들 MCPilot 도구 호출 포함), QA-16, 자산 해시 확인 |
| `release-rc.yml` run 49498091244 (beta `8fc73b2`, rc.3 첫 빌드) | Windows 실패 | Windows 번들에서 MCPilot 서버가 모듈을 모두 거부하고 종료. 원인과 수정은 7장 |

### 2.1 E2E 시나리오

| ID | 내용 | 결과 |
|---|---|---|
| E2E-01 | 일반 대화 스트리밍 | PASS (mock) |
| E2E-02 | 여러 턴 문맥 유지 | PASS (mock) · Live PASS |
| E2E-03 | 여러 도구 다단계 작업 | PASS (mock) · Live PASS 3/3 |
| E2E-04 | MCP 연결과 도구 발견 | PASS (MCPilot0001 stdio, HTTP) · Live PASS |
| E2E-05 | MCP 도구 목록 갱신 | PASS |
| E2E-06 | 첨부 분석 | PASS |
| E2E-07 | Artifact 생성·다운로드(승인 후) | PASS |
| E2E-08 | 실행 중지 | PASS |
| E2E-09 | 도구 실패와 복구(스키마 위반, MCP 0 나누기) | PASS |
| E2E-10 | 프로세스 재시작 후 세션·승인 대기 복원 | PASS |
| E2E-11 | 허용되지 않은 도구 차단 | PASS |
| E2E-12 | Provider 오류(HTTP 오류, 접속 불가) | PASS |

## 3. 교차 QA 매트릭스 (QA-01~18)

| QA | 결과 | 증거 |
|---|---|---|
| QA-01 업스트림 회귀 | PASS | `qa-evidence/qa01-upstream-regression.json`. 업스트림 B0.3 E2E를 포팅 엔진에 그대로 실행 30/31, 원본 엔진도 30/31로 같은 결과. 빠진 1건(S01)은 업스트림 저장소 밖의 B0.2 데이터 폴더가 필요한 검사라 두 엔진 모두 같은 이유로 실패. `b03_rc_contract_check.py` PASS |
| QA-02 단일 런타임 | PASS | `tests/unit/test_architecture.py`: Agent Loop 생성은 `packages/common-engine` 안에만 있음, 제품 코드가 mock을 import하지 않음 |
| QA-03 Live 다단계 | PASS | `qa-evidence/qa03-live-ci.json`: NVIDIA `nemotron-3.5-super-vl-120b-a12b`로 여러 턴 기억 PASS, calc·word_count 다단계 3회 중 3회 성공. MCPilot을 쓰는 Live 시나리오는 비공개 저장소라 CI에서 못 돌려 UAT-06에서 확인 |
| QA-04 MCP 상호운용 | PASS (로컬) | MCPilot0001 @ `9ba9064`을 테스트 환경에서 빌드해 stdio와 Streamable HTTP로 도구 발견·호출. MCPilot0001이 비공개 저장소라 CI에서는 이 테스트를 건너뜀 |
| QA-05 동적 도구 목록 | PASS | E2E-05, 업스트림 S04 검사 |
| QA-06 중지·복구 | PASS | E2E-08, E2E-09, 계약 cancel 검사 |
| QA-07 세션 유지 | PASS | E2E-10 |
| QA-08 첨부·산출물 | PASS | E2E-06, E2E-07 |
| QA-09 파일·도구 권한 | PASS | E2E-11, 숨긴 도구 실행 거부, 꺼진 모듈 403, shell 프로필 로드 거부 |
| QA-10 비밀 보호 | PASS | 프로필 비밀 거부, 설정이 프로필 키를 덮지 못함, 응답·오류 마스킹, 토큰 없는 `/healthz`는 생존 여부만 |
| QA-11 데스크톱·모바일 UI | 엔지니어링 PASS, 실화면 DEFERRED TO PO UAT | UI 클라이언트 E2E PASS, 반응형 CSS 빌드 PASS. 이 환경에서는 브라우저 자동화 설치가 허용되지 않아 화면 확인은 못 함 → UAT-01, UAT-02, UAT-12 |
| QA-12 독립 패키징 | PASS | PKG-01~08 |
| QA-13 깨끗한 환경 실행 | PASS | PKG-06 (Python·Node·gcc 없는 ubuntu:24.04 컨테이너). 깨끗한 Windows 실기는 UAT-01 |
| QA-14 프로필 이식 | PASS | 내보내기·가져오기 왕복, 경로 탈출 zip 거부, 두 참조 프로필 |
| QA-15 업스트림 갱신 리허설 | PASS | `qa-evidence/qa15-upstream-update-rehearsal.json` (아래) |
| QA-16 자원 측정 | PASS (측정 완료) | 4장 |
| QA-17 계보 감사 | PASS | 5장 |
| QA-18 계약 버전 호환 | PASS | 1.0.0 프로필과 이벤트가 1.1.0 스키마에서 유효(단위 테스트) |

**QA-15 상세.** 실제 새 업스트림 버전은 없으므로 두 대체 방법을 모두 했고 구분해서 기록합니다.

- 대체 A (실제 업스트림 변화): 직전 호환 커밋 `v0.3.0-rc.2` (`35a09c1`)의 엔진 위에 현재 패치를 적용 → CLEAN. 두 커밋 사이 업스트림 변화는 2개 파일, +98/−32줄.
- 대체 B (합성 패치): 패치 범위 밖 변경은 CLEAN, 패치가 고치는 줄을 바꾼 합성 변경은 `agent.py`에서 CONFLICT로 감지. 리허설 후 저장소 변경 없음, `lineage verify` PASS(롤백 확인).
- 재현: `bash scripts/sync-upstream/rehearse-qa15.sh <QBPilot0001 클론> v0.3.0-rc.2 out.json`

**교차 검토(역할 분담).** Claude A 관점에서 B 영역(UI·백엔드 계약 일치, 상태 표시, 중지·오류, 데스크톱 수명주기, 설정·비밀, 패키징)을 계약 검사·UI 클라이언트 E2E·포터블 스모크로 확인했습니다. Claude B 관점에서 A 영역(런타임 API, MCP, 도구 실패 복구, 세션 복원, 권한, 독립 기동, 계보·신규 루프 여부)을 E2E·QA-01·QA-02·QA-17로 확인했습니다. 이 과정에서 고친 결함: Live 첫 실행에서 키만 등록하면 Provider가 하나도 잡히지 않던 문제(9장), 설정 잠금이 MCP 서버 추가·삭제에는 걸리지 않던 문제, 토큰이 있을 때 토큰 없이 `/healthz`가 설정 요약을 돌려주던 문제, Windows 체크아웃의 줄바꿈 때문에 계보 해시가 어긋나던 문제.

## 4. 자원 측정 (QA-16)

환경: GitHub `ubuntu-latest` 러너(Linux x86_64, 4 vCPU), frozen 헤드리스 번들, 결정적 mock Provider. 작업: `CALL calc {"expression": "6*7"}` 10회(도구 호출 1회 + 최종 답). 증거: `qa-evidence/qa16-benchmark-linux.json` (release-rc run 49500974730, rc.3 번들).

| 지표 | 값 |
|---|---|
| 시작 시간(`/healthz` 응답까지) | 0.99초 |
| 대기 메모리(RSS) | 109.1 MB |
| 실행 중 최대 메모리(RSS) | 142.1 MB |
| 작업 지연(중앙값 / p90 / 최대) | 0.279 / 0.280 / 0.623초 |
| 작업 성공률 | 10/10 |
| 헤드리스 번들(풀린 크기 / tar.gz) | 281.3 MB / 114.4 MB (rc.2 151.3 / 69.1, 늘어난 대부분은 동봉 Node.js) |
| Windows 포터블 zip / 헤드리스 zip | 79.3 MB / 76.5 MB (rc.2 45.4 / 42.6) |
| 오프라인 번들(Linux 휠만 / Windows 휠까지 넣은 Release 자산) / 웹 번들 | 97.5 MB / 127.6 MB / 0.3 MB |
| LLM 호출 수 | 측정 안 함: 엔진이 호출 수를 보고하지 않고, 추정하지 않음 |
| 토큰 (Live, Provider 보고값) | 아래 Live 표 |

**Live 실행 (Provider 실측).** 환경: GitHub `ubuntu-latest`, 소스 실행 백엔드, NVIDIA `https://integrate.api.nvidia.com/v1`, 모델 `nvidia/nemotron-3.5-super-vl-120b-a12b`. run 49500668490, beta `efc3489`. 토큰은 run.end의 Provider 보고값입니다.

| 작업 | 결과 | 시간 | 입력 / 출력 토큰 |
|---|---|---|---|
| 여러 턴 기억(두 번째 턴에 이름 답하기, 두 턴 합계 시간) | PASS | 2.11초 | 5,448 / 33 |
| calc·word_count 다단계 1회차 | PASS | 3.18초 | 10,972 / 246 |
| 다단계 2회차 | PASS | 2.77초 | 10,972 / 223 |
| 다단계 3회차 | PASS | 3.11초 | 10,972 / 232 |
| MCPilot 도구 호출("1250의 18%", `mcpilot_calculator_percentage`, 번들 런타임) | PASS | 3.67초 | 9,085 / 117 |

업스트림 비교: CHAI 원본은 데스크톱 RC 형태로만 배포돼 같은 조건의 비교 환경이 없어 생략했습니다(선택 항목). 지연은 mock 응답 기준이라 실제 모델 지연을 뜻하지 않습니다.

## 5. 계보 감사 (QA-17)

| 항목 | 결과 |
|---|---|
| 실행되는 Agent Runner | `chai_host/agent.py`의 Deep Agents `create_deep_agent` (원본 그대로, PyPI 0.7.46 고정) |
| 도구 실행·컨텍스트 관리·복구 | Deep Agents·LangGraph 미들웨어와 체크포인트(원본), MCP는 `langchain-mcp-adapters` 0.3.2 |
| 원본 파일 매핑 | `upstream/manifest.json` 6개 모듈 84개 파일(rc.3에서 MCPilot0001 44개 추가), 원본 blob 해시 일치 (`lineage.py verify` PASS, Linux·Windows CI 모두) |
| 로컬 패치 | common-engine 15개 중 4개 파일(191줄 패치, 모두 추가형), web-adapter 9개 중 2개, web-package 4개 중 2개, desktop-shell 10개 중 7개, desktop-package 2개 중 2개, mcpilot 44개 중 1개(MM-P01, Windows 권한 검사) |
| 어댑터 역할 | `apps/backend/micro_backend`: 수명주기, 프로필→환경 변환, 게이트웨이(모듈 가드·토큰·로고). 실행 계획·도구 선택 없음 |
| 중복 Agent Loop | 없음 (QA-02 가드) |
| Mock 런타임의 제품 유입 | 없음 (mock은 `tests/fixtures`에만, 제품 코드 import 0) |

AC-01~08 준수: 위반 없음. 엔진 수정은 모두 패치 파일로 추적되며, 업스트림 저장소는 읽기만 했습니다.

## 6. 배포 검증과 Deferred 항목

| ID | 결과 | 증거 |
|---|---|---|
| PKG-01 웹 빌드·런타임 연결 | PASS | CI 웹 빌드, `test_backend_serves_web_bundle`, 포터블 스모크 web_ui_served |
| PKG-02 Windows 포터블 빌드 | PASS | `qa-evidence/pkg02-smoke-windows-portable.json` (sidecar 기동·종료, 데이터 폴더 유지, 프로세스 수준) |
| PKG-03 Windows 헤드리스 CLI | PASS | `qa-evidence/pkg03-smoke-headless-windows.json` (풀린 zip에서 도구 실행·이벤트·프로필·info, PATH에 Node.js 없이 번들 MCPilot 도구 호출 225) |
| PKG-04 번들 구성·해시 | PASS | release-rc가 `CHECKSUMS.sha256` 생성 후 `sha256sum -c`로 확인 |
| PKG-05 오프라인 의존성 무결성 | PASS | `qa-evidence/pkg05-08-verify-offline.json`: 네트워크를 끈 상태에서 휠 87개 설치, npm 오프라인 빌드, 실행 |
| PKG-06 깨끗한 환경 실행 | PASS | `qa-evidence/pkg06-smoke-clean-container.json`: Python·Node·gcc 없는 ubuntu:24.04 |
| PKG-07 헤드리스 실행 | PASS | `qa-evidence/pkg07-smoke-headless-linux.json` (번들 MCPilot 도구 호출 포함) |
| PKG-08 외부 인터넷 의존성 | PASS | 네트워크 격리 상태 확인, 웹 번들에 외부 CDN·폰트·스크립트·fetch 없음 |
| PKG-09 실제 Windows GUI | DEFERRED TO PO UAT → UAT-01 | 아래 |
| PKG-10 사내 폐쇄망 설치 | DEFERRED TO PO UAT → UAT-13 | 아래 |
| PKG-11 Native IPC·OS 대화상자 | DEFERRED TO PO UAT → UAT-14 | 아래 |

**PKG-09 → UAT-01.** 미검증 사유: 이 개발 환경과 CI 러너에는 화면이 있는 Windows 데스크톱이 없고, CI 스모크는 프로세스 수준까지만 확인합니다. 환경: Windows 10/11 x64, WebView2 런타임. 절차: 포터블 zip 해시 확인 → 압축 해제 → `Micro Agent.exe` 실행 → 창이 뜨고 첫 화면 문구가 보이는지 → 질문 하나 보내기 → 창 닫기 → 작업 관리자에서 `micro-agent.exe`가 남지 않았는지 확인 → 다시 실행해 이전 대화가 기록에 있는지 확인. 예상: 창 표시, 답 스트리밍, 종료 시 sidecar 함께 종료, 기록 유지. 실패 기준: 창이 비거나 열리지 않음, 백엔드 연결 오류, 종료 후 sidecar 잔존, 기록 소실.

**PKG-10 → UAT-13.** 미검증 사유: 사내 폐쇄망과 내부 Provider는 이 환경에서 접근할 수 없습니다(인터넷 차단 상태 설치는 Linux 네임스페이스에서 PKG-05로 확인). 환경: 인터넷이 없는 사내 PC, Python 3.13, 내부 OpenAI 호환 엔드포인트. 절차: 사용 안내서 7장대로 오프라인 번들 설치 → 실행 → 설정에서 내부 Provider 입력 → 질문 → MCP 서버 하나 연결. 예상: 외부 다운로드 없이 설치, 내부 Provider로 답변. 실패 기준: 설치 중 외부 접속 시도나 실패, 웹 UI 리소스 누락, 내부 Provider 연결 불가.

**PKG-11 → UAT-14.** 미검증 사유: 파일 선택 대화상자, 다운로드 저장, 창 수명주기는 실제 데스크톱 세션이 있어야 합니다. 환경: UAT-01과 같음. 절차: 첨부 버튼으로 OS 파일 선택 → 파일 분석 질문 → 파일 생성 요청 후 승인 → 다운로드로 OS 저장 대화상자 → 창 최소화·복원·종료. 예상: 대화상자 정상 동작, 저장 파일 내용 일치, 수명주기 오류 없음. 실패 기준: 대화상자 미표시, 첨부·저장 실패, 종료 시 오류나 프로세스 잔존.

## 7. 잔여 결함과 알려진 제한

결함(엔지니어링 QA 시점): Critical 0, High 0, Medium 0. PO UAT 1차에서 나온 결함은 11장에 따로 적었습니다.

| 구분 | 내용 |
|---|---|
| 수정됨 | Live 첫 실행(run 49432927574)에서 키만 있으면 Provider가 잡히지 않아 400 오류. 참조 프로필에 키가 아닌 기본 주소·모델을 넣어 해결, rc.2로 올림 |
| 제한 | 실제 화면 검증(QA-11 화면, PKG-09~11)은 PO UAT로 이관. 이 환경에서 브라우저 자동화 설치가 허용되지 않음 |
| 수정됨 (rc.3) | MCPilot0001 로더가 Windows에서 모든 모듈을 거부하고 서버가 종료됨(release-rc run 49498091244). Node.js가 Windows 파일에 0o666 권한 비트를 보고해 그룹·기타 쓰기 검사에 걸림. 반입본에 패치 MM-P01(Windows에서만 그 검사 생략, 경로 비교는 대소문자 무시)을 넣고 POSIX 동작은 그대로 둠. 회귀 테스트 추가 |
| 해소 (rc.3) | MCPilot0001을 저장소에 넣어 MCP 상호운용 테스트와 MCPilot Live 시나리오가 CI에서 실행됨 |
| 제한 | 번들 크기 증가: Node.js 22를 동봉해 Windows 포터블 zip 45→79 MB, Linux 헤드리스 tar.gz 69→114 MB |
| 제한 | macOS 배포는 조건부 범위라 만들지 않음 |
| 제한 | 이 개발 환경에서 Git 태그 푸시가 거부되어 RC 태그는 아직 없음. Draft Release는 커밋 기준으로 생성됨 |
| Low | 실행 중에 설정 화면에서 모델이나 주소를 지우면 재시작 전까지 프로필 기본값이 돌아오지 않음. 재시작하면 기본값 적용 |
| 정리 | 이전 Draft `v1.0.0-rc.1`, `v1.0.0-rc.2`가 Releases에 남아 있음. 쓰지 않으며, PO가 지워도 됨 |
| Low | 업스트림 B0.3 S01 검사는 저장소 밖 데이터가 필요해 원본과 포팅 엔진 모두 실행 불가 |

## 8. PO UAT 체크리스트

모든 항목은 Draft Release의 번들로 진행합니다. 개발 환경이나 빌드는 필요 없습니다. 사용법은 `USER_AND_CUSTOMIZATION_GUIDE.md`.

| ID | 시나리오 | 절차 요약 | 통과 기준 |
|---|---|---|---|
| UAT-01 | Windows 데스크톱 실행 | 6장 PKG-09 절차 | 6장 예상 결과 |
| UAT-02 | 웹 접속·사용 | 헤드리스 `micro-agent serve` 후 PC와 휴대폰 폭 브라우저로 접속 | 화면 깨짐 없이 대화 가능 |
| UAT-03 | Provider 설정 | 설정에서 키만 입력 후 질문(주소·모델은 프로필 기본값), 이어서 사내 Base URL·모델로 바꿔 질문 | 두 경우 모두 답변 수신, 키가 화면에 평문으로 안 보임 |
| UAT-04 | 대화·스트리밍 | 일반 질문 두 개 | 글자가 이어서 표시, 두 번째 질문이 첫 문맥을 기억 |
| UAT-05 | 다단계 업무 | "1234*5678을 계산하고 결과 문장의 단어 수를 세 줘" | 도구 두 개 호출 후 맞는 답 |
| UAT-06 | MCPilot0001 연동 | 번들만으로(`MCPILOT_HOME`·Node.js 설치 없이) reference-mcp 프로필로 "What is 18% of 1250?" | MCP 도구 호출, 225 |
| UAT-07 | 첨부·산출물 | 문서 첨부 요약, 파일 생성 요청 후 승인·다운로드 | 요약 정확, 파일 내려받기 |
| UAT-08 | 기록·세션 복원 | 대화 후 앱 재시작, 기록에서 열기 | 이전 대화 그대로 |
| UAT-09 | 중지·오류 복구 | 긴 작업 중 중지, Provider 주소를 틀리게 바꿔 질문 후 되돌리기 | 즉시 중지, 오류 표시 후 정상 복귀 |
| UAT-10 | 프로필 변경 | 설정에서 reference-mcp로 전환(데스크톱은 앱을 종료했다가 다시 실행), 프로필 내보내기·가져오기 | 오류 없이 제목·로고·언어·도구가 바뀜 |
| UAT-11 | 권한 | reference-mcp에서 설정 변경 시도, 파일 쓰기 요청 | 설정 잠금, 허용 안 된 도구 차단 |
| UAT-12 | Compact UI 사용성 | 데스크톱·모바일 폭에서 30분 사용 | 불필요한 정보 없이 읽기 쉬움(주관 평가) |
| UAT-13 | 폐쇄망 설치·내부 Provider | 6장 PKG-10 절차 | 6장 예상 결과 |
| UAT-14 | Native IPC·OS 대화상자·수명주기 | 6장 PKG-11 절차 | 6장 예상 결과 |

## 9. Live 검증 기록

1. PO가 저장소 Actions Secret `NVIDIA_API_KEY`를 등록했습니다(2026-12-15). 키 값은 어디에도 출력하거나 저장하지 않았습니다.
2. 첫 실행(ci run 49432927574, beta `c169b77`): Live 2건 FAIL. 백엔드가 `nvidia (선택 가능: 없음)`으로 400을 돌려줬습니다. 원인은 키만 있고 주소·모델이 비어 있으면 엔진이 Provider를 등록하지 않는데, 참조 프로필에 기본 주소·모델이 없었던 것입니다. 사용자가 키만 넣어도 같은 문제가 나는 제품 결함이었습니다.
3. 수정: 두 참조 프로필에 비밀이 아닌 기본값(`https://integrate.api.nvidia.com/v1`, 업스트림이 실측에 쓴 `nvidia/nemotron-3.5-super-vl-120b-a12b`)을 넣었습니다. 환경변수, 설정 화면(settings.json), `.env` 값이 있으면 그쪽이 이깁니다. 회귀 테스트 2건 추가.
4. 재실행: run 49433515428, 49433865460, 49434347445 모두 Live 2건 PASS, 다단계 3/3. 최종 후보 코드 기준 증거는 run 49434347445 (`qa-evidence/qa03-live-ci.json`).
5. 교정이 생겨 WO §10.1에 따라 RC 번호를 1.0.0-rc.2로 올리고, release-rc 워크플로를 `live_status`에 PASS와 증거 위치를 넣어 다시 실행해 Draft `v1.0.0-rc.2`를 만들었습니다.
6. 사내 엔드포인트를 쓰려면 변수 `NVIDIA_BASE_URL`, `NVIDIA_MODEL`을 등록하거나 설정 화면에서 바꾸면 됩니다.
7. rc.3: MCPilot0001이 저장소에 들어와 `test_live_03`(MCPilot 도구 Live 호출)도 CI에서 돕니다. run 49497723017(beta `8fc73b2`), run 49500668490(beta `efc3489`) 모두 Live 3건 PASS. 최종 증거는 run 49500668490.

## 10. Final Closure

1. **선정 업스트림과 근거:** CHAI(QBPilot0001). 단일 프로세스 독립 기동, 공식 MCP 클라이언트, Windows 데스크톱 래퍼, 외부 게이트웨이 비의존으로 Hard Filter 통과. HDAI는 3개 항목 탈락. 가중 96 대 50 (`ARCHITECTURE_AND_UPSTREAM.md` 1장).
2. **원본 버전:** `HyangDan2/QBPilot0001` branch `wo-chai-b03-uat-hf02`, commit `3b0f9347131b2cc2a5ccae7eeec48a43d59de036`, `v0.3.0-rc.3`. MCP 서버는 `HyangDan2/MCPilot0001` branch `beta`, commit `9ba90647319e67d7449a2e151d1a296af944173a`(MIT). 두 저장소 모두 비공개이며, 같은 소유자 내부 재사용으로 공개 저장소인 이 제품에 소스를 반입했습니다.
3. **재사용과 신규 범위:** 재사용은 `chai_host` 엔진 호스트, Deep Agents·LangGraph·MCP 어댑터(고정 버전), CHAI 웹 어댑터, Tauri 셸. 신규는 계약 패키지, 프로필 관리자, 백엔드 어댑터(게이트웨이·CLI), Compact UI 화면, 패키징·검증 스크립트. 신규 Agent Loop 0.
4. **계보 감사:** PASS (5장).
5. **Architecture Contract:** AC-01~08 준수, 위반 없음.
6. **Gate 결과:** 00 PASS, 01 PASS, 02 PASS(Live 포함), 03 PASS, 04 PASS(PKG-09~11 Deferred), 05 PASS.
7. **실행한 테스트:** 로컬 pytest 77 passed / 3 skipped(Live), CI pytest 80 passed / 0 skipped(Live 3건 PASS 포함), 업스트림 검사 30/31(원본과 동일), release-rc 성공 (2장).
8. **MCPilot0001 상호운용:** stdio와 Streamable HTTP에서 발견·호출·목록 갱신 PASS, 번들 런타임으로 Live 모델 도구 호출 PASS(CI), Windows·Linux 번들 스모크에서 Node.js 없이 도구 호출 PASS. 실제 PC 확인은 UAT-06 재시험.
9. **단독 자원 측정:** 시작 0.99초, 대기 109 MB, 실행 중 142 MB, 지연 중앙값 0.28초(mock), 성공 10/10. Live 다단계 작업은 약 3초, 회당 약 11,200 토큰 (4장).
10. **업스트림 비교:** 같은 조건 환경이 없어 생략(선택 항목).
11. **독립·오프라인 배포:** PKG-01~08 PASS (6장).
12. **RC와 Asset 위치:** GitHub `HyangDan2/CDEPilot0002` Releases의 Draft `v1.0.0-rc.3` (prerelease, 공개 전환하지 않음, build commit `efc3489`). `RELEASE_MANIFEST.json` 상태는 READY FOR PO UAT, 정식 승격은 PO UAT 승인 후에만 가능하다고 적혀 있습니다. Draft 안의 보고서 사본은 rc.3 빌드 직전 판이라 rc.3 결과가 빠져 있고, 저장소의 이 문서가 최신입니다. 이 개발 환경에서는 태그 푸시가 거부되어, Draft는 beta 커밋을 대상으로 release-rc 워크플로가 만들었습니다. Git 태그 `v1.0.0-rc.3`는 PO가 Draft를 게시할 때 그 커밋에 생성됩니다. 포터블·헤드리스(Windows, Linux)·웹·오프라인 번들, `RELEASE_MANIFEST.json`, `CHECKSUMS.sha256`, `DEPENDENCY_LICENSE_INVENTORY.json`, QA 증거, 이 보고서 사본.
13. **잔여 결함·미검증:** 엔지니어링 QA 기준 Critical·High·Medium 0, Low 1. PO UAT 1차 결함 3건은 rc.3에서 수정, PO 재시험 필요. 미검증은 실화면 항목(Deferred)과 UAT-06, 07, 10 재시험, UAT-12 화면 재설계(PO 승인 대기) (7장, 11장).
14. **Physical UAT Deferred:** PKG-09→UAT-01, PKG-10→UAT-13, PKG-11→UAT-14 (6장).
15. **PO UAT 절차:** 8장. Live 검증 기록은 9장.
16. **후속 제품 파생:** 엔진은 그대로 두고 프로필 폴더(설정, 시스템 프롬프트, 로고, MCP 프리셋, 도구 허용 목록)만 새로 만들어 검증 후 배포합니다. 절차는 `USER_AND_CUSTOMIZATION_GUIDE.md` 6장.

## 11. PO UAT 1차 리뷰 결과 (rc.2, 2026-12-15)

대상: Draft `v1.0.0-rc.2`의 `MicroAgent-1.0.0-rc.2-windows-x64-portable.zip`, PO의 Windows PC. 아래 내용은 PO가 직접 보고한 것과 그 보고를 바탕으로 한 원인 분석입니다. 이 리뷰에서 제품 코드와 Draft는 바꾸지 않았습니다.

**판정: rc.2 불합격, rc.3 필요.** 필수 시나리오 UAT-10(프로필 변경)이 데스크톱에서 오류로 막힙니다. UAT-06(MCPilot 연동)은 MCPilot0001이 없는 폴더로 진행돼 유효한 시험이 아니었고, 재시험이 필요합니다. 나머지 UAT 9개는 PO 확인 PASS입니다. 정식 릴리스 승격은 하지 않습니다.

| 결과 | UAT |
|---|---|
| PASS (PO 확인) | 02, 03, 04, 05, 08, 09, 11, 13, 14 (9개), 01은 실행·화면까지 확인 |
| FAIL | 07 첨부(reference-mcp), 10 프로필 변경(IPC), 12 Compact UI 디자인 |
| 무효, 재시험 필요 | 06 MCPilot 연동 (환경 미준비) |
| 남은 확인 | 01 종료 후 프로세스 잔존, 07 general 프로필 재확인 |

### 11.1 PO가 확인한 것

| 항목 | 결과 | 근거 |
|---|---|---|
| 번들 받기 | 확인 | 포터블 zip은 Draft 페이지 아래 Assets에서 "Show all 24 assets"를 눌러야 보임. Draft는 저장소 쓰기 권한이 있는 계정으로 로그인해야 보임 |
| UAT-01 앱 실행과 화면 | 실행·화면 표시 확인 | PO가 채팅 화면, 설정, 프로필 전환, 첨부를 써 본 보고로 판단. 종료 후 프로세스 잔존과 재실행 시 기록 유지는 보고 없음 |
| UAT-10 프로필 변경 | **FAIL** | 프로필을 고르면 "chai restart backend IPC 실패" |
| UAT-06 MCPilot 연동 | 무효, 재시험 필요 | "MCP는 안 됨"으로 보고됐으나, PO 확인 결과 MCPilot0001이 없는 폴더로 진행함(환경 미준비). 제품 결함 판단 근거 아님. 재시험 절차는 11.2a |
| UAT-07 첨부 분석 | FAIL(reference-mcp) | 텍스트 첨부를 읽지 못함(11.2의 3번) |
| UAT-12 Compact UI 사용성 | **FAIL(디자인)** | 사용자 입력이 말풍선으로 나오는 모양이 보기 좋지 않음, 도구 호출 표시 방식도 바꿔야 함. HDAI 화면을 참고해 바꾸자는 PO 의견 |
| UAT-02 웹 접속 | PASS | PO 보고("나머지는 OK"), headless `micro-agent serve` 후 PC·휴대폰 폭 브라우저 |
| UAT-03 Provider 설정 | PASS | PO 보고, 키만 넣은 경우와 주소·모델 변경 |
| UAT-04 대화·스트리밍 | PASS | PO 보고 |
| UAT-05 다단계 업무 | PASS | PO 보고, 도구 두 개 호출 후 맞는 답 |
| UAT-08 기록·세션 복원 | PASS | PO 보고, 앱 재시작 후 기록 열림 |
| UAT-09 중지·오류 복구 | PASS | PO 보고 |
| UAT-11 권한 | PASS | PO 보고, reference-mcp 설정 잠김과 도구 차단 |
| UAT-13 폐쇄망 설치 | PASS | PO 보고, 오프라인 설치 후 내부 Provider 응답 |
| UAT-14 OS 대화상자·수명주기 | PASS | PO 보고, 첨부 선택·저장 창·최소화·복원·종료 |

PASS 항목은 PO가 통과 기준 목록을 보고 "나머지는 OK"라고 한 보고를 근거로 합니다. 항목별 화면이나 로그 증적은 받지 않았습니다.

### 11.2 결함과 원인

| No | 내용 | 심각도 | 원인 | 우회 | rc.3 수정안 |
|---|---|---|---|---|---|
| 1 | 데스크톱에서 프로필을 바꾸면 "chai restart backend IPC 실패" | High (UAT-10 차단) | 설정 화면(`apps/web/src/micro/Settings.tsx`)이 프로필 선택 뒤 `chai_restart_backend`를 부름. 업스트림 CHAI 셸은 이 명령을 오류 복구 화면에서만 허용(FIX-05)해 일반 화면 호출을 `ipc_origin_denied`로 거부. CI에 실화면이 없어 잡지 못함 | 선택은 오류 전에 이미 저장됨. 앱을 완전히 껐다 켜면 적용 | 데스크톱에서는 재시작 명령을 부르지 않고 "앱을 다시 시작하면 적용됩니다"로 안내. 셸의 보안 경계는 그대로 둠 |
| 2 | reference-mcp에서 "mcp server 'mcpilot' skipped: a ${VAR} it references is not set" | 결함 아님(사용성 Medium) | `MCPILOT_HOME`이 없을 때의 정상 동작. 이 값은 시작 시 OS 환경변수에서만 읽고, exe 옆 `.env`나 설정 화면으로는 들어가지 않음(reference-mcp는 설정도 잠김). general 프로필은 MCP를 쓰지 않아 영향 없음 | 시작 메뉴 "시스템 환경 변수 편집" → 사용자 변수 `MCPILOT_HOME` = MCPilot0001 폴더 → 앱 재실행. Node.js 필요, MCPilot0001 `9ba9064`을 `npm ci && npm run build`로 빌드(`apps/server/dist/main.js`) | exe 옆 `.env`에서도 `MCPILOT_HOME`을 읽게 하고, 안내서에 Windows 절차 추가 |
| 3 | reference-mcp에서 텍스트 첨부를 못 읽음 | Medium | 텍스트 첨부는 `/uploads/`에 넣고 `read_file`로 읽는 구조인데, reference-mcp의 도구 허용 목록에 `read_file`이 없음. 이미지 첨부는 메시지에 바로 실려 정상. general은 `read_file` 허용 | general 프로필에서 첨부 사용 | reference-mcp 허용 목록에 `read_file`(읽기 전용) 추가 |

참고: 첨부 형식은 원래부터 이미지(png, jpeg, webp, gif)와 텍스트(txt, md, csv, json)만 받습니다. PDF·Word는 업스트림과 같은 정책으로 거부합니다.

### 11.2a UAT-06 재시험 준비 (rc.2 기준)

rc.3부터는 MCPilot0001과 Node.js가 번들에 들어 있어 아래 준비가 필요 없습니다. 재시험 절차는 11.6입니다. 아래는 rc.2 기록입니다.

PO 확인 결과 2차 진행 때는 MCPilot0001이 없는 폴더를 썼습니다(아래 3번). 재시험 전에 아래를 순서대로 맞춥니다.

1. `MCPILOT_HOME`을 OS 사용자 환경변수로 넣지 않음. exe 옆 `.env`와 설정 화면으로는 들어가지 않습니다(11.2의 2번). 앱 화면에 "mcp server 'mcpilot' skipped" 경고가 다시 나오면 이 경우입니다.
2. 환경변수를 넣은 뒤 앱을 완전히 종료하고 다시 켜지 않음. 값은 시작 시에만 읽습니다.
3. `MCPILOT_HOME`이 가리키는 폴더에 `apps/server/dist/main.js`가 없음. MCPilot0001 `9ba9064`을 `npm ci && npm run build`로 빌드해야 생기고, 값은 저장소 최상위 폴더여야 합니다.
4. Node.js가 PATH에 없음. 서버를 `node`로 실행합니다.
5. 프로필이 general로 돼 있음. general은 MCP를 쓰지 않습니다. 프로필 전환은 결함 1 때문에 앱 재시작 후에 적용됩니다.
6. 위가 모두 맞는데도 실패하면 제품 결함입니다. MCPilot 연동은 CI에서 Live 모델로 확인하지 못했습니다(저장소 비공개). 앱 로그(데이터 폴더의 로그)의 MCP 관련 줄이 있으면 원인을 좁힐 수 있습니다.

### 11.3 화면 개선 요청 (PO 의견, 승인 필요)

| 항목 | PO 의견 | 제안 |
|---|---|---|
| 사용자 입력 표시 | 말풍선 모양이 보기 좋지 않음 | HDAI 프런트엔드의 메시지 표시 방식을 참고해 사용자 입력 표시를 다시 설계 |
| 도구 호출 표시 | 표시 방식을 바꿔야 함 | HDAI의 도구 실행 표시를 참고해 다시 설계. WO의 UI 원칙(단일행 간결 표시)은 유지 |

진행 방식 제안: HDAI 저장소(AGPilot0005, AGPilot0017)의 프런트엔드를 읽기 전용으로 조사해, 코드를 가져오면 `upstream/manifest.json`에 출처와 패치를 기록하고(AC-02, AC-08), 모양만 참고하면 그렇게 적습니다. 엔진과 계약은 바꾸지 않습니다. 화면 범위가 RC 수정보다 커지므로 rc.3에 넣을지 PO 결정이 필요합니다.

### 11.4 남은 UAT

2차 진행(2026-12-15)으로 UAT-02, 03, 04, 05, 08, 09, 11, 13, 14는 PASS 보고를 받았습니다. 남은 확인은 rc.3 번들로 하는 UAT-06, 07, 10 재시험, UAT-01의 종료 후 프로세스 잔존, UAT-12 화면 재설계 결정입니다(11.6).

### 11.5 rc.3 제안 범위

1. 결함 1: 데스크톱 프로필 전환을 재시작 안내로 변경(필수).
2. 결함 3: reference-mcp에 `read_file` 추가.
3. 결함 2: `MCPILOT_HOME`을 exe 옆 `.env`에서도 읽기, 안내서에 Windows 절차 추가.
4. 화면 개선(PO 승인 시): HDAI를 참고한 사용자 입력 표시와 도구 호출 표시.
5. UAT-06: 2차 실패는 환경 미준비. 3번(`.env`에서 `MCPILOT_HOME` 읽기)과 안내서 보완 후 재시험.
6. 위 수정 뒤 CI·Live 테스트·release-rc를 다시 돌려 Draft `v1.0.0-rc.3` 생성, UAT-06, 07, 10, 12는 PO가 다시 확인.

rc.3를 언제 만들지는 PO 결정 사항입니다.

### 11.6 rc.3 반영 결과 (2026-12-15)

PO 지시("업스트림으로 땡겨서 스탠드얼론으로 되게 빌드, MicroAgent 실행하면 되게")에 따라 만든 Draft `v1.0.0-rc.3`(beta `efc3489`)입니다. 화면 재설계(4번)는 PO 승인 전이라 넣지 않았습니다.

| No | 내용 | rc.3 변경 | 확인 |
|---|---|---|---|
| 1 | 데스크톱 프로필 전환 IPC 오류 | 재시작 명령을 부르지 않고 "앱을 종료했다가 다시 실행하면 적용됩니다"로 안내. 셸 보안 경계는 그대로 | 웹 타입검사·빌드, CI. 실화면은 UAT-10 재시험 |
| 2 | MCP 서버 skipped (`MCPILOT_HOME` 없음) | MCPilot0001 `9ba9064` 소스를 `packages/mcpilot`에 반입하고 배포 때 단일 파일로 빌드해 번들 `runtime/mcpilot`에 넣음. Node.js 22.24.0(해시 고정)도 `runtime/node`에 동봉. reference-mcp는 이 둘을 기본값으로 씀. `MCPILOT_HOME`은 환경변수·설정·exe 옆 `.env` 순으로 덮어쓸 수 있음 | Windows·Linux 번들 스모크에서 `MCPILOT_HOME`과 PATH의 Node.js를 지운 채 도구 호출 225, CI Live MCPilot PASS |
| 3 | reference-mcp 텍스트 첨부 못 읽음 | 첨부가 켜진 프로필은 `read_file`(읽기 전용)만 허용, 쓰기·삭제는 계속 차단 | 단위 테스트, CI |
| 추가 | Windows 번들에서 MCPilot 서버 종료 | 반입본 로더 패치 MM-P01(7장) | release-rc run 49500974730 Windows 스모크 PASS |

계보: MCPilot0001도 CHAI(QBPilot0001)와 같은 방식으로 원본 해시와 패치를 `upstream/manifest.json`, `upstream/patches/mcpilot.patch`에 기록했습니다(44개 파일 중 1개 패치). 업스트림 저장소 자체는 읽기만 했습니다. MCPilot0001은 비공개 저장소지만 MIT 라이선스이고, 반입본은 이 공개 저장소와 공개 Draft 자산에 들어갑니다. 번들한 npm 패키지 78개와 Node.js 라이선스는 `DEPENDENCY_LICENSE_INVENTORY.json`과 번들의 `THIRD_PARTY_NOTICES.txt`에 있습니다(강한 copyleft 0).

**PO 재시험 요청 (rc.3 Windows 포터블 zip):**

1. UAT-06: 새 폴더에 압축을 풀고 `MCPILOT_HOME` 사용자 환경변수가 있으면 지운 뒤 실행, reference-mcp 프로필로 "What is 18% of 1250?". MCP 도구 호출과 225가 나오면 PASS.
2. UAT-10: 설정에서 reference-mcp 선택 시 오류 없이 재실행 안내가 나오고, 앱을 종료했다가 다시 실행하면 제목·도구가 바뀌면 PASS.
3. UAT-07: reference-mcp와 general에서 txt 또는 md 첨부 요약.
4. UAT-01 남은 확인: 앱 종료 후 작업 관리자에 `micro-agent.exe`와 `node.exe`가 남지 않는지.
5. UAT-12: HDAI 참고 화면 재설계를 진행할지 PO 결정. 결정 전까지 FAIL 유지.

## 12. HF01 핫픽스: rc.3 MCP·IPC 오류 (WO-MA-R10-UAT-HF01, rc.4)

PO 재시험 결과(2026-12-15): "실제로 MCP, IPC 에러가 터짐, 1, 7번은 OK". 오류 화면이나 로그는 함께 오지 않아, GitHub Windows 러너에서 실제 rc.3 포터블 zip을 공백·한글이 든 폴더에 풀어 같은 상황을 다시 만들었습니다. 근거: `qa-evidence/hf01-native-windows.json`.

**판정: READY FOR PO UAT (rc.4).** MCP는 실제 Windows 번들에서 원인을 재현하고 고쳤습니다. IPC는 **ENGINEERING VERIFIED / NATIVE UAT NOT VERIFIED**입니다. 창 안쪽(WebView2)을 외부에서 관찰할 수 없어 PO 실기 확인이 필요합니다.

### 12.1 rc.3 실패 원인 (Phase 00)

| 증상 | 재현 | 원인 |
|---|---|---|
| MCP 화면에 서버·도구가 안 보임 | reference-mcp, 채팅 전 `/v1/mcp`: 등록은 정상, 상태 `{}`·도구 `[]` | 엔진이 첫 채팅 때 에이전트를 만들면서만 MCP에 연결. 새로고침도 캐시만 지움 |
| 예전 설정에서 MCP 실패 | `MCPILOT_HOME`이 없는 폴더를 가리킴 → 도구 호출 없음, 오류 "ExceptionGroup…" | 환경변수가 번들 경로보다 앞서고, 경로 오류가 그대로 묻힘 |
| rc.2 데이터로 올린 뒤 401 | 설정에 키 저장됨, Provider는 "not set", 실행 401 | 비어 있는 환경변수 하나가 설정에 저장한 키를 가림 |
| IPC 오류 | 러너에서 재현 못 함 | rc.3 웹 화면은 데스크톱 명령을 부르지 않음. IPC는 백엔드가 죽었을 때 뜨는 셸 복구 화면에만 있음. 원인 미확정 |

정상 경로는 rc.3에서도 동작했습니다: 실제 번들의 Node.js와 MCPilot으로 `mcpilot_calculator_percentage` 호출, 결과 `{"amount":225}`. 창을 닫으면 6개 시나리오 모두 남는 자식 프로세스가 없었습니다.

창 내부 관찰: `WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS`와 WebView2 정책(`AdditionalBrowserArguments`) 둘 다 이 셸의 WebView2에 적용되지 않아 CDP 연결이 안 됐습니다(브라우저 프로세스 명령줄로 확인). 그래서 창 안 IPC 허용·거부, 복구 화면, MCP 탭 화면은 러너에서 보지 못했고, 성공이나 실패로 세지 않았습니다.

### 12.2 rc.4 변경

| 항목 | 내용 | 위치 |
|---|---|---|
| FIX-01 CHAI IPC 수정 이식 | **BLOCKED.** QBPilot0001 HF03/HF04에는 Windows 실기에서 검증된 IPC 수정이 없음(HF04는 진단 전용 기능, 실기 ACL 증거 NOT-RUN). 이식한 파일 0, 셸 보안 경계(ACL, Origin Guard, 복구·기능 명령 분리) 변경 없음 | - |
| FIX-02 준비 상태 | 시작 시 HTTP와 실제 데스크톱 명령 1개(`chai_backend_info`)를 채팅과 무관하게 한 번 확인. `IPC_READY` / `BACKEND_UNAVAILABLE` / `RECOVERY_REQUIRED`와 실패 계층(`tauri_acl`, `origin_guard`, `backend_unavailable`, `native_invoke`, `http`)을 화면 빨간 줄과 설정 > 정보 "상태"에 표시. 재시도·대기·강제 재시작 없음 | `apps/web/src/micro/readiness.ts` |
| FIX-03 채팅 전 MCP | 기동 직후 공식 어댑터 세션으로 initialize와 tools/list만 수행(LLM·키 불필요). 서버별 상태·이유·서버 정보·입출력 스키마, 에이전트 허용 여부. `POST /v1/mcp/probe`, 새로고침이 실제로 재확인. 런타임·레지스트리 추가 없음 | 패치 MA-P06 |
| FIX-04 MCP 탭 | 설정에 MCP 탭. 상태, 서버, 번들 MCPilot, 도구와 스키마, 다시 확인, 실패 이유. 꺼짐과 실패를 구분, 잠긴 프로필은 보기 전용. general 프로필은 MCP 꺼짐 그대로(기본 권한 확대 없음) | `apps/web/src/micro/Mcp.tsx` |
| FIX-05 번들 런타임 | 쓸 수 없는 `MCPILOT_HOME`·`MICRO_NODE`는 번들 것으로 대체하고 무시한 값과 출처를 경고로 표시. 빈 환경변수가 저장한 키를 가리지 않음. MCPilot0001 원본 변경 없음 | `micro_backend/app.py`, 패치 MA-P07 |
| FIX-06 수명주기 | 변경 없음. 아래 실기 결과로 확인 | - |

엔진 반입본 패치는 MA-P01~07, 계보 검증 PASS(84개 파일).

### 12.3 rc.4 검증

| 게이트 | 결과 | 근거 |
|---|---|---|
| HF-01 실패 증적 | PASS(환경 제한 명시) | PO 로그 없음. 러너 재현 3회, 위 12.1 |
| HF-02 첫 채팅 전 IPC | ENGINEERING VERIFIED / NATIVE UAT NOT VERIFIED | 준비 상태 코드·빌드. 창 안 호출은 PO 확인 |
| HF-03 Provider 없이 MCP 확인 | PASS | Windows rc.4, 키 없음: 채팅 전 probe ok, MCPilot0001 0.1.0-alpha. 통합 테스트 |
| HF-04/05 새 폴더·기존 설정 | PASS | Windows rc.4 s1·s2·s5b |
| HF-06/07 번들 Node·MCPilot, stdio | PASS | Windows rc.4 레지스트리가 번들 경로, initialize·tools/list ok |
| HF-08 Streamable HTTP | PASS | 통합 테스트 |
| HF-09 실제 도구 호출 | PASS | Windows rc.4: `mcpilot_calculator_percentage`(1250, 18) → `{"amount":225}`. CI Live run 49546357814 |
| HF-10 새로고침·재연결 | PASS | 통합 테스트(새로고침이 실제 재확인). 서버가 보내는 목록 변경 알림은 연결을 유지하지 않는 구조라 받지 않고, 다시 확인으로 대신함 |
| HF-11 프로필 정책 | PASS | general 403(꺼짐), reference-mcp 허용 목록. 통합 테스트 |
| HF-12 IPC 허용·거부 | ENGINEERING VERIFIED / NATIVE UAT NOT VERIFIED | capability·Origin Guard 변경 없음(rc.3과 동일) |
| HF-13 백엔드 재시작·Origin | ENGINEERING VERIFIED / NATIVE UAT NOT VERIFIED | 사이드카 강제 종료 후 셸은 살아 있고 사용자 조치 없이 새로 띄우지 않음. 복구 화면 동작은 PO 확인 |
| HF-14/15 첨부·세션 | PASS | E2E-06/07/10 |
| HF-16 자식 프로세스 정리 | PASS | Windows rc.3·rc.4 각 6개 시나리오, 창 닫은 뒤 남은 프로세스 0 |
| HF-17 계보 | PASS | `lineage.py verify` |
| HF-18 Windows 포터블 빌드 | PASS | release-rc run 49546787259 |
| HF-19 실제 WebView2 MCP 화면 | DEFERRED TO PO UAT | CDP 불가 |
| HF-20 네이티브 대화상자 | DEFERRED TO PO UAT | 러너 실화면 없음 |

전체 테스트 84개 통과(CI run 49546357814, Live 3/3 포함). Draft `v1.0.0-rc.4`(id 483251355, 빌드 `bb58c09`, 24개 파일, 상태 READY FOR PO UAT). rc.1~rc.3 Draft는 되돌릴 후보로 그대로 둡니다. UAT-12(화면 재설계)는 이번 범위가 아니며 FAIL 그대로입니다.

### 12.4 PO 재시험 (rc.4 Windows 포터블 zip)

1. HF01: 새 폴더에 압축을 풀고 실행.
2. HF02: 채팅하지 않고 설정 > MCP. general이면 "꺼짐" 안내, reference-mcp로 바꾸고 다시 실행.
3. HF03: MCP 탭에 mcpilot "연결됨"과 도구 6개.
4. HF04: "What is 18% of 1250?" → 도구 호출 표시와 225.
5. HF05: MCP 탭 "다시 확인".
6. HF06: general ↔ reference-mcp 전환 후 다시 실행.
7. HF07: 첨부 추가와 결과 파일 저장(general).
8. HF08: rc.3 폴더의 `data`를 rc.4 폴더로 복사해 실행, 4번 반복.
9. HF09: 창을 닫은 뒤 작업 관리자에 `micro-agent.exe`, `node.exe`가 남지 않는지.

화면 위에 빨간 줄이 뜨거나 IPC 오류가 나면 그 문구와 설정 > 정보의 "상태" 줄을 캡처해 주세요. 실패한 계층(`tauri_acl`, `origin_guard` 등)이 나옵니다.

## 13. macOS 빌드 (rc.4, 2026-12-15)

PO 요청("macOS로도 빌드 해주라")으로 rc.4 Draft에 macOS 데스크톱 앱을 추가했습니다. Windows 포터블과 같은 구성입니다: 동결 백엔드, 웹 UI, MCPilot0001, Node.js v22.24.0(SHA-256 고정)이 앱 안에 들어 있어 따로 설치할 것이 없습니다. 제품 코드는 바꾸지 않았고 빌드·패키징만 추가했습니다(`release-macos.yml`, `package.py macos`, `tauri.macos.conf.json`, `fetch-node.py` darwin). 앞으로의 RC는 `release-rc.yml`이 macOS도 함께 만듭니다.

**서명:** Apple Developer ID 서명과 공증이 없고 임시(ad-hoc) 서명만 있습니다. 내려받은 앱은 처음 한 번 `xattr -dr com.apple.quarantine "/Applications/Micro Agent.app"` 또는 시스템 설정의 "그래도 열기"가 필요합니다(D02 2.1a). 정식 서명은 유료 Apple Developer Program 가입이 필요해 이번 범위에서 하지 않았습니다.

**Draft 첨부:** 기존 Windows·Linux 파일은 다시 만들지 않았고 그대로입니다(Windows 포터블 SHA-256 `0e579dbd…` 동일). macOS 파일과 `CHECKSUMS.sha256`, `RELEASE_MANIFEST.json`(`additional_builds`에 macOS 빌드 커밋 기록)만 추가·갱신했습니다.

| 항목 | Intel (x64) | Apple silicon (arm64) |
|---|---|---|
| 빌드·임시 서명·`codesign --verify --deep --strict` | PASS | PASS (Mach-O arm64) |
| Gatekeeper `spctl` | 거부(서명 없는 빌드라 예상대로) | 거부(예상대로) |
| 헤드리스 번들 스모크(스크립트 Mock Provider) | PASS | PASS |
| m1 새 데이터, 기본 프로필: 앱 실행, 백엔드 기동, healthz | PASS | PASS |
| m2 reference-mcp, 키 없음, 채팅 전: MCPilot 연결, 도구 6개 | PASS | PASS |
| m3 키 있음: `mcpilot_calculator_percentage` 실제 호출 → 225 | PASS | PASS |
| m4 없는 `MCPILOT_HOME`: 번들 MCPilot 사용 → 225 | PASS | PASS |
| 종료(AppleScript 종료, SIGTERM) 후 남은 프로세스 | 4개 시나리오 모두 0 | 4개 시나리오 모두 0 |

근거: GitHub macOS 러너(macOS 15.8.3)에서 실제 `.app` 실행 파일을 띄워 앱이 직접 띄운 백엔드에 HTTP로 확인했습니다(`native-check-macos-*.txt`). Intel은 release-macos run 49573400989(beta `c29c28f`, macOS 15.8.3), Apple silicon은 run 49761865140(beta `00ea406`, macOS 26 arm64 러너)입니다. 창 안의 WKWebView 화면과 Tauri IPC는 러너에서 볼 수 없어 PO 실기 확인 항목입니다(Windows와 같은 처리).

점검 중 확인한 사항: 앱 경로 중간에 심볼릭 링크가 있으면 Tauri 보안 검사로 실행되지 않습니다(`/var/...` 임시 폴더에서 재현). 응용 프로그램 폴더나 다운로드 폴더처럼 링크가 없는 경로에서는 정상입니다. D02 문제 해결에 적었습니다.

### 13.1 Apple silicon 빌드

**2026-12-16 Draft에 추가 (PASS).** 12-15에는 GitHub의 Apple silicon 러너가 배정되지 않아 여러 번 자동 취소됐습니다("not acquired by Runner … capacity constraints"). 12-16 재시도(release-macos run 49761865140, `arch=arm64`, `attach_to_draft=true`)에서 러너가 배정됐고, Intel과 같은 점검을 모두 통과한 뒤에만 Draft에 붙었습니다(`MicroAgent-1.0.0-rc.4-macos-arm64.zip`, SHA-256 `efa8537e…`, 헤드리스 `darwin-arm64`, `native-check-macos-arm64.txt`). 이미 첨부된 Windows·Linux·Intel 파일은 바뀌지 않았습니다.

GitHub 러너가 없을 때를 위해 사용자 Mac에서 같은 빌드와 점검을 돌리는 `scripts/release/build-macos-local.sh`를 beta에 추가했습니다.

### 13.2 PO macOS 확인 (Mac에서)

1. 맞는 zip(`macos-arm64` 또는 `macos-x64`)을 풀어 `Micro Agent.app`을 응용 프로그램 폴더로 옮기고 위 `xattr` 명령 실행.
2. 앱 실행 → 창이 뜨고 화면 위 빨간 줄이 없는지, 설정 > 정보 "상태"가 `IPC_READY`인지.
3. 설정에서 키 입력, 프로필 reference-mcp 선택 후 앱 종료·재실행.
4. 채팅 없이 MCP 탭: mcpilot 연결됨, 도구 6개.
5. "What is 18% of 1250?" → 도구 호출 표시와 225.
6. 첨부 추가와 결과 저장(general), 폴더 열기.
7. Cmd+Q로 종료 후 활동 모니터에서 `micro-agent`, `node`가 남지 않는지.

## 14. rc.5: MCP 실패 원인을 앱 화면에 표시 (WO-MA-R10-MCP-P0-DIAG-01 RC5 최소 수정, 2026-12-16)

PO 결정("rc5로 좀", 폐쇄망 반입 후 진단 스크립트 실행이 어려움)에 따라 진단 제안서의 최소 수정을 rc.5에 넣었습니다. 목표는 폐쇄망 PC에서 앱만 실행해도 설정 > MCP 화면에서 원인을 판정하는 것입니다. 폐쇄망 장애의 근본 원인 자체는 아직 UNKNOWN이며, rc.5 화면 캡처로 판정합니다.

### 14.1 변경

| 제안 | 반영 | 내용 |
|---|---|---|
| P1 (H06) | 엔진 패치 MA-P08 | stdio 서버 probe가 실패하면 같은 명령(SDK 기본 환경, 같은 인자·cwd, stdin 열어 둠)으로 한 번 단독 실행해 6초 안의 종료 코드, `Fatal:` 코드, stderr 끝부분, 실행 거부 오류, Node 버전을 `probe.diagnosis`에 담고 오류 문구 끝에 요약을 붙임. 예: `McpError: Connection closed (server exit 78, Fatal: INVALID_ARTIFACT_HASH)` |
| P2-A (H02) | 백엔드 | 쓸 수 있는 `MCPILOT_HOME`·`MICRO_NODE`가 번들 대신 쓰일 때도 값과 출처를 경고로 표시 |
| P2-B | 제외 | 실패 시 번들로 자동 재시도는 동작 변경이라 넣지 않음(PO 결정 사항으로 남김) |
| P3 | 백엔드 | 시작 시 번들 MCPilot 모듈의 manifest 해시, 모듈 폴더, entry, license 존재 확인. 빠지거나 바뀌면 빠진 항목과 가장 긴 경로 길이를 경고로 표시 |
| P4 | 문서 | 짧은 로컬 경로(`C:\MicroAgent`)에 압축 해제 안내, 원인 코드별 조치 표(D02 4장, 8장) |
| 화면 | 웹 UI | 실패한 서버 아래에 "원인 정보"(종료 코드, Fatal, Node 버전, stderr)와 쉬운 안내 문구 |

제외 유지: 경로·해시·링크 보안 검사 삭제나 완화 없음. MCPilot0001 FROZEN 업스트림 코드 변경 없음. 진단 실행은 그 프로세스 하나만 시작하고 그 PID만 종료합니다.

### 14.2 검증

| 항목 | 결과 | 근거 |
|---|---|---|
| 단위 시험(종료 코드·Fatal, env·cwd 전달, 떠 있는 서버 종료, 실행 거부, Node 버전, probe 오류 문구, 번들 점검 3건) | PASS 10/10 | `tests/unit/test_mcp_diagnosis.py` |
| 리눅스 통합: 모듈 파일 하나 지운 MCPilot → 실제 백엔드 API → 설정 > MCP 컴포넌트 렌더링 | PASS: API 오류 끝 `(server exit 78, Fatal: INVALID_ARTIFACT_HASH)`, 렌더링에 `fatal: INVALID_ARTIFACT_HASH`, `exit_code: 78`, Node 버전, 안내 문구 | `test_broken_mcpilot_module_cause_reaches_settings_screen` |
| 전체 회귀(unit+integration), 계보 감사, 웹 빌드 | PASS | ci run 49789309979 |
| rc.5 Draft 빌드(Windows x64, Linux, macOS arm64·x64, 헤드리스, 오프라인) | PASS, 파일 33개 | release-rc run 49789911853 (`feat/r10-rc5-mcp-visibility` 63c9703) |
| Windows 실기(GitHub Windows 러너, 수정 없는 `MicroAgent.exe`, 공백·한글 경로) s1~s5b 회귀 | PASS: MCP 연결, 도구 목록, "What is 18% of 1250?" → `mcpilot_calculator_percentage` → 225 (s3, s4 없는 MCPILOT_HOME, s5b rc.4→rc.5 업그레이드), 종료 후 남은 프로세스 0 | native-diag run 49793227919 |
| Windows 실기 s6: rc.5 번들에서 calculator 모듈 `index.mjs` 삭제 | PASS(API): 앱이 띄운 백엔드의 `/v1/mcp`에 `McpError: Connection closed (server exit 78, Fatal: INVALID_ARTIFACT_HASH)`, diagnosis `exit_code 78`, Node v22.24.0 | 같은 run, `[direct /v1/mcp]` 로그 |
| Windows 실기 화면 캡처 | 미검증: 러너에서 WebView2 원격 디버깅이 켜지지 않아(모든 시나리오 `webview_cdp_flag: false`) 창 안 화면을 읽지 못함. 같은 API 응답을 같은 컴포넌트로 렌더링한 결과는 위 리눅스 통합 시험으로 확인 | PO 실기 확인 항목 |

### 14.3 PO 확인 (폐쇄망 PC)

1. rc.5 포터블 zip 해시 확인 후 `C:\MicroAgent`처럼 짧은 로컬 경로에 압축 해제.
2. `MicroAgent\MicroAgent.exe` 실행 → 설정에서 프로필 reference-mcp 선택 → 앱 종료·재실행.
3. 설정 > MCP 탭: "연결됨"이면 rc.4 증상은 경로 문제였을 가능성이 큼(PASS 후보, "What is 18% of 1250?" → 225로 확인).
4. "연결 실패"이면 서버 항목의 괄호 안 원인, "원인 정보" 블록, 위쪽 경고를 캡처해 전달. 사내 경로가 보이면 캡처에서 가린 뒤 전달.
5. 판정 기준: `Fatal: INVALID_ARTIFACT_HASH` 등 → 모듈 파일 누락·변조(경로 길이, 백신 격리), `server could not start` → 실행 정책·보안 프로그램 차단(임의 해제 금지, 보안 담당자 확인), `stays up when run alone` → 앱 연결 단계 문제(추가 분석).
