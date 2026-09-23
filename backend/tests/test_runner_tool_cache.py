"""Runner resume 时工具调用幂等缓存。"""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import Run, RunStatus
from thor.execution.runner import Runner
from thor.execution.session_discipline import SessionDiscipline
from thor.runtime.state import StaleCheckpoint, StateService, load_checkpoint


def _pending_batch(*, one_call: bool = False) -> dict:
    calls = [
        {
            "id": "call-1",
            "name": "echo",
            "args": {"value": 1},
            "state": "pending",
            "result": None,
        },
        {
            "id": "call-2",
            "name": "lookup",
            "args": {"query": "next"},
            "state": "pending",
            "result": None,
        },
    ]
    return {
        "schema_version": 1,
        "turn": 3,
        "assistant_message": {
            "role": "assistant",
            "content": None,
            "tool_calls": [
                {"id": call["id"], "name": call["name"], "args": call["args"]}
                for call in calls[:1 if one_call else None]
            ],
        },
        "calls": calls[:1 if one_call else None],
        "cursor": 0,
        "evidence": [],
    }


async def test_resume_uses_cached_tool_result_without_reexecute(db_session):
    run = Run(id="run-tool-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)
    db_session.add(run)
    await db_session.commit()

    runner = Runner("t1", "run-tool-1")
    runner._tool_results = {"call-1": '{"ok": true}'}
    call = SimpleNamespace(id="call-1", name="echo", args={"x": 1})
    tools = SimpleNamespace(
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(return_value="should-not-run"),
    )
    policy = {}
    usage = SimpleNamespace(add_tool_call=lambda *a, **k: None)

    emitted = []
    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit
    out = await runner._execute_tool(db_session, run, tools, policy, usage, call)
    assert out == '{"ok": true}'
    tools.execute.assert_not_called()
    assert any(t == "tool.result" and p.get("cached") for t, p in emitted)


async def test_history_tool_message_skips_reexecution():
    history = [
        {"role": "assistant", "tool_calls": [{"id": "c1"}]},
        {"role": "tool", "tool_call_id": "c1", "content": "done"},
    ]
    assert Runner._history_has_tool_result(history, "c1")
    assert not Runner._history_has_tool_result(history, "c2")


def test_runner_keeps_pending_batch_separate_from_legacy_approval():
    runner = Runner("t1", "run-batch-fields")

    assert hasattr(runner, "_pending_tool_batch"), (
        "Runner needs an explicit pending tool batch field"
    )
    assert runner._pending_tool_batch is None
    assert runner._pending_approval is None


def test_runner_publication_schema_version_requires_exact_integer():
    runner = Runner("t1", "run-batch-publication-schema")

    with pytest.raises(ValueError, match="publication schema"):
        runner._publish_pending_tool_batch({
            "schema_version": 1.0,
            "checkpoint_version": 1,
            "pending_tool_batch": _pending_batch(),
            "completed_tool_batch_receipt": None,
        })

    assert runner._pending_tool_batch is None


def test_runner_rejects_out_of_order_or_conflicting_batch_publications():
    runner = Runner("t1", "run-batch-publication-order")
    pending = _pending_batch()
    pending["calls"][0]["state"] = "completed"
    pending["calls"][0]["result"] = {
        "role": "tool", "tool_call_id": "call-1", "content": "first",
    }
    pending["cursor"] = 1
    completed = deepcopy(pending)
    completed["calls"][1]["state"] = "completed"
    completed["calls"][1]["result"] = {
        "role": "tool", "tool_call_id": "call-2", "content": "second",
    }
    completed["cursor"] = 2
    version_two = {
        "schema_version": 1,
        "checkpoint_version": 2,
        "pending_tool_batch": pending,
        "completed_tool_batch_receipt": None,
    }
    version_three = {
        "schema_version": 1,
        "checkpoint_version": 3,
        "pending_tool_batch": None,
        "completed_tool_batch_receipt": {
            "schema_version": 1, "batch": completed,
        },
    }

    runner._publish_pending_tool_batch(version_three)
    assert runner._checkpoint_version == 3
    assert runner._pending_tool_batch is None
    expected_receipt = deepcopy(runner._completed_tool_batch_receipt)

    with pytest.raises(StaleCheckpoint, match="stale"):
        runner._publish_pending_tool_batch(version_two)
    assert runner._checkpoint_version == 3
    assert runner._pending_tool_batch is None
    assert runner._completed_tool_batch_receipt == expected_receipt

    runner._publish_pending_tool_batch(deepcopy(version_three))
    with pytest.raises(ValueError, match="conflicting"):
        runner._publish_pending_tool_batch({
            **version_two, "checkpoint_version": 3,
        })
    assert runner._completed_tool_batch_receipt == expected_receipt


async def test_runner_saves_defensive_normalized_pending_batch(monkeypatch):
    runner = Runner("t1", "run-batch-save")
    assert hasattr(runner, "_save_pending_tool_batch"), (
        "Runner pending batch checkpoint helper is not implemented"
    )
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=1))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )
    batch = _pending_batch()

    publication = await runner._save_pending_tool_batch(
        object(), batch, current_agent="default", turn=3,
        history=[{"role": "user", "content": "go"}],
        usage_partial={"tokens": 4}, commit=False,
    )

    persisted = checkpoint.await_args.kwargs["pending_tool_batch"]
    assert persisted == batch
    assert persisted is not batch
    assert runner._pending_tool_batch is None
    assert hasattr(runner, "_publish_pending_tool_batch"), (
        "Runner needs explicit post-commit batch publication"
    )
    runner._publish_pending_tool_batch(publication)
    assert runner._pending_tool_batch == batch
    assert runner._pending_tool_batch is not persisted
    batch["calls"][0]["args"]["value"] = 999
    persisted["calls"][0]["args"]["value"] = 555
    assert runner._pending_tool_batch["calls"][0]["args"]["value"] == 1


