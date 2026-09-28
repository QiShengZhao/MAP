import asyncio
from datetime import datetime, timedelta
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (ExecutionDispatchOutbox, ExecutionInvocation,
                                Run, RunExecutionMode, RunStatus, Session,
                                WorkflowNodeRun, WorkflowRun)


async def _seed_parent_child(
        db_session, *, child_status="queued", prefix=""):
    parent = WorkflowRun(
        id=f"{prefix}parent-run", tenant_id="tenant-1",
        workflow_id="parent-workflow", status="running",
        invocation_id=f"{prefix}parent-invocation")
    parent_invocation = ExecutionInvocation(
        id=f"{prefix}parent-invocation", tenant_id="tenant-1",
        root_invocation_id=f"{prefix}parent-invocation",
        execution_kind="workflow_run", execution_id=parent.id,
        target_kind="workflow", target_id=parent.workflow_id,
        target_version="v1", definition_digest="sha256:parent")
    child = WorkflowRun(
        id=f"{prefix}child-run", tenant_id="tenant-1",
        workflow_id="child-workflow", status=child_status,
        invocation_id=f"{prefix}child-invocation",
        parent_run_id=parent.id, parent_node_id="call-child")
    child_invocation = ExecutionInvocation(
        id=f"{prefix}child-invocation", tenant_id="tenant-1",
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


async def _seed_run_parent_child(
        db_session, *, parent_status="waiting_children",
        parent_generation=1, child_status="queued", child_output=None,
        prefix=""):
    session = Session(
        id=f"{prefix}agent-wait-session", tenant_id="tenant-1",
        workspace_id="workspace-1", user_id="user-1",
        application_id="application-1")
    # No ORM relationship supplies flush ordering; real PG enforces this FK.
    db_session.add(session)
    await db_session.flush()
    parent = Run(
        id=f"{prefix}parent-agent-run", tenant_id="tenant-1",
        session_id=session.id,
        user_id="user-1", application_id="application-1",
        status=RunStatus(parent_status), dispatch_generation=parent_generation,
        invocation_id=f"{prefix}parent-agent-invocation")
    parent_invocation = ExecutionInvocation(
        id=f"{prefix}parent-agent-invocation", tenant_id="tenant-1",
        root_invocation_id=f"{prefix}parent-agent-invocation",
        execution_kind="run", execution_id=parent.id,
        application_id="application-1", target_kind="agent",
        target_id="parent-agent", target_version="v1",
        definition_digest="sha256:parent-agent")
    child = Run(
        id=f"{prefix}child-agent-run", tenant_id="tenant-1",
        session_id=session.id,
        user_id="user-1", application_id="application-1",
        status=RunStatus(child_status), execution_mode=RunExecutionMode.delegation,
        invocation_id=f"{prefix}child-agent-invocation",
        output_payload=child_output or {})
    child_invocation = ExecutionInvocation(
        id=f"{prefix}child-agent-invocation", tenant_id="tenant-1",
        root_invocation_id=parent_invocation.id,
        parent_invocation_id=parent_invocation.id,
        execution_kind="run", execution_id=child.id,
        application_id="application-1", target_kind="agent",
        target_id="child-agent", target_version="v1",
        definition_digest="sha256:child-agent",
        callsite_id="agent-tool:call-child-agent")
    db_session.add_all([
        session, parent, parent_invocation, child, child_invocation,
    ])
    await db_session.flush()
    return parent, parent_invocation, child, child_invocation


@pytest.fixture
async def wait_recovery_env(db_engine, redis, monkeypatch):
    from thor.core import db as db_mod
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


@pytest.mark.asyncio
async def test_create_run_wait_binds_tool_call_lineage_and_generation(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session)
    deadline = datetime.utcnow() + timedelta(minutes=5)

    first = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=deadline,
        resume_generation=1,
    )
    second = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=deadline + timedelta(minutes=1),
        resume_generation=1,
    )

    assert second.id == first.id
    assert first.status == "pending"
    assert first.parent_execution_kind == "run"
    assert first.parent_execution_id == parent.id
    assert first.parent_node_id == "call-child-agent"
    assert first.child_execution_kind == "run"
    assert first.child_execution_id == child.id
    assert first.invocation_id == child_invocation.id
    assert first.resume_generation == 1
    assert first.deadline_at == deadline


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "cross_tenant",
    "self_child",
    "missing_parent_invocation",
    "unrelated_child_invocation",
    "non_positive_generation",
    "interactive_child",
    "different_session",
    "different_user",
    "non_agent_target",
])
async def test_create_run_wait_rejects_invalid_identity(
        db_session, case) -> None:
    from thor.execution.waits import ExecutionWaitError, ExecutionWaitService

    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session)
    generation = 1
    if case == "cross_tenant":
        child.tenant_id = "tenant-2"
    elif case == "self_child":
        child = parent
        child_invocation = await db_session.get(
            ExecutionInvocation, parent.invocation_id)
    elif case == "missing_parent_invocation":
        parent.invocation_id = None
    elif case == "unrelated_child_invocation":
        child_invocation.parent_invocation_id = "another-parent"
    elif case == "non_positive_generation":
        generation = 0
    elif case == "interactive_child":
        child.execution_mode = RunExecutionMode.interactive
    elif case == "different_session":
        db_session.add(Session(
            id="other-agent-wait-session", tenant_id="tenant-1",
            workspace_id="workspace-1", user_id="user-1",
            application_id="application-1"))
        await db_session.flush()
        child.session_id = "other-agent-wait-session"
    elif case == "different_user":
        child.user_id = "another-user"
    elif case == "non_agent_target":
        child_invocation.target_kind = "workflow"

    with pytest.raises(ExecutionWaitError):
        await ExecutionWaitService.create_run_wait(
            db_session,
            parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child,
            child_invocation=child_invocation,
            deadline_at=None,
            resume_generation=generation,
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("missing", ["child_run", "child_invocation"])
async def test_create_run_wait_rejects_phantom_child_facts(
        db_session, missing) -> None:
    from thor.execution.waits import ExecutionWaitError, ExecutionWaitService

    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session)
    if missing == "child_run":
        await db_session.delete(child)
    else:
        await db_session.delete(child_invocation)
    await db_session.flush()

    with pytest.raises(ExecutionWaitError):
        await ExecutionWaitService.create_run_wait(
            db_session,
            parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child,
            child_invocation=child_invocation,
            deadline_at=None,
            resume_generation=1,
        )


