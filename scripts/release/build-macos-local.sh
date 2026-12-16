#!/usr/bin/env bash
# Build the macOS desktop app on your own Mac (same steps as .github/workflows/release-macos.yml).
# Use it when GitHub has no hosted runner for your Mac's architecture. Run from the repository root:
#
#   bash scripts/release/build-macos-local.sh
#
# Needs: Xcode Command Line Tools (xcode-select --install), Python 3.13, Node.js 22, Rust (rustup).
# Output: .release/out/MicroAgent-<ver>-macos-<arch>.zip (+ headless tarball) and .release/diag/macos-native-summary.txt
# The app check launches the built app a few times and quits it; set NVIDIA_API_KEY (and NVIDIA_BASE_URL,
# NVIDIA_MODEL if you use other than the defaults) in this shell first to include the real MCPilot tool call.
# Nothing is uploaded anywhere; the key is never written to the output.
# Note: the check deletes and recreates ~/Library/Application Support/com.cdepilot.microagent, so it
# moves an existing one aside first and puts it back at the end.
set -euo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd -P)"
cd "$R"
case "$(uname -m)" in arm64) NODE=darwin-arm64; ARCH=arm64;; x86_64) NODE=darwin-x64; ARCH=x64;; *) echo "unsupported: $(uname -m)"; exit 1;; esac
PY="${PY:-python3.13}"
command -v "$PY" >/dev/null || { echo "Python 3.13 not found (set PY=/path/to/python3.13)"; exit 1; }
command -v node >/dev/null && node -e 'process.exit(+process.versions.node.split(".")[0] >= 22 ? 0 : 1)' || { echo "Node.js 22+ needed"; exit 1; }
command -v cargo >/dev/null || { echo "Rust needed: https://rustup.rs"; exit 1; }

VENV="$R/.var/macos-build-venv"
[ -x "$VENV/bin/python" ] || "$PY" -m venv "$VENV"
"$VENV/bin/python" -m pip install -q -r apps/backend/requirements.txt "pyinstaller==6.16.0"
export PYTHONUTF8=1

"$VENV/bin/python" scripts/sync-upstream/lineage.py verify
npm --prefix apps/web ci --no-audit --no-fund && npm --prefix apps/web run build
npm ci --prefix packages/mcpilot-build --no-audit --no-fund
node packages/mcpilot-build/build.mjs runtime/mcpilot
"$VENV/bin/python" scripts/release/fetch-node.py "$NODE" runtime/node
MICRO_REQUIRE_RUNTIME=1 PY="$VENV/bin/python" bash apps/desktop/build/build-sidecar.sh
npm --prefix apps/desktop ci --no-audit --no-fund
(cd apps/desktop && npx tauri build --bundles app)
rm -rf .release/out .release/diag
"$VENV/bin/python" scripts/release/package.py macos .release/out
"$VENV/bin/python" scripts/release/package.py headless .release/out

DATA="$HOME/Library/Application Support/com.cdepilot.microagent"
SAVED=""
if [ -e "$DATA" ]; then SAVED="$DATA.before-build-check.$(date +%s)"; mv "$DATA" "$SAVED"; echo "moved your app data aside: $SAVED"; fi
set +e
PATH="$VENV/bin:$PATH" bash scripts/release/native-diag-macos.sh ".release/out/MicroAgent-"*"-macos-$ARCH.zip" .release/diag
RC=$?
set -e
rm -rf "$DATA"
[ -n "$SAVED" ] && mv "$SAVED" "$DATA" && echo "restored your app data"
(cd .release/out && shasum -a 256 *.zip *.tar.gz)
echo "app check: $([ $RC = 0 ] && echo PASS || echo FAIL), summary .release/diag/macos-native-summary.txt"
exit $RC
