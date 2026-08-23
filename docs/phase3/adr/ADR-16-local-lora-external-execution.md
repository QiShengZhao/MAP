# ADR-16 · Local LoRA External Execution

Status: Accepted

## Context

Local LoRA training may need a rented GPU or worker host, but the application
process must not run GPU work or accept an arbitrary shell string. The
platform needs an inspectable command contract for an external executor.

## Decision

Use `LocalLoRACommandSpec` and `LocalLoRAAdapter` from
`backend/app/domain/training_models.py`. The spec allowlists `python`,
`python3`, and `torchrun`, validates script/model/dataset/output arguments,
and exposes an argv tuple with `shell=False`. `submit()` returns the
descriptor only; it never calls `subprocess`, invokes a shell, or initializes
CUDA/GPU libraries.

## Alternatives considered

- Accept `command: str` and pass it to `shell=True`: rejected as arbitrary
  command execution.
- Run LoRA inside the API worker: rejected because API availability and GPU
  scheduling become coupled.
- Build arguments from unvalidated JSON in a scheduler: rejected; validation
  belongs at the contract boundary.

## Consequences

The external worker owns runtime dependencies, GPU allocation, logs,
checkpoint upload, and exit status. The platform can inspect exact argv before
dispatch. This is a descriptor, not a GPU scheduler or LoRA implementation.

## Security / tenant / environment

Shell metacharacters are rejected and the executable is allowlisted. Output
URI and dataset version are explicit; TrainingRequest carries tenant,
environment, seed, and code version. Config is one argv value and is not
interpreted by a shell.

## Rollback

Stop dispatching local descriptors and route future jobs to the API adapter or
leave them queued. Existing external workers continue under their job lease;
reconcile status before retry. Do not delete uploaded checkpoints during
adapter rollback.

## Evidence and operational status

- `backend/app/domain/training_models.py:485-547` implements the allowlisted
  argv contract and external-only execution.
- `backend/tests/test_training_models.py` verifies `shell=False`, no shell
  metacharacters, and unsafe executable rejection.
- Verified targeted training contract tests: `7 passed`.
- Operational Evidence Pending: no rented GPU, external worker, LoRA command,
  checkpoint, or production execution has been verified.
