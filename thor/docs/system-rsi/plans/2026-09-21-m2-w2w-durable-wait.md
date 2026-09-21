# M2 W2W Durable Wait Implementation Plan

> Follow strict red-green-refactor. Keep each batch independently verifiable and update `thor/README.md` with every code/config/migration change.

**Goal:** Replace synchronous W2W polling with a durable wait/result/resume lifecycle that releases Worker capacity and recovers from crashes or missed wakeups.

**Architecture:** Add a PLATFORM-owned ExecutionWait authority record. Extend WorkflowRun and the existing dispatch outbox with generation-aware resume delivery. WorkflowEngine suspends at waiting nodes, terminal child commits settle waits, and a bounded recovery job reconstructs missing wakeups from database facts.

## Task 1: Freeze schema and migration contract

**Files:**

- Create `backend/tests/test_execution_wait_migration_0213.py`
- Create `thor/alembic/versions/20260921_0213_execution_waits.py`
- Create `thor/domain/execution_wait_models.py`
- Modify `thor/domain/__init__.py`
- Modify `thor/domain/models.py`
- Modify `thor_platform/db_bindings.py`
- Modify migration scan/T17 gate tests and script
- Modify `thor/README.md`

1. Write failing tests for ExecutionWait columns/checks/uniques/indexes, generation columns, and 0212↔0213 round trip.
2. Run the focused tests and preserve the expected red output.
3. Add ORM and migration with explicit ownership markers and fail-closed downgrade.
4. Advance the single migration head to 0213 and rerun schema/revision tests.

## Task 2: Make dispatch generation-aware

**Files:**

- Modify `backend/tests/test_queue_reliability.py`
- Modify `backend/tests/test_execution_dispatch_outbox.py`
- Modify `thor/scheduling/queue.py`
- Modify `thor/execution/dispatch_outbox.py`
- Modify `thor/execution/worker.py`
- Modify `thor/execution/runner.py`
- Modify `thor/README.md`

1. Write failing tests proving generations use distinct Redis markers, worker completion atomically removes only its own delivery and marker, outbox uniqueness includes generation, and stale/waiting outcomes are acknowledged.
2. Add `dispatch_generation` to queue payload/marker/outbox claims and service lookup.
3. Add `WAITING` and `STALE` handled outcomes and pass queue generation into WorkflowEngine.
4. Rerun queue/outbox/worker regression tests.

## Task 3: Persist wait creation and result settlement

**Files:**

- Create `backend/tests/test_execution_waits.py`
- Create `thor/execution/waits.py`
- Modify `thor/execution/workflow.py`
- Modify `thor/README.md`

1. Write failing service tests for atomic creation, duplicate prevention, child-first settlement, duplicate settlement, timeout and parent wake intent.
2. Implement tenant/execution/invocation validation and immutable result settlement.
3. Make WorkflowEngine.start create a wait in the child transaction only for `wait=true` W2W calls.
4. Settle related waits whenever a child WorkflowRun commits a terminal state.
5. Rerun service and existing W2W lineage/async tests.

## Task 4: Suspend and resume the parent graph

**Files:**

- Modify `backend/tests/test_workflow.py`
- Modify `backend/tests/test_queue_reliability.py`
- Modify `thor/execution/workflow.py`
- Modify `thor/execution/worker.py`
- Modify `thor/README.md`

1. Replace old synchronous test assumptions with failing tests for `waiting_children`, released Worker, no duplicate child, result resume, failure resume, and stale generation.
2. Add an internal waiting control-flow exception that is not treated as node failure.
3. Persist parent node/run waiting state, increment generation, enqueue ready wakeups, and return `waiting`.
4. On resume, consume the wait result into the original node and continue the graph.
5. Rerun Workflow, W2W lineage, map/loop and Worker regressions.

## Task 5: Recovery scanner and evidence

**Files:**

- Modify `backend/tests/test_execution_waits.py`
- Modify `backend/tests/test_execution_dispatch_outbox.py`
- Modify `thor/scheduling/dispatch_outbox_job.py`
- Modify `thor/docs/system-rsi/{README.md,delivery-roadmap.md,task_plan.md,progress.md,findings.md}`
- Modify `thor/README.md`

1. Write failing tests for terminal-child recovery, missed ready wakeup, expired wait and bounded tick failure containment.
2. Add a bounded DB recovery scan before outbox drain.
3. Correct the stale roadmap statement that W2W lacks an outbox.
4. Run focused tests, compileall, migration scanner, `git diff --check`, and PostgreSQL T17 only if the isolated local database is reachable.
5. Record verified evidence and remaining M2 gaps without claiming complete M2 or production rollout.
