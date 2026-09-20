# T10 storefront scheduling backend closeout (2026-09-11)

## Scope

This closeout covers only the ERP-owned storefront publishing and scheduling
backend, its SQLite/PostgreSQL tests, and the documentation needed to describe
the result. ERP remains a desktop web product; Shopfront mobile behavior is not
part of this backend change. No production deployment or real payment was
performed.

## Change

`MAPstore/services/shop_erp/storefront_publishing.py` now treats a repeated
schedule request as idempotent through a versioned canonical operation key
covering tenant, page, resolved target release revision, expected current
published revision, publish time, and the complete restore relationship. The
database unique constraint is the final concurrency gate. Inserts run inside a
savepoint; an `IntegrityError` caused by a competing worker is followed by a
safe read of the committed row, never an unhandled 500. The key is resolved
from the next immutable release revision for draft requests, so a retry naming
that generated release converges too. The existing page lock remains useful for
same-page ordering, while the conditional schedule-state write prevents a
concurrent worker from executing a task twice on SQLite.

An idempotent retry returns the original schedule and explicitly linked restore
schedule. It does not create another immutable release or another schedule. The
main schedule and restore child each have a distinct stable operation key; the
child is inserted through the same savepoint/re-read gate. Different tenants or
different publish/restore semantics produce different keys and cannot be
silently merged. Migration `0205` backfills pre-key rows as `legacy:<row id>`
without guessing semantic equivalence, then adds the unique constraint while
remaining compatible with the current single `0204` parent.
Cancelled schedules remain retryable as a new explicit submission. The change
does not add a migration or alter the schedule schema.

The existing guards remain authoritative:

- Scheduled rows retain the expected published revision and immutable target release.
- A stale/current mismatch returns HTTP 409 and records `conflict` with `conflict_reason` and `executed_at`.
- A restore task executes only when its same-tenant, same-page parent executed and the expected published revision still matches; later manual publication therefore wins.
- All reads and writes scope tenant and page ownership; cross-tenant access remains not-found/forbidden through the existing service boundary.
- Release history is append-only at the service boundary; restore creates a new release revision and never edits the source snapshot.

## Tests

Final local runs after the operation-key gate:

```text
SQLite:       19 passed
PostgreSQL:    9 passed
Revision scan: 6 passed
T16 rerun:     2 passed
```

SQLite command:

```sh
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_storefront_schedules.py backend/tests/test_storefront_publishing.py
```

PostgreSQL command, using a random schema on the local disposable database:

```sh
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' backend/tests/test_storefront_schedules_postgres.py backend/tests/test_t10_storefront_publish_gate_postgres.py backend/tests/test_t10_storefront_read_consistency_postgres.py
```

The new assertions are:

- SQLite: repeated draft schedule with an activity-end restore returns the same parent/child IDs and leaves release and schedule counts unchanged.
- PostgreSQL: repeated draft schedule leaves two releases (initial plus scheduled), one schedule, concurrent double-worker creation converges to one schedule, cross-worker retries converge to the same result, and simultaneous main/restore retries leave exactly one parent plus one child.
- Migration scan: `0205` is the only head after `0204`.
- SQLite migration contract: legacy rows are backfilled as `legacy:<row id>`,
  repeated upgrade is safe, and duplicate operation keys are rejected.
- Existing PostgreSQL cases continue to cover cancel/worker races, release and market/resource/schema gates, atomic published reads, stale restore 409, and no pointer/release side effect on conflict.

## Failure history retained

- The first post-change SQLite run was `15 passed, 2 failed`: two older publishing tests used a page without a published storefront site. The test-only fixture was corrected to create the real tenant-owned site; no business fallback was added.
- The first PostgreSQL run inside the default sandbox produced setup `PermissionError` failures while connecting to `127.0.0.1:55439`; this was an environment restriction, not a business assertion. The authorized local PostgreSQL rerun completed.
- The first authorized PostgreSQL rerun was `1 failed, 5 passed` because an existing test still expected the pre-fix duplicate-schedule behavior (`conflict` plus `executed`). The test now asserts the intended idempotent contract; the final run is `6 passed`.
- The operation-key follow-up adds a real PostgreSQL double-worker create,
  cross-worker retry, and simultaneous parent/restore retry. The combined T10
  PostgreSQL run is now `9 passed`; the combined SQLite schedules/publishing
  run is `19 passed`. The revision scan is `6 passed` with `0205` as the only
  head. Existing deprecation warnings remain non-business warnings.
- Earlier T10 history remains unchanged: the initial release-diff process exited 1 before the later `9/9` real browser closeout, and the initial SQLite DDL compatibility case failed before the schema runner fix. Those records are not deleted or reclassified.

## Files changed

- `MAPstore/services/shop_erp/storefront_publishing.py`
- `backend/tests/test_storefront_schedules.py`
- `backend/tests/test_storefront_schedules_postgres.py`
- `backend/tests/test_storefront_publishing.py`
- `README.md`
- `docs/shop-development-t10-scheduling-idempotency-20260911.md`

## Evidence and limits

Existing T10 evidence remains available at `/private/tmp/map-t10-release-history-20260911/evidence.json` and `/private/tmp/map-t10-storefront-publish-gate/evidence.json`. The final database commands above use isolated SQLite files or random PostgreSQL schemas and produce no production writes. No production cache/CDN, deployment, production rollback, payment, carrier callback, or production RLS claim is made by this closeout.
