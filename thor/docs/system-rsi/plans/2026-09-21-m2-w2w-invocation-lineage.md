# M2 Workflow-to-Workflow Invocation Lineage Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every Workflow-to-Workflow child run inherit the exact parent Invocation lineage, without changing the existing WorkflowRun lifecycle authority.

**Architecture:** Extend `WorkflowEngine.start` with a complete optional parent Invocation contract. It creates a root Invocation only when all parent facts are absent; when all are supplied, it calls `InvocationService.create_child` in the same transaction that creates the child WorkflowRun. Existing synchronous polling and queue delivery remain unchanged in this small slice, so no outbox, durable wait, retry deduplication, or recovery claim is made.

**Tech Stack:** Python 3.11 runtime, SQLAlchemy async ORM, FastAPI-adjacent WorkflowEngine, Alembic migration 0211 schema, pytest/SQLite test fixtures.

**Scope boundary:** This is the first M2 execution edge only: Workflow node → Workflow and on-complete → Workflow. It does not create Agent→Agent, Agent→Workflow, Workflow→Agent, cross-process wait records, root budgets, cancellation propagation, frontend topology, or experience memory. `WorkflowRun` remains the status authority and its existing `parent_run_id`/`parent_node_id` remain compatibility fields rather than a replacement for Invocation lineage.

---

## Fixed contract

`WorkflowEngine.start` accepts three parent identity arguments and two immutable callsite fields:

```python
parent_invocation_id: str | None = None
parent_execution_kind: str | None = None
parent_execution_id: str | None = None
invocation_callsite_id: str = ""
invocation_iteration_path: str = ""
```

The parent arguments are all-or-nothing. If all are absent, start creates the same root Invocation as M0. If any is present, all three must be non-empty and `create_child` must validate the tenant plus exact parent execution kind and ID before a child row is added. Any partial or contradictory parent contract raises `WorkflowValidationError` before a `WorkflowRun` is created.

For a workflow node, the parent facts are the executing `WorkflowRun`: its Invocation ID, kind `workflow_run`, and ID. The child callsite is `workflow-node:{parent-workflow-id}:{node-instance-key}`; the node-instance key is also recorded as iteration path so loop instances remain distinguishable. For an on-complete trigger, callsite is `workflow-on-complete:{parent-workflow-id}` and iteration path is empty. The child inherits root ID, application ID, environment, and task revision from its parent; it never receives caller-supplied copies of those facts.

## File map

| File | Responsibility |
| --- | --- |
| `thor/execution/workflow.py` | Enforces the all-or-nothing parent contract, creates child Invocation records, and supplies W2W parent facts at workflow-node and on-complete callsites. |
| `backend/tests/test_workflow.py` | Extends the existing nested Workflow fixtures with persisted Invocation lineage and invalid-parent-contract assertions. |
| `thor/docs/system-rsi/{README.md,delivery-roadmap.md,progress.md,task_plan.md}` | Marks only the W2W Invocation lineage edge as implemented after verification. |

### Task 1: Red W2W lineage test

**Files:**
- Modify: `backend/tests/test_workflow.py`

- [x] **Step 1: Add a failing synchronous child-lineage assertion**

Add `ExecutionInvocation` to the test imports. In `test_engine_workflow_node_sync_subflow`, fetch the Invocation for both `run_a` and `rb` and assert:

```python
parent_invocation = await db.get(ExecutionInvocation, ra.invocation_id)
child_invocation = await db.get(ExecutionInvocation, rb.invocation_id)
assert child_invocation.parent_invocation_id == parent_invocation.id
assert child_invocation.root_invocation_id == parent_invocation.root_invocation_id
assert child_invocation.application_id == parent_invocation.application_id
assert child_invocation.environment == parent_invocation.environment
assert child_invocation.task_revision == parent_invocation.task_revision
assert child_invocation.callsite_id == f"workflow-node:{wf.id}:w1"
assert child_invocation.iteration_path == "w1"
```

- [x] **Step 2: Confirm the test fails under M0 behavior**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_workflow.py::test_engine_workflow_node_sync_subflow -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because M0 creates the child WorkflowRun with an independent root Invocation.