async def test_runner_persists_completion_before_advancing_live_cursor(monkeypatch):
    runner = Runner("t1", "run-batch-complete")
    assert hasattr(runner, "_save_pending_tool_batch"), (
        "Runner pending batch checkpoint helper is not implemented"
    )
    live = _pending_batch()
    runner._pending_tool_batch = deepcopy(live)
    captured = {}

    async def persist(*args, **kwargs):
        assert runner._pending_tool_batch == live
        captured["batch"] = deepcopy(kwargs["pending_tool_batch"])
        return SimpleNamespace(version=2)

    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", persist,
    )
    result = {
        "role": "tool",
        "tool_call_id": "call-1",
        "content": {"ok": True},
    }
    evidence = [{
        "tool_call_id": "call-1",
        "kind": "tool_result",
        "facts": ("real", "normalized"),
    }]

    publication = await runner._save_pending_tool_batch(
        object(), live, current_agent="default", turn=3, history=[],
        completed_call_id="call-1", result=result, evidence=evidence,
        commit=False,
    )

    persisted = captured["batch"]
    assert persisted["calls"][0]["state"] == "completed"
    assert persisted["calls"][0]["result"] == result
    assert persisted["evidence"] == [{
        "tool_call_id": "call-1",
        "kind": "tool_result",
        "facts": ["real", "normalized"],
    }]
    assert persisted["cursor"] == 1
    assert runner._pending_tool_batch == live
    runner._publish_pending_tool_batch(publication)
    assert runner._pending_tool_batch == persisted
    assert live == _pending_batch()
    result["content"]["ok"] = False
    evidence[0]["kind"] = "mutated"
    assert runner._pending_tool_batch["calls"][0]["result"]["content"]["ok"] is True
    assert runner._pending_tool_batch["evidence"][0]["kind"] == "tool_result"


@pytest.mark.parametrize(
    "result",
    [
        "plain string result",
        [{"tool_call_id": "call-1", "content": "nested in a list"}],
        7,
        {"content": "missing ownership"},
        {"tool_call_id": "", "content": "empty ownership"},
        {"tool_call_id": "   ", "content": "blank ownership"},
        {"tool_call_id": 123, "content": "non-string ownership"},
        {"tool_call_id": "call-2", "content": "wrong owner"},
    ],
    ids=[
        "string", "list", "scalar", "dict-without-id", "empty-id",
        "whitespace-id", "non-string-id", "mismatched-id",
    ],
)
async def test_runner_rejects_invalid_result_before_checkpoint(
        monkeypatch, result):
    runner = Runner("t1", "run-batch-invalid-result")
    live = _pending_batch()
    runner._pending_tool_batch = deepcopy(live)
    checkpoint = AsyncMock()
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )

    with pytest.raises(ValueError):
        await runner._save_pending_tool_batch(
            object(), live, current_agent="default", turn=3, history=[],
            completed_call_id="call-1", result=result,
            evidence=[{"tool_call_id": "call-1", "kind": "result"}],
            commit=False,
        )

    checkpoint.assert_not_awaited()
    assert runner._pending_tool_batch == live
    assert live == _pending_batch()


async def test_runner_failed_checkpoint_does_not_mutate_live_batch(monkeypatch):
    runner = Runner("t1", "run-batch-failure")
    assert hasattr(runner, "_save_pending_tool_batch"), (
        "Runner pending batch checkpoint helper is not implemented"
    )
    live = _pending_batch()
    runner._pending_tool_batch = deepcopy(live)
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint",
        AsyncMock(side_effect=RuntimeError("checkpoint failed")),
    )

    with pytest.raises(RuntimeError, match="checkpoint failed"):
        await runner._save_pending_tool_batch(
            object(), live, current_agent="default", turn=3, history=[],
            completed_call_id="call-1",
            result={"tool_call_id": "call-1", "content": "done"},
            evidence=[{"tool_call_id": "call-1", "kind": "result"}],
        )

    assert runner._pending_tool_batch == live
    assert live == _pending_batch()


