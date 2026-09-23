import asyncio
import importlib.util
import importlib
from contextlib import asynccontextmanager
from datetime import datetime, timedelta

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain import models
from thor_platform import db_bindings


@pytest.fixture
async def dispatch_env(db_engine, monkeypatch):
    from thor_platform import db as db_mod

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as session:
            yield session

    monkeypatch.setattr(db_mod, "session_factory", _factory)
    return factory


async def _seed_pending(factory, *, suffix: str = "1",
                        dispatch_generation: int = 0,
                        resume: bool = False):
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    async with factory() as db:
        run = models.WorkflowRun(
            id=f"workflow-run-{suffix}", tenant_id="tenant-1",
            workflow_id="workflow-1",
            status="waiting_children" if resume else "queued",
            invocation_id=f"invocation-{suffix}",
            dispatch_generation=dispatch_generation)
        invocation = models.ExecutionInvocation(
            id=f"invocation-{suffix}", tenant_id="tenant-1",
            root_invocation_id=f"invocation-{suffix}",
            execution_kind="workflow_run", execution_id=run.id,
            application_id="application-1", environment="test",
            task_revision=3, target_kind="workflow", target_id="workflow-1",
            target_version="v1", definition_digest="sha256:test")
        db.add_all([run, invocation])
        await db.flush()
        row = await ExecutionDispatchOutboxService.enqueue_workflow(
            db, run=run, invocation=invocation, resume=resume,
            dispatch_generation=dispatch_generation)
        await db.commit()
        return row.id, run.id


async def _seed_run_pending(
        factory, *, suffix: str = "1", dispatch_generation: int = 0,
        resume: bool = False, manual_resume: bool = False,
        status: str = "queued"):
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    async with factory() as db:
        session = models.Session(
            id=f"session-{suffix}", tenant_id="tenant-1",
            workspace_id=f"workspace-{suffix}", user_id="user-1",
            application_id="application-1")
        run = models.Run(
            id=f"run-{suffix}", tenant_id="tenant-1",
            session_id=session.id, user_id="user-1",
            application_id="application-1", status=status,
            invocation_id=f"run-invocation-{suffix}",
            dispatch_generation=dispatch_generation)
        invocation = models.ExecutionInvocation(
            id=f"run-invocation-{suffix}", tenant_id="tenant-1",
            root_invocation_id=f"run-invocation-{suffix}",
            execution_kind="run", execution_id=run.id,
            application_id="application-1", environment="test",
            task_revision=3, target_kind="agent", target_id="agent-1",
            target_version="v1", definition_digest="sha256:test")
        db.add_all([session, run, invocation])
        await db.flush()
        row = await ExecutionDispatchOutboxService.enqueue_run(
            db, run=run, invocation=invocation, tenant_id="tenant-1",
            application_id="application-1",
            workspace_id=session.workspace_id, resume=resume,
            manual_resume=manual_resume,
            dispatch_generation=dispatch_generation)
        await db.commit()
        return row.id, run.id


def test_execution_dispatch_outbox_model_is_platform_owned() -> None:
    assert hasattr(models, "ExecutionDispatchOutbox")
    model = models.ExecutionDispatchOutbox
    assert model.__tablename__ == "execution_dispatch_outbox"
    assert db_bindings.TABLE_DB[model.__tablename__] == db_bindings.PLATFORM

    table = model.__table__
    assert {
        "tenant_id", "execution_kind", "execution_id", "dispatch_generation"
    } <= set(table.c.keys())
    assert "workspace_id" not in table.c
    assert "manual_resume" not in table.c
    assert any(
        constraint.name == "uq_execution_dispatch_outbox_generation"
        for constraint in table.constraints
    )
    assert {index.name for index in table.indexes} == {
        "ix_execution_dispatch_outbox_due",
        "ix_execution_dispatch_outbox_tenant",
    }


def test_dispatch_outbox_service_module_exists() -> None:
    assert importlib.util.find_spec("thor.execution.dispatch_outbox") is not None


