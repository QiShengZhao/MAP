# ADR-14 · Trainer Adapter Boundary

Status: Accepted

## Context

Training metadata and reproducibility must be available before selecting a
concrete trainer runtime. The platform must support provider fine-tuning and
externally executed local LoRA jobs without importing GPU libraries or
executing arbitrary commands in the API process.

## Decision

Keep the training metadata authority in
`backend/app/domain/training_models.py` and expose a narrow `TrainerAdapter`
protocol. It receives a validated `TrainingRequest` containing tenant,
environment, base model, dataset version, config, seed, and code version, then
returns a submission descriptor. `TrainingJob`, `TrainingConfig`,
`TrainingDataset`, `TrainingRun`, `Checkpoint`, `TrainingMetric`, and
`TrainingArtifact` are platform metadata tables in migration `0148`.

The adapter boundary does not run training. Workers/providers execute outside
the application process. Job states are closed (`queued → running →
succeeded/failed/cancelled`) and invalid ORM transitions fail closed.

## Alternatives considered

- Import PyTorch/Transformers into the API process: rejected; it couples
  serving to GPU runtime.
- Expose an arbitrary shell command: rejected; local LoRA uses allowlisted
  argv.
- Store state only in a queue: rejected; reproducibility and lineage require
  durable metadata.

## Consequences

Workers/providers can evolve behind a stable contract. A submission is not
proof of completion; external workers must report checkpoints and metrics.
This metadata layer supports replay/audit but does not schedule jobs.

## Security / tenant / environment

Training rows carry tenant, `sim`/`prod`, version, and lineage. Only opaque
`secret_ref` values are accepted. Scoped foreign keys bind child evidence to
the same tenant/environment where the parent supports composite keys.

## Rollback

Disable submission and leave queued jobs untouched; route new work to the
previous adapter. For a metadata rollback, export training evidence and
preserve model artifacts before downgrading `0148`.

## Evidence and operational status

- `backend/app/domain/training_models.py:36-187` defines trigger/status sets,
  scope validation, and the job state guard.
- `backend/app/domain/training_models.py:190-411` defines the seven metadata
  entities and reproducibility fields.
- `backend/tests/test_training_models.py` covers state, scope, lineage,
  adapter contracts, and platform registration.
- Verified `7 passed`; isolated `0147 → 0148` created all seven tables;
  Alembic head is `0148`.
- Operational Evidence Pending: no real training worker/GPU run or production
  checkpoint/metric ingestion has been verified.
