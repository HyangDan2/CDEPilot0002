#!/usr/bin/env bash
# Offline / closed-network bundle: source + prebuilt web UI + Python wheelhouse + npm cache.
#   bash scripts/release/offline-bundle.sh VERSION OUT_DIR
# The release workflow adds the win_amd64 wheelhouse from the Windows job.
set -euo pipefail
V="$1"; OUT="$(mkdir -p "$2" && cd "$2" && pwd)"
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
NAME="MicroAgent-$V-offline"
S="$(mktemp -d)/$NAME"
mkdir -p "$S/source" "$S/wheelhouse/manylinux_x86_64" "$S/npm-cache" "$S/web"
git -C "$R" archive HEAD | tar -x -C "$S/source"
cp -R "$R/apps/web/dist/." "$S/web/"
# Prebuilt MCPilot0001 server (platform independent JavaScript), so MCP works without rebuilding it.
[ -f "$R/runtime/mcpilot/apps/server/dist/main.js" ] && mkdir -p "$S/source/runtime" && cp -R "$R/runtime/mcpilot" "$S/source/runtime/mcpilot"
python -m pip download -q -r "$R/apps/backend/requirements.txt" "pyinstaller==6.16.0" -d "$S/wheelhouse/manylinux_x86_64" \
  --only-binary=:all: --platform manylinux2014_x86_64 --platform manylinux_2_17_x86_64 --platform manylinux_2_28_x86_64 \
  --python-version 3.13
for app in web desktop; do
  (cd "$S/source/apps/$app" && npm ci --no-audit --no-fund --ignore-scripts --cache "$S/npm-cache" >/dev/null && rm -rf node_modules)
done
cat > "$S/INSTALL-OFFLINE.md" <<DOC
# Micro Agent $V offline install

Nothing below needs internet access. Python 3.13 must already be installed. Node 22 is needed for the
MCP tools of the reference-mcp profile (the prebuilt MCPilot0001 server is in source/runtime/mcpilot) and for
rebuilding the UI. The ready-made binaries below carry their own Node.js.

## Run from source (Linux / Windows)

    cd source
    python -m venv .venv
    # Linux:   . .venv/bin/activate      Windows:  .venv\\Scripts\\activate
    pip install --no-index --find-links ../wheelhouse/manylinux_x86_64 -r apps/backend/requirements.txt
    #   (Windows: --find-links ../wheelhouse/win_amd64)
    mkdir -p apps/web/dist && cp -R ../web/. apps/web/dist/
    cd apps/backend && python -m micro_backend serve   # opens http://127.0.0.1:8787

## Rebuild the web UI without the network

    cd source/apps/web && npm ci --offline --cache ../../../npm-cache && npm run build

## Ready-made binaries

The Windows portable desktop and the headless bundles in the same release need no Python or Node at all.
The model provider must be reachable from the closed network (for example an internal OpenAI-compatible
endpoint or Ollama); set it in Settings or with NVIDIA_BASE_URL / NVIDIA_MODEL / NVIDIA_API_KEY.
DOC
(cd "$(dirname "$S")" && zip -qr "$OUT/$NAME.zip" "$NAME")
ls -la "$OUT/$NAME.zip"
