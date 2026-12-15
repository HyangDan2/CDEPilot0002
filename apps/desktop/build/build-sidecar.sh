#!/usr/bin/env bash
# Build the frozen Micro Agent sidecar/headless binary (PyInstaller onedir) and smoke it.
#   PY=/path/to/python bash apps/desktop/build/build-sidecar.sh
# Output: apps/desktop/sidecar/micro-agent/ (gitignored). Needs apps/web/dist built first.
# PyInstaller is a build tool only; it is not in the runtime requirements.
set -euo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
cd "$R"
PY="${PY:-python}"
"$PY" -c "import PyInstaller" 2>/dev/null || { echo "PyInstaller missing: $PY -m pip install pyinstaller==6.16.0"; exit 1; }
OUT="$R/apps/desktop/sidecar"
rm -rf "$OUT" "$R/.var/pyi"
"$PY" -m PyInstaller --noconfirm --distpath "$OUT" --workpath "$R/.var/pyi" apps/desktop/build/micro-agent.spec
BIN="$OUT/micro-agent/micro-agent"
[ -f "$BIN.exe" ] && BIN="$BIN.exe"
[ -f "$BIN" ] || { echo "sidecar binary missing: $BIN"; exit 1; }
du -sh "$OUT/micro-agent"
# The bundled Node must stay executable on Linux/macOS (PyInstaller copies data files).
for N in "$OUT"/micro-agent/_internal/runtime/node/node; do [ -f "$N" ] && chmod 0755 "$N"; done

# Smoke: CLI info, then serve on a free loopback port until /healthz and /v1/capabilities answer.
mkdir -p "$R/.var"
"$BIN" info --data-dir "$R/.var/sidecar-smoke-data" >"$R/.var/sidecar-info.json"
PORT="$("$PY" -c 'import socket;s=socket.socket();s.bind(("127.0.0.1",0));print(s.getsockname()[1]);s.close()')"
LOG="$R/.var/sidecar-smoke.log"
CHAI_HOST_PORT="$PORT" MICRO_DATA_DIR="$R/.var/sidecar-smoke-data" "$BIN" serve >"$LOG" 2>&1 &
PID=$!
OK=0
for _ in $(seq 1 60); do
  if curl -fsS -o /dev/null "http://127.0.0.1:$PORT/healthz" && curl -fsS "http://127.0.0.1:$PORT/v1/capabilities" >"$R/.var/sidecar-caps.json"; then OK=1; break; fi
  kill -0 "$PID" 2>/dev/null || break
  sleep 1
done
curl -fsS -o "$R/.var/sidecar-index.html" "http://127.0.0.1:$PORT/" || true
kill "$PID" 2>/dev/null || true
wait "$PID" 2>/dev/null || true
if [ "$OK" = 1 ] && grep -q "<title>Micro Agent</title>" "$R/.var/sidecar-index.html"; then
  echo "SMOKE OK: frozen sidecar answered /healthz, /v1/capabilities and served the web UI on 127.0.0.1:$PORT"
else
  echo "SMOKE FAIL: last 40 log lines"; tail -40 "$LOG"; exit 1
fi
