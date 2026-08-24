# 3E Dataset Build Publication seam verification

## Scope

`agent/intelligence/dataset/publication.py` is the narrow bridge missing from
the original 3E Factory and Registry contracts. It accepts only an exact
`FactoryResult` dataclass plus request tenant/env/dataset/version/actor scope;
recomputes the Factory final manifest hash from the public stage/sample
structure; verifies the matching Registry version is approved and frozen; and
checks complete scope-bound Sample/Split metadata before delegating to the
existing `GovernedParquetPublisher`.

Completion requires both the publisher result and the exact persisted
`dataset_published_object_inventory` row. The receipt binds request fingerprint,
dataset version, Factory manifest SHA-256, object bucket/key/content SHA-256,
row count, and an aware timestamp. Replaying the same request is stable;
reusing its ID with mutable scope/actor/Factory data is rejected. A storage put
followed by an inventory failure produces no completed receipt (the object can
be an orphan for later reconciliation).

Migration `0152` adds the platform-owned, durable
`dataset_publication_requests` request record. Its immutable request fingerprint
binds request ID, tenant/env, dataset/version, actor and Factory projection. A
failed attempt remains `partial` with neither receipt nor completion time and
can retry; only an exact completed, secret-free JSON receipt can replay. The
reader rejects unknown fields, altered scope/version/inventory hash, non-boolean
flags, malformed/unaware time, and malformed completion shape before it can
reach the publisher. The SQLite proof includes a new service and database
session replaying a committed request without invoking a publisher, plus the
database uniqueness constraint for request IDs.

`training_eligible` is an exact Factory boolean carried in the receipt. It is
not a publication prerequisite: a valid `mode="analysis"` evaluation/regression
dataset may be governed and published while its receipt remains
`training_eligible=false`. Consent, tenant/env/sample scope, approval, frozen
state, and Sample `metadata_json.evaluation_status` matching remain mandatory.

This supplements the 2026-08-23 historical `batch3E-verification.md` snapshot:
the latter predates migration `0151` and the publisher inventory authority, and
must not be read as current proof of this seam.

## Local verification

Run from `backend`:

```bash
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_publication.py \
  tests/test_dataset_factory.py \
  tests/test_dataset_parquet.py \
  tests/test_migrations.py
```

The new publication slice was executed locally on 2026-08-24; the 0152
request-ledger subset was re-executed locally on 2026-08-24:

```text
11 publication-request tests passed in three focused groups; migration-chain
tests also passed. Warnings were third-party deprecation notices.
```

It covers a real FactoryResult structure, approved/frozen Registry identity,
publisher→inventory receipt completion and replay, factory/request conflict,
incomplete split rejection before write, post-put inventory failure, durable
cross-session replay with zero publisher invocation, request mutation rejection,
partial retry, strict stored-receipt rejection, and SQLite uniqueness.
It also covers a real Factory `mode="analysis"` result completing publication
with `training_eligible=false`, and rejects a mismatched persisted
`metadata_json.evaluation_status` before storage write.

## Evidence status: PARTIAL

The end-to-end contract uses SQLite and a fake object store. No real MinIO/S3
put/readback/ACL/lifecycle verification, PostgreSQL/RLS transaction, production
multi-process locking/lease proof, or orphan reconciliation authority was run.
This seam does not perform dataset deletion or constitute proof that an
external training worker consumed the published object.
