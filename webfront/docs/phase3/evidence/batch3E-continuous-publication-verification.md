# 3E/3G frozen Dataset publication gate verification

## Scope

`DatasetRegistryTrainingAdapters.quality_gate` now requires a same-context
`data_window` and `dataset_build`, deterministic `FactoryResult` handoff or
rebuild, and an explicitly injected `DatasetBuildPublicationService` after a
Registry version is approved and frozen. A frozen row alone no longer permits a
continuous TrainingJob path: only a strict completed publication receipt bound
to `continuous-publication-{event_id}`, tenant/env/dataset/version/manifest
hash, exact Registry sample count, fixed `map-datasets` bucket and canonical
publisher object key, and `training_eligible=true` passes the gate.

Publication evidence contains only receipt fingerprint, version, hashes,
canonical object identity, row count, eligibility and aware publication time;
it excludes Factory sample payloads. Missing authority, publisher failure,
forged/cross-scope receipt, or changed data-window/build scope fail closed and
return a retryable quality-gate failure. A failed publication leaves the
Registry version frozen, but a retry with the same context invokes publication
again and can complete through publisher/inventory idempotency.

The adapter retains an in-memory FactoryResult only while a failed publication
may be retried; it removes the payload-bearing value on success. Stage output,
lineage and publication evidence contain no Factory sample payload.

## Local verification

Run from `backend`:

```bash
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_training_adapters.py \
  tests/test_continuous_training_job_adapter.py \
  tests/test_dataset_publication.py \
  tests/test_dataset_parquet.py
```

The continuous publication, job, publication-service and Parquet subset was
executed locally on 2026-08-24:

```text
41 passed, 2 warnings in 102.16s
```

It includes a real Factory→Registry→freeze→fake Parquet store→persisted
inventory→quality gate→queued TrainingJob path. The subsequent run stops at
the intentionally absent model-eval adapter, not before publication.

## ContinuousTraining durable submission main chain

`ContinuousTrainingService` now invokes the existing
`SQLAlchemyTrainingJobStageAdapter`, which in turn calls the existing
`TrainingSubmissionService`. A claimed submission receipt is accepted only
when its exact, secret-free projection binds the continuous job, persisted
TrainingJob, queued TrainingRun, tenant/env/task version/trigger, frozen
DatasetVersion, TrainingConfig and a lower-case SHA-256 submission fingerprint.
On success the coordinator returns `training_queued` with the job still
`queued`, finalizes pacing, and does not call model-eval/shadow/canary or
production. Cross-session replay re-reads the same durable Job/Run; a changed
descriptor conflicts before any duplicate row is created.

```bash
cd backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_training.py \
  tests/test_continuous_training_pacing.py \
  tests/test_continuous_training_job_adapter.py
```

Executed locally on 2026-08-24: **48 passed, 2 warnings in 135.14s**. The
test uses SQLite and an injected API descriptor adapter; it verifies queued
metadata and receipt boundaries only. It does not start a worker, contact a
provider/GPU, perform model evaluation, shadow traffic, rollout, or production
deployment.

## Evidence status: PARTIAL

This is SQLite plus a fake object store and injected approval/publisher
authority. No real PostgreSQL/RLS transaction, MinIO/S3 ACL/readback, external
training provider/GPU, model evaluation, gateway shadow, or production traffic
was run. A completed gate is publication evidence only, not training completion.
