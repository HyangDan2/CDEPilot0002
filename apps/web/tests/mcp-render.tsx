/**
 * rc.5 (MCP-P0-DIAG-01): render the Settings > MCP cause block from a real /v1/mcp probe entry.
 * Usage: node mcp-render.mjs <probe-server.json>  -> prints the static markup of the failed server's cause block.
 */
import { readFileSync } from "node:fs";
import { renderToStaticMarkup } from "react-dom/server";

import { DiagnosisView } from "../src/micro/Mcp";
import type { McpProbeServer } from "../src/micro/api";

const srv = JSON.parse(readFileSync(process.argv[2], "utf8")) as McpProbeServer;
if (!srv.diagnosis) throw new Error("no diagnosis in probe entry");
process.stdout.write(renderToStaticMarkup(<DiagnosisView d={srv.diagnosis} />));
