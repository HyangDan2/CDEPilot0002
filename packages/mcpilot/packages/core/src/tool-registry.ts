import type { ValidateFunction } from 'ajv';
import {
  MODULE_ID_PATTERN,
  MODULE_VERSION_PATTERN,
  TOOL_DESCRIPTION_MAX,
  TOOL_NAME_PATTERN,
  TOOL_NAME_PATTERN_SOURCE,
  TOOL_TIMEOUT_MAX_MS,
  TOOL_TIMEOUT_MIN_MS,
  type JsonSchemaObject,
  type ModuleView,
  type RuntimeLimits,
} from '@mcpilot/contracts';
import type { McpModule, ScopedLogger, ToolDefinition } from '@mcpilot/sdk';
import { ModuleNotFoundError, ModuleRegistrationError, type ToolConflict } from './errors.js';
import type { SchemaStore } from './schema-store.js';

export interface RegisteredTool {
  name: string;
  moduleId: string;
  moduleName: string;
  moduleVersion: string;
  definition: ToolDefinition;
  inputSchema: JsonSchemaObject;
  outputSchema?: JsonSchemaObject;
  timeoutMs: number;
  schemaHash: string;
  inputValidator: ValidateFunction;
  outputValidator?: ValidateFunction;
  registeredAt: string;
}

export interface RegisteredModule extends ModuleView {
  tools: string[];
}

export interface ToolRegistryOptions {
  schemaStore: SchemaStore;
  limits: RuntimeLimits;
  logger: ScopedLogger;
  onToolsChanged?: () => void;
}

/**
 * Module/Tool registry with the Tool Naming & Collision Policy of
 * GATE-MCP-01 §5. Registration is atomic: validation and module init happen
 * before any index changes, so a failed registration leaves the registry
 * byte-for-byte unchanged.
 */
export class ToolRegistry {
  private readonly tools = new Map<string, RegisteredTool>();
  private readonly modules = new Map<string, RegisteredModule>();
  private readonly disposers = new Map<string, () => Promise<void> | void>();
  private readonly executing = new Map<string, Set<Promise<unknown>>>();
  private readonly removals = new Map<string, Promise<void>>();
  private readonly quarantined = new Set<string>();
  private readonly schemaStore: SchemaStore;
  private readonly limits: RuntimeLimits;
  private readonly logger: ScopedLogger;
  private onToolsChanged?: () => void;
  private readonly pendingModules = new Map<string, AbortController>();
  private readonly reservedTools = new Map<string, string>();
  private readonly registrations = new Set<Promise<RegisteredModule>>();
  private stopping = false;

  constructor(options: ToolRegistryOptions) {
    this.schemaStore = options.schemaStore;
    this.limits = options.limits;
    this.logger = options.logger;
    this.onToolsChanged = options.onToolsChanged;
  }

  setToolsChangedHandler(handler: () => void): void {
    this.onToolsChanged = handler;
  }

  registerModule(module: McpModule): Promise<RegisteredModule> {
    const registration = this.registerModuleInner(module);
    this.registrations.add(registration);
    const release = () => this.registrations.delete(registration);
    void registration.then(release, release);
    return registration;
  }

