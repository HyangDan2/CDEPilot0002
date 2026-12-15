import type { McpModule, ToolDefinition } from './types.js';

/**
 * Identity helpers. They keep module definitions type-checked and give the
 * Core Runtime plain objects to validate. All policy validation (names,
 * collisions, schemas) happens in the Core at registration time, so the error
 * carries the module context the Work Order asks for.
 */
export function defineTool<
  Input = Record<string, unknown>,
  Output = Record<string, unknown>,
>(tool: ToolDefinition<Input, Output>): ToolDefinition<Input, Output> {
  return tool;
}

export function defineModule(module: McpModule): McpModule {
  return module;
}
