import { randomUUID } from 'node:crypto';
import { Server } from '@modelcontextprotocol/sdk/server/index.js';
import {
  CallToolRequestSchema,
  ErrorCode,
  ListToolsRequestSchema,
  McpError,
  type JSONRPCMessage,
} from '@modelcontextprotocol/sdk/types.js';
import type { Transport, TransportSendOptions } from '@modelcontextprotocol/sdk/shared/transport.js';
import type { MessageExtraInfo } from '@modelcontextprotocol/sdk/types.js';
import type { SessionScopedState } from '@mcpilot/sdk';
import type { RuntimeLimits } from '@mcpilot/contracts';
import type { ExecutionHarness, ToolAccessPolicy } from './harness.js';
import { supportsStructuredContent } from './harness.js';
import type { ToolRegistry } from './tool-registry.js';
import type { Redactor } from './redact.js';
import type { ScopedLogger } from '@mcpilot/sdk';
import type { TransportKind } from '@mcpilot/contracts';

export interface ConnectionInfo {
  protocolVersion?: string;
  clientInfo?: { name: string; version: string };
  initialized: boolean;
}

export interface ConnectionOptions {
  transportKind: TransportKind;
  sessionId?: string;
  state?: SessionScopedState;
  accessPolicy?: ToolAccessPolicy;
}

/**
 * Wraps the transport the SDK owns so the Core can observe initialize traffic
 * (client info, negotiated protocol version) without re-implementing protocol
 * handling. Everything else passes straight through to the SDK.
 */
class ObservingTransport implements Transport {
  onclose?: () => void;
  onerror?: (error: Error) => void;
  onmessage?: (message: JSONRPCMessage, extra?: MessageExtraInfo) => void;

  constructor(
    private readonly inner: Transport,
    private readonly observeInbound: (message: JSONRPCMessage) => void,
    private readonly observeOutbound: (message: JSONRPCMessage) => void,
  ) {
    inner.onmessage = (message, extra) => {
      this.observeInbound(message);
      this.onmessage?.(message, extra);
    };
    inner.onclose = () => this.onclose?.();
    inner.onerror = (error) => this.onerror?.(error);
  }

  start(): Promise<void> {
    return this.inner.start();
  }

  send(message: JSONRPCMessage, options?: TransportSendOptions): Promise<void> {
    this.observeOutbound(message);
    return this.inner.send(message, options);
  }

  close(): Promise<void> {
    return this.inner.close();
  }

  get sessionId(): string | undefined {
    return this.inner.sessionId;
  }

  setProtocolVersion(version: string): void {
    this.inner.setProtocolVersion?.(version);
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object';
}

export interface ConnectionDependencies {
  registry: ToolRegistry;
  harness: ExecutionHarness;
  limits: RuntimeLimits;
  redactor: Redactor;
  logger: ScopedLogger;
  serverName: string;
  serverVersion: string;
}

/** One MCP connection backed by one official SDK Server instance. */
export class McpConnection {
  readonly server: Server;
  readonly state: SessionScopedState;
  readonly info: ConnectionInfo = { initialized: false };
  private transport?: ObservingTransport;
  private closed = false;

  constructor(
    private readonly deps: ConnectionDependencies,
    private readonly options: ConnectionOptions,
  ) {
    this.state = options.state ?? new Map();
    this.server = new Server(
      { name: deps.serverName, version: deps.serverVersion },
      { capabilities: { tools: { listChanged: true } } },
    );
    this.registerHandlers();
  }

