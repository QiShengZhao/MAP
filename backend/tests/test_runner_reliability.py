import asyncio
import json

import pytest
from sqlalchemy import select

from thor.domain.models import RunEvent
from thor.execution import runner as runner_mod
from thor.execution import worker
from thor.execution.runner import Runner


async def test_runner_loads_existing_event_sequence(db_session):
    db_session.add(RunEvent(tenant_id="t1", run_id="r1", seq=3,
                            type="run.started", payload={}))
    await db_session.commit()

    runner = Runner("t1", "r1")

    assert await runner._load_event_seq(db_session) == 3


async def test_runner_does_not_publish_event_when_lease_fenced_commit_rolls_back(
        db_session, monkeypatch):
    published = []

    class _LostLock:
        async def extend(self):
            return False

    async def _publish(channel, payload):
        published.append((channel, payload))

    monkeypatch.setattr(runner_mod.redis_client, "publish", _publish)
    monkeypatch.setattr(runner_mod.settings, "EVENT_BUS", "redis")
    discipline = worker._lease_guarded_discipline(
        _LostLock(), asyncio.Event())
    runner = Runner("t1", "lease-lost-event", "w1",
                    discipline=discipline)

    await runner.emit(
        db_session, "run.completed", {"content": "must not escape"})
    assert published == []

    with pytest.raises(asyncio.CancelledError):
        await runner._commit(db_session)

    assert published == []
    assert await db_session.scalar(select(RunEvent).where(
        RunEvent.run_id == "lease-lost-event")) is None


async def test_runner_publishes_buffered_event_only_after_successful_commit(
        db_session, monkeypatch):
    published = []

    class _OwnedLock:
        async def extend(self):
            return True

    async def _publish(channel, payload):
        published.append((channel, json.loads(payload)))

    monkeypatch.setattr(runner_mod.redis_client, "publish", _publish)
    monkeypatch.setattr(runner_mod.settings, "EVENT_BUS", "redis")
    discipline = worker._lease_guarded_discipline(
        _OwnedLock(), asyncio.Event())
    runner = Runner("t1", "lease-owned-event", "w1",
                    discipline=discipline)

    await runner.emit(
        db_session, "run.completed", {"content": "committed"})
    assert published == []
    await runner._commit(db_session)

    stored = await db_session.scalar(select(RunEvent).where(
        RunEvent.run_id == "lease-owned-event"))
    assert stored is not None
    assert published == [(
        "tenant:t1:run:lease-owned-event:events",
        {
            "seq": 1,
            "type": "run.completed",
            "payload": {"content": "committed"},
        },
    )]
