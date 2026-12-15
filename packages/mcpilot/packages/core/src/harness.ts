import type {
  ErrorCode,
  ExecutionLogRecord,
  ExecutionStatus,
  TransportKind,
} from '@mcpilot/contracts';
import type { ContentBlock, ExecutionContext, SessionScopedState, ToolResult } from '@mcpilot/sdk';
import type { RegisteredTool, ToolRegistry } from './tool-registry.js';
import type { LogBuffer } from './log-buffer.js';
import type { Redactor } from './redact.js';
import type { ScopedLogger } from '@mcpilot/sdk';
import type { RuntimeLimits } from '@mcpilot/contracts';
import { sha256Hex } from './canonical.js';

export interface ExecuteParams {
  toolName: string;
  args?: unknown;
  requestId: string;
  jsonRpcId: string | number | null;
  transport: TransportKind;
  sessionId?: string;
  session: SessionScopedState;
  isolateSession?: boolean;
  allowTool?: (tool: RegisteredTool) => boolean;
  protocolVersion?: string;
  clientInfo?: { name: string; version: string };
  /** Aborted by notifications/cancelled or by transport shutdown. */
  externalSignal?: AbortSignal;
  /** Management API executions do not expose protocol gating. */
  forceStructuredContent?: boolean;
}

export interface ExecuteOutcome {
  ok: boolean;
  status: ExecutionStatus;
  errorCode: ErrorCode | null;
  result?: { content: ContentBlock[]; structuredContent?: unknown; isError?: boolean };
  message?: string;
  latencyMs: number;
  outputBytes: number;
}

export interface ToolAccessPolicy {
  isAllowed(tool: RegisteredTool, params: ExecuteParams): boolean;
}

export interface HarnessOptions {
  registry: ToolRegistry;
  limits: RuntimeLimits;
  logBuffer: LogBuffer;
  redactor: Redactor;
  logger: ScopedLogger;
  accessPolicy?: ToolAccessPolicy;
  now?: () => number;
}

