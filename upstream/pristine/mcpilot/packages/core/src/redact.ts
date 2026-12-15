/**
 * Redaction (GATE-MCP-01 §9.4).
 *
 * Applied before anything is stored in the log buffer or written outside the
 * process: logs, Management API strings and error messages. It never mutates a
 * handler result that is returned to a client.
 */

const SENSITIVE_KEYS = [
  'token',
  'access_token',
  'refresh_token',
  'authorization',
  'password',
  'secret',
  'apiKey',
  'api_key',
  'cookie',
  'set-cookie',
] as const;

export const REDACTED = '[REDACTED]';
export const UNLOGGABLE = '[UNLOGGABLE]';

export function normalizeKey(key: string): string {
  return key.toLowerCase().replace(/[\s_-]/g, '');
}

const SENSITIVE_NORMALIZED = new Set(SENSITIVE_KEYS.map(normalizeKey));

export function isSensitiveKey(key: string): boolean {
  const normalized = normalizeKey(key);
  if (SENSITIVE_NORMALIZED.has(normalized)) return true;
  // Catch composite names such as userPassword, clientSecret, X-Api-Key.
  for (const sensitive of SENSITIVE_NORMALIZED) {
    if (normalized.endsWith(sensitive)) return true;
  }
  return false;
}

export interface RedactOptions {
  maxDepth?: number;
  maxKeys?: number;
  secrets?: Iterable<string>;
}

/** Replaces every known credential value inside a string. */
export function scrubSecrets(text: string, secrets: Iterable<string>): string {
  let result = text;
  for (const secret of secrets) {
    if (typeof secret !== 'string' || secret.length < 8) continue;
    if (result.includes(secret)) result = result.split(secret).join(REDACTED);
  }
  return result;
}

function redactInner(
  value: unknown,
  depth: number,
  options: Required<Pick<RedactOptions, 'maxDepth' | 'maxKeys'>>,
  secrets: string[],
  seen: WeakSet<object>,
): unknown {
  if (depth > options.maxDepth) return UNLOGGABLE;
  if (typeof value === 'string') return scrubSecrets(value, secrets);
  if (value === null || typeof value !== 'object') return value;
  if (seen.has(value as object)) return UNLOGGABLE;
  seen.add(value as object);

  if (Array.isArray(value)) {
    if (value.length > options.maxKeys * 10) return UNLOGGABLE;
    return value.map((item) => redactInner(item, depth + 1, options, secrets, seen));
  }

  const source = value as Record<string, unknown>;
  const result: Record<string, unknown> = {};
  let count = 0;
  for (const key of Object.keys(source)) {
    count += 1;
    if (count > options.maxKeys) {
      result.__truncated__ = UNLOGGABLE;
      break;
    }
    if (isSensitiveKey(key)) {
      result[key] = REDACTED;
      continue;
    }
    result[key] = redactInner(source[key], depth + 1, options, secrets, seen);
  }
  return result;
}

/** Deep-copies a value with sensitive keys and credential strings redacted. */
export function redactValue(value: unknown, options: RedactOptions = {}): unknown {
  const resolved = {
    maxDepth: options.maxDepth ?? 8,
    maxKeys: options.maxKeys ?? 200,
  };
  const secrets = Array.from(options.secrets ?? []);
  return redactInner(value, 0, resolved, secrets, new WeakSet());
}

/**
 * Holds the runtime's own credentials (auth token, live session ids) so that
 * accidental inclusion in an error message is scrubbed too.
 */
export class Redactor {
  private readonly secrets = new Set<string>();

  addSecret(secret: string | undefined): void {
    if (secret && secret.length >= 8) this.secrets.add(secret);
  }

  removeSecret(secret: string | undefined): void {
    if (secret) this.secrets.delete(secret);
  }

  scrub(text: string): string {
    return scrubSecrets(text, this.secrets);
  }

  redact(value: unknown, options: RedactOptions = {}): unknown {
    return redactValue(value, { ...options, secrets: this.secrets });
  }
}
