import { randomUUID } from 'node:crypto';
import { readFile, readdir, stat } from 'node:fs/promises';
import { join, resolve } from 'node:path';
import { Router, type Request, type Response } from 'express';
import type { ApiErrorBody, ErrorCode, ManualSummary } from '@mcpilot/contracts';
import type { McpilotRuntime } from '@mcpilot/core';

export interface ManagementControl {
  currentRevision(): number;
  list(): unknown;
  inspect(id: string): unknown;
  attach(id: string, body: unknown): Promise<{ module: { state: string } }>;
  detach(id: string): Promise<{ module: { state: string } }>;
  compositions(): unknown;
  validate(body: unknown): Promise<unknown>;
  apply(body: unknown): Promise<{ status: string }>;
  playgroundAllowed(id: string): boolean;
}

export function isAdministrativePath(path: string): boolean {
  const lower = path.toLowerCase().replace(/\/+$/, '');
  return lower.startsWith('/api/modules/') || lower === '/api/compositions' ||
    lower.startsWith('/api/compositions/');
}

function requestIdOf(req: Request): string {
  const value = (req as Request & { requestId?: string }).requestId;
  return value ?? randomUUID();
}

export function sendApiError(
  res: Response,
  status: number,
  code: ErrorCode,
  message: string,
  details?: Record<string, unknown>,
): void {
  const body: ApiErrorBody = {
    error: { code, message, requestId: requestIdOf(res.req), ...(details ? { details } : {}) },
  };
  res.status(status).json(body);
}

async function listManuals(dir: string): Promise<ManualSummary[]> {
  let files: string[] = [];
  try {
    files = await readdir(dir);
  } catch {
    return [];
  }
  const manuals: ManualSummary[] = [];
  for (const file of files.filter((name) => name.endsWith('.md')).sort()) {
    const path = join(dir, file);
    try {
      const [content, stats] = await Promise.all([readFile(path, 'utf8'), stat(path)]);
      const titleLine = content.split('\n').find((line) => line.startsWith('# '));
      manuals.push({
        slug: file.replace(/\.md$/, ''),
        title: titleLine ? titleLine.slice(2).trim() : file,
        updatedAt: stats.mtime.toISOString(),
      });
    } catch {
      // Skip unreadable files; the list is best effort.
    }
  }
  return manuals;
}

/**
 * Runtime views, stateless Playground execution and optional administration.
 * Execution delegates to the same Harness as /mcp.
 */
