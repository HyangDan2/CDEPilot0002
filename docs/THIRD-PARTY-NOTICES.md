# THIRD-PARTY-NOTICES

- 생성: `python benchmarks/b01/build_third_party_notices.py` (수기 아님 — 아래 출처를 그대로 반영)
- 동결 사이드카 Python 배포물 32개 · 프런트 npm dependency 4개 · Rust crate 471개
- **전수 법률 검토가 아니다.** 판정 기준과 채택/배제 이유는 `docs/LICENSE_REGISTER.md`를 따른다.
  `확인 필요`는 이 환경에서 라이선스 메타데이터를 구하지 못한 항목으로, 공개 배포 전에 채워야 한다.

## 1. Desktop/Server 공통 백엔드 (PyInstaller 동결 번들에 실제 들어간 것)

출처: `apps/desktop/sidecar/chai-host/_internal/*.dist-info/METADATA`

| 패키지 | 버전 | 라이선스(메타데이터) |
|---|---|---|
| `aiosqlite` | 0.22.1 | MIT License |
| `anyio` | 4.16.0 | 확인 필요 |
| `attrs` | 26.1.0 | 확인 필요 |
| `click` | 8.5.1 | 확인 필요 |
| `cryptography` | 51.0.1 | 확인 필요 |
| `deepagents` | 0.7.46 | MIT |
| `fastapi` | 0.165.2 | 확인 필요 |
| `httpcore2` | 2.18.1 | BSD License |
| `httpx` | 0.29.0 | BSD License |
| `httpx2` | 2.18.1 | BSD License |
| `jsonschema` | 4.26.0 | 확인 필요 |
| `langchain` | 1.5.2 | MIT |
| `langchain-core` | 1.9.2 | MIT |
| `langchain-google-genai` | 4.5.4 | MIT |
| `langchain-ollama` | 1.2.0 | MIT |
| `langchain-openai` | 1.8.8 | MIT |
| `langgraph` | 1.2.25 | 확인 필요 |
| `langgraph-checkpoint` | 4.3.2 | 확인 필요 |
| `langgraph-checkpoint-sqlite` | 3.1.3 | 확인 필요 |
| `mcp` | 1.30.0 | MIT |
| `ollama` | 0.6.5 | 확인 필요 |
| `openai` | 3.66.0 | Apache Software License |
| `opentelemetry-api` | 1.46.1 | 확인 필요 |
| `orjson` | 3.13.0 | Apache Software License |
| `pydantic` | 2.14.4 | 확인 필요 |
| `pydantic_core` | 2.50.5 | 확인 필요 |
| `pydantic-settings` | 2.16.4 | MIT License |
| `python-dotenv` | 1.2.4 | BSD-3-Clause |
| `starlette` | 1.10.0 | 확인 필요 |
| `urllib3` | 2.8.0 | 확인 필요 |
| `uvicorn` | 0.56.0 | 확인 필요 |
| `websockets` | 17.4 | 확인 필요 |


## 2. 프런트엔드 (apps/web dependencies)

| 패키지 | 버전 | 라이선스(메타데이터) |
|---|---|---|
| `@assistant-ui/react` | 0.15.38 | MIT |
| `@assistant-ui/react-markdown` | 0.14.26 | MIT |
| `react` | 19.3.1 | MIT |
| `react-dom` | 19.3.1 | MIT |


## 3. 데스크톱 셸 (Tauri 2 / Rust)

출처: `apps/desktop/src-tauri/Cargo.lock` (crate 이름·버전만. 라이선스는 crates.io 조회가 필요해 확인 필요로 남긴다.)

| 패키지 | 버전 | 라이선스(메타데이터) |
|---|---|---|
| `adler2` | 2.0.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `aho-corasick` | 1.1.5 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `alloc-no-stdlib` | 3.0.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `alloc-stdlib` | 0.3.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `android_system_properties` | 0.1.7 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `anyhow` | 1.0.105 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `ashpd` | 0.11.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-broadcast` | 0.7.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-channel` | 2.5.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-executor` | 1.14.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-fs` | 2.3.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-io` | 2.6.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-lock` | 3.5.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-net` | 2.0.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-process` | 2.6.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-recursion` | 1.2.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-signal` | 0.2.15 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-task` | 4.8.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `async-trait` | 0.1.92 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `atk` | 0.19.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `atk-sys` | 0.19.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `atomic-waker` | 1.1.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `autocfg` | 1.5.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `base64` | 0.21.7 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `base64` | 0.22.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `base64` | 0.23.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bit-set` | 0.11.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bit-vec` | 0.10.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bitflags` | 2.13.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `block-buffer` | 0.12.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `block2` | 0.6.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `blocking` | 1.7.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `brotli` | 9.1.5 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `brotli-decompressor` | 6.4.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bs58` | 0.5.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bumpalo` | 3.20.4 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bytemuck` | 1.25.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `byteorder` | 1.5.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `bytes` | 1.12.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cairo-rs` | 0.22.11 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cairo-sys-rs` | 0.22.9 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `camino` | 1.2.6 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cargo-platform` | 0.3.3 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cargo_metadata` | 0.23.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cargo_toml` | 1.0.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cc` | 1.13.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cesu8` | 1.1.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cfb` | 0.14.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cfg-expr` | 0.20.11 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cfg-if` | 1.0.5 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `chai-desktop` | 0.2.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `chrono` | 0.4.45 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `combine` | 4.6.10 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `concurrent-queue` | 2.5.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `const-oid` | 0.10.3 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cookie` | 0.18.3 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `core-foundation` | 0.10.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `core-foundation-sys` | 0.8.7 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `core-graphics` | 0.25.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `core-graphics-types` | 0.2.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cpufeatures` | 0.3.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `crc32fast` | 1.5.6 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `crossbeam-channel` | 0.5.17 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `crossbeam-utils` | 0.8.23 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `crypto-common` | 0.2.2 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cssparser` | 0.38.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `cssparser-macros` | 0.7.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `ctor` | 1.0.14 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `darling` | 0.24.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `darling_core` | 0.24.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `darling_macro` | 0.24.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `dbus` | 0.9.12 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `deranged` | 0.5.9 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `derive_more` | 2.1.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `derive_more-impl` | 2.1.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `digest` | 0.11.3 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `dirs` | 7.0.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `dirs-sys` | 0.5.0 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `dispatch2` | 0.3.1 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |
| `displaydoc` | 0.2.7 | 확인 필요 (오프라인 crates.io 메타데이터 미수집) |

- (이하 생략: 391개 트랜지티브 crate는 Cargo.lock 참조)

## 4. 모델·데이터 제공자

- NVIDIA api.nvidia.com (cloud) — API 이용약관은 운영자 계약 범위. 이 저장소에 키를 넣지 않는다.
- Local Ollama — 로컬 실행, 제품 필수 경로가 아니다(UAT-12: Ollama chat이 죽어도 NVIDIA 경로 동작).
- 모델 가중치는 동봉하지 않는다.
