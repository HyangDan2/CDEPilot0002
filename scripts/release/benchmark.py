#!/usr/bin/env python3
"""QA-16 resource benchmark of the frozen headless bundle (Linux, /proc based).

  python scripts/release/benchmark.py BUNDLE_DIR OUT.json [--runs 10] [--asset FILE ...]

Measures: startup time to /healthz, idle RSS, peak RSS while running tasks, bundle size on disk and of
the release assets given with --asset, per-task latency and success rate.
The provider is the scripted mock (tests/fixtures/mock_llm.py), so LLM call counts and tokens are not
reported as live figures (WO-MA-R10-0001: only when live).
"""
from __future__ import annotations

import argparse
import json
import os
import platform
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
TASK = 'CALL calc {"expression": "6*7"}'


def free_port() -> int:
    s = socket.socket(); s.bind(("127.0.0.1", 0)); p = s.getsockname()[1]; s.close(); return p


def tree_rss_kb(pid: int) -> int:
    total, todo = 0, [pid]
    while todo:
        p = todo.pop()
        try:
            for line in Path(f"/proc/{p}/status").read_text().splitlines():
                if line.startswith("VmRSS:"):
                    total += int(line.split()[1])
            for t in Path(f"/proc/{p}/task").iterdir():
                kids = (t / "children").read_text().split()
                todo.extend(int(k) for k in kids)
        except (FileNotFoundError, ProcessLookupError):
            pass
    return total


def dir_bytes(p: Path) -> int:
    return sum(f.stat().st_size for f in p.rglob("*") if f.is_file())


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("bundle"); ap.add_argument("out")
    ap.add_argument("--runs", type=int, default=10); ap.add_argument("--asset", action="append", default=[])
    a = ap.parse_args()
    exe = Path(a.bundle) / "micro-agent"
    mport, port = free_port(), free_port()
    mock = subprocess.Popen([sys.executable, str(ROOT / "tests/fixtures/mock_llm.py"), "--port", str(mport)],
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    time.sleep(1.0)
    env = {**os.environ, "NVIDIA_BASE_URL": f"http://127.0.0.1:{mport}/v1", "NVIDIA_MODEL": "mock-model",
           "NVIDIA_API_KEY": "test-not-a-secret", "MICRO_DATA_DIR": tempfile.mkdtemp(prefix="micro-bench-"),
           "CHAI_HOST_PORT": str(port)}
    env.pop("MICRO_API_TOKEN", None)
    t0 = time.perf_counter()
    srv = subprocess.Popen([str(exe), "serve", "--no-web"], env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    base = f"http://127.0.0.1:{port}"
    startup = None
    with httpx.Client(timeout=5) as c:
        while time.perf_counter() - t0 < 120:
            try:
                if c.get(f"{base}/healthz").status_code == 200:
                    startup = time.perf_counter() - t0; break
            except httpx.HTTPError:
                pass
            time.sleep(0.05)
    res: dict = {"startup_s": round(startup, 3) if startup else None}
    try:
        time.sleep(5)
        res["idle_rss_mb"] = round(tree_rss_kb(srv.pid) / 1024, 1)
        peak, stop = [0], threading.Event()

        def sample():
            while not stop.is_set():
                peak[0] = max(peak[0], tree_rss_kb(srv.pid)); time.sleep(0.05)
        th = threading.Thread(target=sample, daemon=True); th.start()
        lat, ok = [], 0
        with httpx.Client(timeout=120) as c:
            for _ in range(a.runs):
                t = time.perf_counter(); text, end = "", None
                with c.stream("POST", f"{base}/v1/runs", json={"message": TASK}) as r:
                    for line in r.iter_lines():
                        if line.startswith("data:"):
                            ev = json.loads(line[5:].strip())
                            if ev.get("type") == "message.delta":
                                text += ev.get("delta", "")
                            if ev.get("type") in ("run.end", "run.error"):
                                end = ev
                lat.append(time.perf_counter() - t)
                ok += int(bool(end) and end.get("type") == "run.end" and end.get("status") == "completed" and "42" in text)
        stop.set(); th.join()
        res["active_peak_rss_mb"] = round(peak[0] / 1024, 1)
        res["task"] = TASK
        res["runs"] = a.runs
        res["success_rate"] = f"{ok}/{a.runs}"
        res["latency_s"] = {"median": round(statistics.median(lat), 3), "p90": round(sorted(lat)[int(0.9 * (len(lat) - 1))], 3),
                            "max": round(max(lat), 3)}
    finally:
        srv.terminate(); mock.terminate()
        try:
            srv.wait(10)
        except subprocess.TimeoutExpired:
            srv.kill()
    res["bundle_dir_mb"] = round(dir_bytes(Path(a.bundle)) / 1e6, 1)
    res["assets_mb"] = {Path(f).name: round(Path(f).stat().st_size / 1e6, 1) for f in a.asset if Path(f).is_file()}
    doc = {"qa": "QA-16", "provider": "scripted mock (not live): LLM call count and tokens not reported",
           "environment": {"platform": platform.platform(), "cpus": os.cpu_count(), "python": platform.python_version()},
           "results": res,
           "passed": bool(startup) and res.get("success_rate") == f"{a.runs}/{a.runs}"}
    Path(a.out).write_text(json.dumps(doc, indent=2), encoding="utf-8")
    print(json.dumps(doc, indent=2))
    return 0 if doc["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