@pytest.mark.asyncio
async def test_settle_run_child_preserves_output_and_wakes_exact_generation(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    output = {
        "schema_version": 1,
        "status": "completed",
        "content": "delegated answer",
        "error": {},
    }
    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="completed", child_output=output)
    wait = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1

    assert wait.status == "ready"
    assert wait.result_status == "completed"
    assert wait.result == output
    assert wait.error == ""
    assert wait.settled_at is not None
    intent = await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_kind == "run",
        ExecutionDispatchOutbox.execution_id == parent.id,
        ExecutionDispatchOutbox.dispatch_generation == 1,
    ))
    assert intent is not None
    assert intent.resume is True


@pytest.mark.asyncio
async def test_run_child_settlement_is_immutable_and_conflicts_fail_closed(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitError, ExecutionWaitService

    output = {
        "schema_version": 1,
        "status": "failed",
        "content": "",
        "error": {"code": "delegation_failed", "message": "safe failure"},
    }
    _, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="failed", child_output=output)
    parent = await db_session.get(Run, "parent-agent-run")
    wait = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )
    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1
    settled_at = wait.settled_at

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 0
    assert wait.result == output
    assert wait.settled_at == settled_at

    child.output_payload = {
        **output,
        "error": {"code": "changed", "message": "must not replace"},
    }
    with pytest.raises(ExecutionWaitError, match="conflicting"):
        await ExecutionWaitService.settle_run_child(
            db_session, child_run=child)
    assert wait.result == output


@pytest.mark.asyncio
async def test_run_child_result_drops_untrusted_extra_fields(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    child_output = {
        "schema_version": 1,
        "status": "failed",
        "content": "",
        "error": {
            "code": "delegation_failed",
            "message": "safe failure",
            "stack": "private stack",
        },
        "internal_trace": "private trace",
    }
    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="failed", child_output=child_output)
    wait = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1
    assert wait.result == {
        "schema_version": 1,
        "status": "failed",
        "content": "",
        "error": {
            "code": "delegation_failed",
            "message": "safe failure",
        },
    }


