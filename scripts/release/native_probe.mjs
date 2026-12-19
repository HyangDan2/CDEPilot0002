#!/usr/bin/env node
/**
 * Native desktop probe (WO-MA-R10-UAT-HF01 Phase 00 / HF-02, HF-12, HF-13, HF-19).
 *
 * Attaches to the packaged Micro Agent WebView2 over the Chrome DevTools Protocol (CDP). The shell is NOT
 * modified: CDP is enabled from outside with WEBVIEW2_ADDITIONAL_BROWSER_ARGUMENTS=--remote-debugging-port=N.
 * Every IPC call goes through the real window.__TAURI__.core.invoke of the real shell, so a denial here is
 * the real Tauri ACL or the real Rust origin guard, never a mock.
 *
 * A CDP failure is recorded as "cdp_unavailable" and is never read as a product pass or failure.
 *
 * Usage: node native_probe.mjs <page|recovery|run|ui> --cdp 9222 --out result.json [--message "..."]
 * Secrets: values of NVIDIA_API_KEY / OPENAI_API_KEY in this process env are scrubbed from every output.
 */
import { writeFileSync } from "node:fs";

const argv = process.argv.slice(2);
const mode = argv[0];
const opt = (name, dflt) => {
  const i = argv.indexOf(`--${name}`);
  return i >= 0 ? argv[i + 1] : dflt;
};
const CDP = Number(opt("cdp", "9222"));
const OUT = opt("out", `probe-${mode}.json`);
const SECRETS = ["NVIDIA_API_KEY", "OPENAI_API_KEY"].map((k) => process.env[k]).filter((v) => v && v.length > 6);
const scrub = (text) => SECRETS.reduce((s, v) => s.split(v).join("***"), text);
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const result = { mode, cdp_port: CDP, started: new Date().toISOString(), steps: [] };
const step = (name, data) => {
  result.steps.push({ name, at: new Date().toISOString(), ...data });
  console.log(`[${name}]`, scrub(JSON.stringify(data)).slice(0, 1800));
};
const save = () => writeFileSync(OUT, scrub(JSON.stringify(result, null, 2)));

async function targets() {
  const r = await fetch(`http://127.0.0.1:${CDP}/json/list`);
  return (await r.json()).filter((t) => t.type === "page");
}

async function waitTarget(pred, timeoutMs, label) {
  const end = Date.now() + timeoutMs;
  let last = [];
  let cdpSeen = false;
  while (Date.now() < end) {
    try {
      last = await targets();
      cdpSeen = true;
      const hit = last.find(pred);
      if (hit) return hit;
    } catch {
      /* CDP endpoint not up yet */
    }
    await sleep(500);
  }
  step(`wait_${label}`, { ok: false, cdp_reachable: cdpSeen, targets: last.map((t) => t.url) });
  return null;
}

class Session {
  constructor(ws) {
    this.ws = ws;
    this.id = 0;
    this.pending = new Map();
    ws.addEventListener("message", (ev) => {
      const msg = JSON.parse(typeof ev.data === "string" ? ev.data : ev.data.toString());
      if (msg.id && this.pending.has(msg.id)) {
        this.pending.get(msg.id)(msg);
        this.pending.delete(msg.id);
      }
    });
  }
  static async open(target) {
    const ws = new WebSocket(target.webSocketDebuggerUrl);
    await new Promise((ok, bad) => {
      ws.addEventListener("open", ok, { once: true });
      ws.addEventListener("error", bad, { once: true });
    });
    return new Session(ws);
  }
  send(method, params = {}, timeoutMs = 30000) {
    const id = ++this.id;
    return new Promise((ok, bad) => {
      const timer = setTimeout(() => {
        this.pending.delete(id);
        bad(new Error(`CDP timeout: ${method}`));
      }, timeoutMs);
      this.pending.set(id, (msg) => {
        clearTimeout(timer);
        msg.error ? bad(new Error(`${method}: ${msg.error.message}`)) : ok(msg.result);
      });
      this.ws.send(JSON.stringify({ id, method, params }));
    });
  }
  async eval(expression, timeoutMs = 30000) {
    const r = await this.send("Runtime.evaluate", { expression, awaitPromise: true, returnByValue: true }, timeoutMs);
    if (r.exceptionDetails) return { exception: r.exceptionDetails.exception?.description ?? r.exceptionDetails.text };
    return r.result.value;
  }
  close() {
    try {
      this.ws.close();
    } catch {
      /* ignore */
    }
  }
}

