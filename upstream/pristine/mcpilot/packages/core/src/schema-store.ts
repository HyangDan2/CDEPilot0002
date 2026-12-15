import { Ajv2020 } from 'ajv/dist/2020.js';
import type { ValidateFunction } from 'ajv/dist/2020.js';
import addFormatsModule from 'ajv-formats';

// ajv-formats ships CommonJS with a callable default export; its .d.ts is not
// callable under NodeNext resolution, so the cast is deliberate.
const addFormats = addFormatsModule as unknown as (ajv: Ajv2020, options?: unknown) => Ajv2020;
import {
  JSON_SCHEMA_DIALECT,
  SCHEMA_MAX_BYTES,
  type JsonSchemaObject,
} from '@mcpilot/contracts';
import type { ToolConflict } from './errors.js';
import { schemaHash, canonicalize } from './canonical.js';

export interface PreparedSchema {
  toolName: string;
  input: JsonSchemaObject;
  output?: JsonSchemaObject;
  inputValidator: ValidateFunction;
  outputValidator?: ValidateFunction;
  hash: string;
}

export interface PreparedSchemaResult {
  ok: boolean;
  prepared?: PreparedSchema;
  conflicts: ToolConflict[];
}

const MAP_KEYWORDS = ['properties', 'patternProperties', '$defs', 'definitions', 'dependentSchemas'];
const SINGLE_KEYWORDS = ['items', 'contains', 'not', 'if', 'then', 'else', 'propertyNames'];
const ARRAY_KEYWORDS = ['allOf', 'anyOf', 'oneOf', 'prefixItems'];

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** Rejects remote $ref / $id (offline operation, no network resolution). */
function findRemoteRefs(schema: unknown, pointer = '#', found: string[] = []): string[] {
  if (!isPlainObject(schema)) return found;
  const ref = schema.$ref;
  if (typeof ref === 'string' && !ref.startsWith('#')) found.push(`${pointer}/$ref=${ref}`);
  for (const [key, value] of Object.entries(schema)) {
    if (key === 'properties' || key === 'patternProperties' || key === '$defs' || key === 'definitions') {
      if (isPlainObject(value)) {
        for (const [name, sub] of Object.entries(value)) {
          findRemoteRefs(sub, `${pointer}/${key}/${name}`, found);
        }
      }
    } else if (key === 'items' || key === 'contains' || key === 'not' || key === 'if' || key === 'then' || key === 'else' || key === 'propertyNames' || key === 'additionalProperties' || key === 'unevaluatedProperties') {
      findRemoteRefs(value, `${pointer}/${key}`, found);
    } else if (key === 'allOf' || key === 'anyOf' || key === 'oneOf' || key === 'prefixItems') {
      if (Array.isArray(value)) value.forEach((sub, index) => findRemoteRefs(sub, `${pointer}/${key}/${index}`, found));
    }
  }
  return found;
}

/** Boolean schema literals are rejected where the SDK's Tool type requires objects. */
function findBooleanSubschemas(schema: unknown, pointer = '#', found: string[] = []): string[] {
  if (!isPlainObject(schema)) return found;
  for (const keyword of MAP_KEYWORDS) {
    const map = schema[keyword];
    if (isPlainObject(map)) {
      for (const [name, sub] of Object.entries(map)) {
        if (typeof sub === 'boolean') found.push(`${pointer}/${keyword}/${name}`);
        else findBooleanSubschemas(sub, `${pointer}/${keyword}/${name}`, found);
      }
    }
  }
  for (const keyword of SINGLE_KEYWORDS) {
    const sub = schema[keyword];
    if (typeof sub === 'boolean') found.push(`${pointer}/${keyword}`);
    else findBooleanSubschemas(sub, `${pointer}/${keyword}`, found);
  }
  for (const keyword of ARRAY_KEYWORDS) {
    const list = schema[keyword];
    if (Array.isArray(list)) {
      list.forEach((sub, index) => {
        if (typeof sub === 'boolean') found.push(`${pointer}/${keyword}/${index}`);
        else findBooleanSubschemas(sub, `${pointer}/${keyword}/${index}`, found);
      });
    }
  }
  return found;
}

function deepFreeze<T>(value: T): T {
  if (value !== null && typeof value === 'object' && !Object.isFrozen(value)) {
    Object.freeze(value);
    for (const key of Object.keys(value as Record<string, unknown>)) {
      deepFreeze((value as Record<string, unknown>)[key]);
    }
  }
  return value;
}

/** Checks the SDK's Tool.inputSchema shape: properties values must be objects. */
function findSdkIncompatibilities(schema: unknown, pointer = '#', found: string[] = []): string[] {
  if (!isPlainObject(schema)) return found;
  for (const keyword of ['properties']) {
    const map = schema[keyword];
    if (isPlainObject(map)) {
      for (const [name, sub] of Object.entries(map)) {
        if (sub !== null && typeof sub !== 'object') {
          found.push(`${pointer}/${keyword}/${name}`);
        }
      }
    }
  }
  return found;
}

function createCompiler(validateSchema = true): Ajv2020 {
  const compiler = new Ajv2020({
    strict: true,
    allErrors: true,
    coerceTypes: false,
    useDefaults: true,
    removeAdditional: false,
    validateFormats: true,
    allowUnionTypes: false,
    validateSchema,
  });
  addFormats(compiler);
  return compiler;
}

