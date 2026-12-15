/**
 * Module SDK contract types (GATE-MCP-01 §3.1).
 *
 * These types are the whole surface a module author needs. The Core Runtime
 * never imports module internals, and modules never touch Core state.
 */

import type { JsonSchemaObject } from '@mcpilot/contracts';

export type { JsonSchemaObject } from '@mcpilot/contracts';

export interface ToolAnnotations {
  title?: string;
  readOnlyHint?: boolean;
  destructiveHint?: boolean;
  idempotentHint?: boolean;
  openWorldHint?: boolean;
}

export type ContentBlock =
  | { type: 'text'; text: string }
  | { type: 'image'; data: string; mimeType: string }
  | { type: 'audio'; data: string; mimeType: string }
  | { type: 'resource'; resource: Record<string, unknown> }
  | { type: 'resource_link'; uri: string; name: string; [key: string]: unknown };

/** Result returned by a Tool handler. Serialization is the Harness' job. */
export interface ToolResult<Output = Record<string, unknown>> {
  content?: ContentBlock[];
  structuredContent?: Output;
  isError?: boolean;
}

export interface ScopedLogger {
  debug(message: string, fields?: Record<string, unknown>): void;
  info(message: string, fields?: Record<string, unknown>): void;
  warn(message: string, fields?: Record<string, unknown>): void;
  error(message: string, fields?: Record<string, unknown>): void;
}

export interface RuntimeLimitsView {
  readonly maxPayloadBytes: number;
  readonly defaultToolTimeoutMs: number;
  readonly sessionIdleTimeoutMs: number;
  readonly logBufferCapacity: number;
}

/** Session-scoped state. Discarded when the session expires. */
export type SessionScopedState = Map<string, unknown>;

export interface ExecutionContext {
  /** Request-scoped UUID (independent of the JSON-RPC id). */
  requestId: string;
  jsonRpcId: string | number | null;
  sessionId?: string;
  transport: 'stdio' | 'http';
  /** Negotiated MCP protocol version, e.g. "2025-11-25". */
  protocolVersion?: string;
  clientInfo?: { name: string; version: string };
  moduleId: string;
  toolName: string;
  /** Cooperative cancellation: Harness aborts on timeout / cancelled notification. */
  signal: AbortSignal;
  deadlineEpochMs: number;
  logger: ScopedLogger;
  /** Per-call scratch space. Never shared between calls. */
  state: Map<string, unknown>;
  /** Session-scoped storage (per sessionId; process lifetime for stdio). */
  session: SessionScopedState;
}

export interface ModuleContext {
  moduleId: string;
  logger: ScopedLogger;
  config: RuntimeLimitsView;
  /** Aborted when the server starts shutting down. */
  signal: AbortSignal;
}

/** A single Tool registered by a module. */
export interface ToolDefinition<
  Input = Record<string, unknown>,
  Output = Record<string, unknown>,
> {
  /** ^[a-zA-Z0-9_-]{1,64}$ — unique across the whole registry. */
  name: string;
  /** Human-readable title, forwarded as MCP Tool.title. */
  title?: string;
  /** Model-facing description (1..1024 chars). */
  description: string;
  /** Draft 2020-12, root type object. The one and only SSoT. */
  inputSchema: JsonSchemaObject;
  /** Optional. When present, structuredContent is validated against it. */
  outputSchema?: JsonSchemaObject;
  annotations?: ToolAnnotations;
  /** Per-tool timeout ceiling in ms (1..600000). Defaults to runtime default. */
  timeoutMs?: number;
  handler(input: Input, ctx: ExecutionContext): Promise<ToolResult<Output>> | ToolResult<Output>;
}

export interface McpModule {
  /** ^[a-z0-9][a-z0-9_-]{1,31}$ */
  id: string;
  /** Display name, e.g. "Calculator". */
  name: string;
  /** semver, e.g. "0.1.0". */
  version: string;
  /** Tools owned by this module. Immutable after registration. */
  tools: readonly ToolDefinition[];
  /** Called once at registration. May build clients, open connections. */
  init?(ctx: ModuleContext): void | Promise<void>;
  /** Called once at unregistration/shutdown (best effort). */
  dispose?(): void | Promise<void>;
}
