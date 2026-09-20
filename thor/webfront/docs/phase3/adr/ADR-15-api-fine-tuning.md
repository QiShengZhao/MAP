# ADR-15 · API Fine-tuning Adapter

Status: Accepted

## Context

Provider fine-tuning is an integration boundary, not a reason to place API
credentials or provider-specific HTTP behavior in the training ORM. The
current phase needs a deterministic request descriptor and explicit secret
handling that can be tested without network access.

## Decision

Use `ApiFineTuneAdapter` (aliases `ProviderFineTuneAdapter` and
`FineTuneAPIAdapter`) from `backend/app/domain/training_models.py`. It
validates provider, endpoint URI, and opaque `secret_ref`, then returns a
`TrainingSubmission` whose request contains metadata and `secret_ref` only.
The adapter does not resolve secrets, make HTTP requests, or claim completion.

## Alternatives considered

- Pass a bearer token into the adapter: rejected; secret resolution belongs to
  the deployment Secret Manager boundary.
- Persist raw provider request/response bodies: rejected; they may contain
  credentials and are not required for lineage.
- Embed one provider SDK in the domain model: rejected; provider choice is an
  adapter concern.

## Consequences

Provider connectors can be swapped without changing TrainingRun schema. The
descriptor is suitable for an external worker or API gateway. A separate
callback/status consumer is required for completion and metrics.

## Security / tenant / environment

The adapter rejects credential-looking `secret_ref` values and endpoint URL
userinfo. The request carries tenant and `sim`/`prod` explicitly, and callers
must bind it to TrainingJob idempotency and lineage. No secret value is in the
descriptor.

## Rollback

Disable the provider adapter or stop dispatching its descriptors. Existing
provider jobs remain provider-owned; reconcile them before retrying. Revert to
a prior adapter without changing TrainingRun evidence.

## Evidence and operational status

- `backend/app/domain/training_models.py:450-482` implements URI validation,
  secret-reference handling, and the request descriptor.
- `backend/tests/test_training_models.py` verifies `secret_ref`-only output
  and rejects a raw token.
- Verified targeted training contract tests: `7 passed`.
- Operational Evidence Pending: no provider endpoint/network request,
  callback, or real fine-tuning completion has been verified.