@pytest.mark.asyncio
@pytest.mark.parametrize("child_status", ["failed", "cancelled"])
async def test_non_successful_child_creates_exactly_one_parent_resume(
        db_session, child_status) -> None:
    from thor.execution.waits import ExecutionWaitService

    output = {
        "schema_version": 1,
        "status": child_status,
        "content": "",
        "error": {
            "code": f"delegation_{child_status}",
            "message": f"delegation {child_status}",
        },
    }
    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status=child_status, child_output=output)
    await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1
    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 0
    intents = list((await db_session.scalars(select(
        ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_kind == "run",
            ExecutionDispatchOutbox.execution_id == parent.id,
            ExecutionDispatchOutbox.dispatch_generation == 1,
        ))).all())
    assert len(intents) == 1


@pytest.mark.asyncio
async def test_run_wait_settlement_uses_parent_then_wait_lock_order(
        db_session, monkeypatch) -> None:
    from thor.execution.waits import ExecutionWaitService

    output = {
        "schema_version": 1,
        "status": "completed",
        "content": "done",
        "error": {},
    }
    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="completed", child_output=output)
    await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )
    lock_order = []

    def _record_lock(_db, query):
        entity = query.column_descriptions[0].get("entity")
        lock_order.append(getattr(entity, "__tablename__", ""))
        return query

    monkeypatch.setattr(
        ExecutionWaitService, "_lock_if_postgresql",
        staticmethod(_record_lock))

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1
    assert lock_order[:2] == ["runs", "execution_waits"]


@pytest.mark.asyncio
@pytest.mark.parametrize("parent_status,parent_generation", [
    ("running", 1),
    ("waiting_children", 2),
])
async def test_settle_run_child_does_not_wake_inexact_parent(
        db_session, parent_status, parent_generation) -> None:
    from thor.execution.waits import ExecutionWaitService

    output = {
        "schema_version": 1,
        "status": "cancelled",
        "content": "",
        "error": {"code": "cancelled", "message": "delegation cancelled"},
    }
    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, parent_status=parent_status,
        parent_generation=parent_generation,
        child_status="cancelled", child_output=output)
    wait = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=None,
        resume_generation=1,
    )

    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 1
    assert wait.status == "ready"
    assert wait.result == output
    assert await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_id == parent.id,
    )) is None


@pytest.mark.asyncio
async def test_timeout_run_wait_delivers_error_without_faking_child_terminal(
        db_session) -> None:
    from thor.execution.waits import ExecutionWaitService

    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="running")
    child.output_payload = {}
    wait = await ExecutionWaitService.create_run_wait(
        db_session,
        parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child,
        child_invocation=child_invocation,
        deadline_at=datetime.utcnow() - timedelta(seconds=1),
        resume_generation=1,
    )

    cancel_child_id = await ExecutionWaitService.timeout_run_wait(
        db_session,
        tenant_id=parent.tenant_id,
        wait_id=wait.id,
        now=datetime.utcnow(),
    )

    assert cancel_child_id == child.id
    assert wait.status == "ready"
    assert wait.result_status == "timed_out"
    assert wait.result == {
        "schema_version": 1,
        "status": "timed_out",
        "content": "",
        "error": {
            "code": "agent_delegation_timeout",
            "message": "delegated agent timed out",
        },
    }
    assert wait.error == "delegated agent timed out"
    assert child.status == RunStatus.running
    assert child.output_payload == {}
    intent = await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_id == parent.id,
        ExecutionDispatchOutbox.dispatch_generation == 1,
    ))
    assert intent is not None


@pytest.mark.asyncio
async def test_recovery_settles_terminal_agent_child_and_repairs_once(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    output = {
        "schema_version": 1, "status": "completed",
        "content": "recovered answer", "error": {},
    }
    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="completed", child_output=output)
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None, resume_generation=1)
        await db.commit()
        wait_id = wait.id

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    assert await ExecutionWaitRecovery.recover_due(limit=10) == 0
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        intents = list((await db.scalars(select(
            ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.execution_kind == "run",
                ExecutionDispatchOutbox.execution_id == "parent-agent-run",
                ExecutionDispatchOutbox.dispatch_generation == 1,
        ))).all())
    assert wait.status == "ready"
    assert wait.result_status == "completed"
    assert wait.result == output
    assert len(intents) == 1


