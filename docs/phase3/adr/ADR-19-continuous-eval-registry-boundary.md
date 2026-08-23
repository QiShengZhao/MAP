# ADR-19 · Continuous Evaluation and EvalRegistry Boundary

Status: Accepted

## Context

3G scheduled and drift-triggered evaluation must use the same authoritative
EvalRegistry as manual evaluation. `ContinuousEvalService` owns trigger
deduplication, runner invocation, alerting, and the `BaselineRepository`
protocol; it must not grow a second persistence model or silently treat a
numeric score as a gate decision.

## Decision

Use `ContinuousEvalRegistryAdapter` as the injected `BaselineRepository`.
The adapter is tenant-bound and requires an existing `suite_key/version` and
an existing member `case_key/version`. It compares only prior, scope-matching
completed results in `eval_registry_runs/results`, and records through
`app.infra.eval_registry_repo` inside a nested transaction.

The adapter records runner `passed` separately from the regression gate:
`EvalRegistryResult.passed` is the validated runner boolean, while
`EvalRegistryRun.gate_passed` is true only for an explicit
`BaselineDecision(status="no_regression")` **and** `result.passed is True`.
Insufficient baseline, regression, and a hard runner failure therefore cannot
be represented as an accidental passing gate. `EvaluationOutput` has no
compliance field, so `EvalRegistryResult.compliance` is conservatively false;
the runner boolean is preserved as `runner_passed` evidence.
Run keys are idempotent; a changed payload fails closed and a transaction
failure rolls back evaluator, run, and result writes together. Active
evaluators are selected by the complete scope/config payload, so alternating
environment or suite scopes does not create duplicate versions.

## Boundaries and consequences

- Suite/case/evaluator/run/result authority remains the existing EvalRegistry;
  no second table or repository is introduced.
- Environment is persisted and checked in evidence/config because the current
  EvalRegistry run schema has no dedicated `env` column.
- The adapter is injected by the scheduler/service; this change does not add a
  scheduler, drift subscription, or automatic promotion path.
- `ContinuousEvalService` state-machine behavior is unchanged.

## Security and rollback

Tenant, suite version, case membership, environment, and run scope are checked
before compare/record. Metrics/evidence are recursively redacted before
persistence. Unknown/malformed outputs and repository errors fail closed.
Rollback is the existing continuous alert/consumer action; this adapter never
mutates deployment or routing state.

## Evidence and operational status

- `agent/intelligence/continuous/eval_registry.py` implements the adapter.
- `backend/tests/test_continuous_eval_registry.py` covers compare/record,
  scheduled wiring, scope/case checks, idempotency, transaction rollback, and
  non-arbitrary gate status.
- Local SQLite repository and continuous regression suites pass.
- Real scheduler/drift subscription, production runs, and a complete
  automatic L4 loop remain **PARTIAL**; this ADR does not claim those exits.
