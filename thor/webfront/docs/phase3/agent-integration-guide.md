# Agent Integration Guide — Contract Packs (3J7)

This guide describes the contract-only connector packs shipped for phase 3.
The packs are onboarding metadata, not an execution client: they contain no
resolved credential, SQL, database handle, network client, or production
shadow behavior.

## Contract and identity

All samples use contract version `1.0.0` and pack version `1.0.0`.  Loaders
require the complete identity `(application_id, version, tenant_id, env)`;
unknown applications, versions, environments, and blank tenants fail closed.
`sim` and `prod` are built separately, including endpoint and secret-reference
namespaces, so a simulation pack cannot silently address production.

The MAPstore sample exposes read capabilities for products, orders, and
inventory through dedicated `data_api` connectors and `read_only` sources.
Each write capability has its own `http_api` connector and `read_write` data
source; no write route can reuse a read-only source.  Writes explicitly declare
their operation scope, high risk, tenant-admin approval, and an idempotency
key template.  Every capability has exactly one explicit
`capability -> source -> connector` route, and all route references must exist
and share tenant/environment scope.  MAPquant and MAPindustrial are
intentionally small samples: each contains one manifest, one capability pair,
one read/write connector pair, and one read/write data-source pair.

## Secrets and tenant/environment mapping

Connector and data-source contracts carry only opaque `secret_ref` handles
such as `vault://<tenant>/<env>/<application>/<domain>`.  The pack loader does
not resolve those handles.  The runtime must resolve them through its injected
secret port only after binding, policy, tenant, environment, version, endpoint,
approval, and scope checks succeed.  Never place a token, password, key, or
credential in a manifest, endpoint URL, test fixture, log, or audit payload.

`tenant_id` and `env` must match across the manifest, capability, connector,
data source, route, and binding.  Pack loader tenant IDs are restricted to a
safe slug (`A-Z`, `a-z`, digits, `.`, `_`, `-`) before being interpolated into
secret-reference paths.  A binding may only expose the minimum operation
scope needed by the capability.  Data sources use the registry's public
endpoint allowlist and minimal table/field allowlists; loopback, private,
internal, userinfo-bearing, SQL-shaped, and non-allowlisted endpoints are
rejected.

## Health, revocation, rollback, and audit

Registration health is metadata only.  Runtime health probes use the
control-plane health boundary and must not bypass policy or resolve a secret
before authorization.  Binding revocation is immediate: every invocation and
dead-letter replay resolves and authorizes the binding again.

Rollback means retiring/revoking the registered application or binding and
loading the last known-good contract version.  It does not mutate a pack in
place, reuse an expired approval, or replay a write with the original approval
reference.  Write replay requires a fresh approval and the same tenant,
environment, version, scope, endpoint, and idempotency identity.

Registry and runtime audit records should retain application/version,
tenant/environment, binding, capability, operation scope, connector/source
identity, approval decision, idempotency key, outcome, and error class while
excluding secret values and resolved credentials.

## Test checklist

- Load each supported application with explicit version, tenant, and `sim`/`prod`.
- Reject unknown application/version/environment and blank tenant values.
- Verify MAPstore products/orders/inventory read and write metadata.
- Verify every capability has one non-duplicated route and that write routes
  use `http_api`/`read_write` while read routes use `data_api`/`read_only`.
- Verify every write has scope, risk, approval role, and idempotency semantics.
- Validate endpoint scheme/host, no SQL, loopback/private host, internal host,
  URL userinfo, or inline credential.
- Check tenant/environment isolation and no sim/prod configuration reuse.
- Reject unsafe tenant slugs before secret-reference path construction.
- Re-run contract, registry allowlist, runtime authorization, health, revocation,
  rollback, and audit tests.
- For real MAPstore integration, separately verify registered endpoints,
  secret-store resolution, service health, and production approval evidence.

## Operational evidence pending

The repository contains contract and architecture tests only.  No live
MAPstore connector, real secret resolution, production health probe, or
production shadow invocation was performed by this pack sample.  Those checks
remain required before operational rollout.
