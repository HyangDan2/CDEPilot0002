import { createHash } from 'node:crypto';

/**
 * Deterministic JSON canonicalization for schema hashing (RFC 8785 style:
 * lexicographic key order, no insignificant whitespace). Numbers are emitted by
 * JSON.stringify so -0 becomes 0; this is deterministic across runs, which is
 * what the SSoT consistency check needs.
 */
export function canonicalize(value: unknown): string {
  if (value === null) return 'null';
  const type = typeof value;
  if (type === 'number') return Number.isFinite(value as number) ? JSON.stringify(value) : 'null';
  if (type === 'boolean') return value ? 'true' : 'false';
  if (type === 'string') return JSON.stringify(value);
  if (type === 'undefined') return 'null';
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalize(item)).join(',')}]`;
  }
  if (type === 'object') {
    const object = value as Record<string, unknown>;
    const keys = Object.keys(object)
      .filter((key) => object[key] !== undefined)
      .sort();
    return `{${keys.map((key) => `${JSON.stringify(key)}:${canonicalize(object[key])}`).join(',')}}`;
  }
  return 'null';
}

export function sha256Hex(input: string): string {
  return createHash('sha256').update(input, 'utf8').digest('hex');
}

export function schemaHash(input: unknown, output?: unknown): string {
  return sha256Hex(canonicalize({ input, output: output ?? null }));
}
