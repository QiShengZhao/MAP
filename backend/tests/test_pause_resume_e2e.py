"""pause/resume 端到端：检查点往返 + API 恢复入队。"""
from copy import deepcopy
import inspect
import json
from datetime import datetime
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import (ExecutionInvocation, Run, RunState, RunStatus,
                                Session)
from thor.execution.runner import Runner
from thor.runtime import state as state_mod
from thor.runtime.state import Checkpoint, StateService, load_checkpoint, save_checkpoint
from thor.scheduling import queue as queue_mod


def _schema4_batch() -> dict:
    assistant_message = {
        "role": "assistant",
        "content": "I will run both tools.",
        "tool_calls": [
            {"id": "original-call-1", "name": "echo", "args": {"x": 1}},
            {"id": "original-call-2", "name": "ask_agent_research", "args": {
                "question": "check",
            }},
            {"id": "original-call-3", "name": "lookup", "args": {"q": "after"}},
        ],
    }
    return {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": assistant_message,
        "calls": [
            {
                "id": "original-call-1", "name": "echo", "args": {"x": 1},
                "state": "completed",
                "result": {
                    "role": "tool", "tool_call_id": "original-call-1",
                    "content": {"ok": True},
                },
            },
            {
                "id": "original-call-2", "name": "ask_agent_research",
                "args": {"question": "check"}, "state": "waiting", "result": None,
            },
            {
                "id": "original-call-3", "name": "lookup",
                "args": {"q": "after"}, "state": "pending", "result": None,
            },
        ],
        "cursor": 1,
        "evidence": [{
            "tool_call_id": "original-call-1",
            "kind": "tool_result",
            "facts": ("observed", {"ok": True}),
        }],
    }


def _completed_batch_receipt() -> dict:
    batch = _schema4_batch()
    for call in batch["calls"][1:]:
        call["state"] = "completed"
        call["result"] = {
            "role": "tool",
            "tool_call_id": call["id"],
            "content": {"completed": call["id"]},
        }
        batch["evidence"].append({
            "tool_call_id": call["id"],
            "kind": "tool_result",
            "facts": [call["id"]],
        })
    batch["cursor"] = len(batch["calls"])
    return {"schema_version": 1, "batch": batch}


def _normalize(batch):
    assert hasattr(state_mod, "normalize_pending_tool_batch"), (
        "schema-4 pending tool batch normalization is not implemented"
    )
    return state_mod.normalize_pending_tool_batch(batch)


def _replace(batch: dict, **changes) -> dict:
    changed = deepcopy(batch)
    changed.update(changes)
    return changed


def _replace_call(batch: dict, index: int, **changes) -> dict:
    changed = deepcopy(batch)
    changed["calls"][index].update(changes)
    return changed


def _without(batch: dict, key: str) -> dict:
    changed = deepcopy(batch)
    changed.pop(key)
    return changed


def _without_call(batch: dict, index: int, key: str) -> dict:
    changed = deepcopy(batch)
    changed["calls"][index].pop(key)
    return changed


@pytest.fixture
async def pause_resume_ctx(client, redis, monkeypatch):
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    cred = {"email": "pause@x.com", "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register", json={
        **cred, "tenant_name": "pause-resume",
    })).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    h = {"Authorization": f"Bearer {tok}"}
    ws = (await client.post("/v1/workspaces", headers=h,
                            json={"name": "Pause WS"})).json()["workspace_id"]
    return reg, tok, h, ws, redis


