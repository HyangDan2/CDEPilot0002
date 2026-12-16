// mcp-rc4-diagnostic-helper.mjs - offline MCP stdio diagnostic for Micro Agent 1.0.0-rc.4 (WO-MA-R10-MCP-P0-DIAG-01)
// Runs with the Node.js that ships inside the bundle. No network, no installs, no product changes.
// Normally started by mcp-rc4-diagnostic.ps1. It can also run alone when PowerShell scripts are not allowed:
//   <bundle>\sidecar\micro-agent\_internal\runtime\node\node.exe mcp-rc4-diagnostic-helper.mjs all --bundle <folder with MicroAgent.exe> --out result.json
// Modes:
//   inventory --resources <dir> --out <file>          D01 hashes as Node sees the files, D04 loader path checks
//   session   --node <exe> --main <main.js> --cwd <dir> --env sdk|full --out <file> [--timeout ms]   D05-D09
//   all       --bundle <dir> --out <file>              inventory + session (sdk env) on the bundled runtime
import { spawn } from 'node:child_process';
import { createHash } from 'node:crypto';
import { lstatSync, readFileSync, realpathSync, writeFileSync, existsSync, statSync } from 'node:fs';
import { realpath as realpathAsync, lstat as lstatAsync } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';

const EXPECTED = {"candidate":{"version":"1.0.0-rc.4","zip":"MicroAgent-1.0.0-rc.4-windows-x64-portable.zip","zip_sha256":"0e579dbd4b9bae3317aab20a63192ff8f2f9c37d9739fe8759085444edc18113","build_commit":"bb58c09ee24a06ddd31c4853d26030d0b354b7237a7af9cffcf6abba41285345","node":"v22.24.0"},"files":[{"path":"runtime/mcpilot/BUILD_INFO.json","sha256":"7a32193db54a45c27cf48c2f9e23fa5ea57ac5c9665898036438ba28676a1dd8"},{"path":"runtime/mcpilot/LICENSE","sha256":"4edccfc938f6b21c9639e99acf67abd946786e7d771497da1a906f24d984c721"},{"path":"runtime/mcpilot/THIRD_PARTY_NOTICES.txt","sha256":"64edd24473569d41b11dce9e67487fb17e1e635e6f03a9182822bb9f4c604d99"},{"path":"runtime/mcpilot/apps/server/dist/main.js","sha256":"3929ed5560c728f8e15038f9b365458081e836d56a68e7323d2173c497cc9fa1"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/COMPOSITION_MANIFEST_SCHEMA.json","sha256":"2a314fd2494f8c35813bc0b5c135c1ceef1ccce1589aebd58053ad174fc15606"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/MODULE_MANIFEST_SCHEMA.json","sha256":"37a5da4ac2eab5e36093c0f675885c77eadda7b0807b0a451a72a55e35921754"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/catalog.json","sha256":"9585b2083739861ae3fe345d5349ffc65126252f09081a197ca835523965b43b"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/calculator-2d404b25ac68ad0a8c727305c32d0d43ed3548720b1fa67767aba6d9a9a94364/LICENSE","sha256":"4edccfc938f6b21c9639e99acf67abd946786e7d771497da1a906f24d984c721"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/calculator-2d404b25ac68ad0a8c727305c32d0d43ed3548720b1fa67767aba6d9a9a94364/index.mjs","sha256":"55bb7d8211c69b420e725f5ade86c4f4d23a796fe2dc7741d6831a27cf2029f0"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/calculator-c7011b77fd49ab028408c910e60049ca07b5b41f23e86868285ea8794344fcfc.json","sha256":"c7011b77fd49ab028408c910e60049ca07b5b41f23e86868285ea8794344fcfc"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/text-utility-7c181d866f521245d87979756c78fb499db7444ca14315e8bd0a0a1cccbf6580.json","sha256":"7c181d866f521245d87979756c78fb499db7444ca14315e8bd0a0a1cccbf6580"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/text-utility-ddf99b4bcdbc142cfef4ea358ab37805cdb341aafaf7e8b3f49a0b1c2b627019/LICENSE","sha256":"4edccfc938f6b21c9639e99acf67abd946786e7d771497da1a906f24d984c721"},{"path":"runtime/mcpilot/apps/server/dist/platform-assets/modules/text-utility-ddf99b4bcdbc142cfef4ea358ab37805cdb341aafaf7e8b3f49a0b1c2b627019/index.mjs","sha256":"deadc509ee7616f35b3d6ad98d6f024045582d71b69b4a99ee07c2a1830d266c"},{"path":"runtime/node/node.exe","sha256":"f691be7921d1e32d13307f3ed4ef16958d2ea36b69586c5a51043cbd220ca825"},{"path":"profiles/reference-mcp/profile.yaml","sha256":"c4ae631434bfadd292b6be7e9c02a2592f7052f448edaa80e2408753bfda9ff5"},{"path":"../../../MicroAgent.exe","sha256":"38c1235513e8c9797449d4a95eac168605d5b1560774773a33769e7f6d683e53"},{"path":"../micro-agent.exe","sha256":"07c5a6103098528a98110472232484a89f657ee40e5c3aa127684cf0921a27a6"}]};
// Variables the official MCP Python SDK (mcp 1.30, used by the backend) passes to a stdio server on Windows when
// the server config has no env of its own. The reference-mcp profile sets none, so this is what the real host passes.
const SDK_ENV = ['APPDATA', 'HOMEDRIVE', 'HOMEPATH', 'LOCALAPPDATA', 'PATH', 'PATHEXT', 'PROCESSOR_ARCHITECTURE',
  'SYSTEMDRIVE', 'SYSTEMROOT', 'TEMP', 'USERNAME', 'USERPROFILE'];
