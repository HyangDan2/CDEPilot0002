#!/usr/bin/env python3
"""Frozen headless smoke: `micro-agent run` against the scripted mock provider (tests/fixtures/mock_llm.py).

Proves the frozen binary runs the vendored engine end to end (tool call + final answer) with no source tree.
This is mock-provider evidence only; it is not a live provider result.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def main(bundle: str, out: str) -> int:
    exe = Path(bundle) / ("micro-agent.exe" if os.name == "nt" else "micro-agent")
    s = socket.socket(); s.bind(("127.0.0.1", 0)); port = s.getsockname()[1]; s.close()
    mock = subprocess.Popen([sys.executable, str(ROOT / "tests" / "fixtures" / "mock_llm.py"), "--port", str(port)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.5)
    data = tempfile.mkdtemp(prefix="micro-smoke-")
    env = {**os.environ, "NVIDIA_BASE_URL": f"http://127.0.0.1:{port}/v1", "NVIDIA_MODEL": "mock-model",
           "NVIDIA_API_KEY": "test-not-a-secret", "MICRO_DATA_DIR": data}
    checks = {}
    try:
        r = subprocess.run([str(exe), "run", 'CALL word_count {"text":"a b c"}'], env=env, capture_output=True,
                           text=True, timeout=180)
        checks["tool_call_run"] = {"pass": r.returncode == 0 and "words=3" in r.stdout, "detail": r.stdout.strip()[-200:]}
        r = subprocess.run([str(exe), "run", "hello", "--json"], env=env, capture_output=True, text=True, timeout=120)
        ends = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{") and '"run.end"' in x]
        checks["stream_contract_run_end"] = {"pass": bool(ends) and ends[-1].get("status") == "completed",
                                             "detail": json.dumps(ends[-1]) if ends else r.stdout[-200:]}
        r = subprocess.run([str(exe), "profile", "list"], env=env, capture_output=True, text=True, timeout=60)
        ids = [p["id"] for p in json.loads(r.stdout)] if r.returncode == 0 else []
        checks["reference_profiles"] = {"pass": {"general", "reference-mcp"} <= set(ids), "detail": ",".join(ids)}
        # UAT-06: reference-mcp works from the bundle alone: no MCPILOT_HOME, no Node.js on PATH.
        no_node = os.pathsep.join(d for d in env.get("PATH", "").split(os.pathsep)
                                  if d and not any((Path(d) / n).is_file() for n in ("node", "node.exe")))
        mcp_env = {**{k: v for k, v in env.items() if k not in ("MCPILOT_HOME", "MICRO_NODE")}, "PATH": no_node}
        r = subprocess.run([str(exe), "run", 'CALL mcpilot_calculator_percentage {"value": 1250, "rate": 18}',
                            "--profile", "reference-mcp", "--json"], env=mcp_env, capture_output=True, text=True,
                           timeout=180)
        results = [json.loads(x) for x in r.stdout.splitlines() if x.startswith("{") and '"tool.result"' in x]
        checks["bundled_mcpilot_tool_call"] = {
            "pass": r.returncode == 0 and any(e.get("status") == "success" and "225" in e.get("content_head", "")
                                              for e in results),
            # On failure keep the stderr tail too: it carries the MCP load warning with the server's own error.
            "detail": (json.dumps(results[-1]) if results else r.stdout[-400:])
            + ("" if r.returncode == 0 and results and results[-1].get("status") == "success"
               else " | stderr: " + r.stderr.strip()[-600:])}
        r = subprocess.run([str(exe), "info"], env=env, capture_output=True, text=True, timeout=60)
        checks["info"] = {"pass": r.returncode == 0 and "CHAI" in r.stdout, "detail": r.stdout[:200]}
    finally:
        mock.terminate()
    passed = all(c["pass"] for c in checks.values())
    doc = {"kind": "frozen-headless-smoke", "provider": "scripted mock (not live)", "platform": sys.platform,
           "checks": checks, "passed": passed}
    Path(out).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    print(json.dumps(doc, indent=2))
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
