import { createHash } from 'node:crypto';
import { lstat, readFile, readdir, realpath } from 'node:fs/promises';
import { builtinModules } from 'node:module';
import { dirname, extname, isAbsolute, join, resolve } from 'node:path';
import { pathToFileURL } from 'node:url';
import { gunzip } from 'node:zlib';
import { promisify } from 'node:util';
import { Ajv2020, type ValidateFunction } from 'ajv/dist/2020.js';
import { satisfies, valid, validRange } from 'semver';
import { init, parse } from 'es-module-lexer';
import { Parser } from 'tar';
import { canonicalize } from '@mcpilot/core';
import type { McpModule } from '@mcpilot/sdk';
import { PlatformError, type Capabilities, type ModuleManifest, type Pin } from './contracts.js';

const maxFiles = 512;
const maxBytes = 32 * 1024 * 1024;
const schemaDialect = 'https://json-schema.org/draft/2020-12/schema';
const builtins = new Set(builtinModules.map((name) => name.startsWith('node:') ? name : `node:${name}`));
export const digest = (bytes: Buffer | string): string => createHash('sha256').update(bytes).digest('hex');

export interface CatalogEntry extends Pin {
  manifestSha256: string;
  manifest: string;
  tree: string;
  archive?: string;
  capabilities: Capabilities;
}

interface FileDigest { path: string; bytes: number; sha256: string }
interface VerifiedInstall {
  manifest: ModuleManifest;
  entryPath: string;
}

const pathPattern = /^(?:[A-Za-z0-9._-]+\/)*[A-Za-z0-9._-]+$/;
function checkedPath(path: string): string {
  if (!pathPattern.test(path) || path.split('/').some((part) => part === '.' || part === '..')) {
    throw new PlatformError('INVALID_ARTIFACT_PATH');
  }
  return path;
}

// Windows has no POSIX permission bits: Node reports 0o666/0o777 for every writable entry, so the
// group/other-write check would reject every artifact there (access is governed by NTFS ACLs instead).
// Symlink, file-type, hard-link and realpath checks still apply on every platform.
const posixModes = process.platform !== 'win32';
const samePath = (a: string, b: string) => process.platform === 'win32' ? a.toLowerCase() === b.toLowerCase() : a === b;

async function inspectPath(path: string, directory: boolean) {
  const stat = await lstat(path);
  if (stat.isSymbolicLink() || (posixModes && (stat.mode & 0o022) !== 0) || (
    directory ? !stat.isDirectory() : !stat.isFile() || stat.nlink !== 1
  )) throw new PlatformError('INVALID_ARTIFACT_PATH');
  return stat;
}

async function within(root: string, relative: string, directory = false): Promise<string> {
  let path = root;
  const parts = checkedPath(relative).split('/');
  for (const [i, part] of parts.entries()) {
    path = join(path, part);
    await inspectPath(path, i < parts.length - 1 || directory);
  }
  if (!samePath(await realpath(path), path)) throw new PlatformError('INVALID_ARTIFACT_PATH');
  return path;
}

async function boundedRead(path: string, limit = maxBytes): Promise<Buffer> {
  if ((await inspectPath(path, false)).size > limit) throw new PlatformError('ARTIFACT_LIMIT');
  const data = await readFile(path);
  if (data.length > limit) throw new PlatformError('ARTIFACT_LIMIT');
  return data;
}

function ordered(files: FileDigest[]): FileDigest[] {
  return files.sort((a, b) => a.path < b.path ? -1 : a.path > b.path ? 1 : 0);
}

async function treeIndex(root: string): Promise<FileDigest[]> {
  const files: FileDigest[] = [];
  let remaining = maxBytes;
  let entries = 0;
  async function scan(directory: string, parent: string): Promise<void> {
    for (const file of await readdir(directory, { withFileTypes: true })) {
      if (++entries > maxFiles) throw new PlatformError('ARTIFACT_LIMIT');
      const relative = parent + file.name;
      const path = await within(root, relative, file.isDirectory());
      if (file.isDirectory()) {
        await scan(path, relative + '/');
      } else {
        const data = await boundedRead(path, remaining);
        remaining -= data.length;
        files.push({ path: relative, bytes: data.length, sha256: digest(data) });
      }
    }
  }
  await scan(root, '');
  return ordered(files);
}

async function archiveIndex(bytes: Buffer): Promise<FileDigest[]> {
  const files: FileDigest[] = [];
  const names = new Set<string>();
  let size = 0;
  const unpacked = await promisify(gunzip)(bytes, { maxOutputLength: maxBytes + maxFiles * 4096 });
  const parser = new Parser({ strict: true });
  parser.on('entry', (entry) => {
    try {
      const path = checkedPath(entry.type === 'Directory' ? entry.path.replace(/\/$/, '') : entry.path);
      size += entry.size;
      if (names.has(path) || names.size >= maxFiles || size > maxBytes) throw new PlatformError('ARTIFACT_LIMIT');
      names.add(path);
      if (entry.type === 'Directory') {
        entry.resume();
        return;
      }
      if (entry.type !== 'File') throw new PlatformError('INVALID_ARTIFACT_PATH');
      const hash = createHash('sha256');
      entry.on('data', (chunk: Buffer) => hash.update(chunk));
      entry.on('end', () => files.push({ path, bytes: entry.size, sha256: hash.digest('hex') }));
      entry.resume();
    } catch (error) {
      entry.resume();
      parser.abort(error instanceof Error ? error : new Error('Invalid archive'));
    }
  });
  await new Promise<void>((resolve, reject) => {
    parser.once('error', reject);
    parser.once('abort', reject);
    parser.once('finish', resolve);
    parser.end(unpacked);
  });
  return ordered(files);
}