### Task 2: Fail-closed parent identity integration

**Files:**
- Modify: `thor/execution/workflow.py:636-703`
- Modify: `backend/tests/test_workflow.py`

- [x] **Step 1: Add a failing partial-contract test**

Add a direct `WorkflowEngine.start` test that passes only `parent_invocation_id` and asserts no child `WorkflowRun` was persisted:

```python
with pytest.raises(WorkflowValidationError, match="parent invocation"):
    await WorkflowEngine.start(
        db, tenant_id=TENANT, workflow=workflow,
        parent_invocation_id="missing-parent")
count = await db.scalar(select(func.count()).select_from(WorkflowRun))
assert count == 0
```

- [x] **Step 2: Confirm it fails before implementation**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_workflow.py::test_start_rejects_partial_parent_invocation_contract -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because `start` does not yet accept or validate parent Invocation facts.

- [x] **Step 3: Validate the contract before creating a WorkflowRun**

At the beginning of `WorkflowEngine.start`, derive one boolean for whether any parent field was supplied. Reject a partial set before constructing `WorkflowRun`:

```python
parent_values = (
    parent_invocation_id,
    parent_execution_kind,
    parent_execution_id,
)
has_parent = any(value is not None for value in parent_values)
if has_parent and not all(str(value or "").strip() for value in parent_values):
    raise WorkflowValidationError(
        "parent invocation contract requires id, execution kind, and execution id")
```

After flushing the new child run and calculating its definition digest, choose the ledger operation:

```python
if has_parent:
    invocation = await InvocationService.create_child(
        db,
        parent_invocation_id=str(parent_invocation_id),
        tenant_id=tenant_id,
        parent_execution_kind=str(parent_execution_kind),
        parent_execution_id=str(parent_execution_id),
        execution_kind="workflow_run",
        execution_id=run.id,
        target_kind="workflow",
        target_id=workflow.id,
        target_version="legacy:unversioned",
        definition_digest=f"sha256:{definition_digest}",
        callsite_id=invocation_callsite_id,
        iteration_path=invocation_iteration_path,
    )
else:
    invocation = await InvocationService.create_root(
        db,
        tenant_id=tenant_id,
        execution_kind="workflow_run",
        execution_id=run.id,
        application_id="",
        environment=settings.ENV,
        task_revision=0,
        target_kind="workflow",
        target_id=workflow.id,
        target_version="legacy:unversioned",
        definition_digest=f"sha256:{definition_digest}",
        callsite_id=invocation_callsite_id or f"workflow:{trigger}",
        iteration_path=invocation_iteration_path,
    )
run.invocation_id = invocation.id
```

- [x] **Step 4: Re-run both focused tests**

Run the commands from Tasks 1 and 2.

Expected: PASS.

### Task 3: Persist the parent boundary and attach W2W caller facts

**Files:**
- Modify: `thor/execution/workflow.py:2189-2311`
- Modify: `backend/tests/test_workflow.py`

- [x] **Step 1: Persist the parent node-start boundary before opening a child session**

`_run_workflow_node` runs inside the parent engine session, but its child `WorkflowEngine.start` deliberately opens a different session. The parent has already flushed the node's running state and emitted its node-start event. Commit those facts while holding the engine database lock before the child write begins:

```python
async with self._db_lock:
    await db.commit()
```

This prevents a SQLite single-writer lock in tests and makes the actual transaction boundary explicit in every backend. It does not provide an atomic parent/child outbox: a crash after this commit and before the child commit remains an M2 follow-up that must be handled by a durable dispatch record.

- [x] **Step 2: Pass the current parent Invocation into workflow-node starts**

Before opening the child session, require that the current run has an Invocation. Then supply the complete parent contract:

