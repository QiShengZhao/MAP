# ADR-07 · Dataset Registry Authority

Status: Accepted

## Context

Phase 3 needs a transactional authority for dataset identity, versioned
manifests, named splits, and sample governance metadata while dataset bytes
remain in the raw Lake. The implementation must not add another model to the
legacy `domain.models` hotspot.

## Decision

Use the platform-owned Dataset Registry in four tables: `datasets`,
`dataset_versions`, `dataset_splits`, and `dataset_samples`. The ORM is
`backend/app/domain/dataset_models.py`; migration `0145` (down revision
`0130`) creates them and `TABLE_DB` registers them as `PLATFORM`.

`DatasetVersion` owns manifest URI/hash, quality, policy snapshot, approval
evidence, lineage, and `sim`/`prod` environment. Dataset bytes are referenced
by URI/hash; this registry does not become a blob store. Dataset types are
closed by the model constraint and include the 13 registered types.

## Alternatives considered

- Keep metadata in the legacy `domain.models`: rejected because it expands a
  cross-context hotspot.
- Use the analytics warehouse as write authority: rejected; approval and
  freeze need transactional platform semantics.
- Use one polymorphic table: rejected; the four governance boundaries have
  different keys and lifecycle rules.

## Consequences

The registry provides one place for tenant ownership, environment, approval,
quality, consent, retention, and lineage metadata. Consumers reference a
dataset version rather than infer a version from object-store paths. Large
payload bytes remain outside relational metadata tables.

## Security / tenant / environment

Every registry row carrying tenant data has `tenant_id`; version, split, and
sample rows carry `env` constrained to `sim` or `prod`. Sample consent is
closed to `none`, `own_models`, `shared_models`, or `absent`. Synthetic rows
require generator provenance fields. PostgreSQL migration paths apply the
existing tenant RLS helper.

## Rollback

Downgrade `0145` only after dependent manifests and metadata are exported.
Rollback must not delete Lake bytes; it removes only relational authority
after an approved backup. A rollback consumer must point to the previous
approved dataset version.

## Evidence and operational status

- `backend/app/domain/dataset_models.py:32-206` defines the four authorities,
  constraints, governance fields, and frozen-version listener.
- `backend/alembic/versions/20260823_0145_dataset_registry.py:10-13` pins the
  migration to `0130`.
- `backend/tests/test_dataset_registry.py` covers type closure, tenant/env,
  synthetic markers, frozen behavior, and table/index shape.
- Verified targeted Dataset Registry tests: `7 passed`; isolated SQLite
  `stamp 0130 → upgrade 0145` created all four tables.
- Operational Evidence Pending: PostgreSQL RLS execution and production Lake
  durability/restore evidence are not established by this ADR.
