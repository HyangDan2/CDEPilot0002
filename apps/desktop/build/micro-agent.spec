# -*- mode: python ; coding: utf-8 -*-
"""Micro Agent sidecar / headless binary (PyInstaller onedir). Adapted from CHAI chai-host.spec.

Layout inside the bundle (_internal/) mirrors the repository, so paths.resources_root() works unchanged:
  packages/common-engine/chai_host/*.py   vendored engine (source, lineage-auditable in the bundle)
  packages/profile-manager/micro_profile  Agent Profile manager (source)
  packages/agent-contract/                contract schema + helpers (source)
  profiles/                               reference Agent Profiles
  apps/web/dist/                          compact web UI (served same-origin)
  upstream/manifest.json, upstream/licenses/
  runtime/mcpilot/, runtime/node/            bundled MCP server (MCPilot0001) and the Node.js that runs it
Third-party dependencies are collected by analysing a probe that imports those packages; the product
modules themselves are then dropped from the archive so the source copies above are the ones executed.
"""
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_submodules, copy_metadata

HERE = Path(SPECPATH)
ROOT = HERE.parents[2]
PKG = ROOT / "packages"
OWN = ("chai_host", "micro_profile", "contract")

METADATA = (
    "deepagents", "langchain", "langchain-core", "langchain-openai", "langchain-ollama", "langchain-mcp-adapters",
    "langgraph", "langgraph-checkpoint", "langgraph-checkpoint-sqlite", "fastapi", "starlette",
    "pydantic", "pydantic-core", "pydantic-settings", "uvicorn", "httpx", "openai", "mcp",
    "anyio", "python-dotenv", "aiosqlite", "orjson", "jsonschema", "jsonschema-specifications", "PyYAML",
)


def safe_metadata():
    out = []
    for name in METADATA:
        try:
            out += copy_metadata(name)
        except Exception:
            pass
    return out


def tree(src: Path, dest: str, patterns=("*",)):
    out = []
    for pat in patterns:
        for f in src.rglob(pat):
            if f.is_file() and "__pycache__" not in f.parts:
                out.append((str(f), str(Path(dest) / f.relative_to(src).parent)))
    return out


datas = safe_metadata()
datas += tree(PKG / "common-engine" / "chai_host", "packages/common-engine/chai_host", ("*.py",))
datas += tree(PKG / "profile-manager" / "micro_profile", "packages/profile-manager/micro_profile", ("*.py",))
datas += tree(PKG / "agent-contract", "packages/agent-contract", ("*.py", "*.json", "CONTRACT_VERSION"))
datas += tree(ROOT / "profiles", "profiles")
datas += tree(ROOT / "upstream" / "licenses", "upstream/licenses")
datas += [(str(ROOT / "upstream" / "manifest.json"), "upstream")]
web = ROOT / "apps" / "web" / "dist"
if not (web / "index.html").is_file():
    raise SystemExit("apps/web/dist missing: run `npm --prefix apps/web ci && npm --prefix apps/web run build` first")
datas += tree(web, "apps/web/dist")
# MCP runtime (packages/mcpilot-build/build.mjs + scripts/release/fetch-node.py). Release builds set
# MICRO_REQUIRE_RUNTIME=1 so a bundle can never ship without it; a dev build without it still works with
# MCPILOT_HOME and a node on PATH.
import os

for part, probe in (("mcpilot", "apps/server/dist/main.js"), ("node", "LICENSE")):
    src = ROOT / "runtime" / part
    if (src / probe).is_file():
        datas += tree(src, f"runtime/{part}")
    elif os.environ.get("MICRO_REQUIRE_RUNTIME") == "1":
        raise SystemExit(f"runtime/{part} missing: build it first (see apps/desktop/build/build-sidecar.sh)")

hidden = collect_submodules("chai_host") + collect_submodules("micro_backend") + ["micro_profile", "contract"]
hidden += [
    "uvicorn.logging", "uvicorn.loops.auto", "uvicorn.loops.asyncio", "uvicorn.protocols.http.auto",
    "uvicorn.protocols.http.h11_impl", "uvicorn.protocols.websockets.auto",
    "uvicorn.protocols.websockets.wsproto_impl", "uvicorn.lifespan.auto", "uvicorn.lifespan.on",
    "h11", "websockets", "wsproto", "yaml", "jsonschema",
]

a = Analysis(
    [str(HERE / "sidecar_entry.py")],
    pathex=[str(ROOT / "apps" / "backend"), str(PKG / "common-engine"), str(PKG / "profile-manager"),
            str(PKG / "agent-contract")],
    binaries=[],
    datas=datas,
    hiddenimports=hidden,
    hookspath=[],
    runtime_hooks=[],
    excludes=["tkinter", "matplotlib", "PIL", "IPython", "pytest"],
    noarchive=False,
)
# Product modules run from the source copies in packages/ (see docstring), not from the archive.
a.pure = [m for m in a.pure if m[0].split(".")[0] not in OWN]

pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name="micro-agent", debug=False, strip=False, upx=False,
          console=True)  # the shell reads startup logs from stdout; CREATE_NO_WINDOW hides the console
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name="micro-agent")
