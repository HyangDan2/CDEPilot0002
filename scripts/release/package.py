#!/usr/bin/env python3
"""Assemble release bundles from built pieces (used by .github/workflows/release-rc.yml).

  package.py portable  OUT_DIR   # Windows portable desktop: shell exe + sidecar + web + portable.flag
  package.py macos     OUT_DIR   # macOS desktop: "Micro Agent.app" with sidecar + web inside, ad-hoc signed, zipped
  package.py headless  OUT_DIR   # frozen backend only (serve / run / profile / info), any OS
  package.py manifest  ASSET_DIR --tag T --commit C [--evidence f.json ...]  # CHECKSUMS.sha256 + RELEASE_MANIFEST.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import sys
import tarfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
VERSION = __import__("re").search(r"__version__ = \"([^\"]+)\"", (ROOT / "apps" / "backend" / "micro_backend" / "__init__.py").read_text()).group(1)
SIDECAR = ROOT / "apps" / "desktop" / "sidecar" / "micro-agent"

README_PORTABLE = """Micro Agent {v} (Windows x64, portable)

1. Unzip this folder anywhere you can write to (for example a USB drive or D:\\Tools).
2. Run MicroAgent.exe. No installer, no admin rights. Everything you create stays in .\\data
   because portable.flag is present. Delete portable.flag to use %APPDATA% instead.
3. Open Settings (gear icon) and enter the model provider's address, model and API key.
   Nothing is sent anywhere until you do.

MCP tools (profile reference-mcp) run on the MCPilot0001 server and Node.js inside this folder; nothing
else to install. Switching profiles in Settings applies after you quit and reopen the app.
Requirements: Windows 10/11 x64 with the Microsoft Edge WebView2 runtime (built into Windows 11).
Headless use: sidecar\\micro-agent\\micro-agent.exe --help
"""

README_MACOS = """Micro Agent {v} (macOS {arch})

This build is not signed with an Apple Developer ID and not notarized (ad-hoc signature only), so macOS
blocks the first launch of a downloaded copy. One-time setup:

1. Unzip and move "Micro Agent.app" to Applications.
2. In Terminal run:
     xattr -dr com.apple.quarantine "/Applications/Micro Agent.app"
   (Or try to open the app once, then System Settings > Privacy & Security > "Open Anyway".)
3. Open Micro Agent, then Settings (gear icon): enter the model provider's address, model and API key.
   Nothing is sent anywhere until you do.

Data lives in ~/Library/Application Support/com.cdepilot.microagent (no portable mode on macOS).
MCP tools (profile reference-mcp) run on the MCPilot0001 server and Node.js inside the app; nothing else
to install. Switching profiles in Settings applies after you quit and reopen the app.
Requirements: macOS 12 or later, {need}.
Headless use: "Micro Agent.app/Contents/Resources/sidecar/micro-agent/micro-agent" --help
"""

README_HEADLESS = """Micro Agent {v} headless ({plat})

  micro-agent serve [--profile ID] [--port 8787]       web UI + API on 127.0.0.1
  micro-agent run "question" [--profile ID] [--json]   one-shot run, prints the answer
  micro-agent profile list|validate|export|import
  micro-agent info

