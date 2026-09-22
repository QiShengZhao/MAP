from __future__ import annotations

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (
    ExecutionInvocation,
    ExecutionDispatchOutbox,
    Message,
    Run,
    RunEvent,
    RunExecutionMode,
    RunStatus,
    Session,
    Skill,
)
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner, RunOutcome
from thor.runtime.agents import ResolvedAgent
from thor.runtime.agents import AgentRegistry
from thor.llm_runtime.guardrails import GuardrailBlocked


def _child_payload(question: str = "Research safely.") -> dict:
    return {
        "schema_version": 1,
        "question": question,
        "caller": {
            "run_id": "parent-run",
            "tool_call_id": "call-child",
            "agent_name": "caller",
            "turn": 2,
        },
        "max_turns": 8,
    }


async def _seed_child_graph(db_session, *, child_status=RunStatus.running):
    session = Session(
        id="delegation-runner-session",
        tenant_id="tenant-1",
        workspace_id="workspace-1",
        user_id="user-1",
        application_id="application-1",
    )
    parent = Run(
        id="parent-run",
        tenant_id="tenant-1",
        session_id=session.id,
        user_id="user-1",
        application_id="application-1",
        status=RunStatus.waiting_children,
        dispatch_generation=1,
        invocation_id="parent-invocation",
    )
    parent_invocation = ExecutionInvocation(
        id="parent-invocation",
        tenant_id="tenant-1",
        root_invocation_id="parent-invocation",
        execution_kind="run",
        execution_id=parent.id,
        application_id="application-1",
        environment="test",
        target_kind="agent",
        target_id="caller-id",
        target_version="v1",
        definition_digest="sha256:caller",
    )
    child = Run(
        id="child-run",
        tenant_id="tenant-1",
        session_id=session.id,
        user_id="user-1",
        application_id="application-1",
        status=child_status,
        execution_mode=RunExecutionMode.delegation,
        invocation_id="child-invocation",
        input_payload=_child_payload(),
        output_payload={},
        agent_config={"agent": "researcher"},
    )
    child_invocation = ExecutionInvocation(
        id="child-invocation",
        tenant_id="tenant-1",
        root_invocation_id=parent_invocation.id,
        parent_invocation_id=parent_invocation.id,
        execution_kind="run",
        execution_id=child.id,
        application_id="application-1",
        environment="test",
        target_kind="agent",
        target_id="researcher-id",
        target_version="v1",
        definition_digest="sha256:researcher",
        callsite_id="agent-tool:call-child",
    )
    wait = ExecutionWait(
        id="child-wait",
        tenant_id="tenant-1",
        invocation_id=child_invocation.id,
        parent_execution_kind="run",
        parent_execution_id=parent.id,
        parent_node_id="call-child",
        child_execution_kind="run",
        child_execution_id=child.id,
        resume_generation=1,
    )
    db_session.add_all([
        session,
        parent,
        parent_invocation,
        child,
        child_invocation,
        wait,
    ])
    await db_session.commit()
    return parent, child, wait


@pytest.mark.asyncio
async def test_delegation_history_uses_only_target_instructions_and_question(
        db_session, monkeypatch) -> None:
    from thor.memory.service import MemoryService

    _, child, _ = await _seed_child_graph(db_session)
    db_session.add_all([
        Message(
            tenant_id="tenant-1",
            session_id=child.session_id,
            role="user",
            content={"text": "private main-session history"},
        ),
        Skill(
            tenant_id="tenant-1",
            name="private-skill",
            instructions="private skill instructions",
            enabled=True,
        ),
    ])
    await db_session.commit()

    async def _forbidden(*args, **kwargs):
        raise AssertionError("delegation child must not read session memory")

    monkeypatch.setattr(MemoryService, "get_session_summary", _forbidden)
    monkeypatch.setattr(MemoryService, "search", _forbidden)
    agent = ResolvedAgent(
        name="researcher",
        instructions="Research with current policy.",
        model="gpt-4o-mini",
        definition_id="researcher-id",
    )
    runner = Runner(
        "tenant-1", child.id, "workspace-1",
        application_id="application-1")

    history = await runner._build_history(
        db_session, child, agent, tools=SimpleNamespace())

    assert history == [
        {"role": "system", "content": "Research with current policy."},
        {"role": "user", "content": "Research safely."},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("schema_version", 2),
    ("question", ""),
    ("max_turns", 7),
])
async def test_delegation_input_contract_fails_closed(
        db_session, field, value) -> None:
    _, child, _ = await _seed_child_graph(db_session)
    child.input_payload = {**child.input_payload, field: value}
    runner = Runner("tenant-1", child.id, "workspace-1")

    with pytest.raises(ValueError, match="delegation input"):
        runner._delegation_input(child)


