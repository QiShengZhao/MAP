# T15 ERP Outbox Dispatcher

## Scope

This change adds a runnable dispatcher and worker for the existing
`erp_t15_signal_outbox` table. It does not change the ORM model, migration,
signal emitter, database-binding registry, README, external alert provider, or
deployment configuration.

## Runtime contract

- Claims are short transactions. PostgreSQL uses `FOR UPDATE SKIP LOCKED`;
  SQLite uses `BEGIN IMMEDIATE` as a compatible test lock.
- A claimed row becomes `processing`, records `locked_at`, and increments
  `attempts` before the adapter call. The adapter call occurs after commit.
- A stale lease is recoverable. A stale row that has already consumed the last
  attempt becomes `dead` without another delivery attempt.
- Adapter failures clear the lease, return the row to `pending`, and schedule
  exponential backoff. The final failed attempt becomes `dead`.
- Success clears the lease and sets `dispatch_state=dispatched` plus
  `dispatched_at`.
- Every state transition and missing adapter condition emits a JSON log record.

## Adapter safety

`T15DispatchAdapter` is an explicit injected protocol. It requires
`adapter_name`, `environment`, `is_test_adapter`, and `dispatch(row)`. Test
adapters must use `environment="test"` and `is_test_adapter=True`.

The CLI has no default external adapter. Running it without an injected
production adapter logs `adapter_missing_fail_closed` and leaves all rows
`pending`; this is intentional and is not evidence of an external alert
integration.

## Entrypoints

One-shot CLI:

```bash
PYTHONPATH=backend python -m app.observability.t15_signal_worker --once
```

Long-running worker:

```bash
PYTHONPATH=backend python -m app.observability.t15_signal_worker
```

The worker handles SIGINT/SIGTERM through an asyncio stop event. Applications
that have an approved destination inject the adapter into
`run_t15_worker(session_factory, adapter=...)`.

## Evidence

The added test file covers missing-adapter fail-closed behavior, test-adapter
marking, SQLite concurrent claim safety, retry/dead transitions, and a real
PostgreSQL test that runs two workers against the same row and verifies retry,
dead, and lease recovery. The PostgreSQL test is skipped when
`T15_SIGNAL_OUTBOX_DATABASE_URL` is absent; a release report must record that
skip rather than treating it as a production integration.

## Executed evidence

On 2026-09-12, the complete added test file was run against the local real
PostgreSQL instance with a random temporary schema:

```text
4 passed, 38 warnings
```

The PostgreSQL assertions verified one delivery across two concurrent workers,
failure retry followed by `dead` at the configured maximum, and recovery of an
expired lease. The temporary schema was removed during test cleanup. The CLI
entrypoint was also invoked with `--help` successfully. No external alert
provider, mock network route, deployment, payment, or refund was used.
