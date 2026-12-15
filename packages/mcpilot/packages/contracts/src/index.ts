/**
 * @mcpilot/contracts
 *
 * Single vocabulary shared by the Core Runtime, the Management API and the
 * Dashboard: runtime limits, error codes, tool/module view shapes and the
 * policy patterns fixed in GATE-MCP-01.
 */

/** Tool naming policy (GATE-MCP-01 §5). Stricter than the MCP spec on purpose. */
export const TOOL_NAME_PATTERN = /^[a-zA-Z0-9_-]{1,64}$/;
export const TOOL_NAME_PATTERN_SOURCE = '^[a-zA-Z0-9_-]{1,64}$';

/** Module identifier policy (lower-case, 2..32 chars). */
export const MODULE_ID_PATTERN = /^[a-z0-9][a-z0-9_-]{1,31}$/;
export const MODULE_ID_PATTERN_SOURCE = '^[a-z0-9][a-z0-9_-]{1,31}$';

/** semver, optional pre-release/build tail. */
export const MODULE_VERSION_PATTERN = /^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$/;

/** Tool descriptions are 1..1024 characters (MCP spec guidance). */
export const TOOL_DESCRIPTION_MAX = 1024;

/** Per-tool timeout bounds in milliseconds. */
export const TOOL_TIMEOUT_MIN_MS = 1;
export const TOOL_TIMEOUT_MAX_MS = 600_000;

/** Serialized schema size ceiling (64 KiB). */
export const SCHEMA_MAX_BYTES = 65_536;

/** JSON Schema dialect accepted by the Module Contract. */
export const JSON_SCHEMA_DIALECT = 'https://json-schema.org/draft/2020-12/schema';

/** JSON Schema object. Draft 2020-12 is the dialect (root type: object). */
export type JsonSchemaObject = {
  $schema?: string;
  type?: string;
  properties?: Record<string, unknown>;
  required?: string[];
  additionalProperties?: unknown;
  [keyword: string]: unknown;
};

/** Runtime default limits fixed for v0.1.0-alpha (WO MCP-01-C). */
export const DEFAULT_LIMITS = {
  maxPayloadBytes: 1_048_576,
  defaultToolTimeoutMs: 30_000,
  sessionIdleTimeoutMs: 1_800_000,
  logBufferCapacity: 500,
} as const;

export interface RuntimeLimits {
  maxPayloadBytes: number;
  defaultToolTimeoutMs: number;
  sessionIdleTimeoutMs: number;
  logBufferCapacity: number;
}

export const LIMIT_ENV_KEYS = {
  maxPayloadBytes: 'MCPILOT_MAX_PAYLOAD_BYTES',
  defaultToolTimeoutMs: 'MCPILOT_TOOL_TIMEOUT_MS',
  sessionIdleTimeoutMs: 'MCPILOT_SESSION_IDLE_TIMEOUT_MS',
  logBufferCapacity: 'MCPILOT_LOG_BUFFER_CAPACITY',
} as const;

export type TransportKind = 'stdio' | 'http';

export type ExecutionStatus = 'ok' | 'error' | 'timeout' | 'cancelled' | 'rejected';

/** Normalized error vocabulary (GATE-MCP-01 §6.4). */
export type ErrorCode =
  | 'TOOL_NOT_FOUND'
  | 'MODULE_NOT_FOUND'
  | 'MODULE_REGISTRATION_FAILED'
  | 'INVALID_REQUEST'
  | 'METHOD_NOT_FOUND'
  | 'INVALID_ARGUMENTS'
  | 'OUTPUT_SCHEMA_MISMATCH'
  | 'TOOL_HANDLER_ERROR'
  | 'TOOL_TIMEOUT'
  | 'TOOL_CANCELLED'
  | 'TOOL_NOT_ALLOWED'
  | 'UNAUTHORIZED'
  | 'FORBIDDEN_ORIGIN'
  | 'FORBIDDEN_HOST'
  | 'PAYLOAD_TOO_LARGE'
  | 'UNSUPPORTED_MEDIA_TYPE'
  | 'SESSION_EXPIRED'
  | 'SESSION_REQUIRED'
  | 'CONFIG_INVALID'
  | 'INTERNAL_ERROR';

/** In-memory execution log record (GATE-MCP-01 §9.3). No payload values. */
export interface ExecutionLogRecord {
  seq: number;
  timestamp: string;
  requestId: string;
  sessionRef?: string;
  transport: TransportKind;
  moduleId: string;
  toolName: string;
  status: ExecutionStatus;
  errorCode: string | null;
  latencyMs: number;
  inputBytes: number;
  outputBytes: number;
}

/* ------------------------------------------------------------------ */
/* Management API view models (read-only)                              */
/* ------------------------------------------------------------------ */

export interface RuntimeInfoView {
  version: string;
  limits: RuntimeLimits;
  http: {
    enabled: boolean;
    host: string;
    port: number;
    bindingMode: 'loopback' | 'remote';
    authRequired: boolean;
  };
  cors: { origins: string[] };
  protocol: { supported: string[]; latest: string };
  sdk: { name: string; version: string };
  transports: { stdio: boolean; http: boolean };
}

export interface ModuleView {
  id: string;
  name: string;
  version: string;
  status: 'ready' | 'failed';
  toolCount: number;
  registeredAt: string;
}

export interface ToolView {
  playground?: boolean;
  moduleId: string;
  name: string;
  title?: string;
  description: string;
  inputSchema: Record<string, unknown>;
  outputSchema?: Record<string, unknown>;
  annotations?: Record<string, unknown>;
  timeoutMs: number;
  schemaHash: string;
}

export interface ExecuteResponse {
  requestId: string;
  status: 'ok' | 'error';
  result?: {
    content?: unknown[];
    structuredContent?: unknown;
    isError?: boolean;
  };
  error?: { code: string; message: string };
  latencyMs: number;
}

export interface ManualSummary {
  slug: string;
  title: string;
  updatedAt: string;
}

export interface ApiErrorBody {
  error: {
    code: ErrorCode;
    message: string;
    requestId: string;
    details?: Record<string, unknown>;
  };
}
