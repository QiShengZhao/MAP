# M0 Invocation Foundation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use `superpowers:subagent-driven-development` (recommended) or `superpowers:executing-plans` to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Add the immutable, tenant-scoped Invocation ledger that gives every local Agent or Workflow execution a stable root, definition and application identity without creating a second execution state machine.

**Architecture:** `Run` and `WorkflowRun` remain the status authorities. A new `ExecutionInvocation` row records one logical execution identity and its parent/root lineage. This M0 slice creates a root record atomically for new local Agent Runs and WorkflowRuns, and provides a fail-closed child-record service API. It deliberately does not dispatch or wait for children; that M2 work will use the same lineage model.

**Tech Stack:** Python 3.12, SQLAlchemy async ORM, Alembic, FastAPI runtime, pytest with SQLite test database.

**Scope boundary:** This slice does not introduce worker leases, outbox delivery, wait records, root-budget reservations, cross-process recovery, dynamic Agent creation, MCP tasks, experience memory, or frontend claims. Those require their own M2+ contracts. Historical rows remain without an invented Invocation.

---

## File map

| File | Responsibility |
| --- | --- |
| `thor/domain/models.py` | Defines the Invocation ledger schema and the optional Invocation FK on existing execution records. |
| `thor/alembic/versions/20260921_0211_execution_invocations.py` | Adds the additive schema with indexes and check constraints. |
| `thor/execution/invocations.py` | Validates identity facts and creates root/child Invocation rows without mutating Run/WorkflowRun status. |
| `thor/api/routes_run.py` and `thor/runtime/agents.py` | Persist a root Invocation at Agent Run creation, resolving the immutable Agent definition facts in the request transaction. |
| `thor/execution/workflow.py` | Persists a root Invocation at WorkflowRun creation; no nesting behavior is enabled in this slice. |
| `backend/tests/test_execution_invocations.py` | Contract tests for root lineage, child inheritance and fail-closed tenant/parent errors. |
| `backend/tests/test_invocation_migration_0211.py` | Upgrade/downgrade and schema-invariant tests for the additive migration. |
| `backend/tests/test_runner_invocation_identity.py` | Tests Agent Run creation produces exactly one root Invocation. |
| `thor/README.md` and `thor/docs/system-rsi/{README.md,delivery-roadmap.md,progress.md}` | Truthfully mark only the verified M0 identity slice as implemented. |

## Fixed M0 contract

An `ExecutionInvocation` represents one logical local execution. Its immutable identity fields are:

```python
id: str
tenant_id: str
root_invocation_id: str
parent_invocation_id: str | None
execution_kind: Literal["run", "workflow_run"]
execution_id: str
application_id: str
environment: str
task_revision: int
target_kind: Literal["agent", "workflow"]
target_id: str
target_version: str
definition_digest: str
callsite_id: str
iteration_path: str
created_at: datetime
```

For a root Invocation, `root_invocation_id == id` and `parent_invocation_id is NULL`. For a child, root/application/environment/task revision are copied from the validated parent; callers cannot override them. A parent must be in the same tenant, and the parent’s `execution_kind/execution_id` must match the caller execution. No mutable status, result or authority grant is added to this table.

### Task 1: Migration/schema tests — complete

**Files:**
- Create: `backend/tests/test_invocation_migration_0211.py`
- Modify: `backend/tests/test_migrations.py` only if its fixed revision-chain assertions require the new head.

- [x] **Step 1: Write the failing schema test**

```python
def test_0211_adds_execution_invocations_and_optional_execution_links(tmp_path):
    engine = upgrade_database_to("0211", tmp_path)
    inspector = sa.inspect(engine)
    columns = {c["name"]: c for c in inspector.get_columns("execution_invocations")}
    assert {"id", "tenant_id", "root_invocation_id", "parent_invocation_id",
            "execution_kind", "execution_id", "application_id", "environment",
            "task_revision", "target_kind", "target_id", "target_version",
            "definition_digest", "callsite_id", "iteration_path"} <= set(columns)
    assert columns["parent_invocation_id"]["nullable"] is True
    assert "invocation_id" in {c["name"] for c in inspector.get_columns("runs")}
    assert "invocation_id" in {c["name"] for c in inspector.get_columns("workflow_runs")}
```

- [x] **Step 2: Run it before the migration exists**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_invocation_migration_0211.py -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because revision `0211` and table `execution_invocations` do not exist.

- [x] **Step 3: Add the minimal additive migration**