function checkConfigurationSchema(value: unknown): void {
  if (!value || typeof value !== 'object') return;
  for (const [key, child] of Object.entries(value)) {
    if ((['$ref', '$dynamicRef'].includes(key) && (typeof child !== 'string' || !child.startsWith('#'))) ||
        (key === '$schema' && child !== schemaDialect)) {
      throw new PlatformError('INVALID_CONFIGURATION_SCHEMA');
    }
    checkConfigurationSchema(child);
  }
}

const sha = '^[a-f0-9]{64}$';
const catalogSchema = {
  type: 'object', required: ['entries', 'defaults'], additionalProperties: false,
  properties: {
    defaults: { type: 'array', maxItems: 128, uniqueItems: true, items: { type: 'string' } },
    entries: { type: 'array', maxItems: 128, items: {
      type: 'object', additionalProperties: false,
      required: ['moduleId', 'version', 'artifactSha256', 'manifestSha256', 'manifest', 'tree', 'capabilities'],
      properties: {
        moduleId: { type: 'string', pattern: '^(?!catalog$)[a-z0-9][a-z0-9_-]{1,31}$' },
        version: { type: 'string' }, artifactSha256: { type: 'string', pattern: sha },
        manifestSha256: { type: 'string', pattern: sha }, manifest: { type: 'string' },
        tree: { type: 'string' }, archive: { type: 'string' },
        capabilities: { type: 'object', additionalProperties: false, required: ['nodeBuiltins', 'permissions'],
          properties: {
            nodeBuiltins: { type: 'array', items: { type: 'string' } },
            permissions: { type: 'array', items: { type: 'string' } },
          } },
      },
    } },
  },
};

export class ModuleLoader {
  private readonly ajv = new Ajv2020({ strict: true });
  private readonly configurationValidators = new Map<string, ValidateFunction>();
  private readonly verifiedInstalls = new WeakSet<VerifiedInstall>();
  private readonly validateManifest;
  private readonly validateComposition;

  private constructor(
    private readonly root: string,
    readonly entries: readonly CatalogEntry[],
    readonly defaults: readonly string[],
    moduleSchema: object,
    compositionSchema: object,
    private readonly runtimeVersion: string,
    private readonly sdkVersion: string,
  ) {
    this.validateManifest = this.ajv.compile<ModuleManifest>(moduleSchema);
    this.validateComposition = this.ajv.compile(compositionSchema);
  }

  static async open(catalogPath: string, schemas: string, runtimeVersion: string, sdkVersion: string) {
    const path = resolve(catalogPath);
    const root = dirname(path);
    await inspectPath(root, true);
    if (!samePath(await realpath(root), root)) throw new PlatformError('INVALID_CATALOG');
    const catalog: { entries: CatalogEntry[]; defaults: string[] } = JSON.parse(
      (await boundedRead(path, 256 * 1024)).toString('utf8'),
    );
    if (!new Ajv2020({ strict: true }).validate(catalogSchema, catalog)) throw new PlatformError('INVALID_CATALOG');
    const ids = new Set(catalog.entries.map((entry) => entry.moduleId));
    if (ids.size !== catalog.entries.length || catalog.defaults.some((id) => !ids.has(id))) {
      throw new PlatformError('INVALID_CATALOG');
    }
    const readSchema = async (name: string): Promise<object> =>
      JSON.parse(await readFile(join(schemas, `${name}_MANIFEST_SCHEMA.json`), 'utf8'));
    return new ModuleLoader(root, deepFreeze(catalog.entries), Object.freeze(catalog.defaults), await readSchema('MODULE'),
      await readSchema('COMPOSITION'), runtimeVersion, sdkVersion);
  }

  acceptsComposition(value: unknown): boolean {
    return this.validateComposition(value);
  }

