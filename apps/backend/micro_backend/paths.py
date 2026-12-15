"""Where resources and user data live, for dev checkouts and frozen bundles alike."""
from __future__ import annotations

import os
import sys
from pathlib import Path


def resources_root() -> Path:
    """Folder holding packages/, profiles/, apps/web/dist (repo root in dev, bundle dir when frozen)."""
    explicit = os.environ.get("MICRO_RESOURCES", "").strip()
    if explicit:
        return Path(explicit).expanduser().resolve()
    if getattr(sys, "frozen", False):
        return Path(getattr(sys, "_MEIPASS", Path(sys.executable).parent)).resolve()
    return Path(__file__).resolve().parents[3]


def ensure_import_paths() -> Path:
    root = resources_root()
    for sub in ("packages/common-engine", "packages/profile-manager", "packages/agent-contract"):
        p = str(root / sub)
        if (root / sub).is_dir() and p not in sys.path:
            sys.path.insert(0, p)
    return root


def exe_dir() -> Path:
    return Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else resources_root()


def portable() -> bool:
    if os.environ.get("MICRO_PORTABLE", "").strip() in ("1", "true", "yes"):
        return True
    return (exe_dir() / "portable.flag").is_file() or (exe_dir().parent / "portable.flag").is_file()


def data_dir(explicit: str | None = None) -> Path:
    value = explicit or os.environ.get("MICRO_DATA_DIR") or os.environ.get("CHAI_DATA_DIR")
    if value:
        d = Path(value).expanduser()
    elif portable():
        base = exe_dir().parent if (exe_dir().parent / "portable.flag").is_file() else exe_dir()
        d = base / "data"
    elif sys.platform == "win32":
        d = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "MicroAgent"
    elif sys.platform == "darwin":
        d = Path.home() / "Library" / "Application Support" / "MicroAgent"
    else:
        d = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "micro-agent"
    d.mkdir(parents=True, exist_ok=True)
    return d.resolve()


def profiles_dirs(data: Path) -> list[Path]:
    """User profiles (imported) first, then the bundled reference profiles."""
    user = data / "profiles"
    user.mkdir(parents=True, exist_ok=True)
    extra = os.environ.get("MICRO_PROFILE_DIR", "").strip()
    out = [Path(extra).expanduser()] if extra else []
    return out + [user, resources_root() / "profiles"]


def bundled_runtime() -> dict[str, str]:
    """MCP runtime shipped with the product: MICRO_NODE (Node.js) and MCPILOT_HOME (built MCPilot0001).

    Release bundles carry runtime/node and runtime/mcpilot next to the other resources; a dev checkout gets
    them from `node packages/mcpilot-build/build.mjs runtime/mcpilot`. Without a bundled Node, a `node` on
    PATH is used. These are defaults only: environment variables, Settings and .env values win.
    """
    root = resources_root() / "runtime"
    out: dict[str, str] = {}
    node = root / "node" / ("node.exe" if sys.platform == "win32" else "node")
    if node.is_file():
        out["MICRO_NODE"] = str(node)
    else:
        import shutil

        found = shutil.which("node")
        if found:
            out["MICRO_NODE"] = found
    if (root / "mcpilot" / "apps" / "server" / "dist" / "main.js").is_file():
        out["MCPILOT_HOME"] = str(root / "mcpilot")
    return out