export function createManagementRouter(runtime: McpilotRuntime, control?: ManagementControl): Router {
  const router = Router();
  const startedAtMs = Date.now();

  if (control) {
    type Operation = 'catalog' | 'inspect' | 'attach' | 'detach' | 'compositions' | 'validate' | 'apply';
    function handle(operation: Operation, fn: (req: Request<{ id?: string }>) => unknown) {
      return async (req: Request<{ id?: string }>, res: Response) => {
        res.setHeader('Cache-Control', 'no-store');
        const requestId = requestIdOf(req);
        const moduleId = /^[a-z0-9][a-z0-9_-]{1,31}$/.test(req.params.id ?? '') ? req.params.id : undefined;
        const mutation = operation === 'attach' || operation === 'detach';
        let before: unknown;
        if (mutation && moduleId) {
          try { before = (control?.inspect(moduleId) as { module?: { state?: string } }).module?.state; }
          catch { /* Unknown IDs are reported by the operation. */ }
        }
        let after: unknown;
        let pin: unknown;
        let status: number;
        let failure: string | undefined;
        try {
          const body = await fn(req);
          const view = body as { status?: string; module?: { state?: string; version?: string; artifactSha256?: string } };
          after = view.module?.state;
          pin = view.module && { version: view.module.version, artifactSha256: view.module.artifactSha256 };
          status = view.status === 'failed' ? 409 :
            view.status === 'pending' || ['ATTACHING', 'DRAINING'].includes(view.module?.state ?? '') ? 202 : 200;
          if (status === 202 && moduleId) res.setHeader('Location', `/api/modules/${moduleId}`);
          res.status(status).json(body);
        } catch (error) {
          const known = error as { code?: string; status?: number };
          failure = known.code && /^[A-Z][A-Z_]+$/.test(known.code) && known.status ? known.code : 'INTERNAL_ERROR';
          status = failure === 'INTERNAL_ERROR' ? 500 : known.status!;
          res.status(status).json({ error: { code: failure, message: failure, requestId } });
        }
        runtime.logger.audit('administration', 'management request', {
          requestId, principal: 'configured-local-administrator', operation, moduleId, status, failure, before, after, pin,
        });
      };
    }
    router.get('/modules/catalog', handle('catalog', () => control.list()));
    router.get('/modules/:id', handle('inspect', (req) => control.inspect(req.params.id!)));
    router.post('/modules/:id/attach', handle('attach', (req) => control.attach(req.params.id!, req.body)));
    router.post('/modules/:id/detach', handle('detach', (req) => control.detach(req.params.id!)));
    router.get('/compositions', handle('compositions', () => control.compositions()));
    router.post('/compositions/validate', handle('validate', (req) => control.validate(req.body)));
    router.post('/compositions/apply', handle('apply', (req) => control.apply(req.body)));
  }

  router.get('/health', (_req, res) => {
    res.json({
      status: 'ok',
      version: runtime.config.serverVersion,
      uptimeMs: Date.now() - startedAtMs,
      startedAt: runtime.startedAt,
    });
  });

  router.get('/runtime', (_req, res) => {
    res.json(runtime.info());
  });

  router.all('/runtime', (_req, res) => {
    res.setHeader('Allow', 'GET');
    sendApiError(res, 405, 'METHOD_NOT_FOUND', 'Runtime settings are read-only in v0.1.0');
  });

  router.get('/modules', (_req, res) => {
    const modules = runtime.registry.listModules().map(({ tools: _tools, ...view }) => view);
    res.json({ modules, ...(control ? { revision: control.currentRevision() } : {}) });
  });

  router.all('/modules', (req, res) => {
    res.setHeader('Allow', 'GET');
    sendApiError(res, 405, 'METHOD_NOT_FOUND', `Module ${req.method} is not supported (read-only)`);
  });

  router.get('/tools', (_req, res) => {
    const tools = runtime.toolViews().map((tool) =>
      control ? { ...tool, playground: control.playgroundAllowed(tool.moduleId) } : tool);
    res.json({ tools, ...(control ? { revision: control.currentRevision() } : {}) });
  });

  router.get('/tools/:name', (req, res) => {
    const tool = runtime.toolViews().find((candidate) => candidate.name === req.params.name);
    if (!tool) {
      sendApiError(res, 404, 'TOOL_NOT_FOUND', `Tool '${req.params.name}' is not registered`, {
        toolName: req.params.name,
      });
      return;
    }
    res.json(tool);
  });

  router.post('/tools/:name/execute', async (req, res) => {
    const toolName = req.params.name;
    const body = (req.body ?? {}) as { arguments?: unknown };
    const args = body.arguments ?? {};
    if (args === null || typeof args !== 'object' || Array.isArray(args)) {
      sendApiError(res, 400, 'INVALID_ARGUMENTS', '`arguments` must be a JSON object');
      return;
    }
    const outcome = await runtime.harness.execute({
      toolName,
      args,
      requestId: requestIdOf(req),
      jsonRpcId: null,
      transport: 'http',
      session: new Map(),
      allowTool: control ? (tool) => control.playgroundAllowed(tool.moduleId) : undefined,
      protocolVersion: '2025-11-25',
      forceStructuredContent: true,
    });
    if (outcome.errorCode === 'TOOL_NOT_ALLOWED') {
      sendApiError(res, 403, 'TOOL_NOT_ALLOWED', 'This tool is unavailable in the HTTP Playground');
      return;
    }
    if (outcome.errorCode === 'TOOL_NOT_FOUND') {
      sendApiError(res, 404, 'TOOL_NOT_FOUND', `Tool '${toolName}' is not registered`, { toolName });
      return;
    }
    if (outcome.errorCode === 'INVALID_ARGUMENTS' && outcome.status === 'error' && outcome.result === undefined) {
      sendApiError(res, 400, 'INVALID_ARGUMENTS', outcome.message ?? 'Invalid arguments');
      return;
    }
    res.status(200).json({
      requestId: requestIdOf(req),
      status: outcome.ok ? 'ok' : 'error',
      ...(outcome.result
        ? {
            result: {
              content: outcome.result.content,
              ...(outcome.result.structuredContent !== undefined
                ? { structuredContent: outcome.result.structuredContent }
                : {}),
              ...(outcome.result.isError ? { isError: true } : {}),
            },
          }
        : {}),
      ...(outcome.ok ? {} : { error: { code: outcome.errorCode, message: outcome.message } }),
      latencyMs: outcome.latencyMs,
    });
  });

  router.all('/tools/:name/execute', (req, res) => {
    res.setHeader('Allow', 'POST');
    sendApiError(res, 405, 'METHOD_NOT_FOUND', `${req.method} is not supported`);
  });

  router.get('/logs', (req, res) => {
    const limitRaw = typeof req.query.limit === 'string' ? req.query.limit : undefined;
    const beforeRaw = typeof req.query.before === 'string' ? req.query.before : undefined;
    const limit = limitRaw ? Number(limitRaw) : undefined;
    const before = beforeRaw ? Number(beforeRaw) : undefined;
    if (limit !== undefined && (!Number.isSafeInteger(limit) || limit < 1 || limit > runtime.logBuffer.capacity)) {
      sendApiError(res, 400, 'INVALID_REQUEST', `limit must be 1..${runtime.logBuffer.capacity}`);
      return;
    }
    if (before !== undefined && (!Number.isSafeInteger(before) || before < 1)) {
      sendApiError(res, 400, 'INVALID_REQUEST', 'before must be a positive integer sequence number');
      return;
    }
    res.json(runtime.logBuffer.list({ limit, before }));
  });

  router.all('/logs', (_req, res) => {
    res.setHeader('Allow', 'GET');
    sendApiError(res, 405, 'METHOD_NOT_FOUND', 'Logs are read-only');
  });

  router.get('/manuals', async (_req, res) => {
    const manuals = await listManuals(runtime.config.manualsDir);
    res.json({ manuals });
  });

  router.get('/manuals/:slug', async (req, res) => {
    const slug = req.params.slug;
    if (!/^[a-z0-9][a-z0-9-]{0,80}$/.test(slug)) {
      sendApiError(res, 400, 'INVALID_REQUEST', 'Invalid manual slug');
      return;
    }
    const dir = resolve(runtime.config.manualsDir);
    const path = resolve(join(dir, `${slug}.md`));
    if (!path.startsWith(`${dir}/`)) {
      sendApiError(res, 400, 'INVALID_REQUEST', 'Invalid manual path');
      return;
    }
    try {
      const content = await readFile(path, 'utf8');
      res.type('text/markdown; charset=utf-8').send(content);
    } catch {
      sendApiError(res, 404, 'INVALID_REQUEST', `Manual '${slug}' not found`, { slug });
    }
  });

  router.all('/manuals', (_req, res) => {
    res.setHeader('Allow', 'GET');
    sendApiError(res, 405, 'METHOD_NOT_FOUND', 'Manuals are read-only');
  });

  return router;
}
