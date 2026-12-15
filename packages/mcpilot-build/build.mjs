#!/usr/bin/env node
// Build the vendored MCPilot0001 (packages/mcpilot, pinned upstream commit) into a self-contained runtime:
//
//   OUT/apps/server/dist/main.js            stdio/HTTP MCP server, all JavaScript dependencies bundled
//   OUT/apps/server/dist/platform-assets/   module catalog + calculator and text-utility modules
//   OUT/LICENSE, OUT/THIRD_PARTY_NOTICES.txt, OUT/BUILD_INFO.json
//
// The layout keeps `${MCPILOT_HOME}/apps/server/dist/main.js` valid, so the reference-mcp profile runs the
// bundled copy and an external MCPilot0001 checkout the same way. Module packaging follows upstream
// scripts/package-modules.mjs @ the pinned commit (same manifest fields, digests and catalog shape); the
// factory module external-reference is left out because the stdio server never loads it (not a default)
// and its archive step needs GNU tar.
//
// Usage: node packages/mcpilot-build/build.mjs OUT_DIR    (run `npm ci` in packages/mcpilot-build first)
import { mkdir, readFile, rm, writeFile, copyFile } from 'node:fs/promises';
import { dirname, join, resolve } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { build } from 'esbuild';

const HERE = dirname(fileURLToPath(import.meta.url));
const SRC = resolve(HERE, '..', 'mcpilot');
const ROOT = resolve(HERE, '..', '..');
const OUT = resolve(process.argv[2] ?? join(ROOT, 'runtime', 'mcpilot'));
const manifest = JSON.parse(await readFile(join(ROOT, 'upstream', 'manifest.json'), 'utf8'));
const lineage = manifest.imported_modules.find((m) => m.name === 'mcp-server/mcpilot');
if (!lineage) throw new Error('upstream/manifest.json has no mcp-server/mcpilot module');
const sourceRevision = lineage.source_commit_sha;
if (!/^[a-f0-9]{40}$/.test(sourceRevision)) throw new Error('Invalid source revision');

// @mcpilot/<pkg>[/<sub>] -> packages/mcpilot/packages/<pkg>/src/<sub|index>.ts (upstream builds these with tsc).
const workspace = {
  name: 'mcpilot-workspace',
  setup(b) {
    b.onResolve({ filter: /^@mcpilot\/[a-z-]+(\/[a-z-]+)?$/ }, (args) => {
      const [, pkg, sub] = args.path.match(/^@mcpilot\/([a-z-]+)(?:\/([a-z-]+))?$/);
      return { path: join(SRC, 'packages', pkg, 'src', `${sub ?? 'index'}.ts`) };
    });
  },
};
const common = {
  bundle: true, format: 'esm', platform: 'node', target: 'node22', plugins: [workspace],
  nodePaths: [join(HERE, 'node_modules')], logLevel: 'warning', legalComments: 'none',
};

await rm(OUT, { recursive: true, force: true });
const dist = join(OUT, 'apps', 'server', 'dist');
const assets = join(dist, 'platform-assets');
await mkdir(join(assets, 'modules'), { recursive: true });

// 1. Server: one ESM file. CommonJS dependencies (express) need a real require.
const server = await build({
  ...common,
  entryPoints: [join(SRC, 'apps', 'server', 'src', 'main.ts')],
  outfile: join(dist, 'main.js'),
  banner: { js: "import { createRequire as __microCreateRequire } from 'node:module';\n" +
    'const require = __microCreateRequire(import.meta.url);' },
  metafile: true,
});

// 2. Helpers from the vendored sources, so digests match what the server's loader verifies.
const helper = await build({
  ...common, write: false, outfile: 'helpers.mjs',
  stdin: { contents: "export { canonicalize } from '@mcpilot/core'; export { digest } from '@mcpilot/platform';",
    resolveDir: SRC, loader: 'ts' },
  banner: { js: "import { createRequire as __microCreateRequire } from 'node:module';\n" +
    'const require = __microCreateRequire(import.meta.url);' },
});
const helperFile = join(OUT, '.helpers.mjs');
await writeFile(helperFile, helper.outputFiles[0].contents);
const { canonicalize, digest } = await import(pathToFileURL(helperFile).href);
await rm(helperFile);

