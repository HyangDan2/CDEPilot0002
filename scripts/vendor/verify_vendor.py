#!/usr/bin/env python3
"""Zero-patch embedded vendor verification gate (CDEPilot0002#6 Option 2).

Verifies:
1. Both artifacts declared in vendor/manifest.json exist under vendor/chai/ and match SHA-256.
2. Zero vendored engine source copies and zero .patch files exist in the repository.
3. Zero hardcoded ../QBPilot0001 external path dependencies exist in product/build/test scripts.
"""
from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST_PATH = ROOT / "vendor" / "manifest.json"
VENDOR_CHAI_DIR = ROOT / "vendor" / "chai"

FORBIDDEN_PATHS = (
    "packages/common-engine/chai_host",
    "apps/backend/micro_backend/engine",
    "apps/web/src/chai",
    "apps/web/src/engine",
    "upstream/patches",
)

SCAN_DIRS = ("apps", "packages", "scripts", "tests", ".github")
SCAN_SUFFIXES = {".py", ".ts", ".tsx", ".js", ".mjs", ".cjs", ".sh", ".ps1", ".yml", ".yaml", ".json", ".toml", ".spec"}
SKIP_PARTS = {"node_modules", "__pycache__", ".git", "dist", "target", ".venv", "venv"}
EXTERNAL_PATH_NEEDLE = "../" + "QBPilot0001"


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(root: Path = ROOT) -> list[str]:
    errors: list[str] = []
    manifest_path = root / "vendor" / "manifest.json"
    vendor_dir = root / "vendor" / "chai"

    # 1. Manifest + SHA-256 verification
    if not manifest_path.is_file():
        errors.append(f"Missing vendor manifest: {manifest_path.relative_to(root)}")
    else:
        try:
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        except ValueError as exc:
            errors.append(f"Invalid JSON in vendor/manifest.json: {exc}")
            manifest = {}

        artifacts = manifest.get("artifacts")
        if not isinstance(artifacts, dict) or not {"chai_host", "chai_web"}.issubset(artifacts.keys()):
            errors.append("vendor/manifest.json must declare both 'chai_host' and 'chai_web' artifacts")
        else:
            for key in ("chai_host", "chai_web"):
                entry = artifacts.get(key) or {}
                fname = entry.get("file", "")
                expected = entry.get("sha256", "")
                art_path = vendor_dir / fname
                if not fname or not art_path.is_file():
                    errors.append(f"Missing vendor artifact '{key}': vendor/chai/{fname}")
                    continue
                actual = sha256_file(art_path)
                if actual != expected:
                    errors.append(
                        f"SHA-256 mismatch for vendor/chai/{fname}: expected {expected}, got {actual}"
                    )

    # 2. Forbidden vendored source copies and .patch files
    for rel in FORBIDDEN_PATHS:
        if (root / rel).exists():
            errors.append(f"Forbidden vendored source/patch path exists: {rel}")

    for patch_file in root.rglob("*.patch"):
        if any(part in SKIP_PARTS for part in patch_file.parts):
            continue
        errors.append(f"Forbidden .patch file exists: {patch_file.relative_to(root)}")

    # 3. Zero hardcoded ../QBPilot0001 path dependencies
    self_path = Path(__file__).resolve()
    for top in SCAN_DIRS:
        base = root / top
        if not base.exists():
            continue
        for f in base.rglob("*"):
            if not f.is_file() or f.suffix not in SCAN_SUFFIXES:
                continue
            if any(part in SKIP_PARTS for part in f.parts):
                continue
            if f.resolve() == self_path:
                continue
            text = f.read_text(encoding="utf-8", errors="ignore")
            if EXTERNAL_PATH_NEEDLE in text:
                errors.append(f"Hardcoded external path '{EXTERNAL_PATH_NEEDLE}' in {f.relative_to(root)}")

    return errors


def main() -> int:
    errors = verify()
    if errors:
        print("VENDOR VERIFICATION FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    manifest = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    arts = manifest["artifacts"]
    print(
        "VENDOR VERIFICATION PASSED: "
        f"stage={manifest.get('stage')} "
        f"chai_host={arts['chai_host']['file']} "
        f"chai_web={arts['chai_web']['file']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
