# ADR-18 · Serving and Deployment State Boundary

Status: Accepted

## Context

A trained ModelVersion must not become routable merely because an artifact or
provider row exists. Deployment needs an auditable state machine for
evaluation, shadow, canary, serving, and retirement.

## Decision

Use `ModelDeployment` as the deployment metadata authority. A deployment
starts at `registered`; the guard permits only `evaluated`, then `shadow` or
`canary`, then `serving`, and finally `retired`. `routing_weight` and
`canary_percent` are bounded. The record stores tenant/environment,
model-version reference, endpoint metadata, lineage, and timestamps; it does
not execute serving itself.

The 3E5 distillation path calls injected Registry/Deployment and Gateway
adapters only after quality and cost gates pass. A failed gate returns
`dataset_ready` and must not create shadow evidence.

## Alternatives considered

- Treat a registered artifact as serving: rejected; it bypasses evaluation and
  shadow gates.
- Let the Gateway own deployment truth: rejected; Registry is the versioned
  lifecycle and rollback authority.
- Auto-promote after one local test: rejected; production evidence is not
  available in this phase.

## Consequences

Deployment transitions are reviewable and rollback has a terminal retired
state. Serving transport, traffic assignment, and provider failover remain
downstream adapters. A deployment record does not prove real traffic or a
production shadow run.

## Security / tenant / environment

Deployment rows use composite tenant/environment/model-version foreign keys;
endpoint metadata must not contain credentials. Distillation rejects synthetic
tasks for real-task shadow and carries idempotency, tenant, env, and version
evidence to Registry and Gateway adapters.

## Rollback

Retire the candidate and route to the previous approved ModelVersion. Do not
mutate status backwards; create a new deployment record for a new candidate.
Deployment adapters must support retries keyed by training/distillation
idempotency.

## Evidence and operational status

- `backend/app/domain/model_registry_models.py:360-429` defines deployment
  columns, constraints, and transition guards.
- `agent/intelligence/dataset/distillation.py` implements quality/cost gating,
  `dataset_ready` fail-closed behavior, injected deployment, and real-task
  Gateway boundaries.
- `backend/tests/test_model_registry.py` covers deployment states;
  `backend/tests/test_distillation.py` covers success and no-shadow failure
  (`4 passed`).
- Operational Evidence Pending: no real provider serving, production traffic,
  production shadow/canary, or rollback drill has been verified.
