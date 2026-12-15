#!/usr/bin/env python3
"""Dependency / license inventory for the release (WO-MA-R10-0001 §10.1).

  python scripts/release/license-inventory.py OUT.json

Python: the backend runtime closure (requirements.txt and everything it pulls in), read from the installed
distributions' metadata. JavaScript: production packages in apps/web and apps/desktop package-lock.json.
MCP runtime: MCPilot0001 (vendored, MIT), the npm packages bundled into its server (from the runtime's
BUILD_INFO.json when built, else the production closure of packages/mcpilot-build/package-lock.json), and Node.js.
Rust crates of the desktop shell come from Cargo.lock (names and versions; licenses per crate are in the
upstream third-party notice). Unknown licenses are listed as UNKNOWN, never guessed.
"""
from __future__ import annotations

import json
import re
import sys
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement

ROOT = Path(__file__).resolve().parents[2]
COND: dict[str, str] = {}  # platform-conditional deps not in this build's closure (name -> marker)


def py_closure() -> list[dict]:
    reqs = [re.split(r"[=<>\[ ;]", l.strip())[0] for l in (ROOT / "apps/backend/requirements.txt").read_text().splitlines()
            if l.strip() and not l.startswith("#")]
    seen, todo, out = set(), [r.lower().replace("_", "-") for r in reqs], []
    while todo:
        n = todo.pop()
        if n in seen:
            continue
        seen.add(n)
        try:
            d = metadata.distribution(n)
        except metadata.PackageNotFoundError:
            out.append({"name": n, "version": None, "license": "NOT INSTALLED HERE"}); continue
        m = d.metadata
        lic = m.get("License-Expression") or (m.get("License") or "").strip().splitlines()[0:1]
        lic = lic if isinstance(lic, str) else (lic[0] if lic else "")
        if not lic or len(lic) > 80:
            cls = [c.split("::")[-1].strip() for c in m.get_all("Classifier") or [] if c.startswith("License ::")]
            lic = ", ".join(cls) or (lic[:80] if lic else "UNKNOWN")
        out.append({"name": m["Name"], "version": d.version, "license": lic})
        for r in d.requires or []:
            if "extra ==" in r:
                continue
            name = re.split(r"[=<>!~\[ ;(]", r.strip())[0].lower().replace("_", "-")
            if ";" in r and not Requirement(r).marker.evaluate():
                COND.setdefault(name, r.split(";", 1)[1].strip())
                continue
            todo.append(name)
    return sorted(out, key=lambda x: x["name"].lower())


def npm(app: str) -> list[dict]:
    lock = json.loads((ROOT / "apps" / app / "package-lock.json").read_text() if "/" not in app
                      else (ROOT / app / "package-lock.json").read_text())
    out = []
    for path, p in (lock.get("packages") or {}).items():
        if not path or p.get("dev") or p.get("devOptional"):
            continue
        out.append({"name": path.split("node_modules/")[-1], "version": p.get("version"), "license": p.get("license") or "UNKNOWN"})
    return sorted(out, key=lambda x: x["name"])


def mcp_runtime() -> dict:
    info = ROOT / "runtime" / "mcpilot" / "BUILD_INFO.json"
    bundled = json.loads(info.read_text())["bundled_npm_packages"] if info.is_file() else npm("packages/mcpilot-build")
    node = (ROOT / "runtime" / "node" / "VERSION")
    return {"mcpilot": {"name": "MCPilot0001", "version": "0.1.0-alpha", "license": "MIT",
                        "source": "packages/mcpilot (vendored, see upstream/manifest.json)"},
            "nodejs": {"name": "Node.js", "version": node.read_text().split()[0] if node.is_file() else "v22.24.0",
                       "license": "MIT (runtime/node/LICENSE lists its bundled third-party code)"},
            "npm_bundled_in_mcpilot_server": bundled}


def cargo() -> list[dict]:
    lock = ROOT / "apps/desktop/src-tauri/Cargo.lock"
    if not lock.is_file():
        return []
    return [{"name": n, "version": v} for n, v in re.findall(r'name = "([^"]+)"\nversion = "([^"]+)"', lock.read_text())]


def main(out: str) -> int:
    py = py_closure()
    have = {d["name"].lower().replace("_", "-") for d in py}
    doc = {"python_backend_runtime": py, "npm_web_production": npm("web"), "npm_desktop_production": npm("desktop"),
           "python_platform_conditional": [{"name": k, "marker": v} for k, v in sorted(COND.items()) if k not in have],
           "cargo_desktop_crates": cargo(), "mcp_runtime": mcp_runtime(),
           "notices": ["upstream/licenses/CHAI-THIRD-PARTY-NOTICES.md (bundled in every release package)",
                       "runtime/mcpilot/LICENSE and THIRD_PARTY_NOTICES.txt, runtime/node/LICENSE (inside the bundles)"]}
    lic = [d["license"] for k in ("python_backend_runtime", "npm_web_production", "npm_desktop_production") for d in doc[k]]
    lic += [d["license"] for d in doc["mcp_runtime"]["npm_bundled_in_mcpilot_server"]]
    doc["summary"] = {"python": len(doc["python_backend_runtime"]), "npm_web": len(doc["npm_web_production"]),
                      "npm_desktop": len(doc["npm_desktop_production"]), "cargo": len(doc["cargo_desktop_crates"]),
                      "npm_mcpilot_server": len(doc["mcp_runtime"]["npm_bundled_in_mcpilot_server"]),
                      "copyleft_strong": sorted({l for l in lic if re.search(r"\bA?GPL(?!.*LGPL)|AGPL", l or "")}),
                      "unknown": sum(1 for l in lic if l in ("UNKNOWN", "NOT INSTALLED HERE"))}
    Path(out).write_text(json.dumps(doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(doc["summary"], indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
