# Registered signal and outcome HTTP connectors

Thor resolves the decision's `tenant_id`, `env`, and `application_id` against its
existing control-plane `Application`, `Capability`, `AgentBinding`, `DataSource`,
`Connector`, and `AccessPolicy` records. Every observation page and every outcome
delivery loads the live records and checks the real policy checker, including
revocation and expiry, regardless of `THOR_CONTROL_PLANE_POLICY_ENABLED`.
No Commerce Python implementation, ORM, session, or credential store is imported.

The Agent lifespan starts registered signal consumption when
`THOR_SIGNAL_CONNECTORS_ENABLED=true`; its five-second loop discovers registrations
in `THOR_AGENT_ENV`. The existing `OUTCOME_SETTLER_ENABLED` flag and
`OUTCOME_SETTLER_INTERVAL_SEC` control the outcome loop, now also wired into the
Agent lifespan. Shutdown cancels and joins both workers. The scheduled settlement
registration remains available. Concurrent polls are fenced by the durable cursor
and source-ID uniqueness; conflicting pages retry from committed state.

## Parent integration required

Root README, configuration, deployment, credentials, model aggregation, and
migrations belong to the parent task. This scoped implementation does not edit
them, run live database writes, or regenerate baselines.

1. Import `thor.domain.connector_models` in the authoritative Thor model
   aggregation used by migration/metadata loading. Register
   `thor_connector_checkpoints` and `thor_signal_observations` as **PLATFORM**
   tables in Thor's table ownership mapping. Add an incremental migration with
   the columns, scoped unique constraints, checks, rolling-window index, and
   tenant RLS declared in that module. Existing control-plane registry records
   stay in **AGENT_CONTROL**. Do not include either table in Commerce migrations.
2. Supply independent Thor `DATABASE_URL` / `AGENT_CONTROL_DATABASE_URL` and
   Commerce owner URLs. Observations run in **ERP's** registered `connector_api`
   router, using ERP's own session for `erp_outbox_events`. Catalog has no ERP
   session or ORM import for signals; its legacy published-events endpoint
   proxies an intra-Commerce HTTP DTO. Neither app needs the other's DB credentials.
3. Register one active binding chain for each application's observation
   operation `signals.observe.v1`: capability access `read`, source access
   `read_only`, protocol `http_api`, and schema allowlist containing
   `signals.v1`. Connector and source endpoints must match and name the owner
   base URL (for the supplied route, `/internal/erp/events`). Production requires
   HTTPS; simulation accepts HTTP or HTTPS. Userinfo, queries, fragments, path
   traversal, and credentials in URLs are rejected. An ambiguous binding fails
   closed. Source/endpoint changes require explicit, scoped replay planning.
4. For outcome delivery, register a separate `outcomes.deliver.v1` write
   capability, a `read_write` source allowing `outcomes.v1`, and the selected
   application's ERP owner base URL, normally `/internal/erp/events`. Its DTO
   is the existing frozen `decision.settled` envelope and payload; POST suffix
   is `/decision-settled`, with `Idempotency-Key` preserved on every retry.
   ERP now authenticates the dedicated connector credential and all exact scope
   headers before enqueueing its durable outbox. Only `/decision-settled` uses
   this gate; other internal endpoints retain their existing verifier. No
   global/internal-token or registered generic-service-token bypass is provided.
5. Each binding's active allow policy must contain all four runtime selectors:
   `connector_id:<registered-id>`, `data_source_id:<registered-source>`,
   `endpoint:<exact-owner-base-url>`, and `operation:<versioned-operation>`.
   Match the operation scope, application, tenant, and environment. An expired,
   denied, approval-required-but-unverified, revoked, or missing policy leaves
   observations unavailable.
6. Provision a separate opaque `env://NAME` or `file://NAME` **connector**
   `secret_ref` using Thor's existing configured secret resolver. Safe file
   references are basenames, not paths. Service secrets must be 32–512
   non-whitespace characters; JWTs and global `INTERNAL_TOKEN` references or
   values are rejected. The client never forwards user authorization or cookies.
   HTTP headers are `X-Connector-Id`, `X-Connector-Token`, `X-Tenant-Id`,
   `X-Environment`, `X-Application-Id`, and `X-Connector-Schema: 1`.
