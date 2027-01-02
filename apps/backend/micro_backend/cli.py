"""micro-agent command line: serve (web/desktop sidecar/headless server), run (headless one-shot), profile, info."""
from __future__ import annotations

import argparse
import base64
import json
import logging
import mimetypes
import os
import socket
import sys
import threading
import time
from pathlib import Path

from . import __version__, paths

LOOPBACK = ("127.0.0.1", "localhost", "::1")


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def cmd_serve(a) -> int:
    import uvicorn

    from .app import build, build_multi

    if a.host not in LOOPBACK and not os.environ.get("MICRO_API_TOKEN"):
        print("refusing to listen on a non-loopback address without MICRO_API_TOKEN", file=sys.stderr)
        return 2
    web_arg = "" if a.no_web else a.web_dir
    if getattr(a, "profiles", None):
        refs = [p.strip() for p in a.profiles.split(",") if p.strip()]
        app, ctx = build_multi(refs, a.default_profile or a.profile, a.data_dir, web_arg)
    else:
        app, ctx = build(a.profile, a.data_dir, web_arg)
    port = a.port or int(os.environ.get("CHAI_HOST_PORT", "8787"))
    logging.getLogger("micro_backend").info("profile=%s profiles=%s data=%s port=%s",
                                            ctx["profile"].id, ctx.get("profiles", [ctx["profile"].id]), ctx["data"], port)
    server = uvicorn.Server(uvicorn.Config(app, host=a.host, port=port, log_level=a.log_level, access_log=False))
    if os.environ.get("CHAI_PRODUCT", "").strip().upper() == "CHAI":
        # Desktop sidecar lifecycle (same contract as CHAI host_entry.py): the shell owns our stdin;
        # EOF (shell exit, crash or kill) means shut down cleanly so SQLite is closed.
        threading.Thread(target=_watch_parent_pipe, args=(server,), name="parent-pipe", daemon=True).start()
    server.run()
    return 0


def _watch_parent_pipe(server) -> None:
    try:
        while sys.stdin is not None and sys.stdin.buffer.read(1):
            pass
    except Exception:  # noqa: BLE001 - a broken pipe is also a stop signal
        pass
    while not getattr(server, "started", False) and not server.should_exit:
        time.sleep(0.1)
    server.should_exit = True


def _events(resp):
    etype = None
    for line in resp.iter_lines():
        if line.startswith("event:"):
            etype = line[6:].strip()
        elif line.startswith("data:"):
            try:
                yield json.loads(line[5:].strip())
            except json.JSONDecodeError:
                yield {"type": etype or "unknown", "raw": line}


def cmd_run(a) -> int:
    """Headless one-shot run against an in-process backend on a private loopback port."""
    import httpx
    import uvicorn

    from .app import build

    app, ctx = build(a.profile, a.data_dir, "")
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", access_log=False))
    threading.Thread(target=server.run, daemon=True).start()
    base = f"http://127.0.0.1:{port}"
    for _ in range(200):
        try:
            if httpx.get(base + "/healthz", timeout=1).status_code == 200:
                break
        except httpx.HTTPError:
            time.sleep(0.1)
    message = a.message if a.message != "-" else sys.stdin.read()
    body = {"message": message, "thread_id": a.thread}
    if a.provider:
        body["provider"] = a.provider
    atts = []
    for f in a.attach or []:
        p = Path(f)
        mime = mimetypes.guess_type(p.name)[0] or "text/plain"
        if mime.startswith("image/"):
            atts.append({"name": p.name, "mime": mime, "data": base64.b64encode(p.read_bytes()).decode(), "encoding": "base64"})
        else:
            atts.append({"name": p.name, "mime": mime if mime.startswith("text/") else "text/plain",
                         "data": p.read_text(encoding="utf-8", errors="replace"), "encoding": "utf-8"})
    if atts:
        body["attachments"] = atts
    code, thread_id = 0, a.thread
    url = base + "/v1/runs"
    with httpx.Client(timeout=httpx.Timeout(a.timeout, connect=10)) as client:
        while True:
            approval = None
            with client.stream("POST", url, json=body) as resp:
                if resp.status_code != 200:
                    print(f"error: HTTP {resp.status_code} {resp.read().decode()[:300]}", file=sys.stderr)
                    return 1
                for ev in _events(resp):
                    thread_id = ev.get("thread_id") or thread_id
                    if a.json:
                        print(json.dumps(ev, ensure_ascii=False), flush=True)
                    t = ev.get("type")
                    if t == "message.delta" and not a.json:
                        sys.stdout.write(ev.get("delta", ""))
                        sys.stdout.flush()
                    elif t == "tool.call" and not a.json:
                        print(f"\n[tool] {ev.get('name')}", file=sys.stderr)
                    elif t == "tool.approval.required":
                        approval = ev
                    elif t == "run.error":
                        print(f"\nerror: {ev.get('code')}: {ev.get('message')}", file=sys.stderr)
                        code = 1
            if not approval:
                break
            decision = "approve" if a.approve_all else "reject"
            names = ", ".join(str(t.get("name")) for t in approval.get("tools", []))
            print(f"\n[approval] {names}: {decision}" + ("" if a.approve_all else " (use --approve-all to allow)"),
                  file=sys.stderr)
            url = f"{base}/v1/threads/{thread_id}/resume"
            body = {"decisions": [{"type": decision} for _ in approval.get("tools", [])] or [{"type": decision}]}
    if not a.json:
        sys.stdout.write("\n")
        sys.stdout.flush()
        print(f"thread: {thread_id}", file=sys.stderr)
    server.should_exit = True
    return code


