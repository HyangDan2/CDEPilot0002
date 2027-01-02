# CDEPilot0002 — Micro Agent Type B

Standalone common-engine agent product (WO-MA-R10-0001). Ported from a verified upstream agent engine;
see `docs/ARCHITECTURE_AND_UPSTREAM.md` once Phase 00 lands.

Branches: `beta` (integration), `feat/engine` (Engineer A), `feat/product` (Engineer B).

## LLM 연결 모드 (Connection Modes)

Micro Agent는 두 가지 LLM 연결 모드를 지원합니다.

1. **AI Gateway 연결 모드 — 서버 플로우 컨트롤 (`CHAI_PROVIDER=gateway`)**
   - UDS(`GATEWAY_SOCKET=/run/hd2lab-ai-gateway/api.sock`) 또는 HTTP(`GATEWAY_BASE_URL`)를 통해 AI Gateway 서버에 연결합니다.
   - 모델 라우팅, 추론(Thinking/Reasoning) 정책, Fallback 및 컨텍스트/출력 토큰 한도는 AI Gateway 서버가 중앙에서 제어합니다.
   - 기동 시 `GET /v1/models`에서 활성 모델의 `context_length`와 `max_output_tokens`를 조회해 런타임 토큰 예산을 동적으로 동기화합니다.

2. **직접 엔드포인트 연결 모드 — 클라이언트 직접 제어 (`nvidia`, `openai`, 기타 OpenAI 호환 엔드포인트)**
   - Settings UI 또는 환경변수로 Base URL, Model, API Key 및 생성 한도(`temperature`, `max_tokens`)를 직접 지정합니다.
   - 모델별 추론 제어는 공식 지원이 확인된 구체적 모델 ID를 `{P}_REASONING_MODELS`(와일드카드 `*` 금지)와 `{P}_REASONING_MODES`/`{P}_REASONING_DELIVERY`로 명시 선언한 경우에만 활성화됩니다.
