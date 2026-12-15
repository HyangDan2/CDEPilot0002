import type { SessionScopedState } from '@mcpilot/sdk';

export interface SessionRecord<T> {
  id: string;
  value: T;
  state: SessionScopedState;
  createdAt: number;
  lastActivityAt: number;
  inFlight: number;
}

export interface SessionManagerOptions {
  idleTimeoutMs: number;
  now?: () => number;
}

/**
 * Stateful HTTP session tracking (GATE-MCP-01 §9.1). A session with in-flight
 * requests is never considered idle, so a long-running call cannot be expired
 * out from under itself.
 */
export class SessionManager<T> {
  readonly idleTimeoutMs: number;
  private readonly records = new Map<string, SessionRecord<T>>();
  private readonly now: () => number;

  constructor(options: SessionManagerOptions) {
    this.idleTimeoutMs = options.idleTimeoutMs;
    this.now = options.now ?? (() => Date.now());
  }

  create(id: string, value: T, state: SessionScopedState = new Map()): SessionRecord<T> {
    const at = this.now();
    const record: SessionRecord<T> = {
      id,
      value,
      state,
      createdAt: at,
      lastActivityAt: at,
      inFlight: 0,
    };
    this.records.set(id, record);
    return record;
  }

  get(id: string): SessionRecord<T> | undefined {
    return this.records.get(id);
  }

  has(id: string): boolean {
    return this.records.has(id);
  }

  touch(id: string): void {
    const record = this.records.get(id);
    if (record) record.lastActivityAt = this.now();
  }

  begin(id: string): SessionRecord<T> | undefined {
    const record = this.records.get(id);
    if (!record) return undefined;
    record.inFlight += 1;
    record.lastActivityAt = this.now();
    return record;
  }

  end(id: string): void {
    const record = this.records.get(id);
    if (!record) return;
    record.inFlight = Math.max(0, record.inFlight - 1);
    record.lastActivityAt = this.now();
  }

  delete(id: string): SessionRecord<T> | undefined {
    const record = this.records.get(id);
    this.records.delete(id);
    return record;
  }

  /** Removes and returns sessions that exceeded the idle timeout with no work in flight. */
  sweep(): SessionRecord<T>[] {
    const at = this.now();
    const expired: SessionRecord<T>[] = [];
    for (const record of this.records.values()) {
      if (record.inFlight > 0) continue;
      if (at - record.lastActivityAt >= this.idleTimeoutMs) expired.push(record);
    }
    for (const record of expired) this.records.delete(record.id);
    return expired;
  }

  list(): SessionRecord<T>[] {
    return Array.from(this.records.values());
  }

  get size(): number {
    return this.records.size;
  }
}
