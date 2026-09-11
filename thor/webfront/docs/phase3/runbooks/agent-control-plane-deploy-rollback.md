# Agent Control Plane deployment, rollback, and recovery runbook

Status: **PARTIAL — NOT RUN in a real deployment**
Owner: Agent service / Control Plane on-call
Authority: `agent_control` only; ERP, Admin, MAPstore, and Console consume the
Agent API and never open this database.

## Scope and invariants

- Use an independent PostgreSQL connection in `AGENT_CONTROL_DATABASE_URL`.
  `DB_ALLOW_SHARED_FALLBACK=true` is for local/test or a controlled migration
  rehearsal only; production must not fall back to the platform URL.
- Migration `0149` is the Agent Control Plane head after `0148`. Confirm the
  target database and migration head before applying it. The migration covers
  the six `agent_control_*` tables and explicit control-plane RLS only.
- Every request/session must establish `SET LOCAL app.tenant_id` and, for
  narrowly scoped service work, `SET LOCAL app.is_service = 'true'`. Never
  grant a general-purpose application role `BYPASSRLS`.
- Connector/DataSource rows contain metadata and opaque `secret_ref` handles
  only. Secret values are resolved at call time by the deployment Secret
  Manager and must not enter logs, audit, backups exported to operators, API
  responses, or dead letters.

## Deploy / migration

1. No `AGENT_CONTROL_*_ENABLED` feature-disable switch is implemented in this
   repository. Before a maintenance migration, use an approved gateway
   maintenance window or externally block the Agent API write routes. If the
   deployment has no such gateway control, this step requires explicit
   external coordination and the change must not proceed unattended. Keep
   existing reads and runtime calls on the last known-good version until the
   migration check is complete.
2. Verify the database identity, PostgreSQL role, network allowlist, Secret
   Manager access, and that `AGENT_CONTROL_DATABASE_URL` is present without
   printing its value.
3. Run the migration with the repository Alembic environment, targeting the
   Agent Control database, and verify `0149` is the only expected head.
4. Verify all six tables are present, `tenant_isolation` is enabled/forced on
   each, and the policy references `app.tenant_id` / `app.is_service`.
5. Run scoped read probes for one `sim` tenant and one `prod` tenant. Confirm
   that a cross-tenant read returns no rows/403 and that no response contains a
   secret value. Do not use `create_all()` as migration evidence.
6. Remove the externally applied write-route block only after
   connector/binding registration, policy, health, audit, and runtime smoke
   checks pass.

## Secret provisioning and rotation

Provision a vault entry before registering a connector, then register only its
opaque `secret_ref`. Rotation is an additive versioned change: write the new
vault version, validate a connection through the Agent API, switch the
connector reference under approval, and revoke the old vault version after
the observation window. Never paste a value into a ticket, shell history,
fixture, audit detail, or Console form.

## Emergency disable / revoke

There is no repository feature-disable switch. To stop new mutations or
automatic connector calls, coordinate an approved gateway maintenance block
or an equivalent external write-route control while preserving audit reads.
If neither exists, record that external coordination is required rather than
claiming the system is disabled. For a compromised connector, revoke the
connector in its exact tenant/env scope, then revoke dependent bindings. A
revoked connector/binding must fail closed on the next call; do not edit rows
back to `active` and do not claim rollback from a single-row snapshot.
Preserve the revocation audit event and rotate the external secret.

## Rollback

Application rollback means deploying the previous Agent service artifact after
the migration is known backward-compatible. Do not downgrade Alembic or
delete 0149 tables during an incident. If a schema incompatibility is found,
keep the externally coordinated write-route block in place, preserve the
database, and escalate to a reviewed forward migration. Connector/binding restore is **not implemented** by this
runbook; an explicit future restore authority and history model is required.

## Backup and restore

Back up the independent Agent Control database with the organization’s
encrypted PostgreSQL backup policy, including WAL/PITR metadata and a tested
retention label. Restore into an isolated database, verify migration head,
RLS policy, tenant/env probes, row counts, and secret references (never secret
values), then run registry/policy/runtime/audit smoke tests before any cutover.
Cutover requires a reviewed DNS/connection switch and an audit record.

**Operational evidence: NOT RUN.** No production backup, PITR, restore,
PostgreSQL RLS execution-plan, secret rotation, or connector rollback drill is
claimed by this local runbook.

## Evidence and stop conditions

Stop and leave the externally coordinated write-route block in place on any
migration-head mismatch, missing RLS policy, missing Secret Manager access,
cross-scope visibility, API 5xx on a scoped probe, or any secret value in a
serialized response/log/audit sample.
Record command output, database identity (not credentials), artifact version,
tenant/env used, and the reviewer in the deployment ticket.