const PROTOCOL = '2025-11-25';

function args(argv) {
  const out = { _: [] };
  for (let i = 0; i < argv.length; i += 1) {
    if (argv[i].startsWith('--')) { out[argv[i].slice(2)] = argv[i + 1]; i += 1; } else out._.push(argv[i]);
  }
  return out;
}
const now = () => new Date().toISOString();
const sha = (buf) => createHash('sha256').update(buf).digest('hex');
const samePath = (a, b) => (process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b);
const short = (s, n = 4000) => (s && s.length > n ? `${s.slice(0, n)}...[${s.length - n} more chars]` : s);
function errInfo(e) { return e ? { code: e.code ?? null, name: e.name, message: String(e.message).slice(0, 300) } : null; }

// ---------------------------------------------------------------- D01 (Node view) + D04
async function inventory(resources) {
  const res = { mode: 'inventory', started: now(), node: { version: process.version, arch: process.arch, execPath: process.execPath },
    resources, files: [], d04: { checks: [], first_failure: null, loader_code: null } };
  for (const f of EXPECTED.files) {
    const p = join(resources, ...f.path.split('/'));
    const row = { path: f.path, length: p.length, exists: false };
    try {
      const st = lstatSync(p);
      row.exists = true; row.symlink = st.isSymbolicLink(); row.nlink = st.nlink; row.size = st.size;
      const data = readFileSync(p);
      row.sha256_node = sha(data); row.match = row.sha256_node === f.sha256;
      row.first_bytes_hex = data.subarray(0, 4).toString('hex');
    } catch (e) { row.error = errInfo(e); }
    res.files.push(row);
  }
  // Replicate ModuleLoader.open + verify path checks (packages/platform/src/loader.ts L44-72, L191-207, L214-260)
  const check = (name, ok, detail, code) => {
    res.d04.checks.push({ name, ok, ...detail });
    if (!ok && !res.d04.first_failure) { res.d04.first_failure = name; res.d04.loader_code = code; }
    return ok;
  };
  const home = join(resources, 'runtime', 'mcpilot');
  const mainJs = join(home, 'apps', 'server', 'dist', 'main.js');
  const nodeExe = join(resources, 'runtime', 'node', process.platform === 'win32' ? 'node.exe' : 'node');
  // The backend builds MICRO_NODE / MCPILOT_HOME from resources_root().resolve() (paths.py), i.e. the canonical path.
  try { res.canonical = { node: realpathSync.native(nodeExe), main: realpathSync.native(mainJs) }; } catch (e) { res.canonical = { error: errInfo(e) }; }
  // Check the path the product really uses: the backend passes the canonical (resolved) path to node.
  const mainForChecks = res.canonical.main || mainJs;
  res.d04.checked_path = res.canonical.main ? 'canonical path, as the backend passes it' : 'given path';
  res.d04.given_path_differs_from_canonical = res.canonical.main ? !samePath(res.canonical.main, mainJs) : null;
  try {
    // Node turns the entry script into import.meta.url through its JS realpath (symlinks only).
    const entryJs = realpathSync(mainForChecks);
    const entryNative = realpathSync.native(mainForChecks);
    check('entry_realpath', true, { entry_logical: mainForChecks, entry_js_realpath: entryJs, entry_native_realpath: entryNative,
      js_equals_logical: samePath(entryJs, mainForChecks), native_equals_logical: samePath(entryNative, mainForChecks) });
    const assets = join(dirname(entryJs), 'platform-assets');
    const catalogPath = resolve(join(assets, 'catalog.json'));
    const root = dirname(catalogPath);
    const rootStat = await lstatAsync(root);
    if (!check('catalog_root_lstat', !rootStat.isSymbolicLink() && rootStat.isDirectory(), { root }, 'INVALID_ARTIFACT_PATH')) return res;
    const rootReal = await realpathAsync(root);
    if (!check('catalog_root_realpath', samePath(rootReal, root), { root, realpath: rootReal }, 'INVALID_CATALOG')) return res;
    let catalog;
    try { catalog = JSON.parse(readFileSync(catalogPath, 'utf8')); check('catalog_json', true, {}); } catch (e) {
      check('catalog_json', false, { error: errInfo(e) }, 'STARTUP_FAILED or INVALID_CATALOG'); return res;
    }
    const within = async (base, rel, directory) => {
      let p = base;
      const parts = rel.split('/');
      for (const [i, part] of parts.entries()) {
        p = join(p, part);
        const st = await lstatAsync(p);
        const isDir = i < parts.length - 1 || directory;
        if (st.isSymbolicLink() || (isDir ? !st.isDirectory() : (!st.isFile() || st.nlink !== 1))) {
          throw Object.assign(new Error(`bad entry ${rel} at ${part} (symlink=${st.isSymbolicLink()} dir=${st.isDirectory()} nlink=${st.nlink})`), { code: 'INVALID_ARTIFACT_PATH' });
        }
      }
      const real = await realpathAsync(p);
      if (!samePath(real, p)) throw Object.assign(new Error(`realpath differs: ${real}`), { code: 'INVALID_ARTIFACT_PATH' });
      return p;
    };
    for (const entry of catalog.entries) {
      const id = entry.moduleId;
      try {
        const mp = await within(root, entry.manifest, false);
        const bytes = readFileSync(mp);
        if (!check(`${id}:manifest_hash`, sha(bytes) === entry.manifestSha256, { expected: entry.manifestSha256, actual: sha(bytes) }, 'INVALID_MANIFEST_HASH')) return res;
        const manifest = JSON.parse(bytes.toString('utf8'));
        const range = manifest.compatibility?.nodeRange ?? '';
        const major = Number(process.version.slice(1).split('.')[0]);
        const need = Number((range.match(/>=\s*(\d+)/) || [])[1] ?? 0);
        if (!check(`${id}:node_range`, major >= need, { nodeRange: range, node: process.version }, 'INCOMPATIBLE_MODULE')) return res;
        const tree = await within(root, entry.tree, true);
        await within(tree, manifest.license.file, false);
        const ep = await within(tree, manifest.entryPoint.path, false);
        check(`${id}:paths`, true, { entry: ep });
      } catch (e) {
        check(`${id}:paths`, false, { error: errInfo(e) }, e.code === 'INVALID_ARTIFACT_PATH' ? 'INVALID_ARTIFACT_PATH'
          : `loader rejects the module (file error ${e.code ?? e.name}); the server's own code is in the session fatal_code`);
        return res;
      }
    }
  } catch (e) {
    check('entry_or_root', false, { error: errInfo(e) }, `file error ${e.code ?? e.name}`);
  }
  res.finished = now();
  return res;
}