@pytest.mark.asyncio
async def test_recovery_repairs_ready_agent_wait_missing_resume_outbox(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    output = {
        "schema_version": 1, "status": "failed", "content": "",
        "error": {"code": "delegation_failed", "message": "safe"},
    }
    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="failed", child_output=output)
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None, resume_generation=1)
        wait.status = "ready"
        wait.result_status = "failed"
        wait.result = output
        wait.error = "safe"
        wait.settled_at = datetime.utcnow()
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    assert await ExecutionWaitRecovery.recover_due(limit=10) == 0
    async with wait_recovery_env() as db:
        intents = list((await db.scalars(select(
            ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.execution_kind == "run",
                ExecutionDispatchOutbox.execution_id == "parent-agent-run",
                ExecutionDispatchOutbox.dispatch_generation == 1,
        ))).all())
    assert len(intents) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("deadline_mode", ["missing", "future"])
async def test_recovery_quarantines_forged_early_agent_timeout(
        wait_recovery_env, deadline_mode) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="running")
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None, resume_generation=1)
        wait.status = "ready"
        wait.result_status = "timed_out"
        wait.result = {
            "schema_version": 1,
            "status": "timed_out",
            "content": "",
            "error": {
                "code": "agent_delegation_timeout",
                "message": "delegated agent timed out",
            },
        }
        wait.error = "delegated agent timed out"
        wait.settled_at = datetime.utcnow()
        if deadline_mode == "future":
            wait.deadline_at = wait.settled_at + timedelta(minutes=1)
        wait_id = wait.id
        parent_id = parent.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        parent = await db.get(Run, parent_id)
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == parent_id,
            ExecutionDispatchOutbox.resume.is_(True),
        ))
    assert wait.status == "cancelled"
    assert parent.status == RunStatus.failed
    assert intent is None


@pytest.mark.asyncio
async def test_recovery_times_out_agent_wait_then_signals_child(
        wait_recovery_env, redis) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="running")
        child.output_payload = {}
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=datetime.utcnow() - timedelta(seconds=1),
            resume_generation=1)
        wait_id = wait.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    assert await redis.get("cancel:run:child-agent-run") == "1"
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        child = await db.get(Run, "child-agent-run")
    assert wait.status == "ready"
    assert wait.result_status == "timed_out"
    assert child.status == RunStatus.running
    assert child.output_payload == {}


@pytest.mark.asyncio
async def test_recovery_rejects_cross_tenant_agent_child_without_signal(
        wait_recovery_env, redis) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="running")
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=datetime.utcnow() - timedelta(seconds=1),
            resume_generation=1)
        child.tenant_id = "tenant-2"
        wait_id = wait.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    assert await redis.get("cancel:run:child-agent-run") is None
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        parent = await db.get(Run, "parent-agent-run")
    assert wait.status == "cancelled"
    assert parent.status == RunStatus.failed


@pytest.mark.asyncio
async def test_recovery_rejects_same_tenant_child_lineage_drift(
        wait_recovery_env, redis) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="running")
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=datetime.utcnow() - timedelta(seconds=1),
            resume_generation=1)
        child_invocation.callsite_id = "agent-tool:different-call"
        wait_id = wait.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    assert await redis.get("cancel:run:child-agent-run") is None
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        parent = await db.get(Run, "parent-agent-run")
    assert wait.status == "cancelled"
    assert parent.status == RunStatus.failed


@pytest.mark.asyncio
async def test_recovery_revalidates_ready_agent_wait_before_outbox_repair(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    output = {
        "schema_version": 1, "status": "completed",
        "content": "untrusted", "error": {},
    }
    async with wait_recovery_env() as db:
        parent, _, child, child_invocation = await _seed_run_parent_child(
            db, child_status="completed", child_output=output)
        wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=parent,
            parent_tool_call_id="call-child-agent",
            child_run=child, child_invocation=child_invocation,
            deadline_at=None, resume_generation=1)
        wait.status = "ready"
        wait.result_status = "completed"
        wait.result = output
        wait.settled_at = datetime.utcnow()
        child_invocation.callsite_id = "agent-tool:different-call"
        wait_id = wait.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 1
    async with wait_recovery_env() as db:
        wait = await db.get(ExecutionWait, wait_id)
        parent = await db.get(Run, "parent-agent-run")
        intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == parent.id,
            ExecutionDispatchOutbox.resume.is_(True),
        ))
    assert wait.status == "cancelled"
    assert parent.status == RunStatus.failed
    assert intent is None


