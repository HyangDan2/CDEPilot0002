import { canonicalize, type McpilotRuntime } from '@mcpilot/core';
import { valid } from 'semver';
import {
  PlatformError, type CompositionManifest, type ModuleManifest, type ModuleSelection, type ModuleState, type Pin,
} from './contracts.js';
import { digest, ModuleLoader, type CatalogEntry } from './loader.js';

interface RecordState {
  entry: CatalogEntry;
  manifest?: ModuleManifest;
  state: ModuleState;
  installed: boolean;
  enabled: boolean;
  failure?: string;
  active?: ModuleSelection;
  operation?: Promise<void>;
}

interface ApplyAttempt {
  manifest: { compositionId: string; sha256: string };
  selections: Array<{ pin: Pin; configurationHash: string }>;
  status: 'pending' | 'failed' | 'applied' | 'retry_required';
  pending?: string;
  failure?: string;
}

function pinOf({ moduleId, version, artifactSha256 }: Pin): Pin {
  return { moduleId, version, artifactSha256 };
}

function matches(a: Pin, b: Pin): boolean {
  return a.moduleId === b.moduleId && a.version === b.version && a.artifactSha256 === b.artifactSha256;
}

function failureCode(error: unknown, fallback: string): string {
  return error instanceof PlatformError ? error.code : fallback;
}

function inspectConfiguration(value: unknown, referencesAllowed: boolean, depth = 0): void {
  if (depth > 32) throw new PlatformError('CONFIGURATION_LIMIT');
  if (!value || typeof value !== 'object') return;
  for (const [key, child] of Object.entries(value)) {
    if (/^(?:__proto__|prototype|constructor)$/i.test(key)) throw new PlatformError('INVALID_MODULE_CONFIGURATION');
    if (/(?:secret|token|password|credential|authorization|api.?key)/i.test(key)) {
      if (!referencesAllowed || !key.endsWith('Ref') || typeof child !== 'string' ||
          !/^[A-Z][A-Z0-9_]{0,127}$/.test(child)) throw new PlatformError('CREDENTIAL_REFERENCE_REQUIRED');
    }
    inspectConfiguration(child, referencesAllowed, depth + 1);
  }
}

export class ModuleManager {
  private readonly records = new Map<string, RecordState>();
  private tail: Promise<unknown> = Promise.resolve();
  private revision = 0;
  private desired?: CompositionManifest;
  private lastApply?: ApplyAttempt;

  constructor(
    private readonly runtime: McpilotRuntime,
    private readonly loader: ModuleLoader,
    private readonly deployment?: Pick<CompositionManifest, 'transport' | 'security'>,
  ) {
    for (const entry of loader.entries) {
      this.records.set(entry.moduleId, { entry, state: 'DISCOVERED', installed: false, enabled: false });
    }
  }

  private serialize<T>(operation: () => Promise<T>): Promise<T> {
    const result = this.tail.then(operation);
    this.tail = result.catch(() => undefined);
    return result;
  }

  async discover(): Promise<void> {
    for (const record of this.records.values()) {
      if (record.installed) continue;
      try {
        await this.verify(record);
      } catch (error) {
        record.state = 'REJECTED';
        record.failure = failureCode(error, 'ARTIFACT_NOT_INSTALLED');
      }
    }
  }

  private record(id: string): RecordState {
    const record = this.records.get(id);
    if (!record) throw new PlatformError('MODULE_NOT_APPROVED', 404);
    return record;
  }

  private describe(record: RecordState) {
    const { entry, manifest, state, installed, enabled, failure } = record;
    return {
      moduleId: entry.moduleId, name: manifest?.name ?? entry.moduleId, version: entry.version,
      artifactSha256: entry.artifactSha256, sourceRevision: manifest?.sourceRevision,
      dependencies: manifest?.dependencies.modules ?? [], state, installed, enabled, failure,
      playground: manifest?.playground === 'stateless',
    };
  }

  currentRevision(): number { return this.revision; }

  list() { return { revision: this.revision, modules: Array.from(this.records.values(), (entry) => this.describe(entry)) }; }

  inspect(id: string) { return { revision: this.revision, module: this.describe(this.record(id)) }; }

  playgroundAllowed(id: string): boolean {
    const record = this.records.get(id);
    return record?.state === 'ACTIVE' && record.manifest?.playground === 'stateless';
  }

  private async verify(record: RecordState) {
    const verified = await this.loader.verify(record.entry, () => {
      if (record.state === 'DISCOVERED') record.state = 'VERIFIED';
    });
    record.manifest = verified.manifest;
    record.installed = true;
    if (['DISCOVERED', 'VERIFIED', 'REJECTED'].includes(record.state)) record.state = 'INSTALLED';
    return verified;
  }