const IDENTITY = `(() => ({
  href: location.href, origin: location.origin,
  tauri_global: typeof globalThis.__TAURI__, invoke: typeof globalThis.__TAURI__?.core?.invoke,
  internals: typeof globalThis.__TAURI_INTERNALS__,
  window_label: globalThis.__TAURI_INTERNALS__?.metadata?.currentWindow?.label ?? null,
  webview_label: globalThis.__TAURI_INTERNALS__?.metadata?.currentWebview?.label ?? null,
  user_agent: navigator.userAgent
}))()`;

const invokeExpr = (cmd) => `(async () => {
  const t0 = performance.now();
  try {
    const v = await globalThis.__TAURI__.core.invoke(${JSON.stringify(cmd)});
    if (v && Array.isArray(v.log_tail)) v.log_tail = v.log_tail.slice(-6);
    return { ok: true, ms: Math.round(performance.now() - t0), value: v };
  } catch (e) {
    let error = e;
    try { error = typeof e === "string" ? e : JSON.parse(JSON.stringify(e)); } catch { error = String(e); }
    const text = typeof error === "string" ? error : JSON.stringify(error);
    const layer = /not allowed|ACL|capabilit|permission/i.test(text) ? "tauri_acl"
      : (error && error.stage) ? error.stage : "unknown";
    return { ok: false, ms: Math.round(performance.now() - t0), layer, error };
  }
})()`;

const httpExpr = (path) => `(async () => {
  try {
    const r = await fetch(${JSON.stringify(path)});
    const text = await r.text();
    return { status: r.status, body: text.slice(0, 6000) };
  } catch (e) { return { error: String(e) }; }
})()`;

async function probeInvoke(s, cmds, label) {
  const out = {};
  for (const cmd of cmds) out[cmd] = await s.eval(invokeExpr(cmd), 90000);
  step(`invoke_${label}`, { results: out });
  return out;
}