Provider settings come from environment variables (NVIDIA_BASE_URL, NVIDIA_MODEL, NVIDIA_API_KEY,
or OLLAMA_BASE_URL / OLLAMA_MODEL) or from the Settings screen. Data lives in MICRO_DATA_DIR
(or ./data when portable.flag sits next to the binary).
Listening on a non-loopback address requires MICRO_API_TOKEN.
"""


def sha256(p: Path) -> str:
    h = hashlib.sha256()
    with p.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def zip_dir(src: Path, dest: Path, arc_root: str) -> Path:
    with zipfile.ZipFile(dest, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
        for f in sorted(src.rglob("*")):
            if f.is_file():
                z.write(f, f"{arc_root}/{f.relative_to(src).as_posix()}")
    return dest


def portable(out: Path) -> int:
    target = ROOT / "apps" / "desktop" / "src-tauri" / "target" / "release"
    shell = target / "micro-agent-desktop.exe"
    if not shell.is_file():
        raise SystemExit(f"desktop shell missing: {shell}")
    stage = out / "MicroAgent"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    shutil.copy2(shell, stage / "MicroAgent.exe")
    shutil.copytree(SIDECAR, stage / "sidecar" / "micro-agent")
    shutil.copytree(ROOT / "apps" / "web" / "dist", stage / "web")
    (stage / "portable.flag").write_text("portable\n", encoding="utf-8")
    (stage / "README.txt").write_text(README_PORTABLE.format(v=VERSION), encoding="utf-8")
    shutil.copy2(ROOT / "upstream" / "licenses" / "CHAI-THIRD-PARTY-NOTICES.md", stage / "THIRD-PARTY-NOTICES.md")
    z = zip_dir(stage, out / f"MicroAgent-{VERSION}-windows-x64-portable.zip", "MicroAgent")
    print(z, z.stat().st_size)
    return 0


def macos(out: Path) -> int:
    """Wrap the Tauri .app with the frozen sidecar and web UI under Contents/Resources (the shell's resource_dir).

    tauri.macos.conf.json bundles no resources; they are copied here with ditto so the PyInstaller tree keeps its
    symlinks and modes, then the whole bundle gets one ad-hoc signature (no Developer ID, no notarization).
    """
    import subprocess

    bundle = ROOT / "apps" / "desktop" / "src-tauri" / "target" / "release" / "bundle" / "macos" / "Micro Agent.app"
    if not bundle.is_dir():
        raise SystemExit(f"desktop app bundle missing: {bundle}")
    arch = {"arm64": "arm64", "x86_64": "x64"}[platform.machine()]
    stage = out / "MicroAgent"
    shutil.rmtree(stage, ignore_errors=True)
    stage.mkdir(parents=True)
    app = stage / "Micro Agent.app"
    res = app / "Contents" / "Resources"
    run = lambda *cmd: subprocess.run([str(c) for c in cmd], check=True)
    run("ditto", bundle, app)
    run("ditto", SIDECAR, res / "sidecar" / "micro-agent")
    run("ditto", ROOT / "apps" / "web" / "dist", res / "web")
    for node in (res / "sidecar" / "micro-agent").rglob("runtime/node/node"):
        node.chmod(0o755)
    run("codesign", "--force", "--deep", "--sign", "-", app)
    run("codesign", "--verify", "--deep", "--strict", "--verbose=2", app)
    need = "Apple silicon (M1 or later)" if arch == "arm64" else "Intel Mac"
    (stage / "README.txt").write_text(README_MACOS.format(v=VERSION, arch=arch, need=need), encoding="utf-8")
    shutil.copy2(ROOT / "upstream" / "licenses" / "CHAI-THIRD-PARTY-NOTICES.md", stage / "THIRD-PARTY-NOTICES.md")
    z = out / f"MicroAgent-{VERSION}-macos-{arch}.zip"
    z.unlink(missing_ok=True)
    run("ditto", "-c", "-k", "--sequesterRsrc", "--keepParent", stage, z)
    print(z, z.stat().st_size)
    return 0


def headless(out: Path) -> int:
    if not SIDECAR.is_dir():
        raise SystemExit("frozen backend missing: run apps/desktop/build/build-sidecar.sh")
    plat = "windows-x64" if os.name == "nt" else f"{sys.platform}-{platform.machine().lower()}".replace("x86_64", "x64")
    stage = out / "micro-agent"
    shutil.rmtree(stage, ignore_errors=True)
    shutil.copytree(SIDECAR, stage)
    (stage / "README.txt").write_text(README_HEADLESS.format(v=VERSION, plat=plat), encoding="utf-8")
    shutil.copy2(ROOT / "upstream" / "licenses" / "CHAI-THIRD-PARTY-NOTICES.md", stage / "THIRD-PARTY-NOTICES.md")
    name = f"MicroAgent-{VERSION}-{plat}-headless"
    if os.name == "nt":
        z = zip_dir(stage, out / f"{name}.zip", "micro-agent")
    else:
        z = out / f"{name}.tar.gz"
        with tarfile.open(z, "w:gz") as t:
            t.add(stage, arcname="micro-agent")
    print(z, z.stat().st_size)
    return 0


KIND = [("DEPENDENCY_LICENSE", "license-inventory"), ("portable.zip", "windows-portable-desktop"), ("-macos-", "macos-desktop"), ("headless", "headless"), ("offline", "offline-bundle"),
        ("web.zip", "web-bundle"), ("UAT", "uat-checklist")]


def manifest(assets: Path, tag: str, commit: str, evidence: list[str]) -> int:
    files = sorted(p for p in assets.iterdir() if p.is_file() and p.name not in ("CHECKSUMS.sha256", "RELEASE_MANIFEST.json"))
    lines, entries = [], []
    for f in files:
        digest = sha256(f)
        lines.append(f"{digest}  {f.name}")
        kind = next((k for pat, k in KIND if pat in f.name), "evidence" if f.suffix == ".json" else "other")
        entries.append({"name": f.name, "bytes": f.stat().st_size, "sha256": digest, "kind": kind})
    (assets / "CHECKSUMS.sha256").write_text("\n".join(lines) + "\n", encoding="utf-8")
    up = json.loads((ROOT / "upstream" / "manifest.json").read_text(encoding="utf-8"))
    ev = {}
    for e in evidence:
        p = Path(e)
        if p.is_file():
            ev[p.name] = json.loads(p.read_text(encoding="utf-8-sig"))
    live = os.environ.get("LIVE_STATUS", "BLOCKED: no provider key configured for CI")
    doc = {
        "schema": "micro-agent-release/v1",
        "product": "Micro Agent",
        "work_order": "WO-MA-R10-0001 Rev.01",
        "version": VERSION,
        "tag": tag,
        "release_type": "draft-release-candidate",
        "build_commit": commit,
        "built_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "engine": up.get("selected_engine", {}),
        "upstream_modules": [{"name": m["name"], "files": len(m["source_file_mapping"]),
                              "patched": sum(1 for v in m["source_file_mapping"].values() if v["status"] == "patched"),
                              "patch_file": m["patch_file"]} for m in up["imported_modules"]],
        "contract_version": (ROOT / "packages" / "agent-contract" / "CONTRACT_VERSION").read_text().strip(),
        "assets": entries,
        "evidence": ev,
        "live_provider_verification": live,
        "status": ("READY FOR PO UAT" if live.startswith("PASS") else
                   "BLOCKED: mandatory live provider verification incomplete (WO-MA-R10-0001 Gate 02)"),
        "production_promotion": "not allowed before PO UAT sign-off",
    }
    (assets / "RELEASE_MANIFEST.json").write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(f"{len(entries)} assets, CHECKSUMS.sha256 + RELEASE_MANIFEST.json written")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["portable", "macos", "headless", "manifest"])
    ap.add_argument("dir")
    ap.add_argument("--tag", default="")
    ap.add_argument("--commit", default="")
    ap.add_argument("--evidence", action="append", default=[])
    a = ap.parse_args()
    d = Path(a.dir)
    d.mkdir(parents=True, exist_ok=True)
    if a.cmd == "portable":
        sys.exit(portable(d))
    if a.cmd == "macos":
        sys.exit(macos(d))
    if a.cmd == "headless":
        sys.exit(headless(d))
    sys.exit(manifest(d, a.tag, a.commit, a.evidence))
