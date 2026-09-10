# ADR-27 · Agent Control Plane Authority

Status: Accepted (3J0-4 foundation)

## Context

Phase 3J applications need one authoritative, versioned control plane for
application manifests, capabilities, connectors, data sources, access
policies, and scoped Agent bindings.  ERP/Admin are separate domains and
must not import or query the control-plane ORM directly.  A binding that uses
only a string identifier is unsafe: the same identifier can exist in another
tenant or environment, and a stale/revoked/expired binding must not remain
usable.

## Decision

Create six entities in a dedicated `agent_control` logical database:

`Application`, `Capability`, `Connector`, `DataSource`, `AccessPolicy`, and
`AgentBinding`, implemented in
`backend/app/domain/agent_control_models.py` and migrated by `0149`.

Every entity carries `tenant_id`, `env` (`sim`/`prod`), and a positive
`version`.  Application, capability, connector, data-source, policy, and
binding identities are unique within tenant/environment scope.  All graph
edges use composite foreign keys containing tenant and environment; a valid
ID from another scope therefore cannot satisfy a binding.

Credentials are never stored inline.  Connector/DataSource `secret_ref`
values must be opaque URI references, and nested configuration rejects
credential-shaped fields such as token/password/api_key.  Endpoint metadata
is separate from the secret reference.

Capability and policy enums are closed by constructor validation and database
checks.  Write capabilities require an idempotency key; high/critical writes
require explicit approval and role.  Bindings persist operation scope,
timezone-aware expiry, approval reference, revoked flag, and status.  The
binding guard rejects missing timezone/expiry and inconsistent revocation.

PostgreSQL row-level security is enabled by the `0149` migration through a
control-plane-specific tenant policy targeting only the six `agent_control_*`
tables.  It does not invoke the platform-wide `RLS_SQL` helper, which could
rewrite unrelated tables when a local/staged deployment uses shared-database
fallback. SQLite remains a local test surrogate; tests inspect composite FK
metadata and do not treat an SQLite connection with foreign-key pragmas
disabled as production isolation.

## Boundary

This ADR establishes models, migration, database ownership, and constraints
only.  It does not add API routes, runtime connector execution, model-router
hooks, or an Admin/ERP client.  Those consumers must use the versioned wire
contracts in `agent/control_plane/contracts.py` and a future control-plane
API/RPC.

## Evidence

- `backend/tests/test_agent_control_models.py`: 13 tests.
- `backend/tests/test_agent_control_plane_contracts.py`: existing contract
  boundary tests remain green.
- `backend/tests/test_db_boundaries.py` and `test_migrations.py` pass with
  the new logical database registration.
- Isolated SQLite migration `0148 → 0149` reaches `0149 (head)`.