```python
if not run.invocation_id:
    raise WorkflowValidationError(
        f"workflow run {run.id} has no Invocation identity")

sub = await WorkflowEngine.start(
    sub_db, tenant_id=self.tenant_id, workflow=target,
    trigger="subworkflow", payload=payload,
    requested_by=run.requested_by or "",
    parent_run_id=self.run_id, parent_node_id=node_key, depth=depth,
    parent_invocation_id=run.invocation_id,
    parent_execution_kind="workflow_run",
    parent_execution_id=run.id,
    invocation_callsite_id=f"workflow-node:{run.workflow_id}:{node_key}",
    invocation_iteration_path=node_key,
)
```

- [x] **Step 3: Pass the same parent contract for on-complete triggers**

Inside `_trigger_on_complete`, fail closed for a missing parent Invocation and pass:

```python
parent_invocation_id=run.invocation_id,
parent_execution_kind="workflow_run",
parent_execution_id=run.id,
invocation_callsite_id=f"workflow-on-complete:{run.workflow_id}",
```

Do not pass a fake node ID for on-complete.

- [x] **Step 4: Add on-complete lineage assertions**

In `test_engine_on_complete_trigger`, load both Invocation rows and assert that the target run is a child of the completed source run, uses the source root ID, and records the `workflow-on-complete:{source-workflow-id}` callsite.

- [x] **Step 5: Run nested-workflow regressions**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_workflow.py::test_engine_workflow_node_sync_subflow backend/tests/test_workflow.py::test_engine_workflow_node_async_trigger backend/tests/test_workflow.py::test_engine_subflow_failure_propagates backend/tests/test_workflow.py::test_engine_on_complete_trigger backend/tests/test_workflow.py::test_engine_workflow_depth_limit -o addopts='' -p no:cacheprovider -q
```

Expected: PASS. The wait=False case must still enqueue exactly one child run and now link its Invocation; synchronous success/failure and depth behavior must remain unchanged.

### Task 4: M0/M2 regression, documentation, and static checks

**Files:**
- Modify: `thor/README.md`
- Modify: `thor/docs/system-rsi/README.md`
- Modify: `thor/docs/system-rsi/delivery-roadmap.md`
- Modify: `thor/docs/system-rsi/progress.md`
- Modify: `thor/docs/system-rsi/task_plan.md`

- [x] **Step 1: Add exact status wording after verified tests**

State that M2 has only the Workflow→Workflow Invocation lineage edge: nested workflow-node and on-complete child runs preserve a root/parent chain. Keep explicit statements that durable outbox/waits/recovery, idempotent child dispatch, budgets, cancellation, the other three invocation directions, experience memory, and frontend topology are not implemented.

- [x] **Step 2: Run focused M0/M2 tests and static gates**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m compileall -q thor/execution/workflow.py thor/execution/invocations.py
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_invocation_migration_0211.py backend/tests/test_execution_invocations.py backend/tests/test_runner_invocation_identity.py backend/tests/test_workflow.py::test_manual_workflow_start_persists_root_invocation backend/tests/test_workflow.py::test_engine_workflow_node_sync_subflow backend/tests/test_workflow.py::test_engine_workflow_node_async_trigger backend/tests/test_workflow.py::test_engine_subflow_failure_propagates backend/tests/test_workflow.py::test_engine_on_complete_trigger backend/tests/test_workflow.py::test_engine_workflow_depth_limit backend/tests/test_agent_workflow_tool.py -o addopts='' -p no:cacheprovider -q
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python thor/scripts/check_alembic_revisions.py
git diff --check
```

Expected: all selected tests pass, compiler produces no diagnostics, revision scan retains the single 0211 head, and whitespace check is clean. Record an incomplete or hanging suite exactly as observed rather than treating partial dots as a pass.

## Plan self-review

- W2W child lineage is covered by Tasks 1–3 for synchronous, asynchronous, failure, on-complete, and depth-limited paths. Task 3 records the explicit parent-to-child transaction gap, so this slice cannot be misrepresented as an outbox implementation.
- The all-or-nothing parent contract and InvocationService exact-parent validation fail before a contradictory child can be committed.
- No new schema is required: migration 0211 already persists the immutable fields used by this slice.
- The plan does not mislabel the existing polling/queue path as a durable wait/outbox/recovery implementation, and it makes no claim about the other three invocation directions.