// ---------------------------------------------------------------- D05-D09 in one session
function session({ node, main, cwd, envMode, timeout }) {
  return new Promise((done) => {
    const T = Number(timeout) || 20000;
    const res = { mode: 'session', env_mode: envMode, started: now(), command: node, args: [main, '--stdio', '--no-http'], cwd,
      stages: {}, first_failure: null, classification: null, stdout_non_json: [], notifications: [], exit: null };
    const env = {};
    if (envMode === 'full') Object.assign(env, process.env);
    else for (const k of SDK_ENV) { const v = process.env[k] ?? process.env[Object.keys(process.env).find((x) => x.toUpperCase() === k) ?? '']; if (v !== undefined) env[k] = v; }
    res.env_keys = Object.keys(env).sort();
    const t0 = Date.now();
    let stderr = ''; let buf = ''; const waiters = []; const messages = []; let exited = false; let stdinClosedByUs = false;
    const stage = (id, ok, detail) => {
      res.stages[id] = { ok, at_ms: Date.now() - t0, ...detail };
      if (!ok && !res.first_failure) res.first_failure = id;
    };
    let child;
    try {
      child = spawn(node, res.args, { cwd, env, stdio: ['pipe', 'pipe', 'pipe'], windowsHide: true });
    } catch (e) { stage('D05', false, { reason: 'spawn_threw', error: errInfo(e) }); return finish(); }
    res.pid = child.pid ?? null;
    child.on('error', (e) => { if (!res.spawn_error) res.spawn_error = errInfo(e); });
    child.stderr.on('data', (d) => { if (stderr.length < 16000) stderr += d.toString('utf8'); });
    child.stdout.on('data', (d) => {
      buf += d.toString('utf8');
      let i;
      while ((i = buf.indexOf('\n')) >= 0) {
        const line = buf.slice(0, i).replace(/\r$/, ''); buf = buf.slice(i + 1);
        if (!line.trim()) continue;
        let msg;
        try { msg = JSON.parse(line); } catch { res.stdout_non_json.push(short(line, 300)); continue; }
        if (msg.id === undefined) res.notifications.push(msg.method ?? 'unknown');
        messages.push(msg);
        for (const w of [...waiters]) w();
      }
    });
    child.on('exit', (code, signal) => {
      exited = true;
      res.exit = { code, signal, at_ms: Date.now() - t0, after_our_stdin_close: stdinClosedByUs };
      for (const w of [...waiters]) w();
    });
    const send = (obj) => child.stdin.write(`${JSON.stringify(obj)}\n`);
    const waitFor = (id, ms) => new Promise((ok) => {
      const timer = setTimeout(() => { remove(); ok({ timeout: true }); }, ms);
      const check = () => {
        const m = messages.find((x) => x.id === id);
        if (m) { clearTimeout(timer); remove(); ok({ msg: m }); } else if (exited) { clearTimeout(timer); remove(); ok({ exited: true }); }
      };
      const remove = () => { const k = waiters.indexOf(check); if (k >= 0) waiters.splice(k, 1); };
      waiters.push(check); check();
    });
    const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
    const failClass = {
      D05: 'MCPilot startup / catalog / module / config (server exited before the handshake)',
      D06: 'stdio framing / handshake / stdout / pipe',
      D07: 'discovery / module registry / protocol',
      D08: 'dispatch / tool schema / execution',
    };
    (async () => {
      await sleep(1500);
      if (res.spawn_error) { stage('D05', false, { reason: 'spawn_error', error: res.spawn_error }); res.classification = 'Runtime execution / OS policy / binary integrity (spawn refused)'; return finish(); }
      if (exited) { stage('D05', false, { reason: 'exited_before_initialize' }); res.classification = failClass.D05; return finish(); }
      stage('D05', true, { reason: 'alive_after_1500ms' });
      send({ jsonrpc: '2.0', id: 1, method: 'initialize', params: { protocolVersion: PROTOCOL, capabilities: {}, clientInfo: { name: 'mcp-rc4-diagnostic', version: '1.0' } } });
      let r = await waitFor(1, T);
      if (!r.msg || r.msg.error) {
        stage('D06', false, { reason: r.timeout ? 'timeout' : r.exited ? 'exited_before_initialize_response' : 'error_response', error: r.msg?.error ?? null });
        res.classification = r.exited ? failClass.D05 : failClass.D06; return finish();
      }
      const ir = r.msg.result || {};
      stage('D06', true, { protocolVersion: ir.protocolVersion, serverInfo: ir.serverInfo, tools_capability: ir.capabilities?.tools ?? null });
      send({ jsonrpc: '2.0', method: 'notifications/initialized' });
      send({ jsonrpc: '2.0', id: 2, method: 'tools/list', params: {} });
      r = await waitFor(2, T);
      const tools = r.msg?.result?.tools;
      if (!Array.isArray(tools)) {
        stage('D07', false, { reason: r.timeout ? 'timeout' : r.exited ? 'exited' : 'bad_response', error: r.msg?.error ?? null });
        res.classification = failClass.D07; return finish();
      }
      const names = tools.map((t) => t.name);
      stage('D07', tools.length === 6, { count: tools.length, names });
      if (tools.length !== 6) res.classification = failClass.D07;
      const pct = tools.find((t) => /percentage/.test(t.name) && t.inputSchema?.properties?.value && t.inputSchema?.properties?.rate);
      if (!pct) { stage('D08', false, { reason: 'percentage_tool_not_in_list' }); res.classification ??= failClass.D08; return finish(); }
      send({ jsonrpc: '2.0', id: 3, method: 'tools/call', params: { name: pct.name, arguments: { value: 1250, rate: 18 } } });
      r = await waitFor(3, T);
      const result = r.msg?.result;
      const text = JSON.stringify(result ?? r.msg?.error ?? null);
      const amount = result?.structuredContent?.amount ?? (() => { try { return JSON.parse(result?.content?.[0]?.text ?? 'null')?.amount; } catch { return undefined; } })();
      stage('D08', amount === 225 && !result?.isError, { tool: pct.name, amount: amount ?? null, isError: result?.isError ?? null, result_head: short(text, 300), reason: r.timeout ? 'timeout' : r.exited ? 'exited' : undefined });
      if (!(amount === 225)) res.classification ??= failClass.D08;
      finish();
    })();
    async function finish() {
      if (child && !exited) {
        stdinClosedByUs = true;
        try { child.stdin.end(); } catch { /* already closed */ }
        const until = Date.now() + 5000;
        while (!exited && Date.now() < until) await sleep(100);
        if (!exited) { try { child.kill(); } catch { /* gone */ } await sleep(1000); res.killed_after_timeout = true; }
      }
      res.stages.D09 = { ok: exited || !child, exited, after_our_stdin_close: res.exit?.after_our_stdin_close ?? null, exit: res.exit, killed: !!res.killed_after_timeout };
      if (!res.stages.D09.ok && !res.first_failure) res.first_failure = 'D09';
      res.stderr = short(stderr, 6000);
      const fatal = stderr.match(/Fatal:\s*([A-Z_]+)/);
      res.fatal_code = fatal ? fatal[1] : null;
      res.duration_ms = Date.now() - t0;
      res.finished = now();
      done(res);
    }
  });
}

