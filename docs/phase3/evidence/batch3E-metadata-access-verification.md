# 3E Dataset metadata application access and audit verification

## Scope

`DatasetMetadataAccessService` is a narrow application seam around the
existing `DatasetMetadataService`; it does not replace that service or alter
its metadata redaction. Every read, diff, and export request carries exact
request/tenant/env/actor/dataset/operation/version scope. The injected
authorizer must return the exact `DatasetMetadataAccessAuthorizationReceipt`:
same scope, `allowed is True`, a fixed safe role, safe authority and authority
version, and an aware ISO timestamp. Exports additionally require a safe
approval reference and an export-capable role.

The adapter executes the existing metadata service only after authorization,
then requires an exact same-scope `DatasetMetadataAccessAuditAck` before
releasing the already-redacted result. It accepts neither bool nor mapping
authorizer output, and no mapping/extra-shaped ack. Invalid/cross-scope,
naive-time, untrusted-role, credential-shaped request, missing export approval,
or audit failure all fail closed with stable secret-free errors. `diff` uses
one request scope with two distinct versions; `export` still reaches the
underlying frozen-version and pre-existing export-authorizer boundaries.

## Local verification

Run from repository root:

```bash
./.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_dataset_metadata_access.py \
  backend/tests/test_dataset_metadata.py
```

On 2026-08-24 the two files were run locally in small process-window batches:
14 tests passed in total. Each pytest invocation reported the existing two
dependency warnings (Pydantic class config and Starlette multipart).

## Evidence status: PARTIAL

This evidence uses SQLite, the real local `DatasetMetadataService`, and
injected fake authorization/audit authorities. No HTTP application endpoint,
3J identity provider or PostgreSQL RLS transaction, durable audit backend, or
production metadata traffic was connected or exercised.
