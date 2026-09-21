from datetime import datetime, timedelta
from contextlib import asynccontextmanager

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                WorkflowNodeRun, WorkflowRun)


async def _seed_parent_child(db_session, *, child_status="queued"):
    parent = WorkflowRun(
        id="parent-run", tenant_id="tenant-1", workflow_id="parent-workflow",
        status="running", invocation_id="parent-invocation")
    parent_invocation = ExecutionInvocation(
        id="parent-invocation", tenant_id="tenant-1",
        root_invocation_id="parent-invocation",
        execution_kind="workflow_run", execution_id=parent.id,
        target_kind="workflow", target_id=parent.workflow_id,
        target_version="v1", definition_digest="sha256:parent")
    child = WorkflowRun(
        id="child-run", tenant_id="tenant-1", workflow_id="child-workflow",
        status=child_status, invocation_id="child-invocation",
        parent_run_id=parent.id, parent_node_id="call-child")
    child_invocation = ExecutionInvocation(
        id="child-invocation", tenant_id="tenant-1",
        root_invocation_id=parent_invocation.id,
        parent_invocation_id=parent_invocation.id,
        execution_kind="workflow_run", execution_id=child.id,
        target_kind="workflow", target_id=child.workflow_id,
        target_version="v1", definition_digest="sha256:child",
        callsite_id="workflow-node:parent-workflow:call-child")
    db_session.add_all([
        parent, parent_invocation, child, child_invocation,
    ])
    await db_session.flush()
    return parent, parent_invocation, child, child_invocation


@pytest.fixture
async def wait_recovery_env(db_engine, redis, monkeypatch):
    from thor_platform import db as db_mod
    from thor.execution import waits as waits_mod

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as session:
            yield session

    monkeypatch.setattr(db_mod, "session_factory", _factory)
    monkeypatch.setattr(waits_mod, "redis_client", redis)
    return factory


@pytest.mark.asyncio
async def test_create_workflow_wait_is_validated_and_idempotent(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_parent_child(db_session)
    deadline = datetime.utcnow() + timedelta(minutes=5)

    first = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=deadline)
    second = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=deadline)

    assert second.id == first.id
    assert first.status == "pending"
    assert first.invocation_id == child_invocation.id
    assert first.parent_execution_id == parent.id
    assert first.parent_node_id == "call-child"
    assert first.child_execution_id == child.id
    assert first.deadline_at == deadline
    assert len(list((await db_session.scalars(select(ExecutionWait))).all())) == 1


@pytest.mark.asyncio
async def test_settle_completed_child_persists_result_without_early_wake(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_parent_child(
        db_session, child_status="completed")
    db_session.add(WorkflowNodeRun(
        tenant_id="tenant-1", run_id=child.id,
        workflow_id=child.workflow_id, node_id="done", node_type="tool",
        status="completed", output={"value": 42}))
    wait = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=None)

    settled = await ExecutionWaitService.settle_workflow_child(
        db_session, child_run=child)

    assert settled == 1
    assert wait.status == "ready"
    assert wait.result_status == "completed"
    assert wait.result == {
        "run_id": child.id,
        "status": "completed",
        "outputs": {"done": {"value": 42}},
        "count": 1,
    }
    assert wait.settled_at is not None
    assert list((await db_session.scalars(select(ExecutionDispatchOutbox))).all()) == []


@pytest.mark.asyncio
async def test_suspend_parent_advances_generation_and_wakes_ready_wait(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_parent_child(
        db_session, child_status="completed")
    wait = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=None)
    await ExecutionWaitService.settle_workflow_child(
        db_session, child_run=child)

    generation = await ExecutionWaitService.suspend_workflow_parent(
        db_session, parent_run=parent, wait_ids=[wait.id])

    assert generation == 1
    assert parent.status == "waiting_children"
    assert parent.dispatch_generation == 1
    assert wait.resume_generation == 1
    intent = await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_id == parent.id,
        ExecutionDispatchOutbox.dispatch_generation == 1))
    assert intent is not None
    assert intent.resume is True
    assert intent.invocation_id == parent.invocation_id


@pytest.mark.asyncio
async def test_wait_mutations_use_parent_then_wait_lock_order(
        db_session, monkeypatch) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_parent_child(
        db_session, child_status="completed")
    wait = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=None)
    lock_order = []

    def _record_lock(_db, query):
        entity = query.column_descriptions[0].get("entity")
        lock_order.append(getattr(entity, "__tablename__", ""))
        return query

    monkeypatch.setattr(
        ExecutionWaitService, "_lock_if_postgresql",
        staticmethod(_record_lock))

    assert await ExecutionWaitService.settle_workflow_child(
        db_session, child_run=child) == 1
    assert lock_order[:2] == ["workflow_runs", "execution_waits"]

    lock_order.clear()
    assert await ExecutionWaitService.suspend_workflow_parent(
        db_session, parent_run=parent, wait_ids=[wait.id]) == 1
    assert lock_order[:2] == ["workflow_runs", "execution_waits"]