7. Commerce's `COMMERCE_SIGNAL_CONNECTORS` is a JSON map of connector IDs to
   `{tenant_id, env, application_id, source_id, schema_version: 1, secret_ref}`.
   The owner secret reference must be `env://COMMERCE_SIGNAL_<NAME>` or
   `env://COMMERCE_CONNECTOR_<NAME>` with the corresponding dedicated service
   secret provisioned independently. No inline secret belongs in this JSON.
   The owner reloads grants and secret values on every read. Enable the Thor
   worker only after its tables, registry chains, and owner grants exist.
8. `COMMERCE_OUTCOME_CONNECTORS` maps connector IDs to
   `{tenant_id, env, application_id, schema_version: 1, secret_ref}`. Use
   `env://COMMERCE_OUTCOME_<NAME>` or `env://COMMERCE_CONNECTOR_<NAME>` with a
   dedicated opaque secret, not inline/global credentials. All six connector
   headers are mandatory and duplicates are rejected for both operations;
   outcomes also require one exact `Idempotency-Key` matching the envelope.
   Identical retries return the same durable event ID; changed payload or app
   scope under an existing tenant/key returns 409. ERP stores authenticated
   `outcome_provenance` alongside the unchanged frozen H2 fields.
9. `COMMERCE_SIGNAL_PROVENANCE` is the explicit owner map
   `{tenant_id: {schema_version: 1, tenant_id, env, application_id}}`.
   `shop_erp.events.enqueue_event` stamps only new supported events from this
   map, never caller claims. `load_signal_provenance_mapper(mapping)` validates
   the entire opted-in map early and can be injected into the producer;
   ERP startup validates it before workers/registry IO. Missing tenant mapping
   leaves events unstamped and observations unavailable, including empty sources.
   No environment/app is inferred, and replay never relabels historical rows.
   Historical data remediation remains a separate owner decision.
   Native `erp` and packaged `shop-erp` roles both avoid legacy Agent dispatch
   when publishing the ERP outbox; registered HTTP/event interop remains the boundary.

## Observation protocol and durability

`POST /internal/erp/events/signals/observations/v1` accepts
`{schema_version: 1, tenant_id, env, application_id, source_id,
after_published_at, after_id, limit}`. Cursor timestamp and ID are supplied
together; timestamps include a timezone. Maximum page size is 500. Each response
contains the same scope, `observed_at`, value-only `events`, `has_more`,
`next_published_at`, and `next_id`. Events declare their schema/scope, stable `id`,
`occurred_at`, `published_at`, allowlisted `event_type`, and minimal payload.
An empty page preserves the cursor. Pages are ordered by `(published_at, id)`.
The owner reads only published events in the authorized tenant/environment/app.
Malformed supported events in the recent seven-day window block readiness,
including missing provenance; missing evidence cannot become a zero.

Thor streams at most 1 MiB per response, with a maximum 30-second HTTP timeout,
no redirects, and no ambient HTTP proxy/credential forwarding. A poll drains at
most eight pages; a larger replay remains pending and resumes next tick. Every
page validates scope, schema, event payloads, ordering, and its exact checkpoint
before any write. Observations and cursor commit in one Thor transaction. Source
IDs are unique per tenant/environment/application/source; exact replay is
idempotent and changed content under an existing source ID is rejected. Owner
identity is pinned in the checkpoint; credential rotation alone preserves it.

Rolling values use the **occurrence** timestamp, including during backlog replay:
`commerce.order.refunded_cents` sums the latest cumulative refund per order in
seven days; `commerce.order.cancel_count` and `commerce.pricing.change_count`
count events in one day. A complete, fresh authoritative empty source can report
zero. An incomplete replay, unavailable registry/HTTP/database, stale watermark
(over two minutes), unknown metric, or missing registration raises a pending
condition. Settlement does not exhaust a retry budget into an invented outcome.

