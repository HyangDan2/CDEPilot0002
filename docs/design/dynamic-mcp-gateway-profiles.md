# Dynamic MCP Gateway Profile Sync & Profile Switcher Architecture

- **Repos**: `HyangDan2/CDEPilot0002` (MicroAgent), `HyangDan2/MCPilot0001` (`hd2-mcp` Gateway)
- **Related**: `CDEPilot0002#6` (Option 2 Zero-Patch CHAI consumption), `MCPilot0001#3` (v0.2 routing contract)
- **Status**: Approved for Implementation

## 1. Background & Problem

`hd2-mcp` (`MCPilot0001`) already acts as a dynamic MCP Gateway with runtime registries for `apps`, `profiles` (with `revision`), `roles`, and `tokens` (`trustedActorProxy`), exposing:
- `GET /v1/agent/profiles`
- `GET /v1/agent/profiles/:profileId/manifest`
- `POST /mcp/p/:profileId` (Streamable HTTP MCP)

However, `MicroAgent` (`CDEPilot0002`) previously loaded profiles statically via CLI flags (`--profiles office,todo`), local `profile.yaml` files, and per-app environment variables (`HD2_MCP_TODO_URL`). As a result:
1. Opening `/admin/micro-agent/` standalone defaulted to `office` (`transport: page`), showing no MCP tools.
2. Adding or updating apps/profiles/permissions in `/admin/hd2-mcp/` required code changes and a MicroAgent process restart.

## 2. Target Architecture (Hybrid Gateway-Driven Discovery)

### Core Principles
1. **Single Source of Truth (SSOT)**: `hd2-mcp` owns app registration, cross-app profile composition, tool namespacing (`exposedName`), role-based access, and default approval policy (`effect: read/write`, `defaultApproval: auto/ask`).
2. **Scoped Isolation + Parallel Composition**:
   - Single-app contexts (e.g., HD2Todo → `todo-ops`, HD2Office → `office` `transport: page`) only expose that app's tools.
   - Multi-app workflows compose tools into a gateway profile in `/admin/hd2-mcp/` (e.g., `ops-cross`), allowing MicroAgent to invoke multiple MCP tools in parallel within one turn.
3. **Zero-Patch Engine Compatibility**: Profile routing uses `ProfileMux` (`?profile=<id>` / `X-Micro-Profile`) and `@hd2lab/chai-web`'s `configureChaiWeb({ resolveUrl })` without modifying upstream CHAI engine code.
4. **Graceful Degradation**: If `hd2-mcp` is unreachable, local profiles (e.g., `office` with `transport: page`) continue operating independently.

## 3. Component Design

### 3.1 Backend (`CDEPilot0002/apps/backend/micro_backend/`)
- **`mcp_gateway.py`**:
  - Configured via `HD2_MCP_GATEWAY_URL` (falls back to base URL derived from `HD2_MCP_TODO_URL` for backward compatibility) and `HD2_MCP_AUTH_HEADER`.
  - Queries `GET /v1/agent/profiles` and `GET /v1/agent/profiles/{id}/manifest` with short timeouts.
  - Synthesizes `micro_profile.Profile` instances in memory:
    - `mcp.servers[profile_id]`: `{ transport: "streamable_http", url: "{gateway}/mcp/p/{profile_id}", headers: { Authorization: ... } }`
    - `tools.allow`: `[tool.name for tool in manifest.tools]`
    - `tools.approval_required`: tools where `defaultApproval == "ask"` (or `effect == "write"` when unspecified)
    - `security`: `{ shell: false, filesystem: "none", allow_settings_edit: false }`
  - Tracks gateway `revision` with TTL (30s) + explicit refresh (`POST /v1/profiles/refresh`) to hot-swap updated profiles without restarting MicroAgent.
- **`app.py` (`ProfileMux`)**:
  - Merges static local profiles (`office`, `todo`, etc.) with dynamically discovered gateway profiles (`source: "gateway"`).
  - Serves `GET /v1/profiles` with all mounted profiles (including `mounted: true`, `source`, `revision`, `tools_count`) filtered by caller role when applicable.
  - Routes `?profile=<id>` and `X-Micro-Profile: <id>` to both local and dynamic gateway `Gateway` instances.

### 3.2 Frontend (`CDEPilot0002/apps/web/src/`)
- **`micro/basePath.ts`**:
  - Tracks selected profile (`?profile=<id>` URL param + `sessionStorage` when not embedded in `#page=`).
  - `apiUrl(path)` appends `profile=<id>` to `/v1/*` requests so both `micro/api.ts` and `@hd2lab/chai-web` route seamlessly through `ProfileMux`.
- **`App.tsx` & `Settings.tsx`**:
  - Compact **Profile Switcher** dropdown in the top header bar (hidden/locked when embedded in `#page=`).
  - Switching profiles updates the URL query, resets the active thread, reloads profile/capabilities/health/logo, and immediately connects to the selected profile's MCP tools.
  - Supports instant switching for `mounted: true` profiles without restart.

## 4. Verification Plan
1. Unit tests (`pytest tests/unit/`) covering gateway discovery, manifest synthesis, `approval_required` inheritance, `revision` hot-reload, and offline graceful degradation.
2. Frontend typecheck & production build (`npm run typecheck && npm run build`).
3. Live Pi deployment (`/admin/micro-agent/`) verifying dynamic discovery of `todo-ops` from `hd2-mcp` (`127.0.0.1:4100`), live profile switching in browser, and intact `office` page-MCP behavior.
