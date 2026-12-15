import {
  DEFAULT_LIMITS,
  type ModuleView,
  type RuntimeInfoView,
  type ToolView,
} from '@mcpilot/contracts';
import type { McpModule } from '@mcpilot/sdk';
import type { RuntimeConfig } from './config.js';
import { LogBuffer } from './log-buffer.js';
import { Logger } from './logging.js';
import { Redactor } from './redact.js';
import { SchemaStore } from './schema-store.js';
import { ToolRegistry } from './tool-registry.js';
import { ExecutionHarness, type ToolAccessPolicy } from './harness.js';
import { McpProtocolHost, type ConnectionOptions } from './protocol-host.js';
import { SessionManager } from './session-manager.js';

export interface CreateRuntimeOptions {
  config: RuntimeConfig;
  modules?: McpModule[];
  logger?: Logger;
  accessPolicy?: ToolAccessPolicy;
  now?: () => number;
}

/**
 * Composition of the Core Runtime (GATE-MCP-01 §2). It knows nothing about
 * stdio or HTTP framing; transports and the composition root drive it.
 */
export class McpilotRuntime {
  readonly config: RuntimeConfig;
  readonly redactor: Redactor;
  readonly logger: Logger;
  readonly schemaStore: SchemaStore;
  readonly logBuffer: LogBuffer;
  readonly registry: ToolRegistry;
  readonly harness: ExecutionHarness;
  readonly host: McpProtocolHost;
  readonly sessions: SessionManager<unknown>;
  readonly startedAt: string;
  private httpAddress: { host: string; port: number; enabled: boolean } = {
    host: '127.0.0.1',
    port: 0,
    enabled: false,
  };
  private stdioEnabled = false;
  private closed = false;

  private constructor(options: CreateRuntimeOptions) {
    this.config = options.config;
    this.redactor = new Redactor();
    this.redactor.addSecret(options.config.auth.token);
    this.logger =
      options.logger ??
      new Logger({ level: options.config.logLevel, redactor: this.redactor });
    this.logBuffer = new LogBuffer(options.config.limits.logBufferCapacity, this.redactor);
    this.schemaStore = new SchemaStore();
    this.registry = new ToolRegistry({
      schemaStore: this.schemaStore,
      limits: options.config.limits,
      logger: this.logger.child('registry'),
    });
    this.harness = new ExecutionHarness({
      registry: this.registry,
      limits: options.config.limits,
      logBuffer: this.logBuffer,
      redactor: this.redactor,
      logger: this.logger.child('harness'),
      accessPolicy: options.accessPolicy,
      now: options.now,
    });
    this.host = new McpProtocolHost({
      registry: this.registry,
      harness: this.harness,
      limits: options.config.limits,
      redactor: this.redactor,
      logger: this.logger.child('protocol'),
      serverName: options.config.serverName,
      serverVersion: options.config.serverVersion,
    });
    this.registry.setToolsChangedHandler(() => this.host.notifyToolsChanged());
    this.sessions = new SessionManager<unknown>({
      idleTimeoutMs: options.config.limits.sessionIdleTimeoutMs,
      now: options.now,
    });
    this.startedAt = new Date().toISOString();
  }

  static async create(options: CreateRuntimeOptions): Promise<McpilotRuntime> {
    const runtime = new McpilotRuntime(options);
    try {
      for (const module of options.modules ?? []) await runtime.registerModule(module);
    } catch (error) {
      await runtime.stop();
      throw error;
    }
    return runtime;
  }

  registerModule(module: McpModule): Promise<ModuleView> {
    if (this.closed) return Promise.reject(new Error('Runtime is stopping'));
    return this.registry.registerModule(module);
  }

  unregisterModule(id: string): Promise<void> {
    return this.registry.unregisterModule(id, () => this.harness.clearModuleState(id));
  }

  createConnection(options: ConnectionOptions) {
    return this.host.createConnection(options);
  }

  releaseConnection(connection: ReturnType<McpProtocolHost['createConnection']>): void {
    this.host.releaseConnection(connection);
  }

  setHttpAddress(host: string, port: number, enabled = true): void {
    this.httpAddress = { host, port, enabled };
  }

  setStdioEnabled(enabled: boolean): void {
    this.stdioEnabled = enabled;
  }

  info(): RuntimeInfoView {
    return {
      version: this.config.serverVersion,
      limits: { ...this.config.limits },
      http: {
        enabled: this.httpAddress.enabled,
        host: this.httpAddress.host,
        port: this.httpAddress.port,
        bindingMode: this.config.bindingMode,
        authRequired: this.config.auth.required,
      },
      cors: { origins: [...this.config.corsOrigins] },
      protocol: {
        supported: ['2025-11-25', '2025-06-18', '2025-03-26', '2024-11-05', '2024-10-07'],
        latest: '2025-11-25',
      },
      sdk: { name: '@modelcontextprotocol/sdk', version: '1.32.2' },
      transports: { stdio: this.stdioEnabled, http: this.httpAddress.enabled },
    };
  }

  toolViews(): ToolView[] {
    return this.registry.listTools().map((tool) => ({
      moduleId: tool.moduleId,
      name: tool.name,
      title: tool.definition.title,
      description: tool.definition.description,
      inputSchema: tool.inputSchema as Record<string, unknown>,
      outputSchema: tool.outputSchema as Record<string, unknown> | undefined,
      annotations: tool.definition.annotations as Record<string, unknown> | undefined,
      timeoutMs: tool.definition.timeoutMs ?? this.config.limits.defaultToolTimeoutMs,
      schemaHash: tool.schemaHash,
    }));
  }

  async stop(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    await this.host.closeAll();
    for (const record of this.sessions.list()) {
      this.redactor.removeSecret(record.id);
      this.sessions.delete(record.id);
    }
    await this.registry.disposeAll((id) => this.harness.clearModuleState(id));
  }
}

export const RUNTIME_DEFAULT_LIMITS = DEFAULT_LIMITS;
