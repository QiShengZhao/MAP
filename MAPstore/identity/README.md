# Commerce identity owner

Commerce identity owns its database, schema history, users, tenants, membership,
OAuth identifiers, authentication sessions, token revocation, and identity
administration audit. It does not import Thor ORM or a shared application kernel.
Catalog owns seller shops; creating an identity tenant does not create a Catalog
shop. The gateway/deployment integration and root README are coordinated by the
parent task.

## Owner HTTP contracts

All routes below require `X-Internal-Token: COMMERCE_INTERNAL_TOKEN`, verified
with `MAPstore.core.service_credentials.require_commerce_internal_token`.
Missing configuration returns 503; wrong/missing credentials, duplicate token
headers, and connector service-identity headers return 403. Shared legacy/Thor
credentials grant no identity authority. Responses are `Cache-Control: no-store`.

| Route | DTO |
| --- | --- |
| `GET /internal/identity/tenant` | `{tenant_id}` for the existing tenant with `slug=platform` and `commerce_kind=self_operated`; 503 if unavailable. This read never creates a tenant. |
| `GET /internal/identity/tenants/{tenant_id}` | `{id, name, slug, commerce_kind, exists}`; missing tenants have empty name/slug/kind and `exists=false`. |
| `GET /internal/identity/users/{user_id}` | `{id, email, display_name, is_commerce_admin, exists, disabled}`; missing users have empty contact/name and false flags. |
| `GET /internal/identity/erp-identity?user_id=…&tenant_id=…&enforce_scope=true` | `{user_id, email, display_name, account_type, tenant_id, role, store_access, tenants, is_commerce_admin, actor_kind:"user"}`. Tenant choices are `{id,name,role,commerce_kind}`. |
| `GET /internal/identity/tenants/{tenant_id}/members/{user_id}` | `{id, tenant_id, user_id, role, commerce_kind, exists, disabled, is_commerce_admin}`; missing memberships have empty member ID/role and `exists=false`. |

`erp-identity` requires a live user and actual membership in the requested tenant
even when `enforce_scope=false`. Disabled/missing users, missing tenants, and
missing memberships return 403. Commerce managers have `account_type=platform_manager`,
no operating tenant choices, and `store_access=false`. A self-operated membership
limits the user's ERP choices to self-operated tenants. `enforce_scope=false`
allows factual lookup of an existing out-of-scope membership with
`store_access=false`; it does not grant access or change the requested tenant.

The HTTP-only client in `MAPstore/runtime/identity_client.py` exports
`CommerceIdentityOwnerClient` and the singleton `commerce_identity_owner_client`:

```python
await commerce_identity_owner_client.platform_tenant_id(db=None)  # -> str
await commerce_identity_owner_client.tenant_brief(tenant_id)  # -> dict
await commerce_identity_owner_client.user_brief(user_id, db=None)  # -> dict
await commerce_identity_owner_client.erp_identity(
    user_id, tenant_id, db=None, enforce_scope=True)  # -> dict
await commerce_identity_owner_client.member_facts(tenant_id, user_id)  # -> dict
```

The `db` parameters are compatibility arguments, with no local DB fallback.
Transport uses Commerce's own URL and current Commerce service credential, bounded
timeouts, no redirects, and strict DTO validation. Returned IDs must match the
requested context. Extra DTO fields, including password/OAuth secrets, fail closed.
Catalog seller application must require `tenant_brief.exists` and
`commerce_kind=merchant`. Canonical self-operated shop scope must use
`platform_tenant_id()`.

## Human administration

The gateway forwards `/v1/platform/{path}` to Identity with the original
`Authorization: Bearer …`. Every management route checks Commerce JWT signature,
revocation, live user state, membership, role, and `is_commerce_admin`. Internal
service credentials alone do not authorize human management. Mutations recheck
and lock the actor user, tenant, and membership in the owner transaction.

| Method/path under `/v1/platform` | Request / response |
| --- | --- |
| `GET /tenants`, `GET /self-operated-stores` | Array of tenant briefs plus `plan`, `members`, `created_at`; bounded `limit`. The second route lists only self-operated tenants. |
| `POST /self-operated-stores` | `{name,slug,operator_user_id,role?}` → 201 `{tenant_id,name,slug,commerce_kind,operator_user_id,role,audit_id}`. Default role is owner. Creates tenant and first member atomically. |
| `GET /tenants/{tenant_id}/members` | Array of `{id,tenant_id,user_id,role,user}`; `user` is the bounded user brief. |
| `POST /tenants/{tenant_id}/self-operated-members/{user_id}` | Optional `{role}` (owner/admin/member) → `{ok,tenant_id,user_id,role,commerce_kind,audit_id}`. Existing membership updates retain member ID. |
| `DELETE /tenants/{tenant_id}/self-operated-members/{user_id}` | `{ok,tenant_id,user_id,revoked:true,audit_id}`. |
| `GET /users` | User briefs plus `phone`, `disabled_at`, `created_at`, `tenants`; no password/OAuth fields. Bounded `limit`. |
| `POST /users/{user_id}/disable`, `POST /users/{user_id}/enable` | `{ok,user_id,disabled,audit_id}`. Existing access checks observe the committed disabled state immediately. Self-disable is rejected. |
| `PUT /users/{user_id}/commerce-admin` | `{grant:bool}` → `{ok,user_id,is_commerce_admin,audit_id}`. Changing the flag invalidates JWTs carrying the previous authority. Self-demotion is rejected. |
| `PUT /users/{user_id}/platform-admin` | Compatibility path for the same **Commerce-only** grant; no Thor authority. |
| `GET /identity-audit` | Bounded array of `{id,actor_user_id,actor_tenant_id,action,resource_id,details,created_at}`. |