const a = args(process.argv.slice(2));
const mode = a._[0];
let out;
if (mode === 'inventory') out = await inventory(a.resources);
else if (mode === 'session') out = await session({ node: a.node, main: a.main, cwd: a.cwd, envMode: a.env || 'sdk', timeout: a.timeout });
else if (mode === 'all') {
  const resources = join(a.bundle, 'sidecar', 'micro-agent', '_internal');
  const nodeExe = join(resources, 'runtime', 'node', process.platform === 'win32' ? 'node.exe' : 'node');
  const main = join(resources, 'runtime', 'mcpilot', 'apps', 'server', 'dist', 'main.js');
  out = { mode: 'all', candidate: EXPECTED.candidate, inventory: await inventory(resources),
    session: existsSync(nodeExe) && existsSync(main) ? await session({ node: realpathSync.native(nodeExe), main: realpathSync.native(main), cwd: a.bundle, envMode: 'sdk', timeout: a.timeout }) : { skipped: 'node.exe or main.js missing' } };
} else {
  process.stderr.write('usage: inventory|session|all (see header)\n');
  process.exit(2);
}
const text = JSON.stringify(out, null, 1);
if (a.out) writeFileSync(a.out, text, 'utf8'); else process.stdout.write(`${text}\n`);
void statSync;
