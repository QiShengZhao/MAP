# Storefront scheduling PostgreSQL regression scope

Date: 2026-09-10

This narrow regression suite covers the ERP desktop storefront editor's server-side
publication scheduler. It does not add a mobile ERP product; the storefront page
it publishes remains available to Shopfront desktop and mobile browsers.

## Database isolation

`backend/tests/test_storefront_schedules_postgres.py` requires
`COMMERCE_RECEIPT_TEST_URL` to name a local PostgreSQL `postgres` maintenance
database. Each test creates a random `storefront_schedule_*` schema, applies the
existing additive storefront migrations `0193` and `0196` twice, and drops only
that schema at teardown. It neither drops databases nor clears existing schemas.

## Regression assertions

- Two schedule rows pointing at the same immutable release are processed by two
  independent PostgreSQL sessions. Exactly one execution moves the published
  pointer; the duplicate becomes a revision conflict and no additional release
  snapshot is created.
- A committed human publication is followed by a concurrent cancellation and due
  worker invocation on the stale schedule. The worker cannot overwrite the
  human-owned published revision; the schedule is cancelled or conflicts on its
  stale expected revision.

The suite calls the production scheduling service and relies on PostgreSQL row
locking (`FOR UPDATE SKIP LOCKED`), not SQLite behavior or mocks.

## Reproduction

From the repository root, point the URL at a disposable local PostgreSQL 15
instance, then run:

```sh
COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres \
PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest \
  backend/tests/test_storefront_schedules_postgres.py -o addopts='' -q --disable-warnings
```

Environment status: the primary agent verified `/opt/homebrew/opt/postgresql@15/bin/pg_ctl`,
started the existing isolated data directory `/tmp/map-merchant-rls-qDGJv4/data`,
and confirmed the local PostgreSQL 15 instance accepts the `map_test` user on
`127.0.0.1:55439`. The primary agent owns the currently running directed test;
this scope does not start, stop, initialize, clear, or otherwise alter that
instance outside its randomly created test schema.

## First PostgreSQL run status

The first real PostgreSQL run had two failures, so this suite is not yet an
acceptance pass. In both cases the worker outcome assertions for `executed` and
`conflicted` had already passed. The failures occurred afterwards because the
fixture rolls its read session back on exit and the test accessed ORM entities
outside that session; SQLAlchemy then raised `DetachedInstanceError` at lines
134 and 170 while loading expired attributes.

The contained repair is to read the required scalar page/schedule/release values
and perform their assertions while the read session is still open, or copy those
scalars into local snapshots before leaving the session. Preserve the fixture's
rollback behavior and every existing concurrent worker assertion. The test file
is intentionally unchanged pending explicit approval to make that repair.
