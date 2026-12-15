import { defineModule, defineTool } from '@mcpilot/sdk';

export function createModule(configuration: Readonly<Record<string, unknown>>) {
  const prefix = String(configuration.prefix ?? 'Reference');
  return defineModule({
    id: 'external-reference',
    name: 'External Reference',
    version: '1.0.0',
    tools: [defineTool<{ message: string }, { message: string }>({
      name: 'reference_echo',
      description: 'Return a message with the configured prefix.',
      inputSchema: {
        type: 'object', properties: { message: { type: 'string', maxLength: 512 } },
        required: ['message'], additionalProperties: false,
      },
      outputSchema: {
        type: 'object', properties: { message: { type: 'string' } },
        required: ['message'], additionalProperties: false,
      },
      handler: ({ message }) => ({ structuredContent: { message: `${prefix}: ${message}` } }),
    })],
  });
}