async def test_pause_checkpoint_and_restore_roundtrip(pause_resume_ctx, db_session):
    from thor_platform import db as db_mod

    reg, _, _, ws, _ = pause_resume_ctx
    run = Run(id="run-pause-1", tenant_id=reg["tenant_id"], session_id="s1",
              user_id=reg["user_id"], status=RunStatus.running)
    db_session.add(run)
    await db_session.commit()

    runner = Runner(reg["tenant_id"], "run-pause-1", ws)
    history = [{"role": "user", "content": "hello"}]
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    usage = SimpleNamespace(snapshot=lambda: {"tokens": 0})

    async def noop_emit(*args, **kwargs):
        return None

    runner.emit = noop_emit
    runner.seq = 1
    runner._tool_results = {"tc-1": "cached"}
    pending_batch = _schema4_batch()
    assert hasattr(runner, "_pending_tool_batch"), (
        "Runner needs an explicit pending tool batch field"
    )
    runner._pending_tool_batch = _normalize(pending_batch)

    async with db_mod.tenant_session(reg["tenant_id"]) as db:
        await runner._do_pause(
            db, run, current, turn=2, history=history,
            paused_from="running", reason="manual:test", usage=usage,
        )
        refreshed = await db.get(Run, "run-pause-1")
        assert refreshed.status == RunStatus.paused

    async with db_mod.tenant_session(reg["tenant_id"]) as db:
        from thor.runtime.agents import AgentRegistry

        agents = await AgentRegistry.load(db, reg["tenant_id"])
        usage2 = SimpleNamespace(snapshot=lambda: {}, restore=lambda x: None)
        restored = await runner._restore_from_checkpoint(db, run, agents, usage2)
        assert restored is not None
        agent, turn, hist = restored
        assert turn == 2
        assert hist == history
        assert runner._tool_results.get("tc-1") == "cached"
        assert runner._pending_tool_batch == _normalize(pending_batch)
        assert runner._pending_approval is None
        assert runner._checkpoint_version == 1


async def test_resume_api_requeues_paused_run(client, pause_resume_ctx, monkeypatch):
    from thor_platform import db as db_mod

    reg, _, h, ws, redis = pause_resume_ctx
    async with db_mod.tenant_session(reg["tenant_id"]) as db:
        session = Session(
            id="s2", tenant_id=reg["tenant_id"], workspace_id=ws,
            user_id=reg["user_id"], application_id="pause-app")
        run = Run(
            id="run-pause-2", tenant_id=reg["tenant_id"], session_id="s2",
            user_id=reg["user_id"], application_id="pause-app",
            status=RunStatus.paused, paused_at=datetime.utcnow(),
            invocation_id="run-pause-2-invocation")
        invocation = ExecutionInvocation(
            id="run-pause-2-invocation", tenant_id=reg["tenant_id"],
            root_invocation_id="run-pause-2-invocation",
            execution_kind="run", execution_id=run.id,
            application_id="pause-app", target_kind="agent",
            target_id="agent-1")
        db.add_all([session, run, invocation])
        await db.commit()

    monkeypatch.setattr(queue_mod, "redis_client", redis)
    resp = await client.post("/v1/risk/runs/run-pause-2/resume", headers=h)
    assert resp.status_code == 202
    entries = await redis.xrange(queue_mod.STREAM)
    assert len(entries) == 1
    payload = json.loads(entries[0][1]["data"])
    assert payload["run_id"] == "run-pause-2"
    assert payload.get("resume") is True
    assert payload["manual_resume"] is True
    assert payload["dispatch_generation"] == 0
    assert payload["workspace_id"] == ws
    assert payload["application_id"] == "pause-app"


async def test_schema4_checkpoint_roundtrips_exact_normalized_batch(db_session):
    assert state_mod.CHECKPOINT_SCHEMA_VERSION == 4, (
        "new checkpoints must use schema 4"
    )
    assert "pending_tool_batch" in inspect.signature(
        StateService.checkpoint,
    ).parameters, "StateService.checkpoint must accept pending_tool_batch"
    original = _schema4_batch()
    expected = deepcopy(original)
    expected["evidence"][0]["facts"] = ["observed", {"ok": True}]
    approval = {"approval_id": "approval-1", "tool_call_id": "legacy-call"}

    await StateService.checkpoint(
        db_session, "t1", "run-schema4-roundtrip",
        current_agent="default", turn=2,
        history=[{"role": "user", "content": "go"}],
        pending_tool_call=approval, pending_tool_batch=original,
    )
    original["calls"].reverse()
    original["assistant_message"]["content"] = "mutated"
    original["evidence"][0]["facts"] = []

    row = await db_session.get(RunState, "run-schema4-roundtrip")
    loaded = await load_checkpoint(db_session, "run-schema4-roundtrip")
    assert row.state["_schema"] == 4
    assert row.pending_tool_call == approval
    assert row.pending_tool_call != expected
    assert row.state["pending_approval"] == approval
    assert row.state["pending_tool_batch"] == expected
    assert loaded.data["pending_tool_batch"] == expected
    assert [call["id"] for call in loaded.data["pending_tool_batch"]["calls"]] == [
        "original-call-1", "original-call-2", "original-call-3",
    ]
    assert loaded.data["pending_tool_batch"]["assistant_message"] == (
        expected["assistant_message"]
    )

    loaded.data["pending_tool_batch"]["calls"][0]["args"]["x"] = 999
    loaded_again = await load_checkpoint(db_session, "run-schema4-roundtrip")
    assert loaded_again.data["pending_tool_batch"] == expected


