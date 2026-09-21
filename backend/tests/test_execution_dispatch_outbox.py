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


async def _seed_pending(factory, *, suffix: str = "1"):
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService

    async with factory() as db:
        run = models.WorkflowRun(
            id=f"workflow-run-{suffix}", tenant_id="tenant-1",
            workflow_id="workflow-1", status="queued",
            invocation_id=f"invocation-{suffix}")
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
            db, run=run, invocation=invocation)
        await db.commit()
        return row.id, run.id


def test_execution_dispatch_outbox_model_is_platform_owned() -> None:
    assert hasattr(models, "ExecutionDispatchOutbox")
    model = models.ExecutionDispatchOutbox
    assert model.__tablename__ == "execution_dispatch_outbox"
    assert db_bindings.TABLE_DB[model.__tablename__] == db_bindings.PLATFORM

    table = model.__table__
    assert {"tenant_id", "execution_kind", "execution_id"} <= set(table.c.keys())
    assert any(
        constraint.name == "uq_execution_dispatch_outbox_execution"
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
        "resume": False, "kind": "workflow", "application_id": "application-1"
    })]
    async with dispatch_env() as db:
        row = await db.get(models.ExecutionDispatchOutbox, row_id)
        assert row.status == "dispatched"
        assert row.attempts == 1
        assert row.dispatched_at is not None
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