export class SchemaStore {
  private readonly ajv: Ajv2020;
  private readonly injectedCompiler?: Ajv2020;
  private readonly compiled = new Map<string, PreparedSchema>();

  constructor(options: { ajv?: Ajv2020 } = {}) {
    this.injectedCompiler = options.ajv;
    this.ajv = options.ajv ?? createCompiler();
    if (options.ajv) addFormats(options.ajv);
  }

  /** Validates and compiles a tool's schemas without touching the live index. */
  prepare(toolName: string, input: JsonSchemaObject, output?: JsonSchemaObject): PreparedSchemaResult {
    const conflicts: ToolConflict[] = [];
    // Ajv's generated-code scope survives removeSchema(). The default
    // compiler for a prepared tool lives with its input/output validators.
    let compiler = this.injectedCompiler;

    const check = (schema: JsonSchemaObject | undefined, label: 'input' | 'output'): ValidateFunction | undefined => {
      if (!schema) return undefined;
      const where = `${label}Schema`;
      let bytes = 0;
      try {
        bytes = Buffer.byteLength(JSON.stringify(schema), 'utf8');
      } catch {
        conflicts.push({ toolName, reason: 'SCHEMA_INVALID', message: `${where} is not serializable` });
        return undefined;
      }
      if (bytes > SCHEMA_MAX_BYTES) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_TOO_LARGE',
          message: `${where} is ${bytes} bytes (limit ${SCHEMA_MAX_BYTES})`,
        });
        return undefined;
      }
      if (!isPlainObject(schema)) {
        conflicts.push({ toolName, reason: 'SCHEMA_INVALID', message: `${where} must be an object` });
        return undefined;
      }
      if (schema.$schema !== undefined && schema.$schema !== JSON_SCHEMA_DIALECT) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_DIALECT_UNSUPPORTED',
          message: `${where} uses unsupported dialect ${String(schema.$schema)}`,
        });
        return undefined;
      }
      if (schema.type !== 'object') {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_ROOT_TYPE',
          message: `${where} root type must be "object"`,
        });
        return undefined;
      }
      const remoteRefs = findRemoteRefs(schema);
      if (remoteRefs.length > 0) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_REMOTE_REF',
          message: `${where} contains remote $ref (${remoteRefs[0]})`,
          pointer: remoteRefs[0],
        });
        return undefined;
      }
      const booleanSchemas = findBooleanSubschemas(schema);
      if (booleanSchemas.length > 0) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_BOOLEAN_SUBSCHEMA',
          message: `${where} uses a boolean schema at ${booleanSchemas[0]}; write {} instead`,
          pointer: booleanSchemas[0],
        });
        return undefined;
      }
      const incompatible = findSdkIncompatibilities(schema);
      if (incompatible.length > 0) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_SDK_INCOMPATIBLE',
          message: `${where} property at ${incompatible[0]} must be a schema object`,
          pointer: incompatible[0],
        });
        return undefined;
      }
      let metaValid = false;
      try {
        metaValid = this.ajv.validateSchema(schema) as boolean;
      } catch (error) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_INVALID',
          message: `${where} failed meta-schema validation: ${(error as Error).message}`,
        });
        return undefined;
      }
      if (!metaValid) {
        const first = this.ajv.errors?.[0];
        conflicts.push({
          toolName,
          reason: 'SCHEMA_INVALID',
          message: `${where} failed meta-schema validation at ${first?.instancePath || '#'}: ${first?.message ?? 'invalid'}`,
          pointer: first?.instancePath || where,
        });
        return undefined;
      }
      const instance = structuredClone(schema);
      compiler ??= createCompiler(false);
      try {
        return compiler.compile(instance);
      } catch (error) {
        conflicts.push({
          toolName,
          reason: 'SCHEMA_COMPILE_FAILED',
          message: `${where} failed to compile: ${(error as Error).message}`,
        });
        return undefined;
      } finally {
        compiler.removeSchema(instance);
      }
    };

    const inputValidator = check(input, 'input');
    const outputValidator = check(output, 'output');
    if (!inputValidator || conflicts.length > 0) return { ok: false, conflicts };

    const frozenInput = deepFreeze(structuredClone(input));
    const frozenOutput = output ? deepFreeze(structuredClone(output)) : undefined;
    const prepared: PreparedSchema = {
      toolName,
      input: frozenInput,
      output: frozenOutput,
      // Ajv validators are bound to the schema object they compiled; the frozen
      // copy is structurally identical and shares the same apply() behaviour.
      inputValidator,
      outputValidator,
      hash: schemaHash(frozenInput, frozenOutput),
    };
    return { ok: true, prepared, conflicts: [] };
  }

  /** Commits a prepared schema to the live index (atomic with the registry commit). */
  commit(prepared: PreparedSchema): void {
    this.compiled.set(prepared.toolName, prepared);
  }

  discard(toolName: string): void {
    this.compiled.delete(toolName);
  }

  get(toolName: string): PreparedSchema | undefined {
    return this.compiled.get(toolName);
  }

  has(toolName: string): boolean {
    return this.compiled.has(toolName);
  }

  /** Compiles a standalone 2020-12 schema (used by tests and manual tooling). */
  compileStandalone(schema: JsonSchemaObject): ValidateFunction {
    return this.ajv.compile(schema);
  }

  validateSchemaAgainstMeta(schema: JsonSchemaObject): boolean {
    return this.ajv.validateSchema(schema) as boolean;
  }

  canonical(schema: unknown): string {
    return canonicalize(schema);
  }
}