  private selection(record: RecordState, value: unknown): ModuleSelection {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new PlatformError('INVALID_SELECTION', 400);
    const { version, artifactSha256, configuration } = value as ModuleSelection;
    if (('moduleId' in value && value.moduleId !== record.entry.moduleId) ||
        Object.keys(value).some((key) => !['moduleId', 'version', 'artifactSha256', 'configuration'].includes(key)) ||
        !configuration || typeof configuration !== 'object' || Array.isArray(configuration) ||
        !matches(record.entry, { moduleId: record.entry.moduleId, version, artifactSha256 })) {
      throw new PlatformError('INVALID_SELECTION', 400);
    }
    return { moduleId: record.entry.moduleId, version, artifactSha256, configuration };
  }

  async start(composition?: unknown): Promise<void> {
    if (composition !== undefined) {
      const manifest = this.composition(composition);
      const plan = await this.plan(manifest, false);
      for (const selection of plan.attach) await this.attachNow(selection, true);
      this.desired = manifest;
      return;
    }
    const selections = this.loader.defaults.map((id) => {
      const { version, artifactSha256 } = this.record(id).entry;
      return { moduleId: id, version, artifactSha256, configuration: {} };
    });
    for (const selection of selections) await this.verify(this.record(selection.moduleId));
    for (const selection of this.sorted(selections)) await this.attachNow(selection, true);
  }

  attach(id: string, body: unknown) {
    return this.serialize(async () => {
      await this.attachNow(this.selection(this.record(id), body));
      return this.inspect(id);
    });
  }

  enable(id: string, body: unknown) { return this.attach(id, body); }

  private async attachNow(selection: ModuleSelection, startup = false): Promise<void> {
    const record = this.record(selection.moduleId);
    if (record.state === 'ACTIVE') {
      if (canonicalize(record.active) === canonicalize(selection)) return;
      throw new PlatformError('MODULE_ALREADY_ACTIVE', 409);
    }
    if (['ATTACHING', 'DRAINING', 'FAILED'].includes(record.state)) throw new PlatformError('MODULE_UNAVAILABLE', 409);
    let verified;
    try {
      verified = await this.verify(record);
    } catch (error) {
      record.state = 'REJECTED';
      record.installed = false;
      record.failure = failureCode(error, 'ARTIFACT_NOT_INSTALLED');
      this.revision += 1;
      throw new PlatformError(record.failure);
    }
    let module;
    try {
      this.checkConfig(verified.manifest, selection.configuration);
      for (const dependency of verified.manifest.dependencies.modules) {
        const active = this.record(dependency.moduleId);
        if (active.state !== 'ACTIVE' || !matches(active.entry, dependency)) throw new PlatformError('DEPENDENCY_INACTIVE', 409);
      }
      record.state = 'ATTACHING';
      record.failure = undefined;
      record.enabled = true;
      this.revision += 1;
      module = await this.loader.load(verified, selection.configuration);
    } catch (error) {
      if (record.state === 'ATTACHING' || !record.installed || !record.manifest) {
        record.failure = failureCode(error, 'MODULE_LOAD_FAILED');
        record.state = error instanceof PlatformError ? 'REJECTED' : 'FAILED';
        record.enabled = false;
      }
      throw error instanceof PlatformError ? error : new PlatformError('MODULE_LOAD_FAILED');
    }

    const operation = this.runtime.registerModule(module).then(() => {
      record.state = 'ACTIVE';
      record.active = structuredClone(selection);
    }, (error: unknown) => {
      const safelyRolledBack = typeof error === 'object' && error !== null && 'code' in error &&
        error.code === 'MODULE_REGISTRATION_FAILED';
      record.state = safelyRolledBack ? 'REJECTED' : 'FAILED';
      record.enabled = false;
      record.failure = safelyRolledBack ? 'MODULE_REGISTRATION_FAILED' : 'MODULE_CLEANUP_FAILED';
      throw new PlatformError(record.failure, safelyRolledBack ? 422 : 500);
    }).finally(() => {
      record.operation = undefined;
      this.revision += 1;
    });
    record.operation = operation;
    await this.wait(operation, startup ? 10_000 : 500);
    if (startup && this.record(selection.moduleId).state === 'ATTACHING') throw new PlatformError('MODULE_INIT_PENDING', 503);
  }

  detach(id: string) {
    return this.serialize(async () => {
      await this.detachNow(id);
      return this.inspect(id);
    });
  }

  disable(id: string) { return this.detach(id); }

