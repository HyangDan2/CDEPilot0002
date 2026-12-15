import { DEFAULT_LIMITS, type RuntimeLimits } from '@mcpilot/contracts';
import { McpilotConfigError } from './errors.js';

export type LogLevel = 'debug' | 'info' | 'warn' | 'error' | 'silent';

export interface RuntimeConfig {
  limits: RuntimeLimits;
  http: {
    host: string;
    port: number;
    staticDir?: string;
    enableJsonResponse: boolean;
  };
  auth: {
    token?: string;
    /** True when every HTTP request must carry the Bearer token. */
    required: boolean;
  };
  bindingMode: 'loopback' | 'remote';
  allowRemote: boolean;
  corsOrigins: string[];
  allowedHosts: string[];
  allowedHostsExplicit: boolean;
  logLevel: LogLevel;
  manualsDir: string;
  serverName: string;
  serverVersion: string;
}

export interface ParseConfigInput {
  env?: NodeJS.ProcessEnv;
  argv?: string[];
  /** Overrides used by tests and embedders. Take precedence over env. */
  overrides?: Partial<{
    host: string;
    port: number;
    limits: Partial<RuntimeLimits>;
    token: string;
    corsOrigins: string[];
    allowedHosts: string[];
    allowRemote: boolean;
    staticDir: string;
    manualsDir: string;
    logLevel: LogLevel;
    enableJsonResponse: boolean;
  }>;
}

const LOOPBACK_HOSTS = new Set(['127.0.0.1', '::1', 'localhost', '[::1]']);

export function isLoopbackHost(host: string): boolean {
  return LOOPBACK_HOSTS.has(host.toLowerCase());
}

function readLimit(
  source: Record<string, string | undefined>,
  envKey: string,
  key: keyof RuntimeLimits,
  violations: string[],
): number {
  const raw = source[envKey];
  if (raw === undefined || raw === '') return DEFAULT_LIMITS[key];
  if (!/^\d+$/.test(raw)) {
    violations.push(`${envKey} must be a positive integer (got "${raw}")`);
    return DEFAULT_LIMITS[key];
  }
  const value = Number(raw);
  if (!Number.isSafeInteger(value) || value <= 0) {
    violations.push(`${envKey} must be a positive finite integer (got "${raw}")`);
    return DEFAULT_LIMITS[key];
  }
  return value;
}

function boolFromString(value: string | undefined, fallback: boolean): boolean {
  if (value === undefined || value === '') return fallback;
  return value === 'true' || value === '1' || value === 'yes';
}

/** Normalizes an origin to scheme://host[:port] (lower-case host, default port omitted). */
export function normalizeOrigin(origin: string): string | null {
  try {
    const url = new URL(origin);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    if (url.username || url.password) return null;
    if (url.pathname !== '/' && url.pathname !== '') return null;
    if (url.search || url.hash) return null;
    return url.origin;
  } catch {
    return null;
  }
}

/**
 * Parses runtime configuration from CLI flags and environment variables.
 * Every violation is collected; one McpilotConfigError reports them all.
 * Fail-closed: an authentication misconfiguration never degrades to "no auth".
 */
