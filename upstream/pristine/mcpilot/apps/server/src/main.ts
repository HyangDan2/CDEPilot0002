#!/usr/bin/env node
import { fileURLToPath } from 'node:url';
import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { McpilotConfigError, McpilotRuntime, parseRuntimeConfig } from '@mcpilot/core';
import { ModuleLoader, ModuleManager, PlatformError, type CompositionManifest } from '@mcpilot/platform';
import { startHttpServer, startStdioTransport } from '@mcpilot/transports';

const EX_CONFIG = 78;
const assets = fileURLToPath(new URL('../dist/platform-assets/', import.meta.url));
const sdkVersion = '0.1.0-alpha';

function tokenFrom(reference?: string): string | undefined {
  if (!reference) return undefined;
  const token = process.env[reference];
  if (!token || token.length < 32 || token.trim() !== token) throw new PlatformError('MISSING_CONFIGURED_CREDENTIAL');
  return token;
}

async function main(): Promise<void> {
  const argv = process.argv.slice(2);
  const baseline = parseRuntimeConfig({ argv });
  const loader = await ModuleLoader.open(process.env.MCPILOT_CATALOG ?? join(assets, 'catalog.json'),
    assets, baseline.serverVersion, sdkVersion);
  const compositionPath = process.env.MCPILOT_COMPOSITION;
  const input: unknown = compositionPath ? JSON.parse(await readFile(compositionPath, 'utf8')) : undefined;
  if (input !== undefined && !loader.acceptsComposition(input)) throw new PlatformError('INVALID_COMPOSITION');
  const composition = input as CompositionManifest | undefined;
  const wantsStdio = composition ? composition.transport.kind !== 'http' : argv.includes('--stdio');
  const wantsHttp = composition ? composition.transport.kind !== 'stdio' : !argv.includes('--no-http');
  if (!wantsStdio && !wantsHttp) throw new PlatformError('NO_ENABLED_TRANSPORT');
  const adminRef = composition ? composition.security.adminAuthRef :
    process.env.MCPILOT_ADMIN_TOKEN && wantsHttp ? 'MCPILOT_ADMIN_TOKEN' : undefined;
  const dataRef = composition ? composition.security.dataAuthRef :
    baseline.auth.token && process.env.MCPILOT_AUTH_TOKEN ? 'MCPILOT_AUTH_TOKEN' : undefined;
  const adminToken = tokenFrom(adminRef);
  const dataToken = composition ? tokenFrom(dataRef) : baseline.auth.token;

  // stdout belongs to the MCP protocol in stdio mode.
  if (wantsStdio) {
    const toStderr = (...args: unknown[]) => {
      process.stderr.write(`${args.map((value) => (typeof value === 'string' ? value : JSON.stringify(value))).join(' ')}\n`);
    };
    console.log = toStderr;
    console.info = toStderr;
    console.debug = toStderr;
    console.warn = toStderr;
  }

  const config = composition ? parseRuntimeConfig({
    argv,
    env: { ...process.env, MCPILOT_AUTH_TOKEN: undefined },
    overrides: { port: composition.transport.httpPort, limits: composition.runtimeLimits, token: dataToken },
  }) : baseline;
  if (adminToken && (!wantsHttp || config.bindingMode !== 'loopback' ||
      !['127.0.0.1', '::1'].includes(config.http.host) || adminToken === config.auth.token)) {
    throw new PlatformError('INVALID_LOCAL_ADMINISTRATION');
  }
  if (composition && config.auth.token !== dataToken) throw new PlatformError('COMPOSITION_PROFILE_MISMATCH');
  const runtime = await McpilotRuntime.create({ config });
  runtime.redactor.addSecret(adminToken);
  const kind = wantsHttp ? wantsStdio ? 'dual' : 'http' : 'stdio';
  const manager = new ModuleManager(runtime, loader, {
    transport: { kind, httpPort: wantsHttp ? config.http.port : undefined },
    security: { binding: 'loopback', managementEnabled: Boolean(adminToken), adminAuthRef: adminRef, dataAuthRef: dataRef },
  });
  try {
    await manager.start(composition);
    if (adminToken) await manager.discover();
  } catch (error) {
    const deadline = AbortSignal.timeout(1_000);
    await Promise.race([runtime.stop(), new Promise((resolve) => deadline.addEventListener('abort', resolve, { once: true }))]);
    throw error;
  }

  const shutdownTasks: Array<() => Promise<void>> = [];
  runtime.logger.log('info', 'server', 'runtime started', {
    modules: runtime.registry.listModules().map((module) => `${module.id}@${module.version}`),
    tools: runtime.registry.size,
    bindingMode: config.bindingMode,
    authRequired: config.auth.required,
  });
  if (wantsStdio) {
    const stdio = await startStdioTransport(runtime);
    shutdownTasks.push(stdio.close);
  }
  if (wantsHttp) {
    const http = await startHttpServer(runtime, { control: manager, adminToken });
    shutdownTasks.push(http.close);
    runtime.logger.log('info', 'server', 'http listening', { url: http.url, mcp: `${http.url}/mcp` });
  }

  let stopping = false;
  const shutdown = async (signal: string): Promise<void> => {
    if (stopping) return;
    stopping = true;
    runtime.logger.log('info', 'server', 'shutdown requested', { signal });
    const timer = setTimeout(() => {
      runtime.logger.log('error', 'server', 'shutdown cleanup deadline exceeded');
      process.exit(1);
    }, 5_000);
    for (const task of shutdownTasks.reverse()) {
      try {
        await task();
      } catch {
        runtime.logger.log('warn', 'server', 'transport shutdown failed');
      }
    }
    await runtime.stop();
    clearTimeout(timer);
    process.exit(runtime.registry.hasQuarantinedModules ? 1 : 0);
  };
  process.on('SIGINT', () => void shutdown('SIGINT'));
  process.on('SIGTERM', () => void shutdown('SIGTERM'));
  if (wantsStdio) {
    process.stdin.on('end', () => void shutdown('stdin-end'));
    process.stdin.resume();
  }
}

main().catch((error: unknown) => {
  const failure = error instanceof PlatformError ? error.code :
    error instanceof McpilotConfigError ? error.code : 'STARTUP_FAILED';
  process.stderr.write(`Fatal: ${failure}\n`);
  process.exit(EX_CONFIG);
});