async def test_legacy_schema3_restores_without_untrusted_pending_batch(db_session):
    history = [{"role": "user", "content": "legacy"}]
    approval = {"approval_id": "approval-old", "tool_call_id": "approval-call"}
    db_session.add(RunState(
        run_id="run-schema3-legacy", tenant_id="t1", current_agent="default",
        turn=4, history=history, pending_tool_call=approval, version=7,
        state={
            "_schema": 3,
            "messages": history,
            "history": history,
            "iteration": 4,
            "current_agent": "default",
            "pending_approval": approval,
            "pending_tool_batch": {
                "schema_version": 999,
                "calls": "untrusted legacy lookalike",
            },
        },
    ))
    await db_session.commit()

    loaded = await load_checkpoint(db_session, "run-schema3-legacy")
    assert loaded.data.get("pending_tool_batch") is None

    runner = Runner("t1", "run-schema3-legacy")
    assert hasattr(runner, "_pending_tool_batch"), (
        "Runner needs an explicit pending tool batch field"
    )
    current = SimpleNamespace(name="default")
    agents = SimpleNamespace(default_name="default", get=lambda name: current)
    usage = SimpleNamespace(restore=lambda value: None)

    async def noop_emit(*args, **kwargs):
        return None

    runner.emit = noop_emit
    restored = await runner._restore_from_checkpoint(
        db_session, SimpleNamespace(), agents, usage,
    )

    assert restored == (current, 4, history)
    assert runner._pending_tool_batch is None
    assert runner._pending_approval == approval
    assert runner._checkpoint_version == 7


@pytest.mark.parametrize(
    "malformed",
    [
        [],
        _replace(_schema4_batch(), schema_version=2),
        _replace(_schema4_batch(), schema_version=True),
        _replace(_schema4_batch(), turn=-1),
        _replace(_schema4_batch(), turn=True),
        _without(_schema4_batch(), "assistant_message"),
        _replace(_schema4_batch(), assistant_message="not-a-message"),
        _replace(_schema4_batch(), calls=[]),
        _replace(_schema4_batch(), calls=["not-a-call"]),
        _without_call(_schema4_batch(), 1, "id"),
        _without_call(_schema4_batch(), 1, "name"),
        _without_call(_schema4_batch(), 1, "args"),
        _without_call(_schema4_batch(), 1, "state"),
        _replace_call(_schema4_batch(), 0, id=""),
        _replace_call(_schema4_batch(), 1, name=""),
        _replace_call(_schema4_batch(), 1, args=[]),
        _replace_call(_schema4_batch(), 1, id="original-call-1"),
        _replace_call(_schema4_batch(), 1, state="unknown"),
        _without_call(_schema4_batch(), 0, "result"),
        _replace(_schema4_batch(), cursor=-1),
        _replace(_schema4_batch(), cursor=3),
        _replace_call(_schema4_batch(), 0, state="pending", result=None),
        _replace_call(_schema4_batch(), 2, state="waiting"),
        _replace_call(_schema4_batch(), 0, result=None),
        _replace_call(_schema4_batch(), 1, result={"content": "too early"}),
        _replace_call(_schema4_batch(), 2, result={"content": "too early"}),
        _replace(_schema4_batch(), cursor=True),
        _replace(_schema4_batch(), evidence="not-a-list"),
        _replace(_schema4_batch(), evidence=["not-an-object"]),
        _replace(_schema4_batch(), evidence=[{"kind": "missing-id"}]),
        _replace(_schema4_batch(), evidence=[{"tool_call_id": ""}]),
        _replace(_schema4_batch(), evidence=[{"tool_call_id": "missing-call"}]),
        _replace(_schema4_batch(), evidence=[{"tool_call_id": "original-call-2"}]),
        _replace_call(
            _schema4_batch(), 0,
            result={"tool_call_id": "missing-call", "content": "wrong"},
        ),
    ],
)
def test_pending_tool_batch_rejects_malformed_contract(malformed):
    with pytest.raises((TypeError, ValueError)):
        _normalize(malformed)