  private async registerModuleInner(module: McpModule): Promise<RegisteredModule> {
    if (this.stopping) throw new Error('Registry is stopping');
    const conflicts: ToolConflict[] = [];
    const moduleId = typeof module?.id === 'string' ? module.id : String(module?.id);
    const moduleVersion = typeof module?.version === 'string' ? module.version : String(module?.version);

    if (!MODULE_ID_PATTERN.test(moduleId)) {
      conflicts.push({
        toolName: '-',
        reason: 'INVALID_MODULE_ID',
        message: `Module id "${moduleId}" must match ${MODULE_ID_PATTERN.source}`,
      });
    }
    if (!MODULE_VERSION_PATTERN.test(moduleVersion)) {
      conflicts.push({
        toolName: '-',
        reason: 'INVALID_MODULE_VERSION',
        message: `Module "${moduleId}" version "${moduleVersion}" is not semver`,
      });
    }
    if (this.modules.has(moduleId) || this.pendingModules.has(moduleId) || this.quarantined.has(moduleId)) {
      conflicts.push({
        toolName: '-',
        reason: 'DUPLICATE_MODULE_ID',
        message: `Module "${moduleId}" is already registered`,
        existingModuleId: moduleId,
        incomingModuleId: moduleId,
      });
    }
    if (!Array.isArray(module.tools) || module.tools.length === 0) {
      conflicts.push({
        toolName: '-',
        reason: 'NO_TOOLS',
        message: `Module "${moduleId}" must declare at least one tool`,
      });
    }

    const prepared: Array<{ definition: ToolDefinition; schema: NonNullable<ReturnType<SchemaStore['prepare']>['prepared']> }> = [];
    const localNames = new Set<string>();

    for (const tool of Array.isArray(module.tools) ? module.tools : []) {
      const name = typeof tool?.name === 'string' ? tool.name : String(tool?.name ?? '');
      if (!TOOL_NAME_PATTERN.test(name)) {
        conflicts.push({
          toolName: name,
          reason: 'INVALID_TOOL_NAME',
          message: `Tool name "${name}" must match ${TOOL_NAME_PATTERN_SOURCE}`,
          pattern: TOOL_NAME_PATTERN_SOURCE,
          incomingModuleId: moduleId,
        });
        continue;
      }
      if (localNames.has(name)) {
        conflicts.push({
          toolName: name,
          reason: 'DUPLICATE_TOOL_IN_MODULE',
          message: `Tool "${name}" is declared twice in module "${moduleId}"`,
          incomingModuleId: moduleId,
        });
        continue;
      }
      localNames.add(name);
      const existing = this.tools.get(name)?.moduleId ?? this.reservedTools.get(name);
      if (existing) {
        conflicts.push({
          toolName: name,
          reason: 'DUPLICATE_TOOL_NAME',
          message: `Tool "${name}" from module "${moduleId}" conflicts with module "${existing}"`,
          existingModuleId: existing,
          incomingModuleId: moduleId,
        });
        continue;
      }
      if (typeof tool.description !== 'string' || tool.description.length < 1 || tool.description.length > TOOL_DESCRIPTION_MAX) {
        conflicts.push({
          toolName: name,
          reason: 'INVALID_DESCRIPTION',
          message: `Tool "${name}" description must be 1..${TOOL_DESCRIPTION_MAX} characters`,
          incomingModuleId: moduleId,
        });
        continue;
      }
      if (
        tool.timeoutMs !== undefined &&
        (!Number.isSafeInteger(tool.timeoutMs) || tool.timeoutMs < TOOL_TIMEOUT_MIN_MS || tool.timeoutMs > TOOL_TIMEOUT_MAX_MS)
      ) {
        conflicts.push({
          toolName: name,
          reason: 'INVALID_TIMEOUT',
          message: `Tool "${name}" timeoutMs must be ${TOOL_TIMEOUT_MIN_MS}..${TOOL_TIMEOUT_MAX_MS}`,
          incomingModuleId: moduleId,
        });
        continue;
      }
      if (typeof tool.handler !== 'function') {
        conflicts.push({
          toolName: name,
          reason: 'INVALID_DESCRIPTION',
          message: `Tool "${name}" has no handler`,
          incomingModuleId: moduleId,
        });
        continue;
      }
      const result = this.schemaStore.prepare(name, tool.inputSchema, tool.outputSchema);
      if (!result.ok || !result.prepared) {
        for (const conflict of result.conflicts) {
          conflicts.push({ ...conflict, incomingModuleId: moduleId });
        }
        continue;
      }
      prepared.push({ definition: Object.freeze({ ...tool }), schema: result.prepared });
    }

    if (conflicts.length > 0) {
      this.logger.warn('module registration rejected', {
        moduleId,
        moduleVersion,
        conflicts: conflicts.map((c) => ({ tool: c.toolName, reason: c.reason })),
      });
      throw new ModuleRegistrationError(moduleId, moduleVersion, conflicts);
    }

    // Reserve identities before awaiting init. Unrelated mutations can
    // continue while a module initializes, and listings remain unchanged.
    const controller = new AbortController();
    this.pendingModules.set(moduleId, controller);
    for (const name of localNames) this.reservedTools.set(name, moduleId);
    const registeredAt = new Date().toISOString();
    const changedTools: string[] = [];
    try {
      await module.init?.({ moduleId, logger: this.logger, config: { ...this.limits }, signal: controller.signal });
      if (controller.signal.aborted) throw new Error('Registry is stopping');
      for (const { definition, schema } of prepared) {
        changedTools.push(schema.toolName);
        this.tools.set(schema.toolName, {
          name: schema.toolName,
          moduleId,
          moduleName: module.name,
          moduleVersion,
          definition,
          inputSchema: schema.input,
          outputSchema: schema.output,
          timeoutMs: definition.timeoutMs ?? this.limits.defaultToolTimeoutMs,
          schemaHash: schema.hash,
          inputValidator: schema.inputValidator,
          outputValidator: schema.outputValidator,
          registeredAt,
        });
        this.schemaStore.commit(schema);
      }
      const view: RegisteredModule = {
        id: moduleId,
        name: module.name,
        version: moduleVersion,
        status: 'ready',
        toolCount: changedTools.length,
        registeredAt,
        tools: changedTools,
      };
      this.modules.set(moduleId, view);
      if (typeof module.dispose === 'function') this.disposers.set(moduleId, () => module.dispose!());
      this.logger.info('module registered', { moduleId, version: moduleVersion, tools: changedTools });
      this.emitChanged();
      return view;
    } catch (error) {
      for (const name of changedTools) {
        this.tools.delete(name);
        this.schemaStore.discard(name);
      }
      this.modules.delete(moduleId);
      this.disposers.delete(moduleId);
      try {
        await module.dispose?.();
      } catch {
        this.quarantined.add(moduleId);
        throw new Error('Module registration cleanup failed');
      }
      throw new ModuleRegistrationError(moduleId, moduleVersion, [{
        toolName: '-',
        reason: 'MODULE_INIT_FAILED',
        message: `Module "${moduleId}" initialization or commit failed: ${(error as Error).message}`,
      }]);
    } finally {
      this.pendingModules.delete(moduleId);
      for (const name of localNames) this.reservedTools.delete(name);
    }
  }