@pytest.mark.asyncio
async def test_recovery_quarantines_bad_agent_output_and_continues_batch(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        bad_parent, _, bad_child, bad_invocation = (
            await _seed_run_parent_child(
                db, child_status="completed",
                child_output={"schema_version": 2, "status": "completed"},
                prefix="000-"))
        bad_wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=bad_parent,
            parent_tool_call_id="call-child-agent",
            child_run=bad_child, child_invocation=bad_invocation,
            deadline_at=None, resume_generation=1)
        sibling_child = Run(
            id="000-sibling-agent-run", tenant_id=bad_parent.tenant_id,
            session_id=bad_parent.session_id, user_id=bad_parent.user_id,
            application_id=bad_parent.application_id,
            status=RunStatus.running,
            execution_mode=RunExecutionMode.delegation,
            invocation_id="000-sibling-agent-invocation",
            output_payload={})
        sibling_invocation = ExecutionInvocation(
            id=sibling_child.invocation_id,
            tenant_id=bad_parent.tenant_id,
            root_invocation_id=bad_parent.invocation_id,
            parent_invocation_id=bad_parent.invocation_id,
            execution_kind="run", execution_id=sibling_child.id,
            application_id=bad_parent.application_id,
            target_kind="agent", target_id="sibling-agent",
            callsite_id="agent-tool:sibling-call")
        db.add_all([sibling_child, sibling_invocation])
        await db.flush()
        sibling_wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=bad_parent,
            parent_tool_call_id="sibling-call",
            child_run=sibling_child,
            child_invocation=sibling_invocation,
            deadline_at=None, resume_generation=1)
        good_output = {
            "schema_version": 1, "status": "completed",
            "content": "trusted", "error": {},
        }
        good_parent, _, good_child, good_invocation = (
            await _seed_run_parent_child(
                db, child_status="completed", child_output=good_output,
                prefix="999-"))
        good_wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=good_parent,
            parent_tool_call_id="call-child-agent",
            child_run=good_child, child_invocation=good_invocation,
            deadline_at=None, resume_generation=1)
        bad_parent_id, bad_wait_id = bad_parent.id, bad_wait.id
        sibling_wait_id = sibling_wait.id
        good_parent_id, good_wait_id = good_parent.id, good_wait.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 2
    async with wait_recovery_env() as db:
        bad_parent = await db.get(Run, bad_parent_id)
        bad_wait = await db.get(ExecutionWait, bad_wait_id)
        sibling_wait = await db.get(ExecutionWait, sibling_wait_id)
        good_parent = await db.get(Run, good_parent_id)
        good_wait = await db.get(ExecutionWait, good_wait_id)
        good_intent = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == good_parent_id,
            ExecutionDispatchOutbox.resume.is_(True),
        ))
    assert bad_parent.status == RunStatus.failed
    assert bad_wait.status == "cancelled"
    assert sibling_wait.status == "cancelled"
    assert good_parent.status == RunStatus.waiting_children
    assert good_wait.status == "ready"
    assert good_intent is not None


@pytest.mark.asyncio
async def test_recovery_limit_skips_inert_waits_to_reach_actionable_work(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        workflow_parent, _, workflow_child, workflow_invocation = (
            await _seed_parent_child(
                db, child_status="queued", prefix="000-"))
        inert = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=workflow_parent, parent_node_id="call-child",
            child_run=workflow_child,
            child_invocation=workflow_invocation,
            deadline_at=datetime.utcnow() + timedelta(hours=1))
        workflow_parent.status = "waiting_children"
        workflow_parent.dispatch_generation = 1
        inert.resume_generation = 1

        output = {
            "schema_version": 1, "status": "completed",
            "content": "actionable", "error": {},
        }
        agent_parent, _, agent_child, agent_invocation = (
            await _seed_run_parent_child(
                db, child_status="completed", child_output=output))
        actionable = await ExecutionWaitService.create_run_wait(
            db, parent_run=agent_parent,
            parent_tool_call_id="call-child-agent",
            child_run=agent_child, child_invocation=agent_invocation,
            deadline_at=None, resume_generation=1)
        inert_id = inert.id
        actionable_id = actionable.id
        await db.commit()

    assert await ExecutionWaitRecovery.recover_due(limit=1) == 1
    async with wait_recovery_env() as db:
        inert = await db.get(ExecutionWait, inert_id)
        actionable = await db.get(ExecutionWait, actionable_id)
    assert inert.status == "pending"
    assert actionable.status == "ready"