async def test_runner_clears_fully_completed_batch_in_checkpoint(monkeypatch):
    runner = Runner("t1", "run-batch-clear")
    assert hasattr(runner, "_save_pending_tool_batch"), (
        "Runner pending batch checkpoint helper is not implemented"
    )
    live = _pending_batch(one_call=True)
    runner._pending_tool_batch = deepcopy(live)
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=2))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )

    result = {
        "role": "tool", "tool_call_id": "call-1", "content": "done",
    }
    publication = await runner._save_pending_tool_batch(
        object(), live, current_agent="default", turn=3, history=[],
        completed_call_id="call-1",
        result=result,
        evidence=[{"tool_call_id": "call-1", "kind": "result"}],
        commit=False,
    )

    assert checkpoint.await_args.kwargs["pending_tool_batch"] is None
    receipt = checkpoint.await_args.kwargs["completed_tool_batch_receipt"]
    assert receipt["schema_version"] == 1
    assert receipt["batch"]["calls"][0]["result"] == result
    assert checkpoint.await_args.kwargs["history"] == [result]
    assert runner._pending_tool_batch == live
    runner._publish_pending_tool_batch(publication)
    assert runner._pending_tool_batch is None


async def test_runner_final_completion_records_exact_result_once(monkeypatch):
    runner = Runner("t1", "run-batch-final-once")
    live = _pending_batch(one_call=True)
    runner._pending_tool_batch = deepcopy(live)
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=2))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )
    result = {
        "role": "tool", "tool_call_id": "call-1", "content": "done",
    }

    await runner._save_pending_tool_batch(
        object(), live, current_agent="default", turn=3,
        history=[deepcopy(result), deepcopy(result)],
        completed_call_id="call-1", result=result,
        evidence=[{"tool_call_id": "call-1", "kind": "result"}],
        commit=False,
    )

    assert checkpoint.await_args.kwargs["history"] == [result]


async def test_runner_validates_final_result_before_clearing_batch(monkeypatch):
    runner = Runner("t1", "run-batch-final-validation")
    live = _pending_batch(one_call=True)
    runner._pending_tool_batch = deepcopy(live)
    checkpoint = AsyncMock()
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )

    with pytest.raises(ValueError, match="JSON-serializable"):
        await runner._save_pending_tool_batch(
            object(), live, current_agent="default", turn=3, history=[],
            completed_call_id="call-1",
            result={"tool_call_id": "call-1", "content": object()},
            evidence=[{"tool_call_id": "call-1", "kind": "result"}],
            commit=False,
        )

    checkpoint.assert_not_awaited()
    assert runner._pending_tool_batch == live


async def _seed_pending_batch(db, run_id: str, batch: dict, history=None):
    await StateService.checkpoint(
        db, "t1", run_id, current_agent="default", turn=batch["turn"],
        history=list(history or []), pending_tool_batch=batch,
    )


