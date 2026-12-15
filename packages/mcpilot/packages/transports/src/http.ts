import { randomUUID, createHash, timingSafeEqual } from 'node:crypto';
import { createServer as createHttpServer, type Server as NodeHttpServer } from 'node:http';
import type { AddressInfo } from 'node:net';
import { existsSync } from 'node:fs';
import { resolve } from 'node:path';
import express, { type NextFunction, type Request, type Response } from 'express';
import { StreamableHTTPServerTransport } from '@modelcontextprotocol/sdk/server/streamableHttp.js';
import type { ErrorCode } from '@mcpilot/contracts';
import type { McpConnection, McpilotRuntime } from '@mcpilot/core';
import { createManagementRouter, isAdministrativePath, sendApiError, type ManagementControl } from './management.js';

export interface HttpServerHandle {
  server: NodeHttpServer;
  port: number;
  url: string;
  close: () => Promise<void>;
}

interface HttpSessionEntry {
  sessionId?: string;
  transport: StreamableHTTPServerTransport;
  connection: McpConnection;
}

function hashToken(token: string): Buffer {
  return createHash('sha256').update(token, 'utf8').digest();
}

function headerValue(value: string | string[] | undefined): string | undefined {
  return Array.isArray(value) ? value[0] : value;
}

function safeEqual(a: string, b: string): boolean {
  const left = hashToken(a);
  const right = hashToken(b);
  return left.length === right.length && timingSafeEqual(left, right);
}

/**
 * HTTP transport (GATE-MCP-01 §7, §8):
 *  - /mcp  : MCP Streamable HTTP (official SDK transport, stateful sessions)
 *  - /api/*: Management API
 * Middleware enforces host, origin, bearer auth and the payload limit before any
 * handler runs. Fail-closed: a missing token never means "open".
 */
export interface HttpManagementOptions {
  control: ManagementControl;
  adminToken?: string;
}