@pytest.mark.parametrize(
    "result",
    [
        "plain string result",
        [{"tool_call_id": "original-call-1", "content": "nested in a list"}],
        7,
        {"content": "missing ownership"},
        {"tool_call_id": "", "content": "empty ownership"},
        {"tool_call_id": "   ", "content": "blank ownership"},
        {"tool_call_id": 123, "content": "non-string ownership"},
        {"tool_call_id": "original-call-2", "content": "wrong owner"},
    ],
    ids=[
        "string", "list", "scalar", "dict-without-id", "empty-id",
        "whitespace-id", "non-string-id", "mismatched-id",
    ],
)
def test_completed_result_requires_exact_tool_call_identity(result):
    batch = _replace_call(_schema4_batch(), 0, result=result)

    with pytest.raises(ValueError):
        _normalize(batch)


@pytest.mark.parametrize("schema_version", [1.0, "1"], ids=["float", "string"])
def test_pending_batch_schema_version_requires_exact_integer(schema_version):
    with pytest.raises(ValueError, match="schema_version must be integer 1"):
        _normalize(_replace(_schema4_batch(), schema_version=schema_version))


async def test_schema4_load_rejects_malformed_pending_batch(db_session):
    db_session.add(RunState(
        run_id="run-schema4-malformed", tenant_id="t1", version=1,
        state={
            "_schema": 4,
            "messages": [],
            "pending_tool_batch": _replace(_schema4_batch(), cursor=99),
        },
    ))
    await db_session.commit()

    with pytest.raises(ValueError):
        await load_checkpoint(db_session, "run-schema4-malformed")


async def test_save_checkpoint_rejects_non_json_pending_batch(db_session):
    batch = _schema4_batch()
    batch["calls"][1]["args"] = {"bad": object()}
    cp = Checkpoint("run-schema4-json", "t1", {
        "messages": [], "current_agent": "default",
        "pending_tool_batch": batch,
    })

    with pytest.raises((TypeError, ValueError)):
        await save_checkpoint(db_session, cp)


async def test_save_checkpoint_detaches_caller_owned_batch(db_session):
    batch = _schema4_batch()
    expected = _normalize(batch)
    cp = Checkpoint("run-schema4-detached", "t1", {
        "messages": [], "current_agent": "default",
        "iteration": 2, "turn": 2,
        "pending_tool_batch": batch,
    })

    await save_checkpoint(db_session, cp)
    cp.data["pending_tool_batch"]["calls"][0]["id"] = "mutated-after-save"

    loaded = await load_checkpoint(db_session, "run-schema4-detached")
    assert loaded.data["pending_tool_batch"] == expected


