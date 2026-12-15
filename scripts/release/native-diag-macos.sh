#!/usr/bin/env bash
# macOS desktop bundle check on a GitHub-hosted macOS runner (unmodified, packaged "Micro Agent.app").
#   bash scripts/release/native-diag-macos.sh MicroAgent-<v>-macos-<arch>.zip OUT_DIR
#
# Scenarios (each launches the real app binary, finds the shell's own sidecar by PID, talks to it over HTTP):
#   m1 fresh data, default profile, no key        -> healthz, capabilities, MCP view; then select reference-mcp
#   m2 reference-mcp, no key, no chat              -> MCP probed before any chat (status + tools)
#   m3 reference-mcp + key (if NVIDIA_API_KEY set) -> real "What is 18% of 1250?" run, must call
#                                                     mcpilot_calculator_percentage and return amount 225
#   m4 stale MCPILOT_HOME + key                    -> bundled MCPilot still used
# Each scenario ends with a quit (m1, m3: Apple Event quit, falls back to SIGTERM; m2, m4: SIGTERM to the shell
# PID) and checks that no process the app started is left. Only PIDs this script started are ever signalled.
# WKWebView UI and Tauri IPC are not observed here (no inspector); that stays a native UAT item.
# Secrets: the key is passed only in the app's environment and scrubbed by native_probe.mjs.
set -uo pipefail
ZIP="$1"; OUT="$2"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
PROBE="$R/scripts/release/native_probe.mjs"
mkdir -p "$OUT"
# Tauri refuses to start when the path to its executable contains a symlink (macOS: /var -> /private/var,
# so a plain mktemp path fails with "resource_dir: unknown path"). Use the resolved path, as a real
# install (/Applications, ~/Downloads, App Translocation under /private/var) has none.
WORK="$(cd "$(mktemp -d)" && pwd -P)"
ditto -x -k "$ZIP" "$WORK"
APP="$WORK/MicroAgent/Micro Agent.app"
EXE_NAME="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleExecutable' "$APP/Contents/Info.plist")"
EXE="$APP/Contents/MacOS/$EXE_NAME"
BUNDLE_ID="$(/usr/libexec/PlistBuddy -c 'Print :CFBundleIdentifier' "$APP/Contents/Info.plist")"
DATA="$HOME/Library/Application Support/$BUNDLE_ID"
KEY="${NVIDIA_API_KEY:-}"
unset NVIDIA_API_KEY
SUMMARY="$OUT/macos-native-summary.txt"
FAIL=0
scrub() { if [ -n "$KEY" ]; then python3 -c 'import sys;k=sys.argv[1];sys.stdout.write(sys.stdin.read().replace(k,"***"))' "$KEY"; else cat; fi; }
: >"$SUMMARY"
say() { echo "$*" | tee -a "$SUMMARY"; }

say "[bundle] exe=$EXE_NAME id=$BUNDLE_ID arch=$(uname -m) macos=$(sw_vers -productVersion)"
say "[codesign] $(codesign -dv "$APP" 2>&1 | grep -E 'Signature|TeamIdentifier|Format' | tr '\n' ' ')"
codesign --verify --deep --strict "$APP" >/dev/null 2>&1 && say "[codesign verify] ok" || say "[codesign verify] FAIL"
say "[gatekeeper] $(spctl --assess --type execute -vv "$APP" 2>&1 | tr '\n' ' ') (unsigned build: rejection expected)"
say "[node] $("$APP/Contents/Resources/sidecar/micro-agent/_internal/runtime/node/node" --version 2>&1) $(file -b "$APP/Contents/Resources/sidecar/micro-agent/_internal/runtime/node/node" | cut -c1-60)"
rm -rf "$DATA"

pname() { local c; c="$(ps -o comm= -p "$1" 2>/dev/null)"; [ -n "$c" ] && basename "$c"; }  # paths contain spaces
tree() {  # pid and all descendants, "name#pid<ppid"
  local p="$1"; echo "$(pname "$p")#$p<$(ps -o ppid= -p "$p" 2>/dev/null | tr -d ' ')"
  for c in $(pgrep -P "$p"); do tree "$c"; done
}
pids_of() { sed -E 's/.*#([0-9]+)<.*/\1/'; }

SHELL_PID=""; SIDE=""; PORT=""
launch() {  # $1 scenario, rest: extra env assignments
  local name="$1"; shift
  env "$@" "$EXE" >"$OUT/$name-shell.log" 2>&1 &
  SHELL_PID=$!
  SIDE=""; PORT=""
  for _ in $(seq 1 60); do
    sleep 1
    kill -0 "$SHELL_PID" 2>/dev/null || break
    SIDE="$(pgrep -P "$SHELL_PID" | while read -r c; do [ "$(pname "$c")" = micro-agent ] && echo "$c"; done | head -1)"
    [ -n "$SIDE" ] || continue
    PORT="$(lsof -nP -a -p "$SIDE" -iTCP -sTCP:LISTEN 2>/dev/null | awk 'NR>1{split($9,a,":");print a[2]}' | head -1)"
    [ -n "$PORT" ] && curl -fsS -o /dev/null "http://127.0.0.1:$PORT/healthz" && break
  done
  local alive=yes code=""
  if ! kill -0 "$SHELL_PID" 2>/dev/null; then alive=no; wait "$SHELL_PID"; code=$?; fi
  say "[$name launch] shell_pid=$SHELL_PID alive=$alive${code:+ exit_code=$code} sidecar_pid=${SIDE:-none} port=${PORT:-none}"
  if [ -z "$PORT" ]; then
    FAIL=1
    say "[$name shell log tail]"; tail -40 "$OUT/$name-shell.log" | scrub | tee -a "$SUMMARY"
    say "[$name crash reports] $(ls -t "$HOME/Library/Logs/DiagnosticReports" 2>/dev/null | grep -i micro | head -3 | tr '\n' ' ')"
  fi
  say "[$name tree] $(tree "$SHELL_PID" | tr '\n' ' ')"
}

