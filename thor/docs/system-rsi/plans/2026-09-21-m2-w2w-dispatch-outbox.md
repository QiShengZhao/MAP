# M2 Workflow-to-Workflow Dispatch Outbox Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Atomically persist every new WorkflowRun together with a tenant-scoped dispatch intent, then relay that intent to the existing Redis queue without duplicate child execution.

**Architecture:** Add a PLATFORM-owned `ExecutionDispatchOutbox` row keyed uniquely by local execution. `WorkflowEngine.start` writes the WorkflowRun, its Invocation, node rows, and one pending outbox row before the commit; it then performs a best-effort relay after commit for low latency. The relay claims committed rows, calls the existing idempotent `RunQueue.enqueue`, and records delivery or a retryable error. A scheduler job drains rows left by crashes or Redis outages. The existing WorkflowRun status remains the state authority; this outbox represents delivery intent only.

**Tech Stack:** Python 3.11, SQLAlchemy async ORM, Alembic, Redis Streams/Lua idempotency marker, existing scheduler registry, pytest/SQLite.

**Scope boundary:** Cover only `workflow_run` dispatches in this slice. The outbox schema can name the general execution kind, but no Agent Run producer is migrated yet. This is not a durable parent wait/result contract: parent polling, cancellation, budgets, cross-kind calls, child retries, and recovery of a parent paused on a child remain separate M2 work.

---

## Fixed contract

One `ExecutionDispatchOutbox` row means one local execution needs one delivery to `RunQueue`. It contains immutable queue payload facts (tenant ID, execution kind, execution ID, invocation ID, application ID, and resume flag) plus mutable relay state:

```python
status: Literal["pending", "dispatching", "dispatched", "dead"]
attempts: int
available_at: datetime
locked_at: datetime | None
lock_token: str
dispatched_at: datetime | None
last_error: str
```

The database uniqueness contract is `(tenant_id, execution_kind, execution_id)`. A row is committed before any Redis call. A relay may publish the same execution more than once after a process crash, but Redis uses the existing run dispatch key and stream Lua script to accept at most one outstanding entry. A relay treats an existing Redis marker as delivery success; a Redis exception leaves the row pending with bounded retry metadata. No handler success is inferred from the outbox state.

## File map

| File | Responsibility |
| --- | --- |
| `thor/domain/models.py` | Defines the PLATFORM execution dispatch outbox model and uniqueness/index contracts. |
| `thor_platform/db_bindings.py` | Binds the new table to PLATFORM. |
| `thor/alembic/versions/20260921_0212_execution_dispatch_outbox.py` | Adds/downgrades the schema with explicit ownership marker and constraints. |
| `thor/execution/dispatch_outbox.py` | Enqueues a committed intent, claims due rows, publishes through RunQueue, and records retry/dispatched state. |
| `thor/execution/workflow.py` | Writes a WorkflowRun dispatch intent in the same transaction and requests post-commit best-effort relay. |
| `thor/scheduling/dispatch_outbox_job.py` and `thor/scheduling/job_modules.py` | Register a bounded periodic outbox drain through the existing scheduler extension point. |
| `backend/tests/test_execution_dispatch_outbox.py` | Tests atomic enqueue facts, idempotency, duplicate Redis-marker success, and Redis failure retry. |
| `backend/tests/test_dispatch_outbox_migration_0212.py` | Tests direct 0212 schema upgrade/downgrade invariants. |
| `backend/tests/test_workflow.py` | Verifies WorkflowEngine.start persists the outbox intent and keeps queue behavior compatible. |
| `backend/tests/test_alembic_revision_scan.py` and `thor/scripts/t17_migration_release_gate.py` | Advance head/tail migration assertions to 0212. |
| `thor/README.md` and `thor/docs/system-rsi/*.md` | Record only the verified W2W durable-dispatch slice. |

### Task 1: Red outbox migration and model tests

**Files:**
- Create: `backend/tests/test_dispatch_outbox_migration_0212.py`
- Create: `thor/alembic/versions/20260921_0212_execution_dispatch_outbox.py`
- Modify: `thor/domain/models.py`
- Modify: `thor_platform/db_bindings.py`

- [x] **Step 1: Write the failing direct-migration test**

Build only the 0211 prerequisite tables needed by the migration, invoke `upgrade()`, and assert the table has all fields plus one unique execution index:

```python
columns = {c["name"] for c in inspect(engine).get_columns(
    "execution_dispatch_outbox")}
assert {"id", "tenant_id", "invocation_id", "execution_kind",
        "execution_id", "application_id", "resume", "status", "attempts",
        "available_at", "locked_at", "lock_token", "dispatched_at",
        "last_error", "created_at", "updated_at"} <= columns
unique = inspect(engine).get_unique_constraints("execution_dispatch_outbox")
assert any(set(c["column_names"]) ==
           {"tenant_id", "execution_kind", "execution_id"} for c in unique)
```

- [x] **Step 2: Run the test before migration 0212 exists**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_dispatch_outbox_migration_0212.py -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because migration 0212 and its table do not exist.

- [x] **Step 3: Add the model and additive migration**