export async function startHttpServer(runtime: McpilotRuntime, management?: HttpManagementOptions): Promise<HttpServerHandle> {
  const config = runtime.config;
  const app = express();
  app.disable('x-powered-by');

  const expectedToken = config.auth.token;
  const adminToken = management?.adminToken;
  if (adminToken !== undefined && (adminToken.length < 32 || adminToken === expectedToken ||
      config.bindingMode !== 'loopback' || !['127.0.0.1', '::1'].includes(config.http.host))) {
    throw new Error('Invalid local administrative configuration');
  }
  if (adminToken) runtime.redactor.addSecret(adminToken);
  const expectedHash = expectedToken ? hashToken(expectedToken) : undefined;
  const sessions = new Map<string, HttpSessionEntry>();
  const activeEntries = new Set<HttpSessionEntry>();

  const recordRejection = (req: Request, code: ErrorCode, bytes = 0): void => {
    runtime.logBuffer.append({
      timestamp: new Date().toISOString(),
      requestId: (req as Request & { requestId?: string }).requestId ?? randomUUID(),
      transport: 'http',
      moduleId: '-',
      toolName: '-',
      status: 'rejected',
      errorCode: code,
      latencyMs: 0,
      inputBytes: bytes,
      outputBytes: 0,
    });
  };

  app.use((req, res, next) => {
    const clientId = headerValue(req.headers['x-request-id']);
    const requestId = clientId && /^[A-Za-z0-9._-]{1,128}$/.test(clientId) ? clientId : randomUUID();
    (req as Request & { requestId?: string }).requestId = requestId;
    res.setHeader('X-Request-Id', requestId);
    res.setHeader('Cache-Control', 'no-store');
    res.setHeader('X-Content-Type-Options', 'nosniff');
    next();
  });

  // Host allowlist (DNS rebinding). Defaults follow the actual listening port.
  app.use((req, res, next) => {
    const host = (req.headers.host ?? '').toLowerCase();
    const port = actualPort();
    const allowed = new Set(config.allowedHosts.map((value) => value.toLowerCase()));
    if (!config.allowedHostsExplicit) {
      allowed.add(`127.0.0.1:${port}`);
      allowed.add(`localhost:${port}`);
      allowed.add(`[::1]:${port}`);
    }
    if (!host || !allowed.has(host)) {
      recordRejection(req, 'FORBIDDEN_HOST');
      if (req.path.startsWith('/api')) {
        sendApiError(res, 403, 'FORBIDDEN_HOST', 'Host header is not allowed');
      } else {
        res.status(403).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32600, message: 'Host header is not allowed' },
        });
      }
      return;
    }
    next();
  });

  // CORS / Origin allowlist. Wildcards are impossible: config validation rejects them.
  app.use((req, res, next) => {
    const originHeader = headerValue(req.headers.origin);
    res.setHeader('Vary', 'Origin');
    if (!originHeader) {
      next();
      return;
    }
    const normalized = normalizeHeaderOrigin(originHeader);
    // Same-origin module scripts also carry an Origin header; that is not a
    // cross-origin request and must not require a CORS allowlist entry.
    let originHost = '';
    try {
      originHost = new URL(originHeader).host.toLowerCase();
    } catch {
      originHost = '';
    }
    const sameOrigin = originHost !== '' && originHost === (req.headers.host ?? '').toLowerCase();
    if (isAdministrativePath(req.path)) {
      if (normalized === normalizeHeaderOrigin(`http://${req.headers.host ?? ''}`) && normalized !== null) next();
      else {
        runtime.logger.audit('administration', 'management origin rejected', { requestId: (req as Request & { requestId?: string }).requestId });
        sendApiError(res, 403, 'FORBIDDEN_ORIGIN', 'Origin is not allowed');
      }
      return;
    }
    if (sameOrigin) {
      next();
      return;
    }
    const allowed = normalized !== null && config.corsOrigins.includes(normalized);
    if (!allowed) {
      recordRejection(req, 'FORBIDDEN_ORIGIN');
      if (req.path.startsWith('/api')) {
        sendApiError(res, 403, 'FORBIDDEN_ORIGIN', 'Origin is not allowed');
      } else {
        res.status(403).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32600, message: 'Origin is not allowed' },
        });
      }
      return;
    }
    res.setHeader('Access-Control-Allow-Origin', originHeader);
    res.setHeader('Access-Control-Expose-Headers', 'mcp-session-id, x-request-id');
    if (req.method === 'OPTIONS') {
      res.setHeader('Access-Control-Allow-Methods', 'GET, POST, DELETE, OPTIONS');
      res.setHeader(
        'Access-Control-Allow-Headers',
        'content-type, authorization, mcp-session-id, last-event-id, x-request-id',
      );
      res.setHeader('Access-Control-Max-Age', '600');
      res.status(204).end();
      return;
    }
    next();
  });

  // Select the authentication realm before parsing or dispatching the request.
  app.use((req, res, next) => {
    const match = /^Bearer\s+(.+)$/i.exec((headerValue(req.headers.authorization) ?? '').trim());
    const supplied = match?.[1]?.trim();
    if (isAdministrativePath(req.path)) {
      if (!adminToken) {
        sendApiError(res, 404, 'INVALID_REQUEST', 'Unknown Management API path');
      } else if (!supplied || !safeEqual(supplied, adminToken)) {
        runtime.logger.audit('administration', 'management authorization rejected', { requestId: (req as Request & { requestId?: string }).requestId });
        rejectUnauthorized(req, res);
      } else {
        next();
      }
      return;
    }
    if (supplied && adminToken && safeEqual(supplied, adminToken)) {
      rejectUnauthorized(req, res);
      return;
    }
    if (req.method === 'OPTIONS') {
      next();
      return;
    }
    if (!config.auth.required) {
      next();
      return;
    }
    if (!expectedHash) {
      // Fail closed: "required but unconfigured" must never mean "open".
      recordRejection(req, 'UNAUTHORIZED');
      rejectUnauthorized(req, res);
      return;
    }
    if (!supplied || !safeEqual(supplied, expectedToken!)) {
      recordRejection(req, 'UNAUTHORIZED');
      rejectUnauthorized(req, res);
      return;
    }
    next();
  });

  function rejectUnauthorized(req: Request, res: Response): void {
    res.setHeader('WWW-Authenticate', 'Bearer realm="MCPilot0001", error="invalid_token"');
    if (req.path.startsWith('/api')) {
      sendApiError(res, 401, 'UNAUTHORIZED', 'Bearer token is missing or invalid');
    } else {
      res.status(401).json({
        jsonrpc: '2.0',
        id: null,
        error: { code: -32001, message: 'Unauthorized' },
      });
    }
  }

  // Payload limit before JSON.parse, byte-accurate (UTF-8), for /mcp and /api/*.
  const limit = config.limits.maxPayloadBytes;
  app.use((req, res, next) => {
    if (!['POST', 'PUT', 'PATCH'].includes(req.method)) {
      next();
      return;
    }
    if (!req.path.startsWith('/mcp') && !req.path.startsWith('/api')) {
      next();
      return;
    }
    const declaredLength = Number(headerValue(req.headers['content-length']));
    const hasBody = (Number.isFinite(declaredLength) && declaredLength > 0) || Boolean(req.headers['transfer-encoding']);
    if (!hasBody) {
      (req as Request & { body?: unknown }).body = {};
      next();
      return;
    }
    const contentType = (headerValue(req.headers['content-type']) ?? '').split(';')[0]!.trim().toLowerCase();
    if (contentType !== 'application/json') {
      recordRejection(req, 'UNSUPPORTED_MEDIA_TYPE');
      if (req.path.startsWith('/api')) {
        sendApiError(res, 415, 'UNSUPPORTED_MEDIA_TYPE', 'Content-Type must be application/json');
      } else {
        res.status(415).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32600, message: 'Content-Type must be application/json' },
        });
      }
      return;
    }
    const declared = Number(headerValue(req.headers['content-length']));
    if (Number.isFinite(declared) && declared > limit) {
      rejectTooLarge(req, res, declared);
      return;
    }
    const chunks: Buffer[] = [];
    let size = 0;
    let tooLarge = false;
    req.on('data', (chunk: Buffer) => {
      size += chunk.length;
      if (size > limit) {
        tooLarge = true;
        chunks.length = 0;
      } else if (!tooLarge) {
        chunks.push(chunk);
      }
    });
    req.on('end', () => {
      if (tooLarge) {
        rejectTooLarge(req, res, size);
        return;
      }
      const raw = Buffer.concat(chunks);
      if (raw.length === 0) {
        (req as Request & { body?: unknown }).body = {};
        next();
        return;
      }
      try {
        (req as Request & { body?: unknown }).body = JSON.parse(raw.toString('utf8'));
      } catch {
        recordRejection(req, 'INVALID_REQUEST', size);
        if (req.path.startsWith('/api')) {
          sendApiError(res, 400, 'INVALID_REQUEST', 'Request body is not valid JSON');
        } else {
          res.status(400).json({
            jsonrpc: '2.0',
            id: null,
            error: { code: -32700, message: 'Parse error' },
          });
        }
        return;
      }
      next();
    });
    req.on('error', () => next());
  });

  function rejectTooLarge(req: Request, res: Response, bytes: number): void {
    if (res.headersSent) return;
    recordRejection(req, 'PAYLOAD_TOO_LARGE', bytes);
    if (req.path.startsWith('/api')) {
      sendApiError(res, 413, 'PAYLOAD_TOO_LARGE', `Payload exceeds ${limit} bytes`);
    } else {
      res.status(413).json({
        jsonrpc: '2.0',
        id: null,
        error: { code: -32600, message: `Payload exceeds ${limit} bytes` },
      });
    }
  }

  /* ------------------------------ MCP endpoint ------------------------------ */

  async function createEntry(): Promise<HttpSessionEntry> {
    const connection = runtime.createConnection({ transportKind: 'http', state: new Map() });
    let resolveEntry: (entry: HttpSessionEntry) => void = () => undefined;
    const entryReady = new Promise<HttpSessionEntry>((resolve) => {
      resolveEntry = resolve;
    });
    const transport = new StreamableHTTPServerTransport({
      sessionIdGenerator: () => randomUUID(),
      onsessioninitialized: (sessionId) => {
        entry.sessionId = sessionId;
        runtime.redactor.addSecret(sessionId);
        runtime.sessions.create(sessionId, entry, connection.state);
        sessions.set(sessionId, entry);
      },
      onsessionclosed: (sessionId) => {
        void closeSession(sessionId);
      },
      enableJsonResponse: config.http.enableJsonResponse,
      keepAliveMs: 15_000,
    });
    transport.onerror = (error) => {
      runtime.logger.log('warn', 'http', 'streamable transport error', { message: error.message });
    };
    const entry: HttpSessionEntry = { transport, connection };
    activeEntries.add(entry);
    resolveEntry(entry);
    await connection.attach(transport);
    await entryReady;
    return entry;
  }

  async function closeEntry(entry: HttpSessionEntry): Promise<void> {
    if (entry.sessionId) {
      sessions.delete(entry.sessionId);
      runtime.sessions.delete(entry.sessionId);
      runtime.redactor.removeSecret(entry.sessionId);
    }
    activeEntries.delete(entry);
    await entry.connection.close();
    try {
      await entry.transport.close();
    } catch {
      // ignore double close
    }
    runtime.releaseConnection(entry.connection);
  }

  async function closeSession(sessionId: string): Promise<void> {
    const entry = sessions.get(sessionId) ?? (runtime.sessions.get(sessionId)?.value as HttpSessionEntry | undefined);
    if (!entry) {
      runtime.sessions.delete(sessionId);
      runtime.redactor.removeSecret(sessionId);
      return;
    }
    await closeEntry(entry);
    runtime.sessions.delete(sessionId);
  }

  let listeningPort = config.http.port;
  function actualPort(): number {
    return listeningPort;
  }

  app.all('/mcp', async (req: Request, res: Response) => {
    if (!['GET', 'POST', 'DELETE'].includes(req.method)) {
      res.setHeader('Allow', 'GET, POST, DELETE, OPTIONS');
      res.status(405).json({ jsonrpc: '2.0', id: null, error: { code: -32600, message: 'Method not allowed' } });
      return;
    }
    if (req.method === 'POST') {
      const accept = headerValue(req.headers.accept) ?? '';
      if (!accept.includes('application/json') && !accept.includes('text/event-stream')) {
        res.status(406).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32600, message: 'Accept must allow application/json or text/event-stream' },
        });
        return;
      }
    }

    const sessionId = headerValue(req.headers['mcp-session-id']);
    if (sessionId) {
      const record = runtime.sessions.begin(sessionId);
      if (!record) {
        res.status(404).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32001, message: 'Session not found or expired' },
        });
        return;
      }
      const entry = record.value as HttpSessionEntry;
      if (req.method === 'GET') {
        res.on('close', () => runtime.sessions.end(sessionId));
      }
      try {
        await entry.transport.handleRequest(req, res, (req as Request & { body?: unknown }).body);
      } catch (error) {
        runtime.logger.log('error', 'http', 'mcp request failed', { message: (error as Error).message });
        if (!res.headersSent) {
          res.status(500).json({
            jsonrpc: '2.0',
            id: null,
            error: { code: -32603, message: 'Internal error' },
          });
        }
      } finally {
        if (req.method !== 'GET') runtime.sessions.end(sessionId);
      }
      return;
    }

    if (req.method === 'GET' || req.method === 'DELETE') {
      res.status(400).json({
        jsonrpc: '2.0',
        id: null,
        error: { code: -32600, message: 'MCP-Session-Id header is required' },
      });
      return;
    }

    // No session yet: this should be an initialize request. The SDK decides;
    // if it does not establish a session we discard the temporary entry.
    let entry: HttpSessionEntry | undefined;
    try {
      entry = await createEntry();
      await entry.transport.handleRequest(req, res, (req as Request & { body?: unknown }).body);
    } catch (error) {
      runtime.logger.log('error', 'http', 'mcp initialize failed', { message: (error as Error).message });
      if (!res.headersSent) {
        res.status(500).json({
          jsonrpc: '2.0',
          id: null,
          error: { code: -32603, message: 'Internal error' },
        });
      }
    } finally {
      if (entry && !entry.sessionId) await closeEntry(entry);
    }
  });

  /* --------------------------- Management API ------------------------------ */

  app.use('/api', createManagementRouter(runtime, management?.control));
  app.use('/api', (_req: Request, res: Response) => {
    sendApiError(res, 404, 'INVALID_REQUEST', 'Unknown Management API path');
  });

  /* ------------------------------- Static ---------------------------------- */
  const staticDir = config.http.staticDir ? resolve(config.http.staticDir) : undefined;
  if (staticDir && existsSync(staticDir)) {
    app.use(express.static(staticDir, { index: 'index.html', fallthrough: true }));
    app.get(/^\/(?!api\/|api$|mcp\/|mcp$).*/, (_req: Request, res: Response) => {
      res.sendFile(resolve(staticDir, 'index.html'));
    });
  }

  app.use((req: Request, res: Response) => {
    if (req.path.startsWith('/api')) {
      sendApiError(res, 404, 'INVALID_REQUEST', 'Unknown path');
    } else {
      res.status(404).json({ error: 'Not Found' });
    }
  });

  app.use((error: Error, req: Request, res: Response, _next: NextFunction) => {
    runtime.logger.log('error', 'http', 'unhandled request error', { message: error.message });
    if (res.headersSent) return;
    if (req.path.startsWith('/api')) {
      sendApiError(res, 500, 'INTERNAL_ERROR', 'Internal error');
    } else {
      res.status(500).json({ jsonrpc: '2.0', id: null, error: { code: -32603, message: 'Internal error' } });
    }
  });

  const server = createHttpServer(app);
  await new Promise<void>((resolveListen, rejectListen) => {
    server.once('error', rejectListen);
    server.listen(config.http.port, config.http.host, () => {
      server.off('error', rejectListen);
      resolveListen();
    });
  });
  const address = server.address() as AddressInfo;
  listeningPort = address.port;
  runtime.setHttpAddress(config.http.host, listeningPort);

  const idleTick = Math.max(100, Math.min(5_000, Math.floor(config.limits.sessionIdleTimeoutMs / 4)));
  const sweeper = setInterval(() => {
    const expired = runtime.sessions.sweep();
    for (const record of expired) {
      void closeEntry(record.value as HttpSessionEntry);
    }
  }, Math.max(100, idleTick));
  sweeper.unref?.();

  const close = async (): Promise<void> => {
    clearInterval(sweeper);
    for (const entry of Array.from(activeEntries)) await closeEntry(entry);
    await new Promise<void>((resolveClose) => server.close(() => resolveClose()));
    runtime.setHttpAddress(config.http.host, listeningPort, false);
  };

  return {
    server,
    port: listeningPort,
    url: `http://${config.http.host}:${listeningPort}`,
    close,
  };
}

function normalizeHeaderOrigin(origin: string): string | null {
  try {
    const url = new URL(origin);
    if (url.protocol !== 'http:' && url.protocol !== 'https:') return null;
    return url.origin;
  } catch {
    return null;
  }
}