@pytest.mark.asyncio
async def test_duplicate_child_settlement_does_not_rewrite_result_or_wake(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_parent_child(
        db_session, child_status="failed")
    child.error = "first failure"
    wait = await ExecutionWaitService.create_workflow_wait(
        db_session, parent_run=parent, parent_node_id="call-child",
        child_run=child, child_invocation=child_invocation,
        deadline_at=None)
    assert await ExecutionWaitService.settle_workflow_child(
        db_session, child_run=child) == 1
    original_settled_at = wait.settled_at
    child.error = "later mutation must not rewrite delivered fact"

    assert await ExecutionWaitService.settle_workflow_child(
        db_session, child_run=child) == 0
    assert wait.error == "first failure"
    assert wait.settled_at == original_settled_at
    assert list((await db_session.scalars(select(ExecutionDispatchOutbox))).all()) == []


@pytest.mark.asyncio
async def test_recovery_wakes_ready_wait_when_notification_was_missed(
        wait_recovery_env) -> None:
    from thor.execution.waits import (ExecutionWaitRecovery,
                                      ExecutionWaitService)

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_parent_child(
            db, child_status="completed")
        wait = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=parent, parent_node_id="call-child",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None)
        await ExecutionWaitService.settle_workflow_child(
            db, child_run=child)
        parent.status = "waiting_children"
        parent.dispatch_generation = 4
        wait.resume_generation = 4
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == "parent-run",
            ExecutionDispatchOutbox.dispatch_generation == 4))
        wait = await db.scalar(select(ExecutionWait))
    assert intent is not None
    assert intent.resume is True
    assert wait.status == "ready"


@pytest.mark.asyncio
async def test_recovery_expires_wait_without_claiming_child_cancelled(
        wait_recovery_env) -> None:
    from thor.execution.waits import (ExecutionWaitRecovery,
                                      ExecutionWaitService)

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_parent_child(db)
        wait = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=parent, parent_node_id="call-child",
            child_run=child, child_invocation=child_invocation,
            deadline_at=datetime.utcnow() - timedelta(seconds=1))
        parent.status = "waiting_children"
        parent.dispatch_generation = 2
        wait.resume_generation = 2
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        wait = await db.scalar(select(ExecutionWait))
        child = await db.get(WorkflowRun, "child-run")
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == "parent-run",
            ExecutionDispatchOutbox.dispatch_generation == 2))
    assert wait.status == "ready"
    assert wait.result_status == "timed_out"
    assert wait.result == {
        "run_id": "child-run", "status": "timed_out",
        "outputs": {}, "count": 0,
    }
    assert child.status == "queued"
    assert intent is not None


@pytest.mark.asyncio
async def test_recovery_settles_terminal_child_after_completion_commit_crash(
        wait_recovery_env) -> None:
    from thor.execution.waits import (ExecutionWaitRecovery,
                                      ExecutionWaitService)

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_parent_child(
            db, child_status="completed")
        wait = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=parent, parent_node_id="call-child",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None)
        parent.status = "waiting_children"
        parent.dispatch_generation = 5
        wait.resume_generation = 5
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        wait = await db.scalar(select(ExecutionWait))
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == "parent-run",
            ExecutionDispatchOutbox.dispatch_generation == 5))
    assert wait.status == "ready"
    assert wait.result_status == "completed"
    assert intent is not None


@pytest.mark.asyncio
async def test_recovery_suspends_unlocked_parent_after_registration_crash(
        wait_recovery_env) -> None:
    from thor.execution.waits import (ExecutionWaitRecovery,
                                      ExecutionWaitService)

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_parent_child(
            db, child_status="completed")
        wait = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=parent, parent_node_id="call-child",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None)
        # Simulate a process dying after child+wait commit but before the
        # parent transaction persisted waiting_children.
        assert parent.status == "running"
        assert wait.status == "pending"
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        parent = await db.get(WorkflowRun, "parent-run")
        wait = await db.scalar(select(ExecutionWait))
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == "parent-run",
            ExecutionDispatchOutbox.dispatch_generation == 1))
    assert parent.status == "waiting_children"
    assert parent.dispatch_generation == 1
    assert wait.status == "ready"
    assert wait.resume_generation == 1
    assert intent is not None
