# MCP RC4 offline diagnostic (WO-MA-R10-MCP-P0-DIAG-01)

Diagnosis only. Changes nothing in the product, the bundle, settings or security policy. No downloads, installs or external calls.

1. Copy `mcp-rc4-diagnostic.ps1` and `mcp-rc4-diagnostic-helper.mjs` into the failing `MicroAgent` folder (next to `MicroAgent.exe`).
2. Quit Micro Agent (or leave it running to add D10/D11), open PowerShell in that folder and run:
   `powershell -NoProfile -File .\mcp-rc4-diagnostic.ps1`
   If scripts are blocked by policy, do not change the policy; run the Node-only part instead:
   `.\sidecar\micro-agent\_internal\runtime\node\node.exe .\mcp-rc4-diagnostic-helper.mjs all --bundle . --out helper-all.json`
3. Submit `MCP_RC4_DIAGNOSTIC_EVIDENCE.json` and `SUMMARY.txt` from `mcp-diag-<time>\` after reading them. Keep `local-only\` on the PC.

`.github/workflows/diag-mcp-rc4.yml` checks the tool on a GitHub-hosted Windows runner with fault injection. That is not a closed-network result.