// 3. Modules, as upstream package-modules.mjs does (indexed-directory artifacts).
for (const name of ['MODULE', 'COMPOSITION']) {
  await copyFile(join(SRC, 'docs', 'wo-mcp-02', `${name}_MANIFEST_SCHEMA.json`), join(assets, `${name}_MANIFEST_SCHEMA.json`));
}
const license = await readFile(join(SRC, 'LICENSE'));
const modules = [
  { id: 'calculator', name: 'Calculator', version: '0.1.0' },
  { id: 'text-utility', name: 'Text Utility', version: '0.1.0' },
];
const entries = [];
for (const { id, name, version } of modules) {
  const result = await build({
    ...common, entryPoints: [join(SRC, 'examples', id, 'src', 'index.ts')], write: false, metafile: true,
    outfile: 'index.mjs',
  });
  if (Object.values(result.metafile.outputs).some((item) => item.imports.length > 0)) {
    throw new Error(`${id} must bundle its JavaScript dependencies`);
  }
  const files = [
    { path: 'LICENSE', content: license },
    { path: 'index.mjs', content: Buffer.from(result.outputFiles[0].contents) },
  ];
  const index = files.map(({ path, content }) => ({ path, bytes: content.length, sha256: digest(content) }));
  const treeDigest = digest(canonicalize(index));
  const tree = `modules/${id}-${treeDigest}`;
  await mkdir(join(assets, tree), { recursive: true, mode: 0o755 });
  for (const { path, content } of files) await writeFile(join(assets, tree, path), content, { mode: 0o644 });
  const capabilities = { nodeBuiltins: [], permissions: [] };
  const moduleManifest = {
    schemaVersion: '1', moduleId: id, name, version,
    compatibility: { sdkRange: '0.1.0-alpha', runtimeRange: '0.1.0-alpha', nodeRange: '>=22' },
    entryPoint: { path: 'index.mjs', export: 'default' },
    artifact: { id, format: 'indexed-directory', sha256: treeDigest },
    dependencies: { modules: [], bundledPackages: [{ name: '@mcpilot/sdk', version: '0.1.0-alpha' }] },
    configurationSchema: { type: 'object', additionalProperties: false },
    requestedCapabilities: capabilities, defaultLimits: {}, sourceRevision,
    license: { spdxExpression: 'MIT', file: 'LICENSE' }, playground: 'stateless',
  };
  const manifestData = JSON.stringify(moduleManifest, null, 2) + '\n';
  const manifestSha256 = digest(manifestData);
  const manifestPath = `modules/${id}-${manifestSha256}.json`;
  await writeFile(join(assets, manifestPath), manifestData);
  entries.push({ moduleId: id, version, artifactSha256: treeDigest, manifestSha256, manifest: manifestPath, tree, capabilities });
}
await writeFile(join(assets, 'catalog.json'),
  JSON.stringify({ entries, defaults: modules.map((m) => m.id) }, null, 2) + '\n');

// 4. Licenses: MCPilot0001 (MIT) and every npm package that ended up inside main.js.
await writeFile(join(OUT, 'LICENSE'), license);
const packages = new Map();
for (const input of Object.keys(server.metafile.inputs)) {
  const m = input.match(/node_modules\/((?:@[^/]+\/)?[^/]+)\//);
  if (m) packages.set(m[1], true);
}
const notices = ['Third-party JavaScript bundled into apps/server/dist/main.js', ''];
const inventory = [];
for (const pkg of [...packages.keys()].sort()) {
  const dir = join(HERE, 'node_modules', pkg);
  const meta = JSON.parse(await readFile(join(dir, 'package.json'), 'utf8'));
  inventory.push({ name: pkg, version: meta.version, license: meta.license ?? 'UNKNOWN' });
  notices.push(`==== ${pkg}@${meta.version} (${meta.license ?? 'UNKNOWN'})`);
  for (const f of ['LICENSE', 'LICENSE.md', 'LICENSE.txt', 'license', 'LICENCE']) {
    try {
      notices.push((await readFile(join(dir, f), 'utf8')).trim());
      break;
    } catch { /* try the next name */ }
  }
  notices.push('');
}
await writeFile(join(OUT, 'THIRD_PARTY_NOTICES.txt'), notices.join('\n') + '\n');
await writeFile(join(OUT, 'BUILD_INFO.json'), JSON.stringify({
  source_repository: lineage.source_repository, source_commit_sha: sourceRevision,
  built_from: 'packages/mcpilot (vendored, unmodified)', modules: entries.map((e) => `${e.moduleId}@${e.version}`),
  bundled_npm_packages: inventory,
}, null, 2) + '\n');
console.log(`mcpilot runtime -> ${OUT} (${entries.length} modules, ${inventory.length} bundled npm packages)`);
