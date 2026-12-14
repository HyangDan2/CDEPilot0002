#!/usr/bin/env bash
# PKG-06 evidence: the frozen headless bundle runs in a clean container that has no Python, no Node,
# no source tree and no build tools (ubuntu:24.04 base image). The scripted mock provider runs on the
# host loopback (shared with --network host); this is not a live-provider result.
#   bash scripts/release/smoke-clean-container.sh BUNDLE_DIR OUT.json
set -uo pipefail
B="$(cd "$1" && pwd)"; OUT="$2"; R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
IMG="${IMG:-ubuntu:24.04}"
PORT=$(python3 -c "import socket;s=socket.socket();s.bind(('127.0.0.1',0));print(s.getsockname()[1])")
python3 "$R/tests/fixtures/mock_llm.py" --port "$PORT" >/dev/null 2>&1 & MOCK=$!
sleep 1.5
run() { docker run --rm --network host -v "$B:/opt/micro-agent:ro" -e MICRO_DATA_DIR=/tmp/micro \
  -e NVIDIA_BASE_URL="http://127.0.0.1:$PORT/v1" -e NVIDIA_MODEL=mock-model -e NVIDIA_API_KEY=test-not-a-secret \
  "$IMG" "$@" 2>&1; }
docker pull -q "$IMG" >/dev/null   # keep pull output out of the recorded checks
TOOLS=$(run sh -c 'command -v python3 python node npm gcc || true')
INFO=$(run /opt/micro-agent/micro-agent info)
CALL=$(run /opt/micro-agent/micro-agent run 'CALL word_count {"text":"a b c"}')
SERVE=$(run bash -c '/opt/micro-agent/micro-agent serve --port 18999 >/tmp/s.log 2>&1 & for i in $(seq 1 60); do
  if exec 3<>/dev/tcp/127.0.0.1/18999 2>/dev/null; then printf "GET /healthz HTTP/1.0\r\n\r\n" >&3; cat <&3; exit 0; fi; sleep 0.5; done; cat /tmp/s.log; exit 1' | tr -d '\r')
kill "$MOCK" 2>/dev/null
python3 - "$OUT" "$IMG" "$TOOLS" "$INFO" "$CALL" "$SERVE" <<'PY'
import json, sys
out, img, tools, info, call, serve = sys.argv[1:]
checks = {
  "clean_image_has_no_runtimes": {"pass": tools.strip() == "", "detail": tools.strip() or f"{img}: no python/node/npm/gcc"},
  "info": {"pass": '"product_version"' in info, "detail": info.strip()[-160:]},
  "tool_call_run": {"pass": "words=3" in call, "detail": call.strip()[-160:]},
  "serve_healthz": {"pass": "200 OK" in serve and '"ok"' in serve.replace(" ", ""), "detail": serve.strip()[-160:]},
}
doc = {"image": img, "checks": checks, "passed": all(c["pass"] for c in checks.values()),
       "note": "scripted mock provider on the host loopback; not a live provider"}
open(out, "w").write(json.dumps(doc, indent=2)); print(json.dumps(doc, indent=2)); sys.exit(0 if doc["passed"] else 1)
PY