```python
op.create_table(
    "execution_invocations",
    sa.Column("id", sa.String(36), primary_key=True),
    sa.Column("tenant_id", sa.String(36), nullable=False),
    sa.Column("root_invocation_id", sa.String(36), nullable=False),
    sa.Column("parent_invocation_id", sa.String(36), nullable=True),
    sa.Column("execution_kind", sa.String(32), nullable=False),
    sa.Column("execution_id", sa.String(36), nullable=False),
    sa.Column("application_id", sa.String(128), nullable=False, server_default=""),
    sa.Column("environment", sa.String(64), nullable=False, server_default=""),
    sa.Column("task_revision", sa.Integer(), nullable=False, server_default="0"),
    sa.Column("target_kind", sa.String(32), nullable=False),
    sa.Column("target_id", sa.String(128), nullable=False),
    sa.Column("target_version", sa.String(128), nullable=False, server_default=""),
    sa.Column("definition_digest", sa.String(128), nullable=False, server_default=""),
    sa.Column("callsite_id", sa.String(128), nullable=False, server_default=""),
    sa.Column("iteration_path", sa.String(512), nullable=False, server_default=""),
    sa.Column("created_at", sa.DateTime(), nullable=False),
    sa.CheckConstraint("execution_kind IN ('run', 'workflow_run')"),
    sa.CheckConstraint("target_kind IN ('agent', 'workflow')"),
)
op.create_index("ix_execution_invocations_tenant_root", "execution_invocations",
                ["tenant_id", "root_invocation_id"])
op.create_index("ix_execution_invocations_parent", "execution_invocations",
                ["parent_invocation_id"])
op.create_index("ix_execution_invocations_execution", "execution_invocations",
                ["tenant_id", "execution_kind", "execution_id"], unique=True)
op.add_column("runs", sa.Column("invocation_id", sa.String(36), nullable=True))
op.add_column("workflow_runs", sa.Column("invocation_id", sa.String(36), nullable=True))
```

Use the repository’s existing migration ownership/preflight pattern when SQLite/PostgreSQL compatibility requires it. Downgrade only objects created by this migration and reject ambiguous ownership rather than silently dropping a pre-existing table or column.

- [x] **Step 4: Re-run schema tests**

Run the Step 2 command.

Expected: PASS, including explicit downgrade/round-trip assertions.

### Task 2: Invocation service tests — complete

**Files:**
- Create: `backend/tests/test_execution_invocations.py`
- Create: `thor/execution/invocations.py`
- Modify: `thor/domain/models.py`

- [x] **Step 1: Write failing behavioral tests**

```python
@pytest.mark.asyncio
async def test_create_root_binds_invocation_to_its_own_lineage(db):
    row = await InvocationService.create_root(
        db, tenant_id="t1", execution_kind="run", execution_id="run-1",
        application_id="app-a", environment="test", task_revision=3,
        target_kind="agent", target_id="agent-a", target_version="v7",
        definition_digest="sha256:agent-v7",
    )
    assert row.root_invocation_id == row.id
    assert row.parent_invocation_id is None
    assert row.execution_id == "run-1"

@pytest.mark.asyncio
async def test_create_child_inherits_protected_lineage_from_parent(db):
    parent = await InvocationService.create_root(...)
    child = await InvocationService.create_child(
        db, parent_invocation_id=parent.id, tenant_id="t1",
        parent_execution_kind="run", parent_execution_id="run-1",
        execution_kind="workflow_run", execution_id="wf-run-1",
        target_kind="workflow", target_id="wf-a", target_version="v2",
        definition_digest="sha256:wf-v2", callsite_id="tool:workflow",
    )
    assert child.root_invocation_id == parent.id
    assert child.application_id == "app-a"
    assert child.environment == "test"
    assert child.task_revision == 3

@pytest.mark.asyncio
async def test_create_child_rejects_cross_tenant_or_wrong_parent_execution(db):
    parent = await InvocationService.create_root(...)
    with pytest.raises(InvocationIdentityError, match="tenant"):
        await InvocationService.create_child(..., tenant_id="other", ...)
    with pytest.raises(InvocationIdentityError, match="parent execution"):
        await InvocationService.create_child(..., parent_execution_id="run-other", ...)
```

- [x] **Step 2: Run the focused service test**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_execution_invocations.py -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because `InvocationService` and `ExecutionInvocation` are absent.

- [x] **Step 3: Implement the model and fail-closed service**

```python
class InvocationIdentityError(ValueError):
    pass

class InvocationService:
    @staticmethod
    async def create_root(db, *, tenant_id, execution_kind, execution_id,
                          application_id, environment, task_revision,
                          target_kind, target_id, target_version,
                          definition_digest, callsite_id="", iteration_path=""):
        row = ExecutionInvocation(
            tenant_id=tenant_id, execution_kind=execution_kind,
            execution_id=execution_id, application_id=application_id,
            environment=environment, task_revision=task_revision,
            target_kind=target_kind, target_id=target_id,
            target_version=target_version, definition_digest=definition_digest,
            callsite_id=callsite_id, iteration_path=iteration_path,
        )
        row.root_invocation_id = row.id
        db.add(row)
        await db.flush()
        return row
```

`create_child` must load the parent through the same database session; reject a missing parent, tenant mismatch and caller execution mismatch before adding any child. It must copy lineage fields from the parent, never accept overrides for them, and set the child’s `parent_invocation_id`.

- [x] **Step 4: Re-run focused service tests**

Run the Step 2 command.

Expected: PASS.

### Task 3: Root-Agent-Run linkage — complete

