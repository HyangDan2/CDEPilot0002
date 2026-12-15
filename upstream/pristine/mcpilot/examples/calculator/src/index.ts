import { defineModule, defineTool } from '@mcpilot/sdk';

const add = defineTool<{ a: number; b: number }, { sum: number }>({
  name: 'calculator_add',
  title: 'Add two numbers',
  description: 'Add two finite numbers and return the sum.',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      a: { type: 'number', description: 'First addend' },
      b: { type: 'number', description: 'Second addend' },
    },
    required: ['a', 'b'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: { sum: { type: 'number' } },
    required: ['sum'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ a, b }) {
    return { structuredContent: { sum: a + b } };
  },
});

const divide = defineTool<{ a: number; b: number; precision?: number }, { quotient: number; precision: number }>({
  name: 'calculator_divide',
  title: 'Divide two numbers',
  description: 'Divide a by b. Returns an error result when b is zero.',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      a: { type: 'number' },
      b: { type: 'number' },
      precision: { type: 'integer', minimum: 0, maximum: 12, default: 6 },
    },
    required: ['a', 'b'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      quotient: { type: 'number' },
      precision: { type: 'integer' },
    },
    required: ['quotient', 'precision'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ a, b, precision }) {
    if (b === 0) {
      return {
        isError: true,
        content: [
          {
            type: 'text',
            text: JSON.stringify({
              code: 'DIVISION_BY_ZERO',
              message: 'The divisor b must not be zero.',
            }),
          },
        ],
      };
    }
    const digits = precision ?? 6;
    const factor = 10 ** digits;
    return { structuredContent: { quotient: Math.round((a / b) * factor) / factor, precision: digits } };
  },
});

const percentage = defineTool<{ value: number; rate: number }, { amount: number }>({
  name: 'calculator_percentage',
  title: 'Percentage of a value',
  description: 'Return `rate` percent of `value` (for example 15% of 24000).',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      value: { type: 'number', description: 'Base value' },
      rate: { type: 'number', description: 'Percentage rate (0-100)', minimum: 0, maximum: 100 },
    },
    required: ['value', 'rate'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: { amount: { type: 'number' } },
    required: ['amount'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ value, rate }) {
    return { structuredContent: { amount: (value * rate) / 100 } };
  },
});

export default defineModule({
  id: 'calculator',
  name: 'Calculator',
  version: '0.1.0',
  tools: [add, divide, percentage],
});
