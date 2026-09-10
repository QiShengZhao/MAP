# ADR-17 · Model Registry

Status: Accepted

## Context

Model identity, version, artifact, capability, benchmark, cost, provider, and
deployment facts must be versioned and tenant-scoped. Legacy JSON provider
configuration remains during migration but must not become a second mutable
authority after Registry rows exist.

## Decision

Use the eight platform-owned Registry entities in
`backend/app/domain/model_registry_models.py`, migrated by `0147` and
registered as `TABLE_DB=PLATFORM`. `ModelVersion` is the reusable model
version authority referenced by training runs; training does not define a
second model-version table. Provider config accepts `secret_ref` and rejects
bare credentials. Deployments use
`registered → evaluated → shadow/canary → serving → retired`.

The JSON bridge in `backend/app/infra/model_registry_adapter.py` is a
compatibility import/drift boundary. It creates or updates unqualified draft
versions and does not make them routable.

## Alternatives considered

- Keep `MODEL_PROVIDERS_JSON` as long-term authority: rejected; it lacks
  durable version/evidence/lineage semantics.
- Let each training job create its own model version: rejected; it splits
  routing authority.
- Allow direct `serving` inserts: rejected; deployment transitions are gates.

## Consequences

Training and routing can refer to stable model-version IDs and evidence. The
JSON bridge remains necessary until configuration is migrated and read-only.
Registry metadata is not model bytes; artifacts remain immutable URI/hash
references.

## Security / tenant / environment

Entities carry tenant, environment, version, and lineage. Composite foreign
keys prevent cross-tenant/environment graph edges. Provider guards reject
token/password/credential fields and permit only opaque secret references.
PostgreSQL migration paths apply tenant RLS.

## Rollback

Disable Registry reads/gray routing and fall back to the JSON bridge while
preserving Registry rows. Retire or make a bad model version non-routable;
preserve benchmark evidence and artifact references.

## Evidence and operational status

- `backend/app/domain/model_registry_models.py:36-55` defines model/status
  closure; `:186-230` defines tenant-scoped ModelVersion; deployment guards are
  at `:360-429`.
- `backend/app/infra/model_registry_adapter.py` implements JSON import and
  drift detection without routing draft, evaluated-only, or non-serving
  versions; the resolver requires a positive-weight serving deployment.
- `backend/tests/test_model_registry.py` covers eight entities, composite
  scope, credential rejection, status constraints, and persistence.
- Verified Model Registry tests and migration `0146 → 0147`; `0148` is the
  current single head after Training metadata.
- Operational Evidence Pending: production Registry cutover, live router
  consumption, benchmark-backed promotion, and production rollback are not
  verified.