**Files:**
- Create: `backend/tests/test_runner_invocation_identity.py`
- Modify: `thor/api/routes_run.py` and `thor/runtime/agents.py`
- Modify: `thor/domain/models.py`

- [x] **Step 1: Write a failing creation test**

```python
@pytest.mark.asyncio
async def test_new_agent_run_has_one_matching_root_invocation(client, db_session):
    response = await client.post("/v1/sessions/.../messages", json={"content": "hello"})
    run_id = response.json()["run_id"]
    run = await db_session.get(Run, run_id)
    invocation = await db_session.get(ExecutionInvocation, run.invocation_id)
    assert invocation is not None
    assert invocation.execution_kind == "run"
    assert invocation.execution_id == run.id
    assert invocation.root_invocation_id == invocation.id
    assert invocation.application_id == run.application_id
```

- [x] **Step 2: Run it before integrating the API creation transaction**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_runner_invocation_identity.py -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because a new Run has no Invocation link.

- [x] **Step 3: Create and link the root record in the existing Run-creation transaction**

Create the `Run`, flush it for its generated ID, then call `InvocationService.create_root` with the exact tenant, application, execution ID and immutable Agent definition facts available at that entry point. Assign `run.invocation_id = invocation.id` and commit once. Do not create an Invocation in a background worker and do not derive tenant/application from untrusted request payload.

- [x] **Step 4: Re-run the root linkage test**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_runner_invocation_identity.py backend/tests/test_runner_signal_events.py backend/tests/test_runner_session_discipline.py -o addopts='' -p no:cacheprovider -q
```

Expected: PASS.

### Task 4: Workflow Run identity compatibility — complete

**Files:**
- Modify: `thor/execution/workflow.py`
- Modify: `backend/tests/test_workflow.py`

- [x] **Step 1: Write the failing root-workflow test**

```python
@pytest.mark.asyncio
async def test_manual_workflow_start_persists_root_invocation(db, workflow):
    run = await WorkflowEngine.start(db, tenant_id="t1", workflow=workflow,
                                     trigger="manual", payload={})
    invocation = await db.get(ExecutionInvocation, run.invocation_id)
    assert invocation.execution_kind == "workflow_run"
    assert invocation.execution_id == run.id
    assert invocation.target_kind == "workflow"
    assert invocation.root_invocation_id == invocation.id
```

- [x] **Step 2: Run it before the workflow integration**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_workflow.py::test_manual_workflow_start_persists_root_invocation -o addopts='' -p no:cacheprovider -q
```

Expected: FAIL because a WorkflowRun does not have an Invocation.

- [x] **Step 3: Add the root Workflow invocation only**

Create the root Invocation in `WorkflowEngine.start` using the loaded, same-tenant `WorkflowDef`; derive a deterministic digest from the serialized definition and record the explicit trigger as callsite. Existing nested Workflow behavior remains unchanged until the separate M2 child-invocation plan is implemented.

- [x] **Step 4: Re-run the focused Workflow test**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_workflow.py backend/tests/test_workflow_agent_node.py backend/tests/test_agent_workflow_tool.py -o addopts='' -p no:cacheprovider -q
```

Expected: PASS.

### Task 5: Static/migration verification and truthful documentation — complete

**Files:**
- Modify: `thor/README.md`
- Modify: `thor/docs/system-rsi/README.md`
- Modify: `thor/docs/system-rsi/delivery-roadmap.md`
- Modify: `thor/docs/system-rsi/progress.md`

- [x] **Step 1: Update documentation after passing tests**

State exactly that M0 has an Invocation identity ledger and root records for new local Run/WorkflowRun creation. Retain all statements that M2 child creation, wait/outbox/recovery, budgets, four-direction execution and frontend execution graph are not complete.

- [x] **Step 2: Run static gates**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m compileall -q thor/domain/models.py thor/execution/invocations.py thor/api/routes_run.py thor/runtime/agents.py thor/execution/workflow.py
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python thor/scripts/check_alembic_revisions.py
git diff --check
```

Expected: no compiler diagnostics, exactly one migration head, and no whitespace errors.

- [x] **Step 3: Run the M0 focused test set**

Run:

```bash
PYTHONPATH=.:backend /Users/feifei/MAP/.venv-test/bin/python -m pytest -c thor/pytest.ini backend/tests/test_invocation_migration_0211.py backend/tests/test_execution_invocations.py backend/tests/test_runner_invocation_identity.py backend/tests/test_workflow.py::test_manual_workflow_start_persists_root_invocation -o addopts='' -p no:cacheprovider -q
```

Expected: PASS. Record the command and exact result in `progress.md`; do not use this targeted suite as proof that M2–M7 are complete.

## Plan self-review

- M0 identity requirements map to Tasks 1–4: schema, root/child lineage service, Agent Run integration and WorkflowRun integration.
- The plan does not claim child dispatch, durable waiting, budget, recovery, Skill/MCP or RSI completion.
- Parent invariants are fail-closed and require exact tenant and execution identity; application/environment/revision cannot be supplied by child callers.
- Every production edit has an explicitly preceding failing test and a verification command.
