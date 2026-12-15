import type { ScopedLogger } from '@mcpilot/sdk';
import type { Redactor } from './redact.js';
import type { LogLevel } from './config.js';

const LEVEL_ORDER: Record<LogLevel, number> = {
  debug: 10,
  info: 20,
  warn: 30,
  error: 40,
  silent: 100,
};

export interface LoggerOptions {
  level: LogLevel;
  redactor: Redactor;
  /** Destination for log lines. Defaults to stderr; stdout is reserved for MCP. */
  write?: (line: string) => void;
}

/** JSON-lines logger. Never writes to stdout, and redacts before writing. */
export class Logger {
  private readonly level: LogLevel;
  private readonly redactor: Redactor;
  private readonly write: (line: string) => void;

  constructor(options: LoggerOptions) {
    this.level = options.level;
    this.redactor = options.redactor;
    this.write = options.write ?? ((line) => process.stderr.write(line));
  }

  child(scope: string): ScopedLogger {
    return {
      debug: (message, fields) => this.emit('debug', scope, message, fields),
      info: (message, fields) => this.emit('info', scope, message, fields),
      warn: (message, fields) => this.emit('warn', scope, message, fields),
      error: (message, fields) => this.emit('error', scope, message, fields),
    };
  }

  log(level: Exclude<LogLevel, 'silent'>, scope: string, message: string, fields?: Record<string, unknown>): void {
    this.emit(level, scope, message, fields);
  }

  audit(scope: string, message: string, fields?: Record<string, unknown>): void {
    this.emit('info', scope, message, fields, true);
  }

  private emit(
    level: Exclude<LogLevel, 'silent'>,
    scope: string,
    message: string,
    fields?: Record<string, unknown>,
    audit = false,
  ): void {
    if (!audit && LEVEL_ORDER[level] < LEVEL_ORDER[this.level]) return;
    const record = {
      ts: new Date().toISOString(),
      level,
      scope,
      ...(audit ? { audit: true } : {}),
      message: this.redactor.scrub(message),
      ...(fields ? { fields: this.redactor.redact(fields) } : {}),
    };
    try {
      this.write(`${JSON.stringify(record)}\n`);
    } catch {
      // Logging must never take the server down.
    }
  }
}