def cmd_profile(a) -> int:
    paths.ensure_import_paths()
    import micro_profile as mp

    from .app import list_profiles

    data = paths.data_dir(a.data_dir)
    try:
        if a.action == "list":
            print(json.dumps(list_profiles(data), ensure_ascii=False, indent=2))
        elif a.action == "validate":
            from .app import find_profile

            p = mp.load(a.target) if a.target and Path(a.target).exists() else find_profile(a.target, data)
            env = mp.to_env(p, data / "validate-tmp")
            print(json.dumps({"valid": True, "id": p.id, "warnings": p.warnings,
                              "tool_allowlist": env["MICRO_TOOL_ALLOWLIST"].split(",")}, indent=2))
        elif a.action == "export":
            from .app import find_profile

            p = find_profile(a.target, data)
            Path(a.out or f"{p.id}.profile.zip").write_bytes(mp.export_zip(p.root))
            print(a.out or f"{p.id}.profile.zip")
        elif a.action == "import":
            p = mp.import_zip(Path(a.target).read_bytes(), data / "profiles", overwrite=a.overwrite)
            print(json.dumps({"imported": p.id, "warnings": p.warnings}))
    except mp.ProfileError as exc:
        print(f"profile error: {exc}", file=sys.stderr)
        return 2
    return 0


def cmd_info(a) -> int:
    root = paths.ensure_import_paths()
    import micro_profile as mp
    from contract import CONTRACT_VERSION

    man = json.loads((root / "upstream" / "manifest.json").read_text()) if (root / "upstream" / "manifest.json").is_file() else {}
    print(json.dumps({"product_version": __version__, "contract_version": CONTRACT_VERSION,
                      "engine": man.get("selected_engine"), "capabilities": mp.capabilities(),
                      "resources": str(root), "data_dir": str(paths.data_dir(a.data_dir)),
                      "portable": paths.portable()}, indent=2, ensure_ascii=False))
    return 0


def main(argv=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    ap = argparse.ArgumentParser(prog="micro-agent", description="CDEPilot0002 Micro Agent backend")
    ap.add_argument("--version", action="version", version=__version__)
    sub = ap.add_subparsers(dest="cmd")
    s = sub.add_parser("serve", help="start the backend (serves the web UI when bundled)")
    s.add_argument("--profile"); s.add_argument("--profiles"); s.add_argument("--default-profile")
    s.add_argument("--data-dir"); s.add_argument("--web-dir")
    s.add_argument("--no-web", action="store_true")
    s.add_argument("--host", default=os.environ.get("CHAI_HOST_BIND", "127.0.0.1"))
    s.add_argument("--port", type=int); s.add_argument("--log-level", default="info")
    r = sub.add_parser("run", help="headless one-shot run; prints the answer")
    r.add_argument("message", help="prompt text, or - for stdin"); r.add_argument("--profile")
    r.add_argument("--data-dir"); r.add_argument("--thread"); r.add_argument("--provider")
    r.add_argument("--attach", action="append"); r.add_argument("--json", action="store_true")
    r.add_argument("--approve-all", action="store_true", help="approve tool calls that need approval (default: reject)")
    r.add_argument("--timeout", type=float, default=600)
    p = sub.add_parser("profile", help="list / validate / export / import Agent Profiles")
    p.add_argument("action", choices=["list", "validate", "export", "import"]); p.add_argument("target", nargs="?")
    p.add_argument("--out"); p.add_argument("--overwrite", action="store_true"); p.add_argument("--data-dir")
    i = sub.add_parser("info", help="version, engine lineage, capabilities"); i.add_argument("--data-dir")
    a = ap.parse_args(argv)
    handlers = {"serve": cmd_serve, "run": cmd_run, "profile": cmd_profile, "info": cmd_info}
    if a.cmd is None:
        a = ap.parse_args(["serve", *(argv or [])])
    return handlers[a.cmd](a)
