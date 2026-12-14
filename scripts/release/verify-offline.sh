#!/usr/bin/env bash
# PKG-05 / PKG-08 evidence: install and run the OFFLINE bundle with the network switched off.
#   sudo unshare -n bash -c 'ip link set lo up && bash scripts/release/verify-offline.sh BUNDLE.zip OUT.json'
# (locally: unshare -rn ...). Needs python3.13 + node 22 on PATH, nothing from the internet.
# Each check is recorded in OUT.json; the script exits 1 if any check fails.
set -uo pipefail
ZIP="$(cd "$(dirname "$1")" && pwd)/$(basename "$1")"; OUT="$2"
W="$(mktemp -d)"; RES="$W/results.tsv"; : > "$RES"
rec() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" >> "$RES"; }
PY="${PY:-python3}"

# loopback up inside a fresh network namespace (ip may be missing; the ioctl needs no tools)
"$PY" - <<'PYEOF' 2>/dev/null || true
import fcntl, socket, struct
s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
ifr = struct.pack("16sH14s", b"lo", 0, b"")
flags = struct.unpack("16sH14s", fcntl.ioctl(s, 0x8913, ifr))[1]          # SIOCGIFFLAGS
fcntl.ioctl(s, 0x8914, struct.pack("16sH14s", b"lo", flags | 0x1, b""))  # SIOCSIFFLAGS IFF_UP
PYEOF

# 0. the network really is off (no DNS, no route)
if "$PY" -c "import socket; socket.create_connection(('pypi.org', 443), 3)" 2>/dev/null; then
  rec network_isolated false "pypi.org reachable"; else rec network_isolated true "no route / no DNS"; fi

unzip -q "$ZIP" -d "$W/x" && B="$(ls -d "$W"/x/*/ | head -1)"
[ -f "$B/INSTALL-OFFLINE.md" ] && rec bundle_layout true "$(cd "$B" && ls | tr '\n' ' ')" || rec bundle_layout false "no INSTALL-OFFLINE.md"

# 1. Python runtime from the wheelhouse only
"$PY" -m venv "$W/venv" && VPY="$W/venv/bin/python"
if "$VPY" -m pip install -q --no-index --find-links "$B/wheelhouse/manylinux_x86_64" \
     -r "$B/source/apps/backend/requirements.txt" > "$W/pip.log" 2>&1; then
  rec wheelhouse_install true "$("$VPY" -m pip list 2>/dev/null | wc -l) packages"
else rec wheelhouse_install false "$(tail -3 "$W/pip.log" | tr '\n' ' ')"; fi

# 2. web UI rebuild from the npm cache only
if (cd "$B/source/apps/web" && npm ci --offline --no-audit --no-fund --cache "$B/npm-cache" > "$W/npm.log" 2>&1 \
    && npm run build >> "$W/npm.log" 2>&1); then rec npm_offline_build true "apps/web built offline"
else rec npm_offline_build false "$(tail -3 "$W/npm.log" | tr '\n' ' ')"; fi

# 3. no external load references in the shipped web UI (script/link/css/font/fetch to a non-local host)
"$PY" - "$B/web" >> "$RES" <<'PYEOF'
import re, sys
from pathlib import Path
root = Path(sys.argv[1]); bad = []
pat = re.compile(r'''(?:src|href)\s*=\s*["'](https?:)?//(?!127\.0\.0\.1|localhost)[^"']+|url\(\s*["']?https?://|@import\s+["']?https?://|fetch\(\s*["'`]https?://|import\(\s*["'`]https?://''', re.I)
for f in root.rglob("*"):
    if f.suffix in (".html", ".css", ".js") and f.is_file():
        for m in pat.finditer(f.read_text(encoding="utf-8", errors="ignore")):
            bad.append(f"{f.name}: {m.group(0)[:80]}")
print(f"web_no_external_loads\t{str(not bad).lower()}\t{'; '.join(bad[:5]) or 'no CDN, remote font, script or fetch to an external host'}")
PYEOF

# 4. the agent runtime works end to end from the bundle (scripted mock provider on loopback)
PORT=$("$VPY" -c "import socket;s=socket.socket();s.bind(('127.0.0.1',0));print(s.getsockname()[1])")
"$VPY" "$B/source/tests/fixtures/mock_llm.py" --port "$PORT" > /dev/null 2>&1 & MOCK=$!
sleep 1.5
OUTRUN=$(cd "$B/source/apps/backend" && MICRO_DATA_DIR="$W/data" NVIDIA_BASE_URL="http://127.0.0.1:$PORT/v1" \
  NVIDIA_MODEL=mock-model NVIDIA_API_KEY=test-not-a-secret timeout 180 "$VPY" -m micro_backend run \
  'CALL calc {"expression": "6*7"}' 2>&1)
kill "$MOCK" 2>/dev/null
echo "$OUTRUN" | grep -q "RESULT: .*42" && rec offline_runtime_run true "$(echo "$OUTRUN" | grep -m1 "RESULT" | cut -c1-120)" \
  || rec offline_runtime_run false "$(echo "$OUTRUN" | tail -3 | tr '\n' ' ' | cut -c1-200)"

"$PY" - "$RES" "$OUT" "$ZIP" <<'PYEOF'
import hashlib, json, sys
rows = [l.rstrip("\n").split("\t", 2) for l in open(sys.argv[1], encoding="utf-8") if l.strip()]
checks = {k: {"pass": v == "true", "detail": d} for k, v, d in rows}
sha = hashlib.sha256(open(sys.argv[3], "rb").read()).hexdigest()
doc = {"bundle": sys.argv[3].rsplit("/", 1)[-1], "sha256": sha, "checks": checks,
       "passed": all(c["pass"] for c in checks.values()), "note": "scripted mock provider on loopback; not a live provider"}
open(sys.argv[2], "w").write(json.dumps(doc, indent=2))
print(json.dumps(doc, indent=2))
sys.exit(0 if doc["passed"] else 1)
PYEOF