  private async detachNow(id: string): Promise<void> {
    const record = this.record(id);
    if (record.state === 'DRAINING' && record.operation) return this.wait(record.operation);
    if (record.state === 'ATTACHING' || record.state === 'FAILED') throw new PlatformError('MODULE_UNAVAILABLE', 409);
    if (record.state !== 'ACTIVE') return;
    for (const dependent of this.records.values()) {
      if (['ACTIVE', 'ATTACHING', 'DRAINING'].includes(dependent.state) &&
          dependent.manifest?.dependencies.modules.some((pin) => pin.moduleId === id)) {
        throw new PlatformError('DEPENDENT_MODULE_ACTIVE', 409);
      }
    }
    record.enabled = false;
    record.state = 'DRAINING';
    this.revision += 1;
    const operation = this.runtime.unregisterModule(id).then(() => {
      record.state = 'DETACHED';
      record.active = undefined;
    }, () => {
      record.state = 'FAILED';
      record.failure = 'MODULE_DISPOSAL_FAILED';
      throw new PlatformError(record.failure, 500);
    }).finally(() => {
      record.operation = undefined;
      this.revision += 1;
    });
    record.operation = operation;
    await this.wait(operation);
  }

  private async wait(operation: Promise<void>, milliseconds = 500): Promise<void> {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      await Promise.race([operation, new Promise<void>((resolve) => { timer = setTimeout(resolve, milliseconds); })]);
    } finally {
      clearTimeout(timer);
    }
  }

  compositions() {
    const selections = Array.from(this.records.values()).flatMap(({ state, active }) =>
      state === 'ACTIVE' && active ? [active] : []);
    const active = selections.map(pinOf);
    const attempt = this.lastApply;
    const byId = new Map(selections.map((selection) => [selection.moduleId, selection]));
    const requested = new Set(attempt?.selections.map(({ pin }) => pin.moduleId));
    const lastApply = attempt && {
      manifest: attempt.manifest,
      status: attempt.status,
      pending: attempt.pending,
      failure: attempt.failure,
      requested: attempt.selections.map(({ pin }) => pin),
      missing: attempt.selections.filter(({ pin }) => !byId.has(pin.moduleId)).map(({ pin }) => pin),
      unexpected: active.filter(({ moduleId }) => !requested.has(moduleId)),
      mismatched: attempt.selections.flatMap(({ pin, configurationHash }) => {
        const actual = byId.get(pin.moduleId);
        if (!actual) return [];
        const sameArtifact = matches(pin, actual);
        const sameConfiguration = configurationHash === digest(canonicalize(actual.configuration));
        return sameArtifact && sameConfiguration ? [] :
          [{ requested: pin, actual: pinOf(actual), artifactChanged: !sameArtifact, configurationChanged: !sameConfiguration }];
      }),
    };
    return {
      revision: this.revision, active, compositionId: this.desired?.compositionId, lastApply,
      inFlight: Array.from(this.records.values()).filter((record) => record.operation)
        .map(({ entry, state }) => ({ moduleId: entry.moduleId, state })),
      manifestSha256: this.desired && digest(canonicalize(this.desired)),
      runtimeVersion: this.runtime.config.serverVersion, runtimeLimits: this.runtime.config.limits,
      ...this.deployment,
    };
  }

  private trackPending(attempt: ApplyAttempt, id: string): void {
    attempt.pending = id;
    const settle = (error?: unknown) => {
      if (this.lastApply !== attempt) return;
      attempt.pending = undefined;
      if (error) {
        attempt.status = 'failed';
        attempt.failure = failureCode(error, 'APPLY_FAILED');
      } else {
        attempt.status = 'retry_required';
      }
    };
    void this.record(id).operation?.then(() => settle(), settle);
  }

  validate(value: unknown) {
    return this.serialize(async () => {
      const manifest = this.composition(value);
      const plan = await this.plan(manifest);
      return { revision: this.revision, attach: plan.attach.map((item) => item.moduleId), detach: plan.detach };
    });
  }

  apply(value: unknown) {
    return this.serialize(async () => {
      if (!value || typeof value !== 'object' || !('expectedRevision' in value) || !('manifest' in value)) {
        throw new PlatformError('INVALID_COMPOSITION_REQUEST', 400);
      }
      if (value.expectedRevision !== this.revision) throw new PlatformError('REVISION_CONFLICT', 409);
      const manifest = this.composition(value.manifest);
      const plan = await this.plan(manifest);
      if (value.expectedRevision !== this.revision) throw new PlatformError('REVISION_CONFLICT', 409);
      const attempt: ApplyAttempt = {
        manifest: { compositionId: manifest.compositionId, sha256: digest(canonicalize(manifest)) },
        selections: manifest.modules.map((entry) => ({
          pin: pinOf(entry), configurationHash: digest(canonicalize(entry.configuration)),
        })),
        status: 'pending',
      };
      this.lastApply = attempt;
      this.revision += 1;
      const attached: string[] = [];
      const detached: string[] = [];
      const rolledBack: string[] = [];
      const rollbackIncomplete: string[] = [];
      const reply = () => ({
        ...this.compositions(), status: attempt.status, pending: attempt.pending, failure: attempt.failure,
        attached, detached, rolledBack, rollbackIncomplete,
      });
      try {
        for (const selection of plan.attach) {
          await this.attachNow(selection);
          if (this.record(selection.moduleId).state === 'ATTACHING') {
            this.trackPending(attempt, selection.moduleId);
            return reply();
          }
          attached.push(selection.moduleId);
        }
      } catch (error) {
        for (const id of [...attached].reverse()) {
          try {
            await this.detachNow(id);
            (this.record(id).state === 'DETACHED' ? rolledBack : rollbackIncomplete).push(id);
          } catch {
            rollbackIncomplete.push(id);
          }
        }
        attempt.status = 'failed';
        attempt.failure = failureCode(error, 'APPLY_FAILED');
        return reply();
      }
      for (const id of plan.detach) {
        try {
          await this.detachNow(id);
        } catch (error) {
          attempt.status = 'failed';
          attempt.failure = failureCode(error, 'APPLY_FAILED');
          return reply();
        }
        if (this.record(id).state === 'DRAINING') {
          this.trackPending(attempt, id);
          return reply();
        }
        detached.push(id);
      }
      this.desired = manifest;
      attempt.status = 'applied';
      return reply();
    });
  }


  private composition(value: unknown): CompositionManifest {
    if (!this.loader.acceptsComposition(value)) throw new PlatformError('INVALID_COMPOSITION', 400);
    const manifest = value as CompositionManifest;
    const config = this.runtime.config;
    if (!valid(manifest.version) || manifest.runtimeVersion !== config.serverVersion ||
        canonicalize(manifest.runtimeLimits) !== canonicalize(config.limits) ||
        (manifest.transport.httpPort !== undefined && manifest.transport.httpPort !== config.http.port) ||
        (this.deployment && (canonicalize(manifest.transport) !== canonicalize(this.deployment.transport) ||
          canonicalize(manifest.security) !== canonicalize(this.deployment.security))) ||
        config.bindingMode !== 'loopback') throw new PlatformError('COMPOSITION_PROFILE_MISMATCH', 409);
    return manifest;
  }

  private checkConfig(manifest: ModuleManifest, configuration: Record<string, unknown>): void {
    inspectConfiguration(configuration, manifest.requestedCapabilities.permissions.includes('secret-references'));
    this.loader.validateConfiguration(manifest, configuration);
  }

  private sorted(selections: ModuleSelection[], manifests?: Map<string, ModuleManifest>): ModuleSelection[] {
    const available = new Map(selections.map((item) => [item.moduleId, item]));
    if (available.size !== selections.length) throw new PlatformError('DUPLICATE_MODULE_ID');
    const visiting = new Set<string>();
    const sorted = new Map<string, ModuleSelection>();
    const visit = (selection: ModuleSelection) => {
      if (sorted.has(selection.moduleId)) return;
      if (visiting.has(selection.moduleId)) throw new PlatformError('DEPENDENCY_CYCLE');
      visiting.add(selection.moduleId);
      const manifest = manifests?.get(selection.moduleId) ?? this.record(selection.moduleId).manifest;
      for (const pin of manifest?.dependencies.modules ?? []) {
        const dependency = available.get(pin.moduleId);
        if (!dependency || !matches(dependency, pin)) throw new PlatformError('DEPENDENCY_MISSING');
        visit(dependency);
      }
      visiting.delete(selection.moduleId);
      sorted.set(selection.moduleId, selection);
    };
    for (const selection of selections) visit(selection);
    return Array.from(sorted.values());
  }

  private async plan(manifest: CompositionManifest, running = true) {
    if (running && Array.from(this.records.values()).some((record) => record.operation)) {
      throw new PlatformError('LIFECYCLE_IN_PROGRESS', 409);
    }
    const selections = [];
    const manifests = new Map<string, ModuleManifest>();
    for (const item of manifest.modules) {
      const record = this.record(item.moduleId);
      if (record.state === 'FAILED') throw new PlatformError('MODULE_UNAVAILABLE', 409);
      const selection = this.selection(record, item);
      const verified = await this.loader.verify(record.entry);
      manifests.set(item.moduleId, verified.manifest);
      this.checkConfig(verified.manifest, selection.configuration);
      if (record.active && canonicalize(record.active) !== canonicalize(selection)) {
        throw new PlatformError('MODULE_ALREADY_ACTIVE', 409);
      }
      selections.push(selection);
    }
    const ordered = this.sorted(selections, manifests);
    const wanted = new Set(ordered.map((item) => item.moduleId));
    const active = Array.from(this.records.values()).flatMap(({ state, active }) =>
      state === 'ACTIVE' && active ? [active] : []);
    return {
      attach: ordered.filter((item) => !this.record(item.moduleId).active),
      detach: this.sorted(active).filter((item) => !wanted.has(item.moduleId)).map((item) => item.moduleId).reverse(),
    };
  }
}
