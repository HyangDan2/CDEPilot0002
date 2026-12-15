import type { McpModule } from './types.js';

/**
 * Lightweight contract assertions for module authors and tests. This does not
 * replace Core registration validation; it only catches obvious shape errors
 * at the call site.
 */
export function assertModuleContract(module: McpModule): void {
  if (!module || typeof module !== 'object') throw new Error('module must be an object');
  if (typeof module.id !== 'string' || module.id.length === 0) throw new Error('module.id is required');
  if (typeof module.version !== 'string' || module.version.length === 0) {
    throw new Error(`module '${module.id}' has no version`);
  }
  if (!Array.isArray(module.tools) || module.tools.length === 0) {
    throw new Error(`module '${module.id}' must declare at least one tool`);
  }
  const seen = new Set<string>();
  for (const tool of module.tools) {
    if (typeof tool.name !== 'string' || tool.name.length === 0) {
      throw new Error(`module '${module.id}' has a tool without a name`);
    }
    if (seen.has(tool.name)) throw new Error(`module '${module.id}' declares tool '${tool.name}' twice`);
    seen.add(tool.name);
    if (typeof tool.handler !== 'function') throw new Error(`tool '${tool.name}' has no handler`);
    if (!tool.inputSchema || tool.inputSchema.type !== 'object') {
      throw new Error(`tool '${tool.name}' inputSchema root type must be object`);
    }
  }
}

export function toolNames(module: McpModule): string[] {
  return module.tools.map((tool) => tool.name);
}