  async verify(catalog: CatalogEntry, onVerified?: () => void): Promise<VerifiedInstall> {
    const approved = this.entries.find((entry) => entry.moduleId === catalog.moduleId);
    if (!approved || (approved !== catalog && canonicalize(approved) !== canonicalize(catalog))) {
      throw new PlatformError('MODULE_NOT_APPROVED');
    }
    const manifestPath = await within(this.root, catalog.manifest);
    const bytes = await boundedRead(manifestPath, 128 * 1024);
    if (digest(bytes) !== catalog.manifestSha256) throw new PlatformError('INVALID_MANIFEST_HASH');
    const manifest: unknown = JSON.parse(bytes.toString('utf8'));
    if (!this.validateManifest(manifest)) throw new PlatformError('INVALID_MANIFEST');
    if (manifest.moduleId !== catalog.moduleId || manifest.version !== catalog.version ||
        manifest.artifact.sha256 !== catalog.artifactSha256) throw new PlatformError('CATALOG_PIN_MISMATCH');
    const { sdkRange, runtimeRange, nodeRange } = manifest.compatibility;
    if (!valid(manifest.version) || ![sdkRange, runtimeRange, nodeRange].every((range) => validRange(range)) ||
        !satisfies(this.sdkVersion, sdkRange) || !satisfies(this.runtimeVersion, runtimeRange) ||
        !satisfies(process.version, nodeRange)) throw new PlatformError('INCOMPATIBLE_MODULE');
    if (manifest.requestedCapabilities.nodeBuiltins.some((name) =>
      !builtins.has(name) || !catalog.capabilities.nodeBuiltins.includes(name)) ||
        manifest.requestedCapabilities.permissions.some((name) => !catalog.capabilities.permissions.includes(name))) {
      throw new PlatformError('CAPABILITY_NOT_APPROVED');
    }
    if (!this.configurationValidators.has(manifest.moduleId)) {
      checkConfigurationSchema(manifest.configurationSchema);
      try {
        const validator = new Ajv2020({ strict: true }).compile(manifest.configurationSchema);
        this.configurationValidators.set(manifest.moduleId, validator);
      } catch {
        throw new PlatformError('INVALID_CONFIGURATION_SCHEMA');
      }
    }
    const tree = await within(this.root, catalog.tree, true);
    const index = canonicalize(await treeIndex(tree));
    if (manifest.artifact.format === 'tar-gzip') {
      if (!catalog.archive) throw new PlatformError('ARTIFACT_NOT_INSTALLED');
      const archive = await boundedRead(await within(this.root, catalog.archive));
      if (digest(archive) !== catalog.artifactSha256 || canonicalize(await archiveIndex(archive)) !== index) {
        throw new PlatformError('INVALID_ARTIFACT_HASH');
      }
    } else if (digest(index) !== catalog.artifactSha256) {
      throw new PlatformError('INVALID_ARTIFACT_HASH');
    }
    onVerified?.();
    if (!['.js', '.mjs'].includes(extname(manifest.entryPoint.path)) || isAbsolute(manifest.entryPoint.path)) {
      throw new PlatformError('INVALID_ENTRY_POINT');
    }
    await within(tree, manifest.license.file);
    const entryPath = await within(tree, manifest.entryPoint.path);
    await init;
    const [imports] = parse((await boundedRead(entryPath)).toString('utf8'));
    if (imports.some(({ d, n }) => d !== -2 && (!n || !manifest.requestedCapabilities.nodeBuiltins.includes(n)))) {
      throw new PlatformError('MODULE_IMPORT_NOT_APPROVED');
    }
    const verified = Object.freeze({ manifest: deepFreeze(manifest), entryPath });
    this.verifiedInstalls.add(verified);
    return verified;
  }

  validateConfiguration(manifest: ModuleManifest, configuration: unknown): void {
    if (JSON.stringify(configuration)?.length > 64 * 1024) throw new PlatformError('CONFIGURATION_LIMIT');
    // A loader owns a fixed catalog. Each validator belongs to the single
    // manifest digest approved for that module ID in this process.
    const validate = this.configurationValidators.get(manifest.moduleId);
    if (!validate?.(configuration)) throw new PlatformError('INVALID_MODULE_CONFIGURATION');
  }

  async load(verified: VerifiedInstall, configuration: Record<string, unknown>): Promise<McpModule> {
    if (!this.verifiedInstalls.has(verified)) throw new PlatformError('ARTIFACT_NOT_VERIFIED');
    const { manifest, entryPath } = verified;
    const exported = (await import(pathToFileURL(entryPath).href))[manifest.entryPoint.export];
    const module = manifest.entryPoint.export === 'createModule' && typeof exported === 'function'
      ? exported(deepFreeze(structuredClone(configuration))) : exported;
    if (!module || module.id !== manifest.moduleId || module.name !== manifest.name || module.version !== manifest.version ||
        !Array.isArray(module.tools) || (module.init !== undefined && typeof module.init !== 'function') ||
        (module.dispose !== undefined && typeof module.dispose !== 'function')) throw new PlatformError('INVALID_SDK_MODULE');
    const result: McpModule = {
      id: module.id, name: module.name, version: module.version,
      tools: Object.freeze(module.tools.map((tool: McpModule['tools'][number]) => Object.freeze({
        ...tool, timeoutMs: tool.timeoutMs ?? manifest.defaultLimits.toolTimeoutMs,
      }))),
      init: module.init?.bind(module),
      dispose: module.dispose?.bind(module),
    };
    return Object.freeze(result);
  }
}

function deepFreeze<T>(value: T): T {
  if (value && typeof value === 'object') {
    for (const child of Object.values(value)) deepFreeze(child);
    Object.freeze(value);
  }
  return value;
}