def test_dispatch_outbox_service_public_api_exists() -> None:
    module = importlib.import_module("thor.execution.dispatch_outbox")
    assert hasattr(module, "ExecutionDispatchOutboxService")
    assert hasattr(module, "ExecutionDispatchOutboxRelay")


def test_dispatch_outbox_scheduler_job_is_registered() -> None:
    from thor.scheduling import job_modules  # noqa: F401
    from thor.scheduling import registry

    assert "dispatch_execution_outbox" in registry.tick_job_names()


@pytest.mark.asyncio
async def test_dispatch_outbox_scheduler_job_contains_tick_failure(
        monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.dispatch_outbox_job import dispatch_execution_outbox

    async def _broken_relay(**kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(ExecutionDispatchOutboxRelay, "dispatch_due",
                        _broken_relay)

    assert await dispatch_execution_outbox() is None


@pytest.mark.asyncio
async def test_dispatch_tick_contains_wait_recovery_failure_and_still_relays(
        monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.execution.waits import ExecutionWaitRecovery
    from thor.scheduling.dispatch_outbox_job import dispatch_execution_outbox

    calls = []

    async def _broken_waits(**kwargs):
        raise RuntimeError("wait database unavailable")

    async def _relay(**kwargs):
        calls.append(kwargs)
        return 0

    monkeypatch.setattr(ExecutionWaitRecovery, "recover_due", _broken_waits)
    monkeypatch.setattr(ExecutionDispatchOutboxRelay, "dispatch_due", _relay)

    assert await dispatch_execution_outbox() is None
    assert calls == [{"limit": 32}]


@pytest.mark.asyncio
async def test_enqueue_workflow_is_atomic_and_idempotent(db_session) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    run = models.WorkflowRun(
        id="workflow-run-1", tenant_id="tenant-1", workflow_id="workflow-1",
        status="queued", invocation_id="invocation-1")
    invocation = models.ExecutionInvocation(
        id="invocation-1", tenant_id="tenant-1",
        root_invocation_id="invocation-1", execution_kind="workflow_run",
        execution_id=run.id, application_id="application-1",
        environment="test", task_revision=3, target_kind="workflow",
        target_id="workflow-1", target_version="v1",
        definition_digest="sha256:test")
    db_session.add_all([run, invocation])
    await db_session.flush()

    first = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation)
    second = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation)
    rows = list((await db_session.scalars(
        select(models.ExecutionDispatchOutbox))).all())

    assert second.id == first.id
    assert len(rows) == 1
    assert first.status == "pending"
    assert first.execution_kind == "workflow_run"
    assert first.execution_id == run.id
    assert first.invocation_id == invocation.id
    assert first.application_id == "application-1"
    assert first.dispatch_generation == 0


@pytest.mark.asyncio
async def test_enqueue_workflow_distinguishes_resume_generations(
        db_session) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    run = models.WorkflowRun(
        id="workflow-run-generation", tenant_id="tenant-1",
        workflow_id="workflow-1", status="waiting_children",
        invocation_id="invocation-generation", dispatch_generation=2)
    invocation = models.ExecutionInvocation(
        id="invocation-generation", tenant_id="tenant-1",
        root_invocation_id="invocation-generation",
        execution_kind="workflow_run", execution_id=run.id,
        application_id="application-1", environment="test",
        task_revision=3, target_kind="workflow", target_id="workflow-1",
        target_version="v1", definition_digest="sha256:test")
    db_session.add_all([run, invocation])
    await db_session.flush()

    initial = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation)
    run.dispatch_generation = 1
    resume_one = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation, resume=True,
        dispatch_generation=1)
    run.dispatch_generation = 2
    resume_two = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation, resume=True,
        dispatch_generation=2)
    duplicate = await ExecutionDispatchOutboxService.enqueue_workflow(
        db_session, run=run, invocation=invocation, resume=True,
        dispatch_generation=2)

    assert [initial.dispatch_generation, resume_one.dispatch_generation,
            resume_two.dispatch_generation] == [0, 1, 2]
    assert duplicate.id == resume_two.id
    assert len(list((await db_session.scalars(
        select(models.ExecutionDispatchOutbox).where(
            models.ExecutionDispatchOutbox.execution_id == run.id)
    )).all())) == 3


