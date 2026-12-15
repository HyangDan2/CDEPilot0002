/** Error types shared across the Core Runtime. */

export class McpilotConfigError extends Error {
  readonly code = 'CONFIG_INVALID';
  readonly violations: string[];
  constructor(violations: string[]) {
    super(`Invalid runtime configuration (${violations.length} issue(s)):\n- ${violations.join('\n- ')}`);
    this.name = 'McpilotConfigError';
    this.violations = violations;
  }
}

export interface ToolConflict {
  toolName: string;
  reason:
    | 'INVALID_TOOL_NAME'
    | 'DUPLICATE_TOOL_NAME'
    | 'DUPLICATE_TOOL_IN_MODULE'
    | 'INVALID_DESCRIPTION'
    | 'INVALID_TIMEOUT'
    | 'INVALID_MODULE_ID'
    | 'INVALID_MODULE_VERSION'
    | 'DUPLICATE_MODULE_ID'
    | 'NO_TOOLS'
    | 'MODULE_INIT_FAILED'
    | 'SCHEMA_INVALID'
    | 'SCHEMA_ROOT_TYPE'
    | 'SCHEMA_DIALECT_UNSUPPORTED'
    | 'SCHEMA_REMOTE_REF'
    | 'SCHEMA_COMPILE_FAILED'
    | 'SCHEMA_TOO_LARGE'
    | 'SCHEMA_BOOLEAN_SUBSCHEMA'
    | 'SCHEMA_SDK_INCOMPATIBLE';
  message: string;
  existingModuleId?: string;
  incomingModuleId?: string;
  pattern?: string;
  pointer?: string;
}

export class ModuleRegistrationError extends Error {
  readonly code = 'MODULE_REGISTRATION_FAILED';
  readonly details: {
    moduleId: string;
    moduleVersion: string;
    conflicts: ToolConflict[];
    registered: false;
  };
  constructor(moduleId: string, moduleVersion: string, conflicts: ToolConflict[], reason?: string) {
    const summary =
      conflicts.length > 0
        ? `${conflicts.length} tool contract conflict${conflicts.length === 1 ? '' : 's'}: ` +
          conflicts
            .slice(0, 4)
            .map((conflict) =>
              conflict.existingModuleId
                ? `'${conflict.toolName}' (${conflict.reason} with module '${conflict.existingModuleId}')`
                : `'${conflict.toolName}' (${conflict.reason})`,
            )
            .join(', ')
        : (reason ?? 'registration failed');
    super(`Module '${moduleId}' was rejected: ${summary}`);
    this.name = 'ModuleRegistrationError';
    this.details = { moduleId, moduleVersion, conflicts, registered: false };
  }
}

export class ModuleNotFoundError extends Error {
  readonly code = 'MODULE_NOT_FOUND';
  constructor(id: string) {
    super(`Module '${id}' is not registered`);
    this.name = 'ModuleNotFoundError';
  }
}