async function pageMode() {
  const t = await waitTarget((x) => /^http:\/\/127\.0\.0\.1:\d+\//.test(x.url), Number(opt("timeout", "90000")), "app_page");
  if (!t) {
    result.verdict = "cdp_unavailable_or_no_app_page";
    return;
  }
  const s = await Session.open(t);
  await sleep(2500); // let the SPA mount; only for the text snapshot, not a readiness fix
  step("identity", { value: await s.eval(IDENTITY) });
  // Feature command (default.json, remote 127.0.0.1) must be allowed; recovery commands must be denied.
  await probeInvoke(s, ["chai_backend_info", "chai_backend_status", "chai_restart_backend"], "app_origin");
  const http = {};
  for (const p of ["/healthz", "/v1/capabilities", "/v1/profile", "/v1/profiles", "/v1/mcp", "/v1/settings"]) {
    http[p] = await s.eval(httpExpr(p));
  }
  step("http_from_page", { results: http });
  step("ui_text", { value: await s.eval("document.body.innerText.slice(0, 1500)") });
  // rc.4+ (FIX-02): the page's own readiness marker; absent on older builds.
  step("readiness", { value: await s.eval(`(() => { const m = document.querySelector('[data-testid="readiness"]');
    const f = document.querySelector('[data-testid="readiness-failure"]');
    return m ? { state: m.dataset.state, ipc: m.dataset.ipc, failure: f ? { kind: f.dataset.kind, text: f.innerText } : null } : null; })()`) });
  await shot(s, opt("shot", ""));
  s.close();
  result.verdict = "probed";
}

async function shot(s, path) {
  if (!path) return;
  try {
    const r = await s.send("Page.captureScreenshot", { format: "png" });
    writeFileSync(path, Buffer.from(r.data, "base64"));
    step("screenshot", { path });
  } catch (e) {
    step("screenshot", { error: String(e) });
  }
}

async function uiMode() {
  // Open the Compact settings sheet without any chat, record what is reachable (Phase 00 #4, #10; HF-19).
  const t = await waitTarget((x) => /^http:\/\/127\.0\.0\.1:\d+\//.test(x.url), 90000, "app_page");
  if (!t) {
    result.verdict = "cdp_unavailable_or_no_app_page";
    return;
  }
  const s = await Session.open(t);
  const clicked = await s.eval(`(async () => {
    for (let i = 0; i < 40 && !document.querySelector('[data-testid="open-settings"]'); i++) await new Promise(r => setTimeout(r, 250));
    const b = document.querySelector('[data-testid="open-settings"]'); if (!b) return "no settings button";
    b.click(); await new Promise(r => setTimeout(r, 1200));
    const sheet = document.querySelector('[data-testid="settings"]');
    const tabs = sheet ? [...sheet.querySelectorAll('button,[role=tab]')].map(x => x.innerText.trim()).filter(Boolean) : [];
    const mcpTab = [...(sheet?.querySelectorAll('button,[role=tab]') ?? [])].find(x => /MCP/i.test(x.innerText));
    let mcp = null;
    if (mcpTab) {
      mcpTab.click();
      // Wait for the probe result the tab shows (rc.4+); older builds have no state marker.
      for (let i = 0; i < 60; i++) {
        const st = document.querySelector('[data-testid="mcp-state"]')?.dataset.state;
        if (st && st !== "not_probed" && st !== "probing") break;
        await new Promise(r => setTimeout(r, 500));
      }
      const panel = document.querySelector('[data-testid="mcp-panel"]');
      mcp = panel ? {
        state: panel.querySelector('[data-testid="mcp-state"]')?.dataset.state ?? null,
        servers: [...panel.querySelectorAll('[data-testid^="mcp-server-"]')].filter(x => !/mcp-server-(error|state|diagnosis|hint)$/.test(x.dataset.testid)).map(x => x.dataset.testid),
        tools: [...panel.querySelectorAll('[data-testid="mcp-tool"]')].map(x => x.innerText.split("\n")[0].trim()).slice(0, 20),
        errors: [...panel.querySelectorAll('[data-testid="mcp-server-error"]')].map(x => x.innerText.slice(0, 500)),
        // rc.5+ (MCP-P0-DIAG-01): the cause shown on screen when a server fails, and the runtime warnings.
        diagnosis: [...panel.querySelectorAll('[data-testid="mcp-server-diagnosis"]')].map(x => ({ fatal: x.dataset.fatal, exit: x.dataset.exit, text: x.innerText.slice(0, 900) })),
        hints: [...panel.querySelectorAll('[data-testid="mcp-server-hint"]')].map(x => x.innerText.slice(0, 300)),
        warnings: [...panel.querySelectorAll('[data-testid="mcp-warning"]')].map(x => x.innerText.slice(0, 500)),
        locked: Boolean(panel.querySelector('[data-testid="mcp-locked"]')),
        disabled: Boolean(document.querySelector('[data-testid="mcp-disabled"]')),
        recheck: Boolean(panel.querySelector('[data-testid="mcp-recheck"]')),
      } : { disabled: Boolean(document.querySelector('[data-testid="mcp-disabled"]')) };
    }
    const about = document.querySelector('[data-testid="tab-about"]');
    let aboutReadiness = null;
    if (about) { about.click(); await new Promise(r => setTimeout(r, 600));
      aboutReadiness = document.querySelector('[data-testid="about-readiness"]')?.innerText ?? null; }
    if (mcpTab) { mcpTab.click(); await new Promise(r => setTimeout(r, 400)); }
    return { sheet: Boolean(sheet), tabs, mcp_tab: Boolean(mcpTab), mcp, about_readiness: aboutReadiness,
             mcp_panel: document.querySelector('[data-testid="mcp-panel"]')?.innerText?.slice(0, 3000) ?? null };
  })()`, 60000);
  step("settings_sheet", { value: clicked });
  await shot(s, opt("shot", ""));
  s.close();
  result.verdict = "probed";
}

async function recoveryMode() {
  const t = await waitTarget((x) => x.url.includes("/recovery.html"), 30000, "recovery_page");
  if (!t) {
    result.verdict = "no_recovery_page";
    return;
  }
  let s = await Session.open(t);
  await sleep(4000); // recovery page polls status every 1.5s; read what the user sees
  step("recovery_identity", { value: await s.eval(IDENTITY) });
  step("recovery_text", { value: await s.eval("document.body.innerText.slice(0, 800)") });
  await shot(s, opt("shot", ""));
  await probeInvoke(s, ["chai_backend_status", "chai_backend_info"], "recovery_origin");
  const restart = await s.eval(invokeExpr("chai_restart_backend"), 120000);
  step("restart", { value: restart });
  s.close();
  const back = await waitTarget((x) => /^http:\/\/127\.0\.0\.1:\d+\//.test(x.url), 60000, "app_after_restart");
  if (back) {
    s = await Session.open(back);
    await sleep(1500);
    step("after_restart_identity", { value: await s.eval(IDENTITY) });
    await probeInvoke(s, ["chai_backend_info", "chai_backend_status"], "new_origin");
    step("after_restart_caps", { value: await s.eval(httpExpr("/v1/capabilities")) });
    s.close();
  }
  result.verdict = "probed";
}

async function runMode() {
  // A real chat run from the real page origin. Tool events come from the backend stream (not from the model text).
  const t = await waitTarget((x) => /^http:\/\/127\.0\.0\.1:\d+\//.test(x.url), 90000, "app_page");
  if (!t) {
    result.verdict = "cdp_unavailable_or_no_app_page";
    return;
  }
  const s = await Session.open(t);
  const message = opt("message", "What is 18% of 1250?");
  const run = await s.eval(`(async () => {
    const r = await fetch("/v1/runs", { method: "POST", headers: { "content-type": "application/json" },
      body: JSON.stringify({ message: ${JSON.stringify(message)} }) });
    if (!r.ok) return { status: r.status, body: (await r.text()).slice(0, 2000) };
    const text = await r.text();
    const events = text.split("\\n").filter(l => l.startsWith("data:")).map(l => { try { return JSON.parse(l.slice(5)); } catch { return null; } }).filter(Boolean);
    const calls = events.filter(e => e.type === "tool.call").map(e => ({ name: e.name, args: e.args ?? e.input ?? null }));
    const results = events.filter(e => e.type === "tool.result").map(e => ({ name: e.name, status: e.status, content_head: String(e.content_head ?? "").slice(0, 400) }));
    const answer = events.filter(e => e.type === "message.delta").map(e => e.delta ?? "").join("");
    const end = events.filter(e => e.type === "run.end").pop() ?? null;
    return { status: r.status, event_types: [...new Set(events.map(e => e.type))], calls, results,
             answer: answer.slice(0, 800), end, errors: events.filter(e => /error/.test(e.type)).slice(0, 3) };
  })()`, 240000);
  step("run", { message, value: run });
  step("mcp_after_run", { value: await s.eval(httpExpr("/v1/mcp")) });
  s.close();
  result.verdict = "probed";
}


async function directMode() {
  // No CDP: talk to the shell's own sidecar over HTTP (port found by the caller from the sidecar PID).
  // This proves backend/MCP behaviour of the packaged sidecar only, never WebView2 UI or Tauri IPC.
  const base = opt("base", "");
  if (!base) throw new Error("--base is required");
  const get = async (path) => {
    try {
      const r = await fetch(base + path);
      const text = await r.text();
      let body; try { body = JSON.parse(text); } catch { body = text.slice(0, 1500); }
      return { status: r.status, body };
    } catch (e) { return { error: String(e) }; }
  };
  for (const path of ["/healthz", "/v1/capabilities", "/v1/profile", "/v1/mcp"]) step(`direct ${path}`, await get(path));
  const message = opt("message", "");
  if (message) {
    try {
      const r = await fetch(base + "/v1/runs", { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ message }) });
      const text = await r.text();
      const events = text.split("\n").filter((l) => l.startsWith("data:")).map((l) => { try { return JSON.parse(l.slice(5)); } catch { return null; } }).filter(Boolean);
      step("direct run", {
        message, status: r.status,
        calls: events.filter((e) => e.type === "tool.call").map((e) => ({ name: e.name, args: e.args ?? e.input ?? null })),
        results: events.filter((e) => e.type === "tool.result").map((e) => ({ name: e.name, status: e.status, content_head: String(e.content_head ?? "").slice(0, 300) })),
        answer: events.filter((e) => e.type === "message.delta").map((e) => e.delta ?? "").join("").slice(0, 600),
        errors: events.filter((e) => /error/.test(e.type)).slice(0, 3),
        body_head: r.ok ? undefined : text.slice(0, 800),
      });
    } catch (e) { step("direct run", { error: String(e) }); }
    step("direct /v1/mcp after run", await get("/v1/mcp"));
  }
  result.verdict = "probed_direct_http";
}

const modes = { direct: directMode, page: pageMode, recovery: recoveryMode, run: runMode, ui: uiMode };
try {
  if (!modes[mode]) throw new Error(`unknown mode ${mode}`);
  await modes[mode]();
} catch (e) {
  result.verdict = "probe_error";
  step("probe_error", { error: String(e?.stack ?? e) });
}
result.finished = new Date().toISOString();
save();