@pytest.mark.asyncio
async def test_enqueue_run_is_atomic_idempotent_and_preserves_identity(
        db_session) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    session = models.Session(
        id="run-session-1", tenant_id="tenant-1", workspace_id="workspace-1",
        user_id="user-1", application_id="application-1")
    run = models.Run(
        id="agent-run-1", tenant_id="tenant-1", session_id=session.id,
        user_id="user-1", application_id="application-1", status="queued",
        invocation_id="agent-invocation-1", dispatch_generation=0)
    invocation = models.ExecutionInvocation(
        id="agent-invocation-1", tenant_id="tenant-1",
        root_invocation_id="agent-invocation-1", execution_kind="run",
        execution_id=run.id, application_id="application-1",
        environment="test", task_revision=0, target_kind="agent",
        target_id="agent-1", target_version="v1",
        definition_digest="sha256:test")
    db_session.add_all([session, run, invocation])
    await db_session.flush()

    kwargs = {
        "run": run, "invocation": invocation, "tenant_id": "tenant-1",
        "application_id": "application-1", "workspace_id": "workspace-1",
        "resume": False, "manual_resume": False, "dispatch_generation": 0,
    }
    first = await ExecutionDispatchOutboxService.enqueue_run(
        db_session, **kwargs)
    duplicate = await ExecutionDispatchOutboxService.enqueue_run(
        db_session, **kwargs)

    assert duplicate.id == first.id
    assert first.execution_kind == "run"
    assert first.execution_id == run.id
    assert first.invocation_id == invocation.id
    assert first.application_id == "application-1"
    assert first.resume is False
    assert first.dispatch_generation == 0
    assert len(list((await db_session.scalars(select(
        models.ExecutionDispatchOutbox).where(
            models.ExecutionDispatchOutbox.execution_kind == "run",
            models.ExecutionDispatchOutbox.execution_id == run.id,
    ))).all())) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,run_generation,resume,manual_resume,generation",
    [
        ("queued", 0, False, False, 0),
        ("queued", 0, True, True, 0),
        ("waiting_children", 2, True, False, 2),
    ],
)
async def test_enqueue_run_accepts_only_the_dispatch_truth_table(
        db_session, status, run_generation, resume, manual_resume,
        generation) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    suffix = f"{status}-{run_generation}-{int(resume)}-{int(manual_resume)}"
    session = models.Session(
        id=f"session-{suffix}", tenant_id="tenant-1",
        workspace_id=f"workspace-{suffix}", user_id="user-1",
        application_id="application-1")
    run = models.Run(
        id=f"run-{suffix}", tenant_id="tenant-1", session_id=session.id,
        user_id="user-1", application_id="application-1", status=status,
        invocation_id=f"invocation-{suffix}",
        dispatch_generation=run_generation)
    invocation = models.ExecutionInvocation(
        id=f"invocation-{suffix}", tenant_id="tenant-1",
        root_invocation_id=f"invocation-{suffix}", execution_kind="run",
        execution_id=run.id, application_id="application-1",
        environment="test", target_kind="agent", target_id="agent-1")
    db_session.add_all([session, run, invocation])
    await db_session.flush()

    row = await ExecutionDispatchOutboxService.enqueue_run(
        db_session, run=run, invocation=invocation, tenant_id="tenant-1",
        application_id="application-1", workspace_id=session.workspace_id,
        resume=resume, manual_resume=manual_resume,
        dispatch_generation=generation)

    assert row.resume is resume
    assert row.dispatch_generation == generation


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,run_generation,resume,manual_resume,generation",
    [
        ("queued", 0, False, True, 0),
        ("queued", 0, True, False, 0),
        ("queued", 1, False, False, 0),
        ("queued", 1, True, False, 1),
        ("waiting_children", 2, False, False, 0),
        ("waiting_children", 2, True, True, 2),
        ("waiting_children", 2, True, False, 1),
        ("paused", 0, True, True, 0),
        ("completed", 0, False, False, 0),
    ],
)
async def test_enqueue_run_rejects_other_dispatch_combinations(
        db_session, status, run_generation, resume, manual_resume,
        generation) -> None:
    from thor.execution.dispatch_outbox import (
        DispatchOutboxError,
        ExecutionDispatchOutboxService,
    )

    suffix = (
        f"invalid-{status}-{run_generation}-{int(resume)}-"
        f"{int(manual_resume)}-{generation}")
    session = models.Session(
        id=f"session-{suffix}", tenant_id="tenant-1",
        workspace_id=f"workspace-{suffix}", user_id="user-1",
        application_id="application-1")
    run = models.Run(
        id=f"run-{suffix}", tenant_id="tenant-1", session_id=session.id,
        user_id="user-1", application_id="application-1", status=status,
        invocation_id=f"invocation-{suffix}",
        dispatch_generation=run_generation)
    invocation = models.ExecutionInvocation(
        id=f"invocation-{suffix}", tenant_id="tenant-1",
        root_invocation_id=f"invocation-{suffix}", execution_kind="run",
        execution_id=run.id, application_id="application-1",
        environment="test", target_kind="agent", target_id="agent-1")
    db_session.add_all([session, run, invocation])
    await db_session.flush()

    with pytest.raises(DispatchOutboxError):
        await ExecutionDispatchOutboxService.enqueue_run(
            db_session, run=run, invocation=invocation,
            tenant_id="tenant-1", application_id="application-1",
            workspace_id=session.workspace_id, resume=resume,
            manual_resume=manual_resume, dispatch_generation=generation)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "overrides",
    [
        {"tenant_id": "tenant-2"},
        {"application_id": "application-2"},
        {"workspace_id": "workspace-2"},
    ],
)
async def test_enqueue_run_rejects_mismatched_identity(
        db_session, overrides) -> None:
    from thor.execution.dispatch_outbox import (
        DispatchOutboxError,
        ExecutionDispatchOutboxService,
    )

    session = models.Session(
        id=f"identity-session-{next(iter(overrides))}", tenant_id="tenant-1",
        workspace_id="workspace-1", user_id="user-1",
        application_id="application-1")
    run = models.Run(
        id=f"identity-run-{next(iter(overrides))}", tenant_id="tenant-1",
        session_id=session.id, user_id="user-1",
        application_id="application-1", status="queued",
        invocation_id=f"identity-invocation-{next(iter(overrides))}")
    invocation = models.ExecutionInvocation(
        id=run.invocation_id, tenant_id="tenant-1",
        root_invocation_id=run.invocation_id, execution_kind="run",
        execution_id=run.id, application_id="application-1",
        target_kind="agent", target_id="agent-1")
    db_session.add_all([session, run, invocation])
    await db_session.flush()
    kwargs = {
        "tenant_id": "tenant-1", "application_id": "application-1",
        "workspace_id": "workspace-1", "resume": False,
        "manual_resume": False, "dispatch_generation": 0,
    }
    kwargs.update(overrides)

    with pytest.raises(DispatchOutboxError):
        await ExecutionDispatchOutboxService.enqueue_run(
            db_session, run=run, invocation=invocation, **kwargs)


