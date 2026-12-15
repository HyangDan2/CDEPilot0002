import { z } from 'zod';
import type { JsonSchemaObject, ToolDefinition, ToolResult } from './types.js';

/**
 * Optional Zod helper (GATE-MCP-01 §3.3).
 *
 * Zod is a *writing* tool only. The JSON Schema produced here at definition
 * time is frozen as the single source of truth; runtime validation is always
 * performed by the Core Runtime with Ajv (Draft 2020-12). Zod constructs that
 * JSON Schema cannot express are rejected instead of silently dropped, because
 * dropping them would change validation semantics.
 */
export class ZodNotRepresentableError extends Error {
  readonly code = 'ZOD_NOT_REPRESENTABLE';
  constructor(message: string) {
    super(message);
    this.name = 'ZodNotRepresentableError';
  }
}

export interface ZodToolOptions<Input, Output> {
  name: string;
  title?: string;
  description: string;
  inputSchema: z.ZodType<Input>;
  outputSchema?: z.ZodType<Output>;
  annotations?: ToolDefinition['annotations'];
  timeoutMs?: number;
  handler(input: Input, ctx: Parameters<ToolDefinition<Input, Output>['handler']>[1]): Promise<ToolResult<Output>> | ToolResult<Output>;
}

function toJsonSchema(schema: z.ZodType, label: string): JsonSchemaObject {
  let json: unknown;
  try {
    json = z.toJSONSchema(schema, { target: 'draft-2020-12', unrepresentable: 'throw' });
  } catch (error) {
    throw new ZodNotRepresentableError(
      `${label} cannot be represented as JSON Schema: ${(error as Error).message}`,
    );
  }
  const object = json as JsonSchemaObject;
  if (object.type !== 'object') {
    throw new ZodNotRepresentableError(`${label} root type must be object`);
  }
  if (!object.$schema) object.$schema = 'https://json-schema.org/draft/2020-12/schema';
  return object;
}

export function defineToolFromZod<Input, Output = Record<string, unknown>>(
  options: ZodToolOptions<Input, Output>,
): ToolDefinition<Input, Output> {
  const inputSchemaJson = toJsonSchema(options.inputSchema, `${options.name}.inputSchema`);
  const outputSchemaJson = options.outputSchema
    ? toJsonSchema(options.outputSchema, `${options.name}.outputSchema`)
    : undefined;

  return {
    name: options.name,
    title: options.title,
    description: options.description,
    inputSchema: inputSchemaJson,
    outputSchema: outputSchemaJson,
    annotations: options.annotations,
    timeoutMs: options.timeoutMs,
    handler: options.handler,
  };
}