Self-operated grants reject missing/disabled users and Commerce managers, and
reject merchant tenant IDs. The canonical `platform` slug is reserved; establish
that tenant through an explicitly reconciled migration, not an implicit read.
Catalog shop operations remain with Catalog. There is no cross-owner transaction
or implicit SellerShop creation in Identity.

Identity mutations and `identity_admin_audit` insertion share one database
transaction; audit failure rolls back the mutation. Audit details are fixed
owner-generated facts (IDs, old/new role or state), never arbitrary request
content or secrets. Actor identity comes from the verified Bearer context.
Audit metadata is separate from the existing auth metadata, while both belong
to this owner's Alembic history. Revision `commerce_identity_0002` adds the audit.

## Explicit legacy data adoption

`python -m MAPstore.identity.migrate inspect|copy|verify` requires explicit
`--source-url`, `--target-url`, and `--manifest` arguments. There is no
`DATABASE_URL`/Thor/config/environment fallback for either endpoint. Supported
drivers are `sqlite+aiosqlite` and `postgresql+asyncpg`. The identity image includes
both drivers and the Commerce credential helper. Run the Commerce identity
schema migration separately before inspection/copy; adoption does not create,
stamp, downgrade, delete, or update source schema/data.

Example manifest shape (IDs are supplied by the deployment owner):

```json
{
  "version": 1,
  "tenant_ids": ["canonical-self-tenant-id", "seller-tenant-id"],
  "seller_tenant_ids": ["seller-tenant-id"],
  "tenant_kinds": {
    "canonical-self-tenant-id": "self_operated",
    "seller-tenant-id": "merchant"
  },
  "commerce_admin_user_ids": ["explicit-commerce-manager-user-id"]
}
```

Run `inspect` with the explicit endpoints. Reconcile the selected Commerce IDs,
seller IDs, classifications, and explicit administrator grants, then add the
receipt's `source_fingerprint` and `manifest_fingerprint` under a `reconciliation`
object. `copy` and `verify` require both fingerprints to match current data and
selection. Source changes or altered grants require a new inspection/reconciliation.
Receipts include counts, scoped IDs, and opaque aggregate fingerprints; they
contain no emails, password hashes, OAuth subject values, session/token values,
tenant settings, or per-credential digests. Duplicate manifest keys/IDs, invalid
credentials/metadata, stale reconciliation, and database errors fail closed with
sanitized errors.

```text
python -m MAPstore.identity.migrate inspect --source-url EXPLICIT_SOURCE --target-url EXPLICIT_TARGET --manifest MANIFEST_PATH
python -m MAPstore.identity.migrate copy --source-url EXPLICIT_SOURCE --target-url EXPLICIT_TARGET --manifest RECONCILED_MANIFEST_PATH
python -m MAPstore.identity.migrate copy --apply --source-url EXPLICIT_SOURCE --target-url EXPLICIT_TARGET --manifest RECONCILED_MANIFEST_PATH
python -m MAPstore.identity.migrate verify --source-url EXPLICIT_SOURCE --target-url EXPLICIT_TARGET --manifest RECONCILED_MANIFEST_PATH
```

Copy is a dry run unless `--apply` is present. IDs, disabled timestamps, member
roles, creation timestamps, and validated bcrypt/OAuth metadata are preserved.
Naive historical timestamps are interpreted as UTC. Emails are validated and
normalized; normalization collisions require reconciliation. Only member users
of selected tenants are copied; an admin ID must belong to those scoped users.
Source platform-admin flags grant nothing. Reflected source seller tenant IDs
within the selected scope must match the manifest when `seller_shops` exists.
Selected tenants require an explicit, matching source `commerce_kind`; no slug
inference is used. Unknown OAuth providers/invalid subjects or malformed hashes
are rejected, rather than converted to usable credentials.

The source uses SQLite query-only snapshots or PostgreSQL repeatable-read/read-only
transactions. Only whitelisted identity columns are selected. Sessions, token
tables, OAuth access/refresh tokens, and source tenant settings are not copied;
target settings start empty to keep source configuration/credentials separate.
Same-database aliases, orphans, ambiguous identities, conflicting primary IDs,
and unique-key collisions are rejected. Existing rows must match exactly; replay
is idempotent. Target copy, verification, and commit are atomic and serialized
with SQLite's write reservation or PostgreSQL identity-table locks.

## Verification and limits

Behavior tests are `MAPstore/tests/test_commerce_identity_migration.py` and
`MAPstore/tests/test_commerce_identity_owner_api.py`, executed with
`.venv-test/bin/pytest --no-cov`. Existing identity API/storage/token tests are
regression checks. The migration suite includes an optional fresh PostgreSQL 15
cluster using `/opt/homebrew/opt/postgresql@15/bin`, a private temporary directory,
Unix sockets only, and no existing database URL. It verifies owner Alembic drift,
copy/replay/verify, source read-only transactions, database aliases, and management
audit rollback. PostgreSQL shared memory requires execution outside the filesystem
sandbox. If binaries are unavailable, that optional test explicitly skips.

No real historical source path, production migration, live DB writes, image
rollout, gateway cutover, or Catalog shop mutation is implied by fixture tests.