@pytest.mark.asyncio
async def test_enqueue_run_rejects_wrong_invocation_binding(db_session) -> None:
    from thor.execution.dispatch_outbox import (
        DispatchOutboxError,
        ExecutionDispatchOutboxService,
    )

    session = models.Session(
        id="wrong-invocation-session", tenant_id="tenant-1",
        workspace_id="workspace-1", user_id="user-1",
        application_id="application-1")
    run = models.Run(
        id="wrong-invocation-run", tenant_id="tenant-1",
        session_id=session.id, user_id="user-1",
        application_id="application-1", status="queued",
        invocation_id="expected-invocation")
    invocation = models.ExecutionInvocation(
        id="other-invocation", tenant_id="tenant-1",
        root_invocation_id="other-invocation", execution_kind="run",
        execution_id=run.id, application_id="application-1",
        target_kind="agent", target_id="agent-1")
    db_session.add_all([session, run, invocation])
    await db_session.flush()

    with pytest.raises(DispatchOutboxError):
        await ExecutionDispatchOutboxService.enqueue_run(
            db_session, run=run, invocation=invocation,
            tenant_id="tenant-1", application_id="application-1",
            workspace_id="workspace-1", resume=False,
            manual_resume=False, dispatch_generation=0)


@pytest.mark.asyncio
async def test_relay_treats_existing_queue_marker_as_dispatched(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_pending(dispatch_env)
    sent = []

    async def _already_queued(tenant_id, execution_id, **kwargs):
        sent.append((tenant_id, execution_id, kwargs))
        return False

    monkeypatch.setattr(RunQueue, "enqueue", _already_queued)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert sent == [("tenant-1", run_id, {
        "resume": False, "kind": "workflow",
        "application_id": "application-1", "dispatch_generation": 0,
        "defer_if_locked": False,
    })]
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"
        assert row.attempts == 1
        assert row.dispatched_at is not None
        assert row.lock_token == ""


@pytest.mark.asyncio
async def test_run_relay_resolves_exact_workspace_and_resume_mode(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix="system-resume", dispatch_generation=2,
        resume=True, status="waiting_children")
    sent = []

    async def _enqueue(tenant_id, execution_id, **kwargs):
        sent.append((tenant_id, execution_id, kwargs))
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _enqueue)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    assert sent == [("tenant-1", run_id, {
        "workspace_id": "workspace-system-resume",
        "resume": True,
        "manual_resume": False,
        "kind": "run",
        "application_id": "application-1",
        "dispatch_generation": 2,
        "defer_if_locked": True,
    })]
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"


