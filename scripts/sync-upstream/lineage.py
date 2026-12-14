#!/usr/bin/env python3
"""Upstream source lineage tool (AC-02 / AC-08 / QA-15 / QA-17).

  python scripts/sync-upstream/lineage.py verify            # pristine == pinned upstream blobs, engine == pristine + patch
  python scripts/sync-upstream/lineage.py diff              # regenerate upstream/patches/common-engine.patch
  python scripts/sync-upstream/lineage.py rehearse SRC_DIR [MODULE]  # apply a module patch onto another upstream copy (temp dir)

A module with "scope": "mapped_files" tracks only the files in its source_file_mapping inside local_path
(for directories such as apps/web that also hold product-owned files).

Single source of truth: upstream/manifest.json.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
MANIFEST = ROOT / "upstream" / "manifest.json"


def git_blob_sha(path: Path) -> str:
    data = path.read_bytes()
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


def load() -> dict:
    return json.loads(MANIFEST.read_text(encoding="utf-8"))


def make_patch(pristine: Path, engine: Path, only: list[str] | None = None) -> str:
    """Unified diff pristine -> engine, paths relative to the module dir (a/<file>, b/<file>)."""
    with tempfile.TemporaryDirectory() as tmp:
        a, b = Path(tmp) / "a", Path(tmp) / "b"
        ignore = shutil.ignore_patterns("__pycache__", "*.pyc")
        shutil.copytree(pristine, a, ignore=ignore)
        if only is None:
            shutil.copytree(engine, b, ignore=ignore)
        else:
            for rel in only:
                if (engine / rel).is_file():
                    (b / rel).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(engine / rel, b / rel)
            b.mkdir(exist_ok=True)
        out = subprocess.run(["git", "diff", "--no-index", "--no-color", "--no-ext-diff", "--full-index", "--no-prefix",
                              "a", "b"], cwd=tmp, capture_output=True, text=True)
        if out.returncode not in (0, 1):
            raise SystemExit(out.stderr)
        return out.stdout


def module_paths(m: dict, mod: dict) -> tuple[Path, Path, Path]:
    return ROOT / mod["pristine_path"], ROOT / mod["local_path"], ROOT / mod["patch_file"]


def scoped(mod: dict) -> list[str] | None:
    return sorted(mod["source_file_mapping"]) if mod.get("scope") == "mapped_files" else None


def verify() -> int:
    m = load()
    problems: list[str] = []
    for mod in m["imported_modules"]:
        pristine, engine, patch = module_paths(m, mod)
        mapping = mod["source_file_mapping"]
        pristine_files = sorted(p.relative_to(pristine).as_posix() for p in pristine.rglob("*")
                                if p.is_file() and "__pycache__" not in p.parts)
        if sorted(mapping) != pristine_files:
            problems.append(f"{mod['name']}: source_file_mapping does not cover pristine files exactly")
        for rel, entry in mapping.items():
            f = pristine / rel
            if not f.is_file():
                problems.append(f"{rel}: pristine file missing")
                continue
            sha = git_blob_sha(f)
            if sha != entry["upstream_blob_sha"]:
                problems.append(f"{rel}: pristine blob {sha} != upstream {entry['upstream_blob_sha']}")
            local = engine / rel
            status = "unmodified" if local.is_file() and local.read_bytes() == f.read_bytes() else (
                "patched" if local.is_file() else "removed")
            if status != entry["status"]:
                problems.append(f"{rel}: status {status} != manifest {entry['status']}")
        if scoped(mod) is None:
            additions = sorted(p.relative_to(engine).as_posix() for p in engine.rglob("*")
                               if p.is_file() and "__pycache__" not in p.parts
                               and not (pristine / p.relative_to(engine)).exists())
            declared = sorted(a["path"] for a in mod.get("local_additions", []))
            if additions != declared:
                problems.append(f"{mod['name']}: undeclared local additions {sorted(set(additions) ^ set(declared))}")
        expected = make_patch(pristine, engine, scoped(mod))
        if not patch.is_file() or patch.read_text(encoding="utf-8") != expected:
            problems.append(f"{mod['name']}: {patch.relative_to(ROOT)} out of date (run lineage.py diff)")
    for p in problems:
        print("FAIL", p)
    print("lineage verify:", "FAIL" if problems else "PASS",
          f"({sum(len(x['source_file_mapping']) for x in m['imported_modules'])} upstream files)")
    return 1 if problems else 0


def diff() -> int:
    m = load()
    for mod in m["imported_modules"]:
        pristine, engine, patch = module_paths(m, mod)
        patch.parent.mkdir(parents=True, exist_ok=True)
        patch.write_text(make_patch(pristine, engine, scoped(mod)), encoding="utf-8")
        print("wrote", patch.relative_to(ROOT))
    return 0


def rehearse(src: str, name: str | None = None) -> int:
    """Apply the local patch on another upstream copy of the module. Prints CLEAN/CONFLICT and the temp dir."""
    m = load()
    mods = m["imported_modules"]
    mod = next((x for x in mods if x["name"] == name), None) if name else mods[0]
    if mod is None:
        raise SystemExit(f"unknown module {name}; known: {[x['name'] for x in mods]}")
    _, _, patch = module_paths(m, mod)
    tmp = Path(tempfile.mkdtemp(prefix="lineage-rehearse-"))
    shutil.copytree(src, tmp / "a", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    subprocess.run(["git", "init", "-q"], cwd=tmp, check=True)
    res = subprocess.run(["git", "apply", "--reject", "-p1", "--directory=a",
                          str(patch)], cwd=tmp, capture_output=True, text=True)
    ok = res.returncode == 0
    print("rehearse:", "CLEAN" if ok else "CONFLICT", tmp / "a")
    if not ok:
        print(res.stderr.strip()[:2000])
    return 0 if ok else 2


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "verify"
    if cmd == "verify":
        sys.exit(verify())
    if cmd == "diff":
        sys.exit(diff())
    if cmd == "rehearse":
        sys.exit(rehearse(sys.argv[2], sys.argv[3] if len(sys.argv) > 3 else None))
    raise SystemExit(__doc__)