async def test_commit_false_rollback_preserves_caller_and_allows_retry(
        db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    cp = Checkpoint("run-rollback-retry", "t1", {
        "messages": [{"role": "user", "content": "seed"}],
        "history": [{"role": "user", "content": "seed"}],
        "current_agent": "default", "iteration": 2, "turn": 2,
    })
    async with factory() as seed:
        await save_checkpoint(seed, cp)
    assert cp.version == 1

    retry_history = [{"role": "user", "content": "retry after rollback"}]
    cp.data["messages"] = deepcopy(retry_history)
    cp.data["history"] = deepcopy(retry_history)
    before_data = deepcopy(cp.data)
    before_version = cp.version

    async with factory() as rolled_back:
        candidate = await save_checkpoint(rolled_back, cp, commit=False)
        assert candidate is not cp
        assert candidate.version == before_version + 1
        assert cp.version == before_version
        assert cp.data == before_data
        await rolled_back.rollback()

    assert cp.version == before_version
    assert cp.data == before_data
    async with factory() as retry:
        candidate = await save_checkpoint(retry, cp, commit=False)
        await retry.commit()
    state_mod.publish_checkpoint(cp, candidate)

    assert cp.version == before_version + 1
    assert cp.data == candidate.data
    async with factory() as verify:
        loaded = await load_checkpoint(verify, cp.run_id)
    assert loaded.version == cp.version
    assert loaded.data["messages"] == retry_history


@pytest.mark.parametrize(
    "field",
    ["pending_tool_batch", "completed_tool_batch_receipt"],
)
async def test_save_checkpoint_rejects_batch_turn_mismatch(
        db_session, field):
    payload = (_schema4_batch() if field == "pending_tool_batch"
               else _completed_batch_receipt())
    cp = Checkpoint(f"run-save-turn-mismatch-{field}", "t1", {
        "messages": [], "history": [], "current_agent": "default",
        "iteration": 3, "turn": 3, field: payload,
    })

    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await save_checkpoint(db_session, cp)


@pytest.mark.parametrize(
    "field",
    ["pending_tool_batch", "completed_tool_batch_receipt"],
)
async def test_load_checkpoint_rejects_batch_turn_mismatch(db_session, field):
    payload = (_schema4_batch() if field == "pending_tool_batch"
               else _completed_batch_receipt())
    run_id = f"run-load-turn-mismatch-{field}"
    db_session.add(RunState(
        run_id=run_id, tenant_id="t1", version=1,
        state={
            "_schema": 4, "messages": [], "history": [],
            "current_agent": "default", "iteration": 3, "turn": 3,
            field: payload,
        },
    ))
    await db_session.commit()

    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await load_checkpoint(db_session, run_id)


@pytest.mark.parametrize("schema", [1, 2, 3])
async def test_legacy_schema_ignores_untrusted_batch_fields(db_session, schema):
    run_id = f"run-schema{schema}-compat"
    db_session.add(RunState(
        run_id=run_id, tenant_id="t1", version=1,
        state={
            "_schema": schema,
            "messages": [{"role": "user", "content": "legacy"}],
            "pending_tool_batch": {"untrusted": True},
            "completed_tool_batch_receipt": {"untrusted": True},
        },
    ))
    await db_session.commit()

    loaded = await load_checkpoint(db_session, run_id)

    assert loaded.data.get("pending_tool_batch") is None
    assert loaded.data.get("completed_tool_batch_receipt") is None


@pytest.mark.parametrize(
    "schema",
    [True, 0, -1, 1.0, "1", 5],
    ids=["bool", "zero", "negative", "float", "string", "too-new"],
)
async def test_checkpoint_schema_must_be_exact_supported_integer(
        db_session, schema):
    run_id = f"run-invalid-schema-{type(schema).__name__}-{schema}"
    db_session.add(RunState(
        run_id=run_id, tenant_id="t1", version=1,
        state={"_schema": schema, "messages": []},
    ))
    await db_session.commit()

    with pytest.raises(
            ValueError, match="checkpoint _schema must be an integer from 1 to 4"):
        await load_checkpoint(db_session, run_id)


@pytest.mark.parametrize(
    "location",
    ["args", "result", "evidence", "assistant_message"],
)
def test_pending_batch_rejects_mapping_key_collisions(location):
    batch = _schema4_batch()
    collision = {1: "integer", "1": "string"}
    if location == "args":
        batch["calls"][1]["args"]["collision"] = collision
    elif location == "result":
        batch["calls"][0]["result"]["content"] = collision
    elif location == "evidence":
        batch["evidence"][0]["collision"] = collision
    else:
        batch["assistant_message"]["collision"] = collision

    with pytest.raises(ValueError, match="mapping keys must be strings"):
        _normalize(batch)


async def test_state_service_requires_batch_turn_to_match_outer_turn(db_session):
    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await StateService.checkpoint(
            db_session, "t1", "run-turn-mismatch",
            current_agent="default", turn=3, history=[],
            pending_tool_batch=_schema4_batch(),
        )


async def test_state_service_rejects_equal_but_non_integer_outer_turn(db_session):
    with pytest.raises(ValueError, match="batch turn must match checkpoint turn"):
        await StateService.checkpoint(
            db_session, "t1", "run-turn-type-mismatch",
            current_agent="default", turn=2.0, history=[],
            pending_tool_batch=_schema4_batch(),
        )


async def test_schema4_load_rejects_malformed_completed_receipt(db_session):
    receipt = _completed_batch_receipt()
    receipt["schema_version"] = 2
    db_session.add(RunState(
        run_id="run-malformed-receipt", tenant_id="t1", version=1,
        state={
            "_schema": 4,
            "messages": [],
            "pending_tool_batch": None,
            "completed_tool_batch_receipt": receipt,
        },
    ))
    await db_session.commit()

    with pytest.raises(ValueError, match="completed tool batch receipt"):
        await load_checkpoint(db_session, "run-malformed-receipt")


async def test_completed_receipt_schema_version_requires_exact_integer(db_session):
    receipt = _completed_batch_receipt()
    receipt["schema_version"] = 1.0
    db_session.add(RunState(
        run_id="run-float-receipt-schema", tenant_id="t1", version=1,
        state={
            "_schema": 4,
            "messages": [],
            "pending_tool_batch": None,
            "completed_tool_batch_receipt": receipt,
        },
    ))
    await db_session.commit()

    with pytest.raises(ValueError, match="completed tool batch receipt"):
        await load_checkpoint(db_session, "run-float-receipt-schema")


async def test_checkpoint_compare_and_swap_and_unique_s3_keys(
        db_engine, monkeypatch):
    stale_type = getattr(state_mod, "StaleCheckpoint", None)
    assert stale_type is not None, "checkpoint CAS must expose StaleCheckpoint"
    from thor_platform.config import settings
    from thor_platform.object_storage import object_storage

    stored = {}

    async def fake_put(key, data, mime="application/octet-stream"):
        stored[key] = data

    async def fake_get(key):
        return stored[key]

    monkeypatch.setattr(object_storage, "put", fake_put)
    monkeypatch.setattr(object_storage, "get", fake_get)
    monkeypatch.setattr(settings, "CHECKPOINT_S3_THRESHOLD_MESSAGES", 2)
    monkeypatch.setattr(settings, "CHECKPOINT_INLINE_TAIL_MESSAGES", 1)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    batch = _schema4_batch()
    async with factory() as seed:
        await StateService.checkpoint(
            seed, "t1", "run-cas", current_agent="default", turn=2,
            history=[{"role": "user", "content": "seed"}],
            pending_tool_batch=batch,
        )

    async with factory() as first, factory() as second:
        first_cp = await load_checkpoint(first, "run-cas")
        second_cp = await load_checkpoint(second, "run-cas")
        assert first_cp.version == second_cp.version == 1
        winner_history = [
            {"role": "user", "content": f"winner-{index}"}
            for index in range(4)
        ]
        loser_history = [
            {"role": "user", "content": f"loser-{index}"}
            for index in range(4)
        ]
        first_cp.data["messages"] = winner_history
        first_cp.data["history"] = winner_history
        second_cp.data["messages"] = loser_history
        second_cp.data["history"] = loser_history

        await save_checkpoint(first, first_cp)
        with pytest.raises(stale_type):
            await save_checkpoint(second, second_cp)
        assert first_cp.version == 2
        assert second_cp.version == 1
        await second.rollback()

    keys = list(stored)
    assert len(keys) == 2
    assert len(set(keys)) == 2
    assert all("/v2-" in key for key in keys)
    async with factory() as verify:
        loaded = await load_checkpoint(verify, "run-cas")
        assert loaded.data["messages"] == winner_history
        assert loaded.data["pending_tool_batch"] == _normalize(batch)
        assert loaded.data["messages_ref"] in stored
        assert json.loads(stored[loaded.data["messages_ref"]])["messages"] == (
            winner_history
        )


async def test_checkpoint_new_row_race_fails_closed(db_engine):
    stale_type = getattr(state_mod, "StaleCheckpoint", None)
    assert stale_type is not None, "checkpoint insert races must fail stale"
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    first_cp = Checkpoint("run-new-race", "t1", {
        "messages": [], "history": [], "current_agent": "default",
    }, version=None)
    second_cp = Checkpoint("run-new-race", "t1", {
        "messages": [], "history": [], "current_agent": "default",
    }, version=None)

    async with factory() as first:
        await save_checkpoint(first, first_cp)
    async with factory() as second:
        with pytest.raises(stale_type):
            await save_checkpoint(second, second_cp)
        await second.rollback()

    assert first_cp.version == 1
    assert second_cp.version is None