  trackExecution(tool: RegisteredTool, handler: Promise<unknown>): void {
    const pending = this.executing.get(tool.moduleId) ?? new Set();
    this.executing.set(tool.moduleId, pending);
    pending.add(handler);
    const release = () => {
      pending.delete(handler);
      if (pending.size === 0) this.executing.delete(tool.moduleId);
    };
    void handler.then(release, release);
  }

  unregisterModule(id: string, clearState?: () => void): Promise<void> {
    if (this.quarantined.has(id)) return Promise.reject(new Error('Module cleanup is quarantined'));
    const existing = this.removals.get(id);
    if (existing) return existing;

    const module = this.modules.get(id);
    if (!module) return Promise.reject(new ModuleNotFoundError(id));
    // Hide the generation synchronously while reserving its names until
    // cleanup completes. No new handler can enter after this snapshot.
    const pending = Array.from(this.executing.get(id) ?? []);
    const removal = Promise.allSettled(pending).then(async () => {
      try {
        await this.disposers.get(id)?.();
        clearState?.();
      } catch {
        this.quarantined.add(id);
        this.logger.warn('module disposal failed', { moduleId: id });
        throw new Error('Module disposal failed');
      }
      this.disposers.delete(id);
      for (const toolName of module.tools) {
        this.tools.delete(toolName);
        this.schemaStore.discard(toolName);
      }
      this.modules.delete(id);
      this.logger.info('module unregistered', { moduleId: id });
    });
    this.removals.set(id, removal);
    this.emitChanged();
    const finish = () => this.removals.delete(id);
    void removal.then(finish, finish);
    return removal;
  }

  async disposeAll(clearState?: (id: string) => void): Promise<void> {
    this.stopping = true;
    for (const controller of this.pendingModules.values()) controller.abort();
    await Promise.allSettled(this.registrations);
    const ids = Array.from(this.modules.keys()).reverse();
    for (const id of ids) {
      if (this.quarantined.has(id)) continue;
      try {
        await this.unregisterModule(id, () => clearState?.(id));
      } catch {
        // The affected module is quarantined and the registry logs its failure.
      }
    }
  }

  private visible(id: string): boolean {
    return !this.removals.has(id) && !this.quarantined.has(id);
  }

  private emitChanged(): void {
    try {
      this.onToolsChanged?.();
    } catch (error) {
      this.logger.warn('tools/list_changed notification failed', { message: (error as Error).message });
    }
  }

  getTool(name: string): RegisteredTool | undefined {
    const tool = this.tools.get(name);
    return tool && this.visible(tool.moduleId) ? tool : undefined;
  }

  hasTool(name: string): boolean {
    return this.getTool(name) !== undefined;
  }

  listTools(): RegisteredTool[] {
    return Array.from(this.tools.values()).filter((tool) => this.visible(tool.moduleId)).sort((a, b) => a.name.localeCompare(b.name));
  }

  listModules(): RegisteredModule[] {
    return Array.from(this.modules.values()).filter((module) => this.visible(module.id)).sort((a, b) => a.id.localeCompare(b.id));
  }

  getModule(id: string): RegisteredModule | undefined {
    return this.visible(id) ? this.modules.get(id) : undefined;
  }

  get hasQuarantinedModules(): boolean {
    return this.quarantined.size > 0;
  }

  get size(): number {
    return this.tools.size - Array.from(this.modules.values())
      .filter((module) => !this.visible(module.id)).reduce((count, module) => count + module.tools.length, 0);
  }
}
