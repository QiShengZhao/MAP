# ADR-08 · Dataset Storage and Versioning

Status: Accepted

## Context

Dataset construction needs deterministic manifests, content hashes, privacy
stages, quality filtering, leakage checks, approval evidence, and immutable
freeze semantics. The implementation must remain usable offline without an
object-store service in unit tests.

## Decision

Store dataset payload bytes in the existing Lake/object-storage boundary and
store transactional manifests in the Dataset Registry. `DatasetFactory` uses
an injected `ManifestStore`; `LakeManifestStore` is the production adapter,
while the null/memory seam supports offline tests. The factory emits fixed
stages: `raw`, `filtering`, `privacy`, `dedup`, `quality`, `labeling`,
`evaluation`, and `version`. Canonical JSON is used for manifest hashes.

Dataset versions are numbered per dataset and carry `manifest_uri` and
`manifest_hash`. A version may freeze only with approval evidence; after the
first freeze ORM updates are rejected. Leakage checks compare sample IDs,
content hashes, environment, held-out membership, and RSI visibility.

## Alternatives considered

- Iceberg/Hudi as first metadata authority: rejected for this narrow path; it
  adds an unnecessary table-format control plane.
- Hash serialized input order: rejected; factory input is sorted and
  canonicalized for order-independent manifests.
- Allow post-freeze corrections in place: rejected; corrections create a new
  version and preserve auditability.

## Consequences

Builds are reproducible and stage evidence is addressable. The factory remains
adapter-friendly, but Lake retention/restore jobs are separate concerns.
Content-addressed dedup can remove lower-quality duplicates before quality
gating.

## Security / tenant / environment

Factory preflight rejects samples from another tenant or environment and
unknown PII types before the first manifest write. Consent is checked by mode;
analysis mode is not training-eligible. Privacy redaction is versioned, and
manifest paths are scoped by `tenant_id/env/dataset_name`.

## Rollback

Stop new builds, retain frozen manifests and Lake objects, and route consumers
to the previous approved `DatasetVersion`. Never mutate a frozen version to
repair a bad build; create a new version or archive the invalid draft.

## Evidence and operational status

- `agent/intelligence/dataset/factory.py:184-240` defines Raw/Prepared sample
  contracts; `:331-480` defines stages, hashes, consent, PII, dedup, quality,
  and eligibility.
- `backend/app/domain/dataset_models.py:65-123` enforces version constraints
  and frozen immutability.
- `backend/tests/test_dataset_factory.py` covers stage persistence,
  determinism, consent, PII fail-closed, quality exclusion, and leakage.
- Verified targeted factory/registry/materializer tests and isolated `0145`
  migration verification.
- Operational Evidence Pending: production Lake writes, Parquet restore, and
  PostgreSQL freeze/RLS execution are not verified here.