@pytest.mark.asyncio
async def test_recovery_scans_workflow_and_agent_waits_with_distinct_results(
        wait_recovery_env) -> None:
    from thor.execution.waits import (
        ExecutionWaitRecovery,
        ExecutionWaitService,
    )

    async with wait_recovery_env() as db:
        workflow_parent, _, workflow_child, workflow_invocation = (
            await _seed_parent_child(db, child_status="completed"))
        db.add(WorkflowNodeRun(
            tenant_id="tenant-1", run_id=workflow_child.id,
            workflow_id=workflow_child.workflow_id, node_id="answer",
            node_type="tool", status="completed", output={"value": 42}))
        workflow_wait = await ExecutionWaitService.create_workflow_wait(
            db, parent_run=workflow_parent, parent_node_id="call-child",
            child_run=workflow_child,
            child_invocation=workflow_invocation, deadline_at=None)
        workflow_parent.status = "waiting_children"
        workflow_parent.dispatch_generation = 3
        workflow_wait.resume_generation = 3

        agent_output = {
            "schema_version": 1, "status": "completed",
            "content": "agent answer", "error": {},
        }
        agent_parent, _, agent_child, agent_invocation = (
            await _seed_run_parent_child(
                db, child_status="completed", child_output=agent_output))
        agent_wait = await ExecutionWaitService.create_run_wait(
            db, parent_run=agent_parent,
            parent_tool_call_id="call-child-agent",
            child_run=agent_child, child_invocation=agent_invocation,
            deadline_at=None, resume_generation=1)
        await db.commit()
        workflow_wait_id = workflow_wait.id
        agent_wait_id = agent_wait.id

    assert await ExecutionWaitRecovery.recover_due(limit=10) == 2
    async with wait_recovery_env() as db:
        workflow_wait = await db.get(ExecutionWait, workflow_wait_id)
        agent_wait = await db.get(ExecutionWait, agent_wait_id)
    assert workflow_wait.result == {
        "run_id": "child-run", "status": "completed",
        "outputs": {"answer": {"value": 42}}, "count": 1,
    }
    assert agent_wait.result == {
        "schema_version": 1, "status": "completed",
        "content": "agent answer", "error": {},
    }


@pytest.mark.asyncio
async def test_agent_finalize_timeout_and_cancel_race_does_not_deadlock(
        db_session, db_engine) -> None:
    from thor.execution.delegation import AgentDelegationService
    from thor.execution.runner import Runner
    from thor.execution.waits import ExecutionWaitService

    if db_engine.dialect.name != "postgresql":
        pytest.skip("row-lock race requires PostgreSQL")

    parent, _, child, child_invocation = await _seed_run_parent_child(
        db_session, child_status="running")
    wait = await ExecutionWaitService.create_run_wait(
        db_session, parent_run=parent,
        parent_tool_call_id="call-child-agent",
        child_run=child, child_invocation=child_invocation,
        deadline_at=datetime.utcnow() - timedelta(seconds=1),
        resume_generation=1)
    parent_id = parent.id
    child_id = child.id
    wait_id = wait.id
    tenant_id = parent.tenant_id
    await db_session.commit()
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    barrier = asyncio.Barrier(3)

    async def _finalize():
        async with factory() as db:
            stored = await db.get(Run, child_id)
            runner = Runner(tenant_id, child_id, "workspace-1")
            usage = SimpleNamespace(snapshot=lambda: {})
            await barrier.wait()
            await runner._finish_delegation(
                db, stored, status="completed", content="race result",
                error_code="", error_message="", usage=usage)

    async def _timeout():
        async with factory() as db:
            await barrier.wait()
            await ExecutionWaitService.timeout_run_wait(
                db, tenant_id=tenant_id,
                wait_id=wait_id, now=datetime.utcnow())
            await db.commit()

    async def _cancel():
        async with factory() as db:
            await barrier.wait()
            await AgentDelegationService.cancel_waiting_parent(
                db, tenant_id=tenant_id,
                parent_run_id=parent_id)
            await db.commit()

    await asyncio.wait_for(
        asyncio.gather(_finalize(), _timeout(), _cancel()), timeout=5)

    db_session.expire_all()
    stored_parent = await db_session.get(Run, parent_id)
    stored_wait = await db_session.get(ExecutionWait, wait_id)
    assert stored_parent.status == RunStatus.cancelled
    assert stored_wait.status == "cancelled"
    intents = list((await db_session.scalars(select(
        ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_kind == "run",
            ExecutionDispatchOutbox.execution_id == parent_id,
            ExecutionDispatchOutbox.dispatch_generation == 1,
    ))).all())
    assert len(intents) <= 1
