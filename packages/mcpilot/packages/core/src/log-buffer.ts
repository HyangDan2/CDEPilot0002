import type { ExecutionLogRecord } from '@mcpilot/contracts';
import type { Redactor } from './redact.js';

export interface LogListResult {
  capacity: number;
  records: ExecutionLogRecord[];
  dropped: number;
}

/**
 * In-memory bounded ring buffer (GATE-MCP-01 §9.3). Newest records are appended
 * and the oldest are dropped once capacity is reached. Records are redacted
 * before they enter the buffer; this class never sees raw payloads.
 */
export class LogBuffer {
  readonly capacity: number;
  private readonly buffer: ExecutionLogRecord[] = [];
  private readonly redactor: Redactor;
  private nextSeq = 1;
  private droppedCount = 0;
  private totalAppended = 0;

  constructor(capacity: number, redactor: Redactor) {
    if (!Number.isSafeInteger(capacity) || capacity <= 0) {
      throw new Error(`logBufferCapacity must be a positive integer (got ${capacity})`);
    }
    this.capacity = capacity;
    this.redactor = redactor;
  }

  append(record: Omit<ExecutionLogRecord, 'seq'>): ExecutionLogRecord {
    const entry: ExecutionLogRecord = {
      ...record,
      seq: this.nextSeq,
      requestId: this.redactor.scrub(record.requestId),
      moduleId: this.redactor.scrub(record.moduleId),
      toolName: this.redactor.scrub(record.toolName),
      errorCode: record.errorCode === null ? null : this.redactor.scrub(record.errorCode),
      sessionRef: record.sessionRef ? this.redactor.scrub(record.sessionRef) : undefined,
    };
    this.nextSeq += 1;
    this.totalAppended += 1;
    this.buffer.push(entry);
    while (this.buffer.length > this.capacity) {
      this.buffer.shift();
      this.droppedCount += 1;
    }
    return entry;
  }

  list(options: { limit?: number; before?: number } = {}): LogListResult {
    const limit = Math.min(Math.max(options.limit ?? this.capacity, 1), this.capacity);
    let records = this.buffer;
    if (options.before !== undefined) {
      records = records.filter((record) => record.seq < options.before!);
    }
    const slice = records.slice(Math.max(records.length - limit, 0));
    return { capacity: this.capacity, records: slice.map((record) => ({ ...record })), dropped: this.droppedCount };
  }

  get size(): number {
    return this.buffer.length;
  }

  get dropped(): number {
    return this.droppedCount;
  }

  get appended(): number {
    return this.totalAppended;
  }
}