probe() {  # $1 scenario, $2 message (optional), $3 --mcp-off for the general profile
  local name="$1" msg="${2:-}" verdict_arg="${3:-${2:-}}"
  [ -n "$PORT" ] || { say "[$name probe] skipped: no sidecar port"; return; }
  # Settle the MCP probe started at boot before reading /v1/mcp.
  for _ in $(seq 1 30); do
    st="$(curl -fsS "http://127.0.0.1:$PORT/v1/mcp" | python3 -c 'import json,sys;print((json.load(sys.stdin).get("probe") or {}).get("state",""))' 2>/dev/null)"
    case "$st" in probing|not_probed|"") sleep 1;; *) break;; esac
  done
  if [ -n "$msg" ]; then
    NVIDIA_API_KEY="$KEY" node "$PROBE" direct --base "http://127.0.0.1:$PORT" --out "$OUT/$name-direct.json" --message "$msg" | tee -a "$SUMMARY"
  else
    node "$PROBE" direct --base "http://127.0.0.1:$PORT" --out "$OUT/$name-direct.json" | tee -a "$SUMMARY"
  fi
  # Verdict from the probe's own JSON: MCP probed before any chat; with a message, a real
  # mcpilot_calculator_percentage call whose tool result carries 225 (an answer alone does not count).
  python3 "$R/scripts/release/macos_verdict.py" "$OUT/$name-direct.json" "$verdict_arg" | tee -a "$SUMMARY"
  [ "${PIPESTATUS[0]}" = 0 ] || FAIL=1
}

quit_app() {  # $1 scenario, $2 applescript|sigterm
  local name="$1" how="$2" before left
  before="$(tree "$SHELL_PID")"
  local used="$how"
  if [ "$how" = applescript ]; then
    osascript -e "tell application id \"$BUNDLE_ID\" to quit" >/dev/null 2>&1 &
    local osa=$!
    for _ in $(seq 1 20); do sleep 1; kill -0 "$SHELL_PID" 2>/dev/null || break; done
    kill "$osa" 2>/dev/null
    if kill -0 "$SHELL_PID" 2>/dev/null; then used="applescript_no_effect->sigterm"; kill -TERM "$SHELL_PID"; fi
  else
    kill -TERM "$SHELL_PID"
  fi
  for _ in $(seq 1 20); do sleep 1; kill -0 "$SHELL_PID" 2>/dev/null || break; done
  sleep 8   # the sidecar has up to 6 s to close SQLite; MCP children follow the sidecar
  left="$(for p in $(echo "$before" | pids_of); do kill -0 "$p" 2>/dev/null && echo "$before" | grep "#$p<"; done | tr '\n' ' ')"
  [ -n "$left" ] && FAIL=1
  say "[$name exit] quit=$used shell_exited=$(kill -0 "$SHELL_PID" 2>/dev/null && echo no || echo yes) product_children_left=[${left}]"
  # Clean up only what this script started, by PID.
  for p in $(echo "$before" | pids_of); do kill -KILL "$p" 2>/dev/null; done
  sleep 1
}

launch m1-fresh
probe m1-fresh "" --mcp-off
[ -n "$PORT" ] && say "[m1-fresh select reference-mcp] $(curl -fsS -X POST -H 'content-type: application/json' -d '{"id":"reference-mcp"}' "http://127.0.0.1:$PORT/v1/profile/select" | cut -c1-300)"
quit_app m1-fresh applescript

launch m2-existing-nochat
probe m2-existing-nochat
quit_app m2-existing-nochat sigterm

if [ -n "$KEY" ]; then
  KEYENV=(NVIDIA_API_KEY="$KEY" NVIDIA_BASE_URL="${NVIDIA_BASE_URL:-}" NVIDIA_MODEL="${NVIDIA_MODEL:-}")
  launch m3-existing-run "${KEYENV[@]}"
  probe m3-existing-run "What is 18% of 1250?"
  quit_app m3-existing-run applescript

  STALE="$WORK/old-folder-without-mcpilot"; mkdir -p "$STALE"
  launch m4-stale-mcpilot-home MCPILOT_HOME="$STALE" "${KEYENV[@]}"
  probe m4-stale-mcpilot-home "What is 18% of 1250?"
  quit_app m4-stale-mcpilot-home sigterm
else
  say "[m3/m4] NOT RUN: no NVIDIA_API_KEY in this job"
fi

# Scrub the key from the shell logs before they are kept.
if [ -n "$KEY" ]; then for f in "$OUT"/*.log; do python3 - "$f" "$KEY" <<'EOF'
import sys; p, k = sys.argv[1], sys.argv[2]
t = open(p, encoding="utf-8", errors="replace").read().replace(k, "***"); open(p, "w", encoding="utf-8").write(t)
EOF
done; fi
rm -rf "$WORK"
say "[overall] $([ "$FAIL" = 0 ] && echo PASS || echo FAIL)"
exit "$FAIL"