@pytest.mark.asyncio
async def test_delegation_agent_resolution_never_falls_back_to_default(
        db_session) -> None:
    _, child, _ = await _seed_child_graph(db_session)
    fallback = ResolvedAgent(
        name="default", instructions="fallback", model="gpt-4o-mini")
    agents = AgentRegistry({"default": fallback}, [])
    agents.default_name = "default"

    with pytest.raises(GuardrailBlocked, match="no longer enabled"):
        Runner._select_agent(agents, child, "researcher")


@pytest.mark.asyncio
async def test_delegation_execution_revalidates_authorization_and_identity_graph(
        db_session) -> None:
    _, child, _ = await _seed_child_graph(db_session)
    target = ResolvedAgent(
        name="researcher",
        instructions="Research.",
        model="gpt-4o-mini",
        definition_id="researcher-id",
    )
    agents = AgentRegistry({"researcher": target}, ["researcher"])
    agents.default_name = "researcher"
    runner = Runner(
        "tenant-1", child.id, "workspace-1",
        application_id="application-1")

    await runner._validate_delegation_identity(db_session, child, agents)

    agents.agent_tools = []
    with pytest.raises(GuardrailBlocked, match="revoked"):
        await runner._validate_delegation_identity(
            db_session, child, agents)

    agents.agent_tools = ["researcher"]
    invocation = await db_session.get(
        ExecutionInvocation, child.invocation_id)
    invocation.target_id = "another-agent"
    await db_session.flush()
    with pytest.raises(GuardrailBlocked, match="inconsistent"):
        await runner._validate_delegation_identity(
            db_session, child, agents)

    child.agent_config = {
        "agent": "researcher",
        "paradigm": "reflexion",
    }
    invocation.target_id = "researcher-id"
    await db_session.flush()
    with pytest.raises(GuardrailBlocked, match="inconsistent"):
        await runner._validate_delegation_identity(
            db_session, child, agents)


@pytest.mark.asyncio
async def test_delegation_execute_settles_wait_when_runtime_resolution_fails(
        db_session, monkeypatch) -> None:
    _, child, _ = await _seed_child_graph(db_session)

    @asynccontextmanager
    async def _tenant_session(_tenant_id):
        yield db_session

    class _PauseController:
        def __init__(self, *_args, **_kwargs):
            pass

        async def start(self):
            pass

        async def stop(self):
            pass

    class _Usage:
        def __init__(self, *_args, **_kwargs):
            self._snapshot = {}

        def snapshot(self):
            return dict(self._snapshot)

        async def flush(self, _db):
            pass

    monkeypatch.setattr(runner_mod, "tenant_session", _tenant_session)
    monkeypatch.setattr(runner_mod, "PauseController", _PauseController)
    monkeypatch.setattr(runner_mod, "UsageMeter", _Usage)
    monkeypatch.setattr(
        runner_mod.PolicyService,
        "get",
        AsyncMock(side_effect=RuntimeError("revoked runtime binding")),
    )
    monkeypatch.setattr(
        runner_mod.SandboxManager,
        "release_for_run",
        AsyncMock(return_value=None),
    )
    runner = Runner(
        "tenant-1", child.id, "workspace-1",
        application_id="application-1")

    outcome = await runner.execute()

    assert outcome == RunOutcome.FAILED
    persisted_child = await db_session.get(Run, child.id)
    persisted_wait = await db_session.get(ExecutionWait, "child-wait")
    assert persisted_child.status == RunStatus.failed
    assert persisted_child.output_payload == {
        "schema_version": 1,
        "status": "failed",
        "content": "",
        "error": {
            "code": "delegation_failed",
            "message": "delegated agent failed",
        },
    }
    assert persisted_wait.status == "ready"
    assert persisted_wait.result == persisted_child.output_payload


