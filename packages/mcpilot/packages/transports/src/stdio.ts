import { randomUUID } from 'node:crypto';
import type { Transport } from '@modelcontextprotocol/sdk/shared/transport.js';
import type { JSONRPCMessage } from '@modelcontextprotocol/sdk/types.js';
import type { McpilotRuntime } from '@mcpilot/core';

export interface LineFramedOptions {
  input?: NodeJS.ReadableStream;
  output?: NodeJS.WritableStream;
  maxPayloadBytes: number;
  onInvalidMessage?: (info: { code: 'PAYLOAD_TOO_LARGE' | 'PARSE_ERROR'; bytes: number }) => void;
}

const NEWLINE = 0x0a;

/**
 * newline-framed stdio transport.
 *
 * The SDK owns protocol framing semantics, but the Work Order requires a byte
 * limit per individual protocol message before JSON.parse and a strict stdout
 * purity guarantee. This transport implements only the byte stream:
 * - inbound: split on \n, UTF-8 byte length checked first, then JSON.parse;
 * - outbound: one JSON-RPC message per line, nothing else ever written.
 *
 * `console.log` is not used anywhere in the runtime; logs go to stderr.
 */
export class LineFramedStdioTransport implements Transport {
  onclose?: () => void;
  onerror?: (error: Error) => void;
  onmessage?: (message: JSONRPCMessage, extra?: unknown) => void;

  private buffer: Buffer = Buffer.alloc(0);
  private closed = false;
  private readonly input: NodeJS.ReadableStream;
  private readonly output: NodeJS.WritableStream;
  private readonly maxPayloadBytes: number;
  private readonly onInvalidMessage?: LineFramedOptions['onInvalidMessage'];

  constructor(options: LineFramedOptions) {
    this.input = options.input ?? process.stdin;
    this.output = options.output ?? process.stdout;
    this.maxPayloadBytes = options.maxPayloadBytes;
    this.onInvalidMessage = options.onInvalidMessage;
  }

  async start(): Promise<void> {
    this.input.on('data', this.handleData);
    this.input.on('end', this.handleEnd);
    this.input.on('error', this.handleError);
  }

  private readonly handleData = (chunk: Buffer | string): void => {
    const data = typeof chunk === 'string' ? Buffer.from(chunk, 'utf8') : chunk;
    this.buffer = this.buffer.length === 0 ? data : Buffer.concat([this.buffer, data]);
    for (;;) {
      const index = this.buffer.indexOf(NEWLINE);
      if (index === -1) break;
      const line = this.buffer.subarray(0, index);
      this.buffer = this.buffer.subarray(index + 1);
      this.handleLine(line);
    }
    // A single unterminated message over the limit is rejected immediately
    // instead of buffering unbounded input.
    if (this.buffer.length > this.maxPayloadBytes) {
      const bytes = this.buffer.length;
      this.buffer = Buffer.alloc(0);
      this.reject('PAYLOAD_TOO_LARGE', bytes);
    }
  };

  private handleLine(rawLine: Buffer): void {
    let line = rawLine;
    if (line.length > 0 && line[line.length - 1] === 0x0d) line = line.subarray(0, line.length - 1);
    if (line.length === 0) return;
    if (line.length > this.maxPayloadBytes) {
      this.reject('PAYLOAD_TOO_LARGE', line.length);
      return;
    }
    let parsed: unknown;
    try {
      parsed = JSON.parse(line.toString('utf8'));
    } catch {
      this.reject('PARSE_ERROR', line.length);
      this.writeMessage({
        jsonrpc: '2.0',
        id: null,
        error: { code: -32700, message: 'Parse error' },
      });
      return;
    }
    if (Array.isArray(parsed)) {
      this.writeMessage({
        jsonrpc: '2.0',
        id: null,
        error: { code: -32600, message: 'Batch requests are not supported' },
      });
      return;
    }
    if (parsed === null || typeof parsed !== 'object') return;
    this.onmessage?.(parsed as JSONRPCMessage);
  }

  private reject(code: 'PAYLOAD_TOO_LARGE' | 'PARSE_ERROR', bytes: number): void {
    this.onInvalidMessage?.({ code, bytes });
    if (code === 'PAYLOAD_TOO_LARGE') {
      this.writeMessage({
        jsonrpc: '2.0',
        id: null,
        error: {
          code: -32600,
          message: `Payload too large: ${bytes} bytes exceeds maxPayloadBytes (${this.maxPayloadBytes})`,
        },
      });
    }
  }

  private writeMessage(message: unknown): void {
    try {
      this.output.write(`${JSON.stringify(message)}\n`);
    } catch (error) {
      this.onerror?.(error as Error);
    }
  }

  private readonly handleEnd = (): void => {
    if (this.closed) return;
    this.closed = true;
    this.onclose?.();
  };

  private readonly handleError = (error: Error): void => {
    this.onerror?.(error);
  };

  async send(message: JSONRPCMessage): Promise<void> {
    this.writeMessage(message);
  }

  async close(): Promise<void> {
    if (this.closed) return;
    this.closed = true;
    this.input.off('data', this.handleData);
    this.input.off('end', this.handleEnd);
    this.input.off('error', this.handleError);
    this.onclose?.();
  }
}

export interface StartStdioOptions {
  /** Overrides for tests. */
  input?: NodeJS.ReadableStream;
  output?: NodeJS.WritableStream;
}

/** Wires a stdio connection to the Core Runtime. Returns a stop function. */
export async function startStdioTransport(
  runtime: McpilotRuntime,
  options: StartStdioOptions = {},
): Promise<{ transport: LineFramedStdioTransport; close: () => Promise<void> }> {
  const connection = runtime.createConnection({ transportKind: 'stdio' });
  const transport = new LineFramedStdioTransport({
    input: options.input,
    output: options.output,
    maxPayloadBytes: runtime.config.limits.maxPayloadBytes,
    onInvalidMessage: ({ code, bytes }) => {
      runtime.logBuffer.append({
        timestamp: new Date().toISOString(),
        requestId: randomUUID(),
        transport: 'stdio',
        moduleId: '-',
        toolName: '-',
        status: 'rejected',
        errorCode: code === 'PAYLOAD_TOO_LARGE' ? 'PAYLOAD_TOO_LARGE' : 'INVALID_REQUEST',
        latencyMs: 0,
        inputBytes: bytes,
        outputBytes: 0,
      });
    },
  });
  runtime.setStdioEnabled(true);
  await connection.attach(transport);
  let stopped = false;
  return {
    transport,
    close: async () => {
      if (stopped) return;
      stopped = true;
      await connection.close();
      await transport.close();
      runtime.releaseConnection(connection);
      runtime.setStdioEnabled(false);
    },
  };
}