export function parseRuntimeConfig(input: ParseConfigInput = {}): RuntimeConfig {
  const env = input.env ?? process.env;
  const argv = input.argv ?? [];
  const overrides = input.overrides ?? {};
  const violations: string[] = [];

  const cli = new Map<string, string | true>();
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i]!;
    if (!arg.startsWith('--')) continue;
    const eq = arg.indexOf('=');
    if (eq > 0) {
      cli.set(arg.slice(2, eq), arg.slice(eq + 1));
    } else if (arg === '--stdio' || arg === '--no-http' || arg === '--allow-remote') {
      cli.set(arg.slice(2), true);
    } else if (i + 1 < argv.length && !argv[i + 1]!.startsWith('--')) {
      cli.set(arg.slice(2), argv[i + 1]!);
      i += 1;
    } else {
      cli.set(arg.slice(2), true);
    }
  }

  const limits: RuntimeLimits = {
    maxPayloadBytes:
      overrides.limits?.maxPayloadBytes ??
      readLimit(env, 'MCPILOT_MAX_PAYLOAD_BYTES', 'maxPayloadBytes', violations),
    defaultToolTimeoutMs:
      overrides.limits?.defaultToolTimeoutMs ??
      readLimit(env, 'MCPILOT_TOOL_TIMEOUT_MS', 'defaultToolTimeoutMs', violations),
    sessionIdleTimeoutMs:
      overrides.limits?.sessionIdleTimeoutMs ??
      readLimit(env, 'MCPILOT_SESSION_IDLE_TIMEOUT_MS', 'sessionIdleTimeoutMs', violations),
    logBufferCapacity:
      overrides.limits?.logBufferCapacity ??
      readLimit(env, 'MCPILOT_LOG_BUFFER_CAPACITY', 'logBufferCapacity', violations),
  };
  for (const [key, value] of Object.entries(limits)) {
    if (!Number.isSafeInteger(value) || value <= 0) {
      violations.push(`${key} must be a positive finite integer (got ${String(value)})`);
    }
  }

  const cliHost = cli.get('host');
  const host = (typeof cliHost === 'string' ? cliHost : undefined) ?? overrides.host ?? env.MCPILOT_HOST ?? '127.0.0.1';
  if (typeof host !== 'string' || host.length === 0) violations.push('host must not be empty');

  const cliPort = cli.get('port');
  const portRaw =
    (typeof cliPort === 'string' ? cliPort : undefined) ??
    (overrides.port !== undefined ? String(overrides.port) : undefined) ??
    env.MCPILOT_PORT ??
    '8787';
  const port = Number(portRaw);
  if (!/^\d+$/.test(String(portRaw).trim()) || !Number.isSafeInteger(port) || port < 0 || port > 65535) {
    violations.push(`port must be an integer between 0 and 65535 (got "${String(portRaw)}")`);
  }

  const allowRemote =
    cli.has('allow-remote') ||
    (overrides.allowRemote ?? boolFromString(env.MCPILOT_ALLOW_REMOTE, false));

  const cliToken = cli.get('token');
  const tokenRaw =
    (typeof cliToken === 'string' ? cliToken : undefined) ?? overrides.token ?? env.MCPILOT_AUTH_TOKEN;
  let token: string | undefined;
  if (tokenRaw !== undefined && tokenRaw !== '') {
    if (tokenRaw.length < 32) {
      violations.push('MCPILOT_AUTH_TOKEN must be at least 32 characters');
    }
    const hasControlCharacter = Array.from(tokenRaw).some((character) => {
      const code = character.charCodeAt(0);
      return code < 0x20 || code === 0x7f;
    });
    if (/\s/.test(tokenRaw) || hasControlCharacter) {
      violations.push('MCPILOT_AUTH_TOKEN must not contain whitespace or control characters');
    }
    token = tokenRaw;
  }

  const cliCors = cli.get('cors-origin');
  const corsRaw =
    overrides.corsOrigins ??
    (typeof cliCors === 'string' ? [cliCors] : undefined) ??
    (env.MCPILOT_CORS_ORIGINS ? env.MCPILOT_CORS_ORIGINS.split(',') : []);
  const corsOrigins: string[] = [];
  for (const raw of corsRaw) {
    const candidate = raw.trim();
    if (candidate === '') continue;
    if (candidate === '*' || candidate === 'null') {
      violations.push(`CORS origin "${candidate}" is not allowed (wildcard origins are forbidden)`);
      continue;
    }
    const normalized = normalizeOrigin(candidate);
    if (!normalized) {
      violations.push(`CORS origin "${candidate}" is not a valid scheme://host[:port] origin`);
      continue;
    }
    if (!corsOrigins.includes(normalized)) corsOrigins.push(normalized);
  }

  const bindingMode: 'loopback' | 'remote' =
    isLoopbackHost(host) && !allowRemote ? 'loopback' : 'remote';
  if (bindingMode === 'remote' && !token) {
    violations.push(
      'Remote binding (non-loopback host or MCPILOT_ALLOW_REMOTE=true) requires MCPILOT_AUTH_TOKEN (>= 32 chars)',
    );
  }
  const authRequired = Boolean(token) || bindingMode === 'remote';

  const hostsRaw =
    overrides.allowedHosts ??
    (env.MCPILOT_ALLOWED_HOSTS ? env.MCPILOT_ALLOWED_HOSTS.split(',') : undefined);
  const allowedHostsExplicit = hostsRaw !== undefined;
  const allowedHosts = (hostsRaw ?? [`127.0.0.1:${port}`, `localhost:${port}`, `[::1]:${port}`])
    .map((h) => h.trim())
    .filter(Boolean);

  const logLevelRaw = (env.MCPILOT_LOG_LEVEL ?? overrides.logLevel ?? 'info') as LogLevel;
  const logLevels: LogLevel[] = ['debug', 'info', 'warn', 'error', 'silent'];
  if (!logLevels.includes(logLevelRaw)) {
    violations.push(`MCPILOT_LOG_LEVEL must be one of ${logLevels.join(', ')} (got "${logLevelRaw}")`);
  }

  const cliStatic = cli.get('static-dir');
  const staticDir =
    (typeof cliStatic === 'string' ? cliStatic : undefined) ?? overrides.staticDir ?? env.MCPILOT_STATIC_DIR;

  const cliJson = cli.get('json-response');
  const enableJsonResponse =
    overrides.enableJsonResponse ??
    boolFromString(typeof cliJson === 'string' ? cliJson : env.MCPILOT_HTTP_JSON_RESPONSE, false);

  const manualsDir = overrides.manualsDir ?? env.MCPILOT_MANUALS_DIR ?? 'docs/manuals';

  if (violations.length > 0) throw new McpilotConfigError(violations);

  return {
    limits,
    http: { host, port, staticDir, enableJsonResponse },
    auth: { token, required: authRequired },
    bindingMode,
    allowRemote,
    corsOrigins,
    allowedHosts,
    allowedHostsExplicit,
    logLevel: logLevels.includes(logLevelRaw) ? logLevelRaw : 'info',
    manualsDir,
    serverName: 'MCPilot0001',
    serverVersion: '0.1.0-alpha',
  };
}
