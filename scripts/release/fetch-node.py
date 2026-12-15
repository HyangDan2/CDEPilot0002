#!/usr/bin/env python3
"""Fetch the pinned Node.js runtime that runs the bundled MCPilot0001 server (no Node needed on the user's PC).

  fetch-node.py win-x64 OUT_DIR     # OUT_DIR/node.exe + LICENSE
  fetch-node.py linux-x64 OUT_DIR   # OUT_DIR/node + LICENSE
  fetch-node.py darwin-arm64 OUT_DIR / darwin-x64 OUT_DIR   # macOS (Apple silicon / Intel): OUT_DIR/node + LICENSE

The archive is checked against the SHA-256 pinned below (copied from nodejs.org SHASUMS256.txt) before use.
Node.js is MIT licensed; its LICENSE (which also lists bundled third-party code) ships next to the binary.
"""
from __future__ import annotations

import hashlib
import io
import shutil
import sys
import tarfile
import urllib.request
import zipfile
from pathlib import Path

VERSION = "v22.24.0"  # Node.js 22 "Jod" LTS, security release of 2026-12-07; MCPilot0001 needs >=22
SHA256 = {
    "win-x64": ("zip", "4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366"),
    "linux-x64": ("tar.xz", "d97f6cf3dcda8aac8401ffc168b0e6b6debb387a10816752e40e4bc88de33fa2"),
    "darwin-arm64": ("tar.xz", "f9ae3f7a1f6b2824904a30a5c9bb0b9cd9ef0d8fbc1f1c9545adaa5bc8f071b8"),
    "darwin-x64": ("tar.xz", "69056ebc84cffca68420333923a49f5add99040b42d3245d72d55f21b0f09322"),
}


def main(plat: str, out: Path) -> int:
    ext, want = SHA256[plat]
    name = f"node-{VERSION}-{plat}"
    url = f"https://nodejs.org/dist/{VERSION}/{name}.{ext}"
    with urllib.request.urlopen(url, timeout=300) as r:
        data = r.read()
    got = hashlib.sha256(data).hexdigest()
    if got != want:
        raise SystemExit(f"{url}: sha256 {got} != pinned {want}")
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    if ext == "zip":
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            (out / "node.exe").write_bytes(z.read(f"{name}/node.exe"))
            (out / "LICENSE").write_bytes(z.read(f"{name}/LICENSE"))
    else:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:xz") as t:
            for member, dest in ((f"{name}/bin/node", "node"), (f"{name}/LICENSE", "LICENSE")):
                f = t.extractfile(member)
                (out / dest).write_bytes(f.read())
        (out / "node").chmod(0o755)
    (out / "VERSION").write_text(f"{VERSION} {plat} sha256:{want}\n", encoding="utf-8")
    print(f"node {VERSION} {plat} -> {out}")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3 or sys.argv[1] not in SHA256:
        raise SystemExit(__doc__)
    sys.exit(main(sys.argv[1], Path(sys.argv[2])))
