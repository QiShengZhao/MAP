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
model-version reference, endpoint metadata, lineage, and timestamps. A version
is eligible for Registry resolution only when it is admitted, has a `serving`
deployment, and that deployment has positive `routing_weight`; evaluated-only
versions never reach the Router.

Provider-weight optimization uses the separate immutable
`ModelRoutePolicy` authority because provider weights and model-version
deployment weights have different meanings. A PLATFORM adapter requires an
applied MODEL candidate, approved gate receipt and human-confirmation audit,
then atomically persists the OptimizationJob and one active policy version.
Rollback is compare-and-set against the active version and appends a new
version rather than rewriting history. The Router reads this authority only
behind `MODEL_ROUTE_POLICY_ENABLED`; an authority failure is fail-closed.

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

Deployment transitions and route-policy changes are reviewable, while
provider failover remains in the runtime Router. These records and local
runtime tests still do not prove real traffic or a production shadow run.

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
- `backend/app/infra/model_route_rollout.py` plus migration `0173` implement
  gated provider-weight versions and rollback; `backend/tests/test_model_route_rollout.py`
  covers authority and runtime failure-closed behavior.
- Operational Evidence Pending: no real provider serving, production traffic,
  production shadow/canary, or rollback drill has been verified.
