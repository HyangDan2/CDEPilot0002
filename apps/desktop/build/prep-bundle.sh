#!/usr/bin/env bash
# Stage Tauri resources: sidecar/micro-agent (frozen backend) and web (compact UI) under src-tauri/.
set -euo pipefail
R="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../.." && pwd)"
T="$R/apps/desktop/src-tauri"
[ -d "$R/apps/desktop/sidecar/micro-agent" ] || { echo "run build-sidecar.sh first"; exit 1; }
[ -f "$R/apps/web/dist/index.html" ] || { echo "build apps/web first"; exit 1; }
rm -rf "$T/sidecar" "$T/web"
mkdir -p "$T/sidecar"
cp -R "$R/apps/desktop/sidecar/micro-agent" "$T/sidecar/micro-agent"
cp -R "$R/apps/web/dist" "$T/web"
echo "staged: $(du -sh "$T/sidecar" | cut -f1) sidecar, $(du -sh "$T/web" | cut -f1) web"
