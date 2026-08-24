# Batch 3J8 local output-boundary acceptance

Date: 2026-08-24 (Asia/Shanghai)
Status: **PARTIAL**

This evidence records local serialization and leakage checks only. It does not
claim a real PostgreSQL deployment, RLS execution, backup/restore, secret
rotation, or production connector rollback drill.

## Executed checks

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -q --no-cov \
  tests/test_agent_control_plane_secret_leakage.py
```

The test covers Registry views and audit-public serialization, recursive policy
redaction, runtime authorization/secret errors, OpenAPI schema fields, and the
Agent Console source boundary. Known marker values are asserted absent from
the output surfaces; test fixtures themselves are not scanned as secrets.

Result: **4 passed** for the new leakage suite. The combined control-plane
regression (`secret_leakage`, policy, runtime, API) completed with **40 passed**.

The deployment/recovery procedure is documented at
`docs/phase3/runbooks/agent-control-plane-deploy-rollback.md` and explicitly
labels real operational evidence as **NOT RUN**.

## Remaining evidence

- independent PostgreSQL `agent_control` database and migration 0149 execution;
- PostgreSQL RLS policy execution under `app.tenant_id` and `app.is_service`;
- encrypted backup/PITR restore and deletion-cascade rehearsal;
- Secret Manager rotation and revoked connector/binding incident drill;
- production/staging API, Console, and runtime observations.
