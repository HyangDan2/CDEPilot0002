#!/usr/bin/env python3
"""Verdict for one native-diag-macos.sh scenario, read from native_probe.mjs direct-mode JSON.

  macos_verdict.py PROBE.json [MESSAGE|--mcp-off]
PASS needs: /v1/healthz answered and the MCP management probe finished (state not probing/not_probed).
--mcp-off: the default profile (general) has MCP turned off, so only healthz is required there.
With MESSAGE: a real mcpilot_calculator_percentage tool call whose tool result carries 225. An answer
alone (the model saying 225 without the tool) does not count.
"""
import json
import sys

steps = {s["name"]: s for s in json.load(open(sys.argv[1], encoding="utf-8"))["steps"]}
msg = sys.argv[2] if len(sys.argv) > 2 else ""
mcp_off = msg == "--mcp-off"
if mcp_off:
    msg = ""
health = (steps.get("direct /healthz") or {}).get("status") == 200
mcp = (steps.get("direct /v1/mcp") or {}).get("body") or {}
probe = mcp.get("probe") or {} if isinstance(mcp, dict) else {}
servers = probe.get("servers") or {}
conn = {k: bool(v.get("connected")) for k, v in servers.items() if isinstance(v, dict)}
tools = {k: len(v.get("tools") or []) for k, v in servers.items() if isinstance(v, dict)}
bad = not health or (not mcp_off and probe.get("state") in (None, "probing", "not_probed"))
line = f"[verdict]{' (general profile, MCP off)' if mcp_off else ''} healthz={health} mcp_probe_state={probe.get('state')} connected={conn} tools={tools}"
if msg:
    run = steps.get("direct run") or {}
    calls = [c.get("name") for c in run.get("calls", [])]
    hit = any("225" in (r.get("content_head") or "") for r in run.get("results", [])
              if r.get("name") == "mcpilot_calculator_percentage")
    line += f" calls={calls} tool_result_225={hit}"
    bad = bad or not hit
print(line + (" FAIL" if bad else " PASS"))
sys.exit(1 if bad else 0)
