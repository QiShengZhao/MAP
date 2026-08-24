# Batch 3H5 Dataset deletion governance authority verification

## Scope

`dataset_version_deletion_governance` and
`dataset_published_object_inventory` are independent Platform metadata
authorities added in migration `0151` (down revision `0150`). They keep
version-scoped legal hold, UTC-normalized retention deadline, reference-clear
decision, and exact bucket/key/SHA-256 inventory separate from frozen
`DatasetVersion` and its descriptive free-text `retention` field.

`GovernedParquetPublisher` writes the one exact inventory row only after its
canonical `map-datasets/datasets/{tenant}/{env}/{dataset}/v{version}.parquet`
`put` succeeds. Replays with the identical body hash are idempotent; a row
conflict or inventory DB failure returns no publish result. The latter can
leave an object orphan for a separate reconciliation authority, and is never
reported as a complete publication.

`agent/intelligence/dataset/deletion_governance.py` is read-only: it consumes
only this publisher inventory plus persisted governance rows and frozen Dataset
Registry scope. It never uses `DatasetVersion.manifest_uri`/`manifest_hash` as
the Parquet object identity, does not delete Registry metadata, call a storage
client, or infer physical object deletion. Multi-version receipts require one
authority/version pair and use the latest valid stored assessment time.

## Local verification

Run from `backend`:

```bash
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_deletion_governance.py \
  tests/test_dataset_parquet.py \
  tests/test_dataset_deletion_eligibility.py
```

The suite covers publisher→inventory→governance→eligibility, idempotent
publication, DB-failure-after-put behavior, tenant/env/version scope, legal
hold, reference state, active retention, missing inventory, fixed-key/hash
validation, multi-version authority/time consistency, credential/wide-prefix
persistence rejection, and unique governance conflict.

Executed locally on 2026-08-24:

```text
37 passed, 2 warnings in 92.10s
```

The existing Dataset Registry suite also passed (`7 passed, 2 warnings in
17.26s`), and `tests/test_migrations.py::test_upgrade_head_from_empty_database`
passed (`1 passed, 2 warnings in 2.16s`).

This includes an isolated stamped `0150` → `0151` migration, publisher
idempotency, and post-put inventory-failure test.

## Evidence status: PARTIAL

SQLite tests exercise ORM and authority-contract behavior only. No real
PostgreSQL migration run, S3/MinIO inventory readback, object-store deletion,
legal/compliance system, or cross-service reference graph was connected.
Eligibility is not deletion completion; both `metadata_deleted` and
`objects_deleted` remain false.
