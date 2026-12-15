import { execFileSync } from 'node:child_process';
import { mkdir, copyFile, readFile, writeFile } from 'node:fs/promises';
import { resolve, join } from 'node:path';
import { build } from 'esbuild';
import { canonicalize } from '@mcpilot/core';
import { digest } from '@mcpilot/platform';

const output = resolve(process.argv[2] ?? 'apps/server/dist/platform-assets');
const sourceRevision = process.env.MCPILOT_BUILD_REVISION ??
  execFileSync('git', ['rev-parse', 'HEAD'], { encoding: 'utf8' }).trim();
if (!/^[a-f0-9]{40}$/.test(sourceRevision)) throw new Error('Invalid source revision');
await mkdir(output, { recursive: true });
for (const name of ['MODULE', 'COMPOSITION']) {
  await copyFile(`docs/wo-mcp-02/${name}_MANIFEST_SCHEMA.json`, join(output, `${name}_MANIFEST_SCHEMA.json`));
}

const modules = [
  { id: 'calculator', name: 'Calculator', version: '0.1.0' },
  { id: 'text-utility', name: 'Text Utility', version: '0.1.0' },
  { id: 'external-reference', name: 'External Reference', version: '1.0.0', factory: true },
];
const entries = [];
for (const { id, name, version, factory } of modules) {
  const result = await build({
    entryPoints: [`examples/${id}/dist/index.js`], bundle: true, format: 'esm', platform: 'node',
    target: 'node22', write: false, metafile: true, outfile: 'index.mjs',
  });
  if (Object.values(result.metafile.outputs).some((item) => item.imports.length > 0)) {
    throw new Error(`${id} must bundle its JavaScript dependencies`);
  }
  const files = [
    { path: 'LICENSE', content: await readFile('LICENSE') },
    { path: 'index.mjs', content: result.outputFiles[0].contents },
  ];
  const index = files.map(({ path, content }) => ({ path, bytes: content.length, sha256: digest(content) }));
  const treeDigest = digest(canonicalize(index));
  const tree = `modules/${id}-${treeDigest}`;
  await mkdir(join(output, tree), { recursive: true, mode: 0o755 });
  for (const { path, content } of files) await writeFile(join(output, tree, path), content, { mode: 0o644 });
  const archive = factory ? `modules/${id}-${treeDigest}.tgz` : undefined;
  if (archive) execFileSync('tar', [
    '--format=ustar', '--sort=name', '--mtime=@0', '--owner=0', '--group=0', '--numeric-owner',
    '-czf', join(output, archive), '-C', join(output, tree), 'LICENSE', 'index.mjs',
  ]);
  const artifactSha256 = archive ? digest(await readFile(join(output, archive))) : treeDigest;
  const capabilities = { nodeBuiltins: [], permissions: [] };
  const manifest = {
    schemaVersion: '1', moduleId: id, name, version,
    compatibility: { sdkRange: '0.1.0-alpha', runtimeRange: '0.1.0-alpha', nodeRange: '>=22' },
    entryPoint: { path: 'index.mjs', export: factory ? 'createModule' : 'default' },
    artifact: { id, format: archive ? 'tar-gzip' : 'indexed-directory', sha256: artifactSha256 },
    dependencies: { modules: [], bundledPackages: [{ name: '@mcpilot/sdk', version: '0.1.0-alpha' }] },
    configurationSchema: {
      type: 'object', additionalProperties: false,
      ...(factory ? { properties: { prefix: { type: 'string', maxLength: 32 } } } : {}),
    },
    requestedCapabilities: capabilities, defaultLimits: {}, sourceRevision,
    license: { spdxExpression: 'MIT', file: 'LICENSE' }, playground: 'stateless',
  };
  const manifestData = JSON.stringify(manifest, null, 2) + '\n';
  const manifestSha256 = digest(manifestData);
  const manifestPath = `modules/${id}-${manifestSha256}.json`;
  await writeFile(join(output, manifestPath), manifestData);
  entries.push({ moduleId: id, version, artifactSha256, manifestSha256, manifest: manifestPath, tree, archive, capabilities });
}
await writeFile(join(output, 'catalog.json'), JSON.stringify({ entries, defaults: ['calculator', 'text-utility'] }, null, 2) + '\n');