Use default `pending` state, default attempt count 0, default timestamps, check constraints for `workflow_run`/`run` and relay states, a due index over `status, available_at, created_at`, and the unique execution constraint. Follow 0211’s ownership-marker pattern: pre-existing unmarked objects must not be silently removed by downgrade.

- [x] **Step 4: Re-run direct migration tests**

Expected: PASS including round-trip downgrade assertions.

### Task 2: Red relay-service contracts

**Files:**
- Create: `thor/execution/dispatch_outbox.py`
- Create: `backend/tests/test_execution_dispatch_outbox.py`

- [x] **Step 1: Add failing enqueue and relay tests**

Use a SQLite session fixture and monkeypatch `RunQueue.enqueue`. Cover:

```python
row = await ExecutionDispatchOutboxService.enqueue_workflow(
    db, run=workflow_run, invocation=invocation)
assert row.status == "pending"
assert row.execution_kind == "workflow_run"
assert row.execution_id == workflow_run.id

await db.commit()
assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
assert sent == [(tenant_id, workflow_run.id, "workflow")]
assert row.status == "dispatched"
```

Also assert a second enqueue for the same execution returns the existing row; a `False` queue return caused by an existing Redis marker records `dispatched`; and a raised Redis error increments attempts, returns the row to `pending` with a future available_at, and retains only an allowlisted error code.

- [x] **Step 2: Run relay tests before implementation**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_execution_dispatch_outbox.py -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because the service and relay do not exist.

- [x] **Step 3: Implement a claim-then-publish relay**

Define `enqueue_workflow(db, *, run, invocation)` which validates exact tenant/invocation/execution identity, checks for a duplicate row, and adds a pending row without committing. Define `dispatch_due(limit=32)` using a service session: atomically claim due pending or expired dispatching rows, commit the short claim, call `RunQueue.enqueue` outside the transaction, then conditionally record dispatched/retry using the lease token. SQLite claims use `BEGIN IMMEDIATE`; PostgreSQL claims use `FOR UPDATE SKIP LOCKED`. Retry errors record only `queue_unavailable` and a generated diagnostic ID, never raw Redis exception text.

- [x] **Step 4: Re-run relay tests**

Expected: PASS.

### Task 3: Make WorkflowRun creation atomic with dispatch intent

**Files:**
- Modify: `thor/execution/workflow.py`
- Modify: `backend/tests/test_workflow.py`

- [x] **Step 1: Write the failing Workflow start test**

After `WorkflowEngine.start`, assert one `ExecutionDispatchOutbox` row with the created run ID and Invocation ID exists even when `RunQueue.enqueue` raises. Assert the returned WorkflowRun remains `queued`; dispatch failure must not erase the committed execution identity.

- [x] **Step 2: Run the test before integration**

Run its exact pytest node. Expected: FAIL because start sends directly to Redis and writes no durable intent.

- [x] **Step 3: Replace direct enqueue with commit then best-effort relay**

Before the existing `db.commit()` in `WorkflowEngine.start`, call `enqueue_workflow`. After commit, call `dispatch_due(limit=1, execution_id=run.id)` in a narrow try/except that logs but never changes the queued run or deletes the outbox row. Remove the direct `RunQueue.enqueue` call. The relay service owns Redis publication, including for roots and children.

- [x] **Step 4: Re-run Workflow start, W2W lineage, and relay contracts**

Run targeted root, sync/async child, on-complete, outbox, and agent workflow-tool tests. Expected: all pass; a simulated queue failure leaves a pending persisted row.

### Task 4: Scheduler drain, migration gate, and truthful documentation

**Files:**
- Modify: `thor/scheduling/scheduler.py`
- Modify: `backend/tests/test_alembic_revision_scan.py`
- Modify: `thor/scripts/t17_migration_release_gate.py`
- Modify: `thor/README.md` and `thor/docs/system-rsi/*.md`

- [x] **Step 1: Register a bounded scheduler tick**

Add `dispatch_execution_outbox` that calls `ExecutionDispatchOutboxRelay.dispatch_due(limit=32)` and register it as an existing tick job. A single tick error logs and returns; it must not prevent other scheduler jobs from running.

- [x] **Step 2: Advance release-gate checks to 0212**

Add the head/parent/tail checks plus required table/column assertions, and update the static test expectations. Do not alter historical migration compatibility behavior.

- [x] **Step 3: Verify and document exactly**

Run compileall, direct migration tests, relay tests, Workflow/W2W tests, Agent-to-Workflow tests, migration scan, and `git diff --check`. State only that WorkflowRun dispatch intent is durable and best-effort relayed; do not call it durable waiting, exactly-once handler execution, or complete M2.

## Plan self-review

- The W2W producer transaction, relay idempotency, retry state, scheduler recovery, and 0212 migration chain each have a separate testable task.
- Redis publication can duplicate after a crash, but existing RunQueue Lua deduplication constrains outstanding queue delivery; handler execution semantics remain outside this plan.
- The design does not mutate existing Run/WorkflowRun lifecycle authority and explicitly preserves known M2 work: waits, results, cancellation, budgets, and three other directions.