@pytest.mark.asyncio
async def test_delegation_completion_writes_output_and_wait_not_message_memory(
        db_session, monkeypatch) -> None:
    from thor.memory.service import MemoryService

    parent, child, wait = await _seed_child_graph(db_session)
    calls = []

    async def _forbidden(*args, **kwargs):
        calls.append((args, kwargs))
        raise AssertionError("delegation completion must not update memory")

    monkeypatch.setattr(MemoryService, "update_session_summary", _forbidden)
    monkeypatch.setattr(MemoryService, "capture_candidates", _forbidden)
    runner = Runner(
        "tenant-1", child.id, "workspace-1",
        application_id="application-1")
    child_id = child.id
    usage = SimpleNamespace(snapshot=lambda: {"total_tokens": 12})

    await runner._finish(db_session, child, "delegated answer", usage)

    assert child.status == RunStatus.completed
    assert child.output_payload == {
        "schema_version": 1,
        "status": "completed",
        "content": "delegated answer",
        "error": {},
    }
    assert await db_session.scalar(select(func.count(Message.id)).where(
        Message.run_id == child.id)) == 0
    assert calls == []
    assert wait.status == "ready"
    assert wait.result == child.output_payload
    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.id == parent.id,
        Run.status == RunStatus.waiting_children,
    )) == 1
    events = list((await db_session.scalars(select(RunEvent).where(
        RunEvent.run_id == child.id,
    ).order_by(RunEvent.seq))).all())
    result_event = next(
        event for event in events
        if event.type == "agent.delegation.result")
    assert result_event.payload == {
        "child_run_id": child.id,
        "status": "completed",
        "settled_waits": 1,
    }
    assert "delegated answer" not in str(result_event.payload)

    with pytest.raises(ValueError, match="immutable"):
        await runner._finish(db_session, child, "changed answer", usage)
    persisted_child = await db_session.scalar(select(Run).where(
        Run.id == child_id,
        Run.tenant_id == "tenant-1",
    ))
    assert persisted_child.output_payload["content"] == "delegated answer"


@pytest.mark.asyncio
@pytest.mark.parametrize("terminal", ["failed", "cancelled"])
async def test_delegation_non_success_terminal_output_is_stable_and_sanitized(
        db_session, terminal) -> None:
    _, child, wait = await _seed_child_graph(db_session)
    runner = Runner("tenant-1", child.id, "workspace-1")
    usage = SimpleNamespace(snapshot=lambda: {})

    if terminal == "failed":
        await runner._fail(
            db_session,
            child,
            "postgresql://user:secret@host/db private stack",
            usage,
        )
    else:
        await runner._finish_delegation_cancelled(db_session, child, usage)

    assert child.status.value == terminal
    assert child.output_payload["schema_version"] == 1
    assert child.output_payload["status"] == terminal
    assert child.output_payload["content"] == ""
    assert set(child.output_payload["error"]) == {"code", "message"}
    assert "secret" not in child.output_payload["error"]["message"]
    assert wait.status == "ready"
    assert wait.result == child.output_payload
    events = list((await db_session.scalars(select(RunEvent).where(
        RunEvent.run_id == child.id,
    ))).all())
    assert "secret" not in str([event.payload for event in events])

    with pytest.raises(ValueError, match="immutable"):
        await runner._finish_delegation(
            db_session,
            child,
            status="completed",
            content="conflicting result",
            error_code="",
            error_message="",
            usage=usage,
        )


@pytest.mark.asyncio
async def test_delegation_terminal_rolls_back_if_wait_settlement_fails(
        db_session, monkeypatch) -> None:
    from thor.execution.waits import ExecutionWaitService

    _, child, _ = await _seed_child_graph(db_session)
    runner = Runner("tenant-1", child.id, "workspace-1")
    child_id = child.id
    usage = SimpleNamespace(snapshot=lambda: {})

    async def _fail(*args, **kwargs):
        raise RuntimeError("injected settlement failure")

    monkeypatch.setattr(ExecutionWaitService, "settle_run_child", _fail)
    with pytest.raises(RuntimeError, match="settlement"):
        await runner._finish(db_session, child, "answer", usage)

    refreshed = await db_session.get(Run, child_id)
    assert refreshed.status == RunStatus.running
    assert refreshed.output_payload == {}
    assert await db_session.scalar(select(func.count(RunEvent.id)).where(
        RunEvent.run_id == child_id)) == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("wait_terminal", ["timed_out", "cancelled"])
async def test_late_child_terminal_does_not_revive_closed_parent_wait(
        db_session, wait_terminal) -> None:
    parent, child, wait = await _seed_child_graph(db_session)
    if wait_terminal == "timed_out":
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
    else:
        wait.status = "cancelled"
        parent.status = RunStatus.cancelled
    await db_session.commit()
    runner = Runner("tenant-1", child.id, "workspace-1")
    usage = SimpleNamespace(snapshot=lambda: {})

    await runner._finish(db_session, child, "late answer", usage)

    assert child.status == RunStatus.completed
    assert wait.status == ("ready" if wait_terminal == "timed_out"
                           else "cancelled")
    assert wait.result_status == ("timed_out" if wait_terminal == "timed_out"
                                  else "")
    assert await db_session.scalar(select(func.count(
        ExecutionDispatchOutbox.id)).where(
            ExecutionDispatchOutbox.execution_id == parent.id,
        )) == 0
