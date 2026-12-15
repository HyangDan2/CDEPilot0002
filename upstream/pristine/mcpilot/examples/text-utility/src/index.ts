import { defineModule, defineTool } from '@mcpilot/sdk';

const textLength = defineTool<{ text: string }, { characters: number; words: number; bytes: number }>({
  name: 'text_length',
  title: 'Text metrics',
  description: 'Measure characters, words and UTF-8 bytes of a string.',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      text: { type: 'string', minLength: 1, maxLength: 100000 },
    },
    required: ['text'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      characters: { type: 'integer', minimum: 0 },
      words: { type: 'integer', minimum: 0 },
      bytes: { type: 'integer', minimum: 0 },
    },
    required: ['characters', 'words', 'bytes'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ text }) {
    return {
      structuredContent: {
        characters: Array.from(text).length,
        words: text.trim().split(/\s+/).filter(Boolean).length,
        bytes: Buffer.byteLength(text, 'utf8'),
      },
    };
  },
});

const textTransform = defineTool<{ text: string; mode: 'upper' | 'lower' | 'reverse' | 'trim' | 'slug' }, { result: string; mode: string }>({
  name: 'text_transform',
  title: 'Transform text',
  description: 'Transform text with one of: upper, lower, reverse, trim, slug.',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      text: { type: 'string', minLength: 1, maxLength: 100000 },
      mode: { type: 'string', enum: ['upper', 'lower', 'reverse', 'trim', 'slug'] },
    },
    required: ['text', 'mode'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      result: { type: 'string' },
      mode: { type: 'string' },
    },
    required: ['result', 'mode'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ text, mode }) {
    let result: string;
    switch (mode) {
      case 'upper':
        result = text.toUpperCase();
        break;
      case 'lower':
        result = text.toLowerCase();
        break;
      case 'reverse':
        result = Array.from(text).reverse().join('');
        break;
      case 'trim':
        result = text.trim();
        break;
      case 'slug':
        result = text
          .normalize('NFKD')
          .toLowerCase()
          .replace(/[^\p{Letter}\p{Number}]+/gu, '-')
          .replace(/^-+|-+$/g, '');
        break;
      default:
        return {
          isError: true,
          content: [{ type: 'text', text: JSON.stringify({ code: 'UNKNOWN_MODE', message: `Unknown mode: ${String(mode)}` }) }],
        };
    }
    return { structuredContent: { result, mode } };
  },
});

const textSplit = defineTool<{ text: string; separator?: string; limit?: number }, { parts: string[]; count: number }>({
  name: 'text_split',
  title: 'Split text',
  description: 'Split text by a separator (default newline) and return at most `limit` parts.',
  inputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      text: { type: 'string', minLength: 1 },
      separator: { type: 'string', minLength: 1, maxLength: 8, default: '\n' },
      limit: { type: 'integer', minimum: 1, maximum: 1000, default: 100 },
    },
    required: ['text'],
    additionalProperties: false,
  },
  outputSchema: {
    $schema: 'https://json-schema.org/draft/2020-12/schema',
    type: 'object',
    properties: {
      parts: { type: 'array', items: { type: 'string' } },
      count: { type: 'integer', minimum: 0 },
    },
    required: ['parts', 'count'],
    additionalProperties: false,
  },
  annotations: { readOnlyHint: true, idempotentHint: true },
  async handler({ text, separator, limit }) {
    const parts = text.split(separator ?? '\n').slice(0, limit ?? 100);
    return { structuredContent: { parts, count: parts.length } };
  },
});

export default defineModule({
  id: 'text-utility',
  name: 'Text Utility',
  version: '0.1.0',
  tools: [textLength, textTransform, textSplit],
});
