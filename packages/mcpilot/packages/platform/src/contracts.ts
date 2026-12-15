import type { RuntimeLimits } from '@mcpilot/contracts';

export interface Pin {
  moduleId: string;
  version: string;
  artifactSha256: string;
}

export interface ModuleSelection extends Pin {
  configuration: Record<string, unknown>;
}

export interface Capabilities {
  nodeBuiltins: string[];
  permissions: string[];
}

export interface ModuleManifest {
  schemaVersion: '1';
  moduleId: string;
  name: string;
  version: string;
  compatibility: { sdkRange: string; runtimeRange: string; nodeRange: string };
  entryPoint: { path: string; export: 'default' | 'createModule' };
  artifact: { id: string; format: 'tar-gzip' | 'indexed-directory'; sha256: string };
  dependencies: { modules: Pin[]; bundledPackages: Array<{ name: string; version: string }> };
  requestedCapabilities: Capabilities;
  configurationSchema: Record<string, unknown>;
  defaultLimits: { toolTimeoutMs?: number };
  sourceRevision: string;
  license: { spdxExpression: string; file: string };
  playground?: 'stateless' | 'disabled';
}

export interface CompositionManifest {
  schemaVersion: '1';
  compositionId: string;
  version: string;
  runtimeVersion: string;
  profile: 'standalone' | 'sidecar' | 'minimal' | 'multi-module';
  transport: { kind: 'http' | 'stdio' | 'dual'; httpPort?: number };
  modules: ModuleSelection[];
  runtimeLimits: RuntimeLimits;
  security: { binding: 'loopback'; managementEnabled: boolean; adminAuthRef?: string; dataAuthRef?: string };
}

export type ModuleState =
  | 'DISCOVERED' | 'VERIFIED' | 'INSTALLED' | 'ATTACHING' | 'ACTIVE'
  | 'DRAINING' | 'DETACHED' | 'FAILED' | 'REJECTED';

export class PlatformError extends Error {
  constructor(readonly code: string, readonly status = 422) {
    super(code);
  }
}