Only these three application-level aggregates are supported. Entity-specific
attribution and historical snapshots at an earlier settlement time are not
implemented. Durable narrow event history is currently retained; the parent
must account for retention/storage growth without deleting replay identities.
Paging assumes immutable source IDs and a stable publication cursor; the owner
must preserve publication history and avoid inserting newly visible events
behind a previously issued cursor. Production TLS and deployed receiver
authentication remain unverified by the local tests.

## Verification

Unit tests use real file-backed SQLite state and bounded HTTP fixtures;
Commerce API tests exercise its real FastAPI routes and own SQLite ORM state.
The subprocess ASGI integration test transmits HTTP bytes to the real ERP routes,
producer and outbox without importing Commerce Python into Thor. It covers
actual settlement, durable relay, restart, exact retry, and payload conflict.
Restart, replay, cumulative refunds, concurrent consumers, atomic rollback,
existing session transactions, registration/policy revocation, scope/schema,
unsafe URLs, global/user credentials, response bounds, pending decisions,
lifecycle cancellation, and durable outcome relay retry are covered.

```sh
.venv-test/bin/pytest --no-cov thor/tests/test_registered_signal_connector.py thor/tests/test_signal_connector_http_integration.py thor/tests/test_outcome_binding_gap.py MAPstore/tests/test_signal_connector_observation_api.py MAPstore/tests/test_signal_connector_provenance.py MAPstore/tests/test_outcome_connector_receiver.py MAPstore/tests/test_catalog_published_events.py
```

The independent root `tests/test_registered_signal_real_http.py` reuses the
parent's `integration.six_blocks.live_fixture.live_commerce` private PG/Redis
cluster and native ERP uvicorn HTTP process. It does not create schema, replace
HTTP, simulate upstream publication, or change a running owner's environment.
Before spawning ERP, the parent fixture must provision the JSON and random
secret env values returned by `registered_connector_owner_env(signal_secret,
outcome_secret)` in that test module (use two distinct random opaque secrets).
Scope/IDs are fixed there; its `sim` scope
permits native loopback HTTP without weakening the production HTTPS gate.
The fixture supplies `env`, `urls['erp']`, `admin_urls['thor']`,
`admin_urls['erp']`, and `directory`. An optional `admin_urls['agent_control']`
selects a separate control DB; otherwise the test explicitly uses Thor's private
DB for both Thor-only logical authorities, never the ERP DB.

```sh
.venv-test/bin/pytest --no-cov tests/test_registered_signal_real_http.py
```

Scoped verification on 2026-09-28: the first command above passed **143 tests**;
the owner-boundary command below passed **12 tests**. The native PG/HTTP command
was actually invoked against the disposable parent fixture, but fixture setup
failed before HTTP startup at the Catalog/Support release gate (immutable audit
trigger validation and unowned `alembic_version`). No gate was bypassed. Its
bridge assertions are not yet verified; pre-spawn connector grants are also
required. Root README synchronization and full native/production verification
remain parent-owned.

```sh
.venv-test/bin/pytest --no-cov thor/tests/test_thor_db_owner_boundary.py MAPstore/tests/test_commerce_orm_boundary.py tests/test_cross_app_schema_ownership.py
```

Continuation paths: `MAPstore/services/shop_erp/{connector_api.py,events.py,
events_internal_api.py,main.py}`; `MAPstore/services/shop_catalog/{signal_events.py,
internal_api.py}`; `thor/connectors/{bridge.py,README.md}`;
`thor/intelligence/outcome/settler.py`; `thor/tests/{test_registered_signal_connector.py,
test_signal_connector_http_integration.py}`; `MAPstore/tests/{signal_connector_asgi_owner.py,
test_signal_connector_observation_api.py,test_signal_connector_provenance.py,
test_outcome_connector_receiver.py,test_catalog_published_events.py}`;
`tests/test_registered_signal_real_http.py`. Other dirty changes are retained.