@pytest.mark.asyncio
async def test_run_relay_derives_manual_resume_without_outbox_column(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    _, run_id = await _seed_run_pending(
        dispatch_env, suffix="manual-resume", resume=True,
        manual_resume=True, status="queued")
    sent = []

    async def _enqueue(tenant_id, execution_id, **kwargs):
        sent.append((tenant_id, execution_id, kwargs))
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _enqueue)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert sent == [("tenant-1", run_id, {
        "workspace_id": "workspace-manual-resume",
        "resume": True,
        "manual_resume": True,
        "kind": "run",
        "application_id": "application-1",
        "dispatch_generation": 0,
        "defer_if_locked": True,
    })]


@pytest.mark.asyncio
async def test_run_relay_fails_closed_when_session_identity_drifts(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix="identity-drift")
    async with dispatch_env() as db:
        session = await db.get(models.Session, "session-identity-drift")
        session.application_id = "different-application"
        await db.commit()
    sent = []

    async def _enqueue(*args, **kwargs):
        sent.append((args, kwargs))
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _enqueue)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    assert sent == []
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.execution_id == run_id
        assert row.status == "pending"
        assert row.attempts == 1
        assert row.last_error.startswith("dispatch_identity_invalid:")


@pytest.mark.asyncio
async def test_relay_defers_parent_resume_while_execution_lock_is_held(
        dispatch_env, redis, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    row_id, run_id = await _seed_pending(
        dispatch_env, suffix="locked-resume", dispatch_generation=1,
        resume=True)
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    await redis.set(f"lock:run:{run_id}", "active-owner", ex=30)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    assert await redis.xlen(queue_mod.STREAM) == 0
    assert not await redis.exists(
        queue_mod.RunQueue.dispatch_key(
            run_id, 1, kind="workflow", resume=True,
            manual_resume=False))
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "pending"
        assert row.attempts == 0
        assert row.locked_at is None
        assert row.lock_token == ""


@pytest.mark.asyncio
async def test_relay_returns_queue_failure_to_pending_without_secret_text(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, _ = await _seed_pending(dispatch_env, suffix="retry")
    before = datetime.utcnow()

    async def _unavailable(*args, **kwargs):
        raise RuntimeError("redis-password-must-not-be-persisted")

    monkeypatch.setattr(RunQueue, "enqueue", _unavailable)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "pending"
        assert row.attempts == 1
        assert row.available_at > before
        assert row.locked_at is None
        assert row.lock_token == ""
        assert row.last_error.startswith("queue_unavailable:")
        assert "redis-password" not in row.last_error


@pytest.mark.asyncio
async def test_relay_reclaims_an_expired_dispatch_lease(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_pending(dispatch_env, suffix="expired")
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        row.status = "dispatching"
        row.attempts = 1
        row.locked_at = datetime.utcnow() - timedelta(hours=1)
        row.lock_token = "abandoned-lease"
        await db.commit()

    sent = []

    async def _enqueue(tenant_id, execution_id, **kwargs):
        sent.append((tenant_id, execution_id))
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _enqueue)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert sent == [("tenant-1", run_id)]
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"
        assert row.attempts == 2


@pytest.mark.asyncio
async def test_concurrent_relays_publish_one_outstanding_delivery(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_pending(dispatch_env, suffix="concurrent")
    sent = []

    async def _enqueue(tenant_id, execution_id, **kwargs):
        sent.append((tenant_id, execution_id))
        await asyncio.sleep(0)
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _enqueue)

    results = await asyncio.gather(
        ExecutionDispatchOutboxRelay.dispatch_due(limit=1),
        ExecutionDispatchOutboxRelay.dispatch_due(limit=1),
    )

    assert sum(results) == 1
    assert sent == [("tenant-1", run_id)]
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"
        assert row.attempts == 1


@pytest.mark.asyncio
async def test_relay_stops_retrying_after_bounded_attempts(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling.queue import RunQueue

    row_id, _ = await _seed_pending(dispatch_env, suffix="dead")
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        row.attempts = ExecutionDispatchOutboxRelay.MAX_ATTEMPTS - 1
        await db.commit()

    async def _unavailable(*args, **kwargs):
        raise ConnectionError("private infrastructure detail")

    monkeypatch.setattr(RunQueue, "enqueue", _unavailable)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dead"
        assert row.attempts == ExecutionDispatchOutboxRelay.MAX_ATTEMPTS
        assert row.locked_at is None
        assert row.lock_token == ""
        assert row.last_error.startswith("queue_unavailable:")
        assert "private infrastructure" not in row.last_error


@pytest.mark.asyncio
async def test_dead_run_dispatch_fails_live_run_without_secret_text(
        dispatch_env, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import (
        ExecutionDispatchOutboxRelay,
        ExecutionDispatchOutboxService,
    )
    from thor.scheduling.queue import RunQueue

    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix="dead-run")
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        row.attempts = ExecutionDispatchOutboxRelay.MAX_ATTEMPTS - 1
        await db.commit()

    async def _unavailable(*args, **kwargs):
        raise ConnectionError("redis-password-must-not-leak")

    monkeypatch.setattr(RunQueue, "enqueue", _unavailable)

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 0
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        run = await db.get(models.Run, run_id)
        events = list((await db.scalars(select(models.RunEvent).where(
            models.RunEvent.tenant_id == run.tenant_id,
            models.RunEvent.run_id == run.id,
        ).order_by(models.RunEvent.seq))).all())
        assert row.status == "dead"
        assert run.status == models.RunStatus.failed
        assert run.finished_at is not None
        assert run.error.startswith("dispatch unavailable:")
        assert "redis-password" not in run.error
        assert [(event.seq, event.type) for event in events] == [
            (1, "run.failed"),
        ]
        assert events[0].payload == {
            "reason": "dispatch_dead",
            "diagnostic": f"dispatch unavailable:{row_id}",
        }

        assert await ExecutionDispatchOutboxService.fail_dead_run_deliveries(
            db) == 0
        await db.commit()
        assert len(list((await db.scalars(select(models.RunEvent).where(
            models.RunEvent.tenant_id == run.tenant_id,
            models.RunEvent.run_id == run.id,
        ))).all())) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("status,generation,application,expected", [
    ("waiting_children", 1, "application-1", "failed"),
    ("waiting_children", 2, "application-1", "waiting_children"),
    ("running", 1, "application-1", "running"),
    ("cancelled", 1, "application-1", "cancelled"),
    ("completed", 1, "application-1", "completed"),
    ("waiting_children", 1, "other-app", "waiting_children"),
])
async def test_dead_intent_recovery_preserves_newer_or_unrelated_run(
        dispatch_env, status, generation, application, expected):
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix="dead-recovery-fence", dispatch_generation=1,
        resume=True, status="waiting_children")
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        run = await db.get(models.Run, run_id)
        row.status = "dead"
        run.status = models.RunStatus(status)
        run.dispatch_generation = generation
        run.application_id = application
        await db.commit()
        changed = await ExecutionDispatchOutboxService.fail_dead_run_deliveries(db)
        assert changed == int(expected == "failed")
        await db.commit()
    async with dispatch_env() as db:
        run = await db.get(models.Run, run_id)
        assert run.status == models.RunStatus(expected)


@pytest.mark.asyncio
async def test_rearm_missing_resume_delivery_and_dispatch_again(
        dispatch_env, redis, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    row_id, run_id = await _seed_pending(
        dispatch_env, suffix="lost-resume", dispatch_generation=1,
        resume=True)
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        row.status = "dispatched"
        row.dispatched_at = datetime.utcnow()
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await ExecutionDispatchOutboxRelay.rearm_missing_workflow_deliveries(
        limit=1) == 1
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "pending"
        assert row.dispatched_at is None
        assert row.locked_at is None
        assert row.lock_token == ""
        assert row.last_error == ""

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert await redis.exists(queue_mod.RunQueue.dispatch_key(
        run_id, 1, kind="workflow", resume=True, manual_resume=False))
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"


@pytest.mark.asyncio
async def test_rearm_missing_run_delivery_and_dispatch_again(
        dispatch_env, redis, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix="lost-run-resume", dispatch_generation=3,
        resume=True, status="waiting_children")
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        row.status = "dispatched"
        row.dispatched_at = datetime.utcnow()
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await ExecutionDispatchOutboxRelay.rearm_missing_deliveries(
        limit=1) == 1
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "pending"
        assert row.dispatched_at is None

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=1) == 1
    assert await redis.exists(queue_mod.RunQueue.dispatch_key(
        run_id, 3, kind="run", resume=True, manual_resume=False))


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status,run_generation,intent_generation,resume,manual_resume",
    [
        ("completed", 0, 0, False, False),
        ("failed", 0, 0, False, False),
        ("cancelled", 0, 0, False, False),
        ("paused", 0, 0, True, True),
        ("awaiting_approval", 0, 0, False, False),
        ("waiting_children", 2, 1, True, False),
        ("waiting_children", 3, 2, True, False),
    ],
)
async def test_rearm_rejects_non_live_run_deliveries(
        dispatch_env, redis, monkeypatch, status, run_generation,
        intent_generation, resume, manual_resume) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    suffix = (
        f"rearm-{status}-{run_generation}-{intent_generation}-"
        f"{int(resume)}-{int(manual_resume)}")
    seed_status = (
        "waiting_children" if intent_generation > 0 else "queued")
    row_id, run_id = await _seed_run_pending(
        dispatch_env, suffix=suffix, dispatch_generation=intent_generation,
        resume=resume, manual_resume=manual_resume, status=seed_status)
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        run = await db.get(models.Run, run_id)
        row.status = "dispatched"
        row.dispatched_at = datetime.utcnow()
        run.status = status
        run.dispatch_generation = run_generation
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await ExecutionDispatchOutboxRelay.rearm_missing_deliveries(
        limit=10) == 0
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"


@pytest.mark.asyncio
async def test_rearm_ignores_terminal_and_superseded_workflow_deliveries(
        dispatch_env, redis, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    terminal_row_id, terminal_run_id = await _seed_pending(
        dispatch_env, suffix="terminal")
    superseded_row_id, superseded_run_id = await _seed_pending(
        dispatch_env, suffix="superseded", dispatch_generation=1,
        resume=True)
    async with dispatch_env() as db:
        terminal_row = await db.get(
            models.ExecutionDispatchOutbox, terminal_row_id)
        terminal_run = await db.get(models.WorkflowRun, terminal_run_id)
        terminal_row.status = "dispatched"
        terminal_row.dispatched_at = datetime.utcnow()
        terminal_run.status = "completed"

        superseded_row = await db.get(
            models.ExecutionDispatchOutbox, superseded_row_id)
        superseded_run = await db.get(models.WorkflowRun, superseded_run_id)
        superseded_row.status = "dispatched"
        superseded_row.dispatched_at = datetime.utcnow()
        superseded_run.dispatch_generation = 2
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await ExecutionDispatchOutboxRelay.rearm_missing_workflow_deliveries(
        limit=10) == 0
    async with dispatch_env() as db:
        terminal_row = await db.get(
            models.ExecutionDispatchOutbox, terminal_row_id)
        superseded_row = await db.get(
            models.ExecutionDispatchOutbox, superseded_row_id)
        assert terminal_row.status == "dispatched"
        assert superseded_row.status == "dispatched"


@pytest.mark.asyncio
async def test_rearm_limit_is_applied_after_live_workflow_filter(
        dispatch_env, redis, monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.scheduling import queue as queue_mod

    terminal_row_id, terminal_run_id = await _seed_pending(
        dispatch_env, suffix="old-terminal")
    live_row_id, _ = await _seed_pending(
        dispatch_env, suffix="new-live")
    async with dispatch_env() as db:
        terminal_row = await db.get(
            models.ExecutionDispatchOutbox, terminal_row_id)
        terminal_run = await db.get(models.WorkflowRun, terminal_run_id)
        terminal_row.status = "dispatched"
        terminal_run.status = "completed"
        live_row = await db.get(models.ExecutionDispatchOutbox, live_row_id)
        live_row.status = "dispatched"
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)

    assert await ExecutionDispatchOutboxRelay.rearm_missing_workflow_deliveries(
        limit=1) == 1
    async with dispatch_env() as db:
        terminal_row = await db.get(
            models.ExecutionDispatchOutbox, terminal_row_id)
        live_row = await db.get(models.ExecutionDispatchOutbox, live_row_id)
        assert terminal_row.status == "dispatched"
        assert live_row.status == "pending"


@pytest.mark.asyncio
async def test_dispatch_tick_contains_missing_delivery_scan_failure(
        monkeypatch) -> None:
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.execution.waits import ExecutionWaitRecovery
    from thor.scheduling.dispatch_outbox_job import dispatch_execution_outbox

    calls = []

    async def _waits(**kwargs):
        calls.append(("waits", kwargs))
        return 0

    async def _broken_rearm(**kwargs):
        calls.append(("rearm", kwargs))
        raise RuntimeError("redis unavailable")

    async def _relay(**kwargs):
        calls.append(("relay", kwargs))
        return 0

    monkeypatch.setattr(ExecutionWaitRecovery, "recover_due", _waits)
    monkeypatch.setattr(
        ExecutionDispatchOutboxRelay,
        "rearm_missing_workflow_deliveries", _broken_rearm)
    monkeypatch.setattr(ExecutionDispatchOutboxRelay, "dispatch_due", _relay)

    assert await dispatch_execution_outbox() is None
    assert calls == [
        ("waits", {"limit": 32}),
        ("rearm", {"limit": 32}),
        ("relay", {"limit": 32}),
    ]