  private registerHandlers(): void {
    const { registry, harness, redactor } = this.deps;

    this.server.setRequestHandler(ListToolsRequestSchema, () => {
      const version = this.info.protocolVersion;
      const tools = registry.listTools().map((tool) => {
        const view: Record<string, unknown> = {
          name: tool.name,
          description: tool.definition.description,
          inputSchema: tool.inputSchema,
        };
        if (tool.definition.title) view.title = tool.definition.title;
        if (tool.definition.annotations) view.annotations = tool.definition.annotations;
        if (tool.outputSchema && supportsStructuredContent(version)) view.outputSchema = tool.outputSchema;
        return view;
      });
      return { tools };
    });

    this.server.setRequestHandler(CallToolRequestSchema, async (request, extra) => {
      const outcome = await harness.execute({
        toolName: request.params.name,
        args: request.params.arguments,
        requestId: randomUUID(),
        jsonRpcId: extra.requestId,
        transport: this.options.transportKind,
        sessionId: extra.sessionId ?? this.options.sessionId,
        session: this.state,
        isolateSession: true,
        protocolVersion: this.info.protocolVersion,
        clientInfo: this.info.clientInfo,
        externalSignal: extra.signal,
      });

      if (outcome.errorCode === 'TOOL_NOT_FOUND') {
        throw new McpError(ErrorCode.InvalidParams, `Unknown tool: ${request.params.name}`);
      }
      if (!outcome.result) {
        throw new McpError(
          ErrorCode.InternalError,
          redactor.scrub(outcome.message ?? 'Tool execution failed'),
        );
      }
      const result: Record<string, unknown> = {
        content: outcome.result.content,
      };
      if (outcome.result.structuredContent !== undefined) {
        result.structuredContent = outcome.result.structuredContent;
      }
      if (outcome.result.isError) result.isError = true;
      return result;
    });

    this.server.oninitialized = () => {
      this.info.initialized = true;
    };
  }

  async attach(transport: Transport): Promise<void> {
    this.transport = new ObservingTransport(
      transport,
      (message) => this.observeInbound(message),
      (message) => this.observeOutbound(message),
    );
    await this.server.connect(this.transport);
  }

  private observeInbound(message: JSONRPCMessage): void {
    if (!isRecord(message) || !('method' in message)) return;
    if (message.method === 'initialize' && isRecord(message.params)) {
      const params = message.params;
      if (isRecord(params.clientInfo)) {
        const name = params.clientInfo.name;
        const version = params.clientInfo.version;
        if (typeof name === 'string' && typeof version === 'string') {
          this.info.clientInfo = { name, version };
        }
      }
      if (typeof params.protocolVersion === 'string') {
        // Tentative; replaced by the version the server actually negotiates.
        this.info.protocolVersion = params.protocolVersion;
      }
    }
  }

  private observeOutbound(message: JSONRPCMessage): void {
    if (!isRecord(message) || !('result' in message)) return;
    const result = message.result;
    if (isRecord(result) && typeof result.protocolVersion === 'string') {
      this.info.protocolVersion = result.protocolVersion;
    }
  }

  notifyToolsChanged(): void {
    if (this.closed || !this.info.initialized) return;
    void this.server.sendToolListChanged().catch(() => {
      // A disconnected client must not affect other sessions.
    });
  }

  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    this.deps.harness.closeSession(this.state);
    try {
      await this.server.close();
    } catch {
      // best effort
    }
  }
}

export interface ProtocolHostOptions extends ConnectionDependencies {}

/** Creates connections; keeps them for tools/list_changed fan-out. */
export class McpProtocolHost {
  private readonly connections = new Set<McpConnection>();
  constructor(private readonly options: ProtocolHostOptions) {}

  createConnection(options: ConnectionOptions): McpConnection {
    const connection = new McpConnection(this.options, options);
    this.connections.add(connection);
    return connection;
  }

  releaseConnection(connection: McpConnection): void {
    this.connections.delete(connection);
  }

  notifyToolsChanged(): void {
    for (const connection of this.connections) connection.notifyToolsChanged();
  }

  async closeAll(): Promise<void> {
    const all = Array.from(this.connections);
    this.connections.clear();
    await Promise.all(all.map((connection) => connection.close()));
  }

  get size(): number {
    return this.connections.size;
  }
}