/** Structured content / outputSchema gating (GATE-MCP-01 §4.6). */
export function supportsStructuredContent(protocolVersion?: string): boolean {
  if (!protocolVersion) return true;
  return protocolVersion >= '2025-06-18';
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

function byteLength(value: unknown): number {
  try {
    return Buffer.byteLength(JSON.stringify(value ?? null), 'utf8');
  } catch {
    return 0;
  }
}

/**
 * The single execution path for every transport, the Dashboard Playground and
 * direct SDK calls: resolve → validate → execute → validate → serialize → record.
 */
export class ExecutionHarness {
  private readonly registry: ToolRegistry;
  private readonly limits: RuntimeLimits;
  private readonly logBuffer: LogBuffer;
  private readonly redactor: Redactor;
  private readonly logger: ScopedLogger;
  private readonly accessPolicy?: ToolAccessPolicy;
  private readonly now: () => number;
  private readonly sessions = new Map<SessionScopedState, {
    modules: Map<string, SessionScopedState>;
    pending: number;
  }>();
  private readonly closedSessions = new WeakSet<SessionScopedState>();

  closeSession(session: SessionScopedState): void {
    this.closedSessions.add(session);
    if (!this.sessions.get(session)?.pending) this.sessions.delete(session);
  }

  clearModuleState(id: string): void {
    for (const record of this.sessions.values()) record.modules.delete(id);
  }

  constructor(options: HarnessOptions) {
    this.registry = options.registry;
    this.limits = options.limits;
    this.logBuffer = options.logBuffer;
    this.redactor = options.redactor;
    this.logger = options.logger;
    this.accessPolicy = options.accessPolicy;
    this.now = options.now ?? (() => Date.now());
  }

  async execute(params: ExecuteParams): Promise<ExecuteOutcome> {
    const startedAt = this.now();
    const tool = this.registry.getTool(params.toolName);
    const inputBytes = byteLength(params.args);

    if (!tool) return this.rejectMissingTool(params, startedAt, inputBytes);

    if (!isPlainObject(params.args ?? {})) {
      return this.finish(params, startedAt, {
        status: 'error',
        errorCode: 'INVALID_ARGUMENTS',
        message: 'Tool arguments must be a JSON object',
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    if (params.allowTool?.(tool) === false || (this.accessPolicy && !this.accessPolicy.isAllowed(tool, params))) {
      return this.finish(params, startedAt, {
        status: 'rejected',
        errorCode: 'TOOL_NOT_ALLOWED',
        message: `Tool '${tool.name}' is not allowed for this caller`,
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    // Deep copy so Ajv defaults never mutate the caller's payload.
    let inputCopy: Record<string, unknown>;
    try {
      inputCopy = structuredClone((params.args ?? {}) as Record<string, unknown>);
    } catch {
      return this.finish(params, startedAt, {
        status: 'error',
        errorCode: 'INVALID_ARGUMENTS',
        message: 'Tool arguments are not cloneable JSON data',
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    const validInput = tool.inputValidator(inputCopy);
    if (!validInput) {
      const details = (tool.inputValidator.errors ?? []).map((error) => {
        const missing = (error.params as { missingProperty?: string } | undefined)?.missingProperty;
        return {
          path: error.keyword === 'required' && missing ? `${error.instancePath}/${missing}` : error.instancePath || '/',
          message: error.message ?? 'invalid',
        };
      });
      return this.finish(params, startedAt, {
        status: 'error',
        errorCode: 'INVALID_ARGUMENTS',
        message: `Invalid arguments for tool '${tool.name}'`,
        details: details.slice(0, 10),
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    if (this.registry.getTool(params.toolName) !== tool) return this.rejectMissingTool(params, startedAt, inputBytes);
    const effectiveTimeout = tool.definition.timeoutMs ?? this.limits.defaultToolTimeoutMs;

    const controller = new AbortController();
    let abortReason: 'timeout' | 'cancelled' | null = null;
    let settled = false;

    const onExternalAbort = () => {
      if (settled) return;
      abortReason = 'cancelled';
      controller.abort(new Error('cancelled'));
    };
    if (params.externalSignal) {
      if (params.externalSignal.aborted) onExternalAbort();
      else params.externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }

    const timer = setTimeout(() => {
      if (settled) return;
      abortReason = 'timeout';
      controller.abort(new Error('timeout'));
    }, effectiveTimeout);

    const isolated = params.isolateSession && !this.closedSessions.has(params.session);
    const record = isolated ? this.sessions.get(params.session) ?? { modules: new Map<string, SessionScopedState>(), pending: 0 } : undefined;
    let session = params.session;
    if (record) {
      session = record.modules.get(tool.moduleId) ?? new Map();
      record.modules.set(tool.moduleId, session);
      record.pending += 1;
      this.sessions.set(params.session, record);
    }
    const ctx: ExecutionContext = {
      requestId: params.requestId,
      jsonRpcId: params.jsonRpcId,
      sessionId: params.sessionId,
      transport: params.transport,
      protocolVersion: params.protocolVersion,
      clientInfo: params.clientInfo,
      moduleId: tool.moduleId,
      toolName: tool.name,
      signal: controller.signal,
      deadlineEpochMs: startedAt + effectiveTimeout,
      logger: this.logger,
      state: new Map(),
      session,
    };

    const handlerPromise = Promise.resolve()
      .then(() => {
        if (controller.signal.aborted || this.closedSessions.has(params.session)) return {};
        return tool.definition.handler(inputCopy, ctx);
      })
      .then(
        (value) => ({ kind: 'value' as const, value }),
        (error: unknown) => ({ kind: 'throw' as const, error }),
      );

    this.registry.trackExecution(tool, handlerPromise);
    if (record) {
      void handlerPromise.then(() => {
        record.pending -= 1;
        if (record.pending === 0 && this.closedSessions.has(params.session)) this.sessions.delete(params.session);
      });
    }

    const abortPromise = new Promise<{ kind: 'abort' }>((resolve) => {
      if (controller.signal.aborted) resolve({ kind: 'abort' });
      else controller.signal.addEventListener('abort', () => resolve({ kind: 'abort' }), { once: true });
    });

    const raced = await Promise.race([handlerPromise, abortPromise]);
    settled = true;
    clearTimeout(timer);
    params.externalSignal?.removeEventListener('abort', onExternalAbort);

    if (raced.kind === 'abort') {
      const status: ExecutionStatus = abortReason === 'timeout' ? 'timeout' : 'cancelled';
      const code: ErrorCode = abortReason === 'timeout' ? 'TOOL_TIMEOUT' : 'TOOL_CANCELLED';
      return this.finish(params, startedAt, {
        status,
        errorCode: code,
        message:
          abortReason === 'timeout'
            ? `Tool '${tool.name}' timed out after ${effectiveTimeout}ms`
            : `Tool '${tool.name}' was cancelled`,
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    if (raced.kind === 'throw') {
      const raw = raced.error as Error;
      const message = this.redactor.scrub(raw?.message ?? String(raw));
      this.logger.error('tool handler threw', {
        moduleId: tool.moduleId,
        toolName: tool.name,
        requestId: params.requestId,
        message,
      });
      return this.finish(params, startedAt, {
        status: 'error',
        errorCode: 'TOOL_HANDLER_ERROR',
        message: `Tool '${tool.name}' failed: ${message}`,
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
      });
    }

    const result = (raced.value ?? {}) as ToolResult;

    if (result.isError) {
      const content = this.normalizeContent(result);
      return this.finish(params, startedAt, {
        status: 'error',
        errorCode: 'TOOL_HANDLER_ERROR',
        message: `Tool '${tool.name}' returned an error result`,
        inputBytes,
        moduleId: tool.moduleId,
        toolName: tool.name,
        result: { content, isError: true },
      });
    }

    let structured = result.structuredContent;
    if (tool.outputSchema) {
      if (!isPlainObject(structured)) {
        return this.finish(params, startedAt, {
          status: 'error',
          errorCode: 'OUTPUT_SCHEMA_MISMATCH',
          message: `Tool '${tool.name}' did not return structuredContent required by its outputSchema`,
          inputBytes,
          moduleId: tool.moduleId,
          toolName: tool.name,
        });
      }
      const candidate = structuredClone(structured);
      const validOutput = tool.outputValidator!(candidate);
      if (!validOutput) {
        const first = tool.outputValidator!.errors?.[0];
        return this.finish(params, startedAt, {
          status: 'error',
          errorCode: 'OUTPUT_SCHEMA_MISMATCH',
          message: `Tool '${tool.name}' output does not match outputSchema at ${first?.instancePath || '/'}: ${first?.message ?? 'invalid'}`,
          inputBytes,
          moduleId: tool.moduleId,
          toolName: tool.name,
        });
      }
      structured = candidate;
    }

    const serialized = this.serialize(result, structured, params);
    const outputBytes = byteLength(serialized);

    this.record(params, {
      moduleId: tool.moduleId,
      toolName: tool.name,
      status: 'ok',
      errorCode: null,
      latencyMs: this.now() - startedAt,
      inputBytes,
      outputBytes,
    });

    return {
      ok: true,
      status: 'ok',
      errorCode: null,
      result: serialized,
      latencyMs: this.now() - startedAt,
      outputBytes,
    };
  }

  private rejectMissingTool(params: ExecuteParams, startedAt: number, inputBytes: number): ExecuteOutcome {
    return this.finish(params, startedAt, {
      status: 'rejected',
      errorCode: 'TOOL_NOT_FOUND',
      message: `Tool '${params.toolName}' is not registered`,
      inputBytes,
      moduleId: '-',
      toolName: '-',
    });
  }

  private normalizeContent(result: ToolResult): ContentBlock[] {
    if (result.content && result.content.length > 0) return result.content;
    if (result.structuredContent !== undefined) {
      return [{ type: 'text', text: JSON.stringify(result.structuredContent) }];
    }
    return [{ type: 'text', text: '' }];
  }

  private serialize(
    result: ToolResult,
    structured: unknown,
    params: ExecuteParams,
  ): { content: ContentBlock[]; structuredContent?: unknown; isError?: boolean } {
    let content: ContentBlock[] = result.content ? [...result.content] : [];
    if (content.length === 0) {
      content = [{ type: 'text', text: JSON.stringify(structured ?? null) }];
    }
    const allowStructured =
      params.forceStructuredContent ?? supportsStructuredContent(params.protocolVersion);
    if (allowStructured && structured !== undefined) {
      return { content, structuredContent: structured };
    }
    return { content };
  }

  private finish(
    params: ExecuteParams,
    startedAt: number,
    details: {
      status: ExecutionStatus;
      errorCode: ErrorCode;
      message: string;
      details?: unknown;
      inputBytes: number;
      moduleId: string;
      toolName: string;
      result?: { content: ContentBlock[]; structuredContent?: unknown; isError?: boolean };
    },
  ): ExecuteOutcome {
    const { redactedMessage, redactedDetails } = this.redactError(details.message, details.details);
    const content: ContentBlock[] = details.result?.content ?? [
      {
        type: 'text',
        text: JSON.stringify({
          code: details.errorCode,
          message: redactedMessage,
          ...(redactedDetails ? { details: redactedDetails } : {}),
        }),
      },
    ];
    const result = { ...details.result, content, isError: true };
    const outputBytes = byteLength(result);
    this.record(params, {
      moduleId: details.moduleId,
      toolName: details.toolName,
      status: details.status,
      errorCode: details.errorCode,
      latencyMs: this.now() - startedAt,
      inputBytes: details.inputBytes,
      outputBytes,
    });
    return {
      ok: false,
      status: details.status,
      errorCode: details.errorCode,
      message: redactedMessage,
      result,
      latencyMs: this.now() - startedAt,
      outputBytes,
    };
  }

  private redactError(message: string, details: unknown): { redactedMessage: string; redactedDetails?: unknown } {
    return {
      redactedMessage: this.redactor.scrub(message),
      redactedDetails: details === undefined ? undefined : this.redactor.redact(details),
    };
  }

  private record(
    params: ExecuteParams,
    fields: {
      moduleId: string;
      toolName: string;
      status: ExecutionStatus;
      errorCode: string | null;
      latencyMs: number;
      inputBytes: number;
      outputBytes: number;
    },
  ): void {
    const record: Omit<ExecutionLogRecord, 'seq'> = {
      timestamp: new Date(this.now()).toISOString(),
      requestId: params.requestId,
      // Only a short hash of the session id, never the id itself.
      sessionRef: params.sessionId ? sha256Hex(params.sessionId).slice(0, 8) : undefined,
      transport: params.transport,
      moduleId: fields.moduleId,
      toolName: fields.toolName,
      status: fields.status,
      errorCode: fields.errorCode,
      latencyMs: Math.max(0, Math.round(fields.latencyMs)),
      inputBytes: fields.inputBytes,
      outputBytes: fields.outputBytes,
    };
    try {
      this.logBuffer.append(record);
    } catch (error) {
      this.logger.warn('log record failed', { message: (error as Error).message });
    }
  }
}