async def test_runner_nonfinal_completion_is_durable_in_real_database(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    batch = _pending_batch()
    async with factory() as seed:
        await _seed_pending_batch(seed, "run-real-nonfinal", batch)
    runner = Runner("t1", "run-real-nonfinal")
    runner._pending_tool_batch = deepcopy(batch)
    result = {
        "role": "tool", "tool_call_id": "call-1", "content": {"ok": True},
    }
    evidence = [{"tool_call_id": "call-1", "kind": "tool_result"}]

    async with factory() as db:
        publication = await runner._save_pending_tool_batch(
            db, batch, current_agent="default", turn=3, history=[],
            completed_call_id="call-1", result=result, evidence=evidence,
        )

    async with factory() as verify:
        loaded = await load_checkpoint(verify, "run-real-nonfinal")
    persisted = loaded.data["pending_tool_batch"]
    assert publication["checkpoint_version"] == loaded.version == 2
    assert persisted["cursor"] == 1
    assert persisted["calls"][0]["result"] == result
    assert persisted["evidence"] == evidence
    assert loaded.data.get("completed_tool_batch_receipt") is None
    assert runner._pending_tool_batch == persisted


async def test_runner_final_completion_keeps_result_and_evidence_durable(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    batch = _pending_batch(one_call=True)
    initial_history = [{"role": "user", "content": "finish it"}]
    async with factory() as seed:
        await _seed_pending_batch(
            seed, "run-real-final", batch, history=initial_history,
        )
    runner = Runner("t1", "run-real-final")
    runner._pending_tool_batch = deepcopy(batch)
    result = {
        "role": "tool", "tool_call_id": "call-1",
        "content": {"answer": "durable"},
    }
    evidence = [{
        "tool_call_id": "call-1", "kind": "tool_result",
        "facts": ["complete"],
    }]

    async with factory() as db:
        publication = await runner._save_pending_tool_batch(
            db, batch, current_agent="default", turn=3,
            history=initial_history, completed_call_id="call-1",
            result=result, evidence=evidence,
        )

    async with factory() as verify:
        loaded = await load_checkpoint(verify, "run-real-final")
    assert loaded.data["pending_tool_batch"] is None
    assert loaded.data["messages"] == initial_history + [result]
    receipt = loaded.data["completed_tool_batch_receipt"]
    assert receipt["schema_version"] == 1
    assert receipt["batch"]["cursor"] == 1
    assert receipt["batch"]["calls"][0]["result"] == result
    assert receipt["batch"]["evidence"] == evidence
    assert publication["completed_tool_batch_receipt"] == receipt
    assert runner._pending_tool_batch is None
    assert runner._completed_tool_batch_receipt == receipt


async def test_runner_commit_false_requires_explicit_commit_and_publish(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    batch = _pending_batch()
    async with factory() as seed:
        await _seed_pending_batch(seed, "run-explicit-publish", batch)
    runner = Runner("t1", "run-explicit-publish")
    runner._pending_tool_batch = deepcopy(batch)
    result = {"role": "tool", "tool_call_id": "call-1", "content": "done"}

    async with factory() as db:
        async with runner._discipline.lock():
            publication = await runner._save_pending_tool_batch(
                db, batch, current_agent="default", turn=3, history=[],
                completed_call_id="call-1", result=result, evidence=[],
                commit=False,
            )
            assert runner._pending_tool_batch == batch
            await runner._discipline.commit(db)
        runner._publish_pending_tool_batch(publication)

    async with factory() as verify:
        loaded = await load_checkpoint(verify, "run-explicit-publish")
    assert loaded.data["pending_tool_batch"]["cursor"] == 1
    assert runner._pending_tool_batch == loaded.data["pending_tool_batch"]


async def test_runner_rollback_does_not_publish_or_advance_live_batch(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    batch = _pending_batch()
    async with factory() as seed:
        await _seed_pending_batch(seed, "run-rollback-batch", batch)
    runner = Runner("t1", "run-rollback-batch")
    runner._pending_tool_batch = deepcopy(batch)
    result = {"role": "tool", "tool_call_id": "call-1", "content": "done"}

    async with factory() as db:
        publication = await runner._save_pending_tool_batch(
            db, batch, current_agent="default", turn=3, history=[],
            completed_call_id="call-1", result=result, evidence=[],
            commit=False,
        )
        assert publication["pending_tool_batch"]["cursor"] == 1
        assert runner._pending_tool_batch == batch
        await db.rollback()

    async with factory() as verify:
        loaded = await load_checkpoint(verify, "run-rollback-batch")
    assert loaded.data["pending_tool_batch"] == batch
    assert runner._pending_tool_batch == batch


async def test_runner_shared_discipline_never_auto_publishes(monkeypatch):
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=2))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )

    async def deferred_commit(db):
        return None

    runner = Runner(
        "t1", "run-shared-discipline",
        discipline=SessionDiscipline(
            commit_fn=deferred_commit, commits_transaction=False),
    )
    batch = _pending_batch()
    runner._pending_tool_batch = deepcopy(batch)

    with pytest.raises(RuntimeError, match="explicit external commit"):
        await runner._save_pending_tool_batch(
            object(), batch, current_agent="default", turn=3, history=[],
        )

    checkpoint.assert_not_awaited()
    assert runner._pending_tool_batch == batch


async def test_runner_requires_batch_turn_to_match_outer_turn(monkeypatch):
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=2))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )
    runner = Runner("t1", "run-runner-turn-mismatch")
    batch = _pending_batch()
    runner._pending_tool_batch = deepcopy(batch)

    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await runner._save_pending_tool_batch(
            object(), batch, current_agent="default", turn=4, history=[],
            commit=False,
        )

    checkpoint.assert_not_awaited()
    assert runner._pending_tool_batch == batch


async def test_runner_rejects_equal_but_non_integer_outer_turn(monkeypatch):
    checkpoint = AsyncMock(return_value=SimpleNamespace(version=2))
    monkeypatch.setattr(
        "thor.execution.runner.StateService.checkpoint", checkpoint,
    )
    runner = Runner("t1", "run-runner-turn-type-mismatch")
    batch = _pending_batch()
    runner._pending_tool_batch = deepcopy(batch)

    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await runner._save_pending_tool_batch(
            object(), batch, current_agent="default", turn=3.0, history=[],
            commit=False,
        )

    checkpoint.assert_not_awaited()
    assert runner._pending_tool_batch == batch
