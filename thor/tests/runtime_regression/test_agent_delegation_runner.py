from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta
import json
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
from thor.execution.delegation import (
    AgentDelegationResult,
    AgentDelegationService,
)
from thor.execution.runner import Runner, RunOutcome
from thor.execution.session_discipline import SessionDiscipline
from thor.runtime.agents import ResolvedAgent
from thor.runtime.agents import AgentRegistry
from thor.llm_runtime.guardrails import GuardrailBlocked
from thor.llm_runtime.model_provider import ModelResult, ToolCall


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
async def test_parent_batch_starts_durable_delegation_and_stops_at_wait(
        db_session, monkeypatch) -> None:
    calls = [
        ToolCall("call-before", "before", {"value": 1}),
        ToolCall(
            "call-handoff", "transfer_to_planner",
            {"reason": "planning needed"}),
        ToolCall(
            "call-child", "ask_agent_researcher",
            {"question": "Research safely."}),
        ToolCall("call-after", "after", {"value": 2}),
    ]
    result = ModelResult(
        content="",
        tool_calls=calls,
        usage={"prompt": 1, "completion": 1},
        provider="test",
        cost_usd=0.01,
    )

    class _Router:
        @staticmethod
        def estimate_tokens(_history):
            return 1, 1

        @staticmethod
        def estimate_cost_usd(*_args):
            return 0.01

        async def chat(self, *_args, **_kwargs):
            return result

    class _Usage:
        cost_usd = 0.0

        def add_tokens(self, *_args, **_kwargs):
            pass

        async def check_token_quota(self, _policy):
            pass

        def snapshot(self):
            return {"total_tokens": 2}

    target = ResolvedAgent(
        name="researcher",
        instructions="Research.",
        model="test-model",
        definition_id="researcher-id",
    )
    current = ResolvedAgent(
        name="caller",
        instructions="Delegate.",
        model="test-model",
        definition_id="caller-id",
    )
    planner = ResolvedAgent(
        name="planner",
        instructions="Plan.",
        model="test-model",
        definition_id="planner-id",
    )
    agents = AgentRegistry(
        {
            "caller": current,
            "planner": planner,
            "researcher": target,
        },
        ["researcher"],
    )
    agents.default_name = "caller"
    run = Run(
        id="parent-batch-run",
        tenant_id="tenant-1",
        session_id="session-1",
        user_id="user-1",
        application_id="application-1",
        invocation_id="parent-invocation",
        status=RunStatus.running,
        agent_config={"agent": "caller"},
    )
    history = [{"role": "user", "content": "do the work"}]
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    runner = Runner(
        "tenant-1", run.id, "workspace-1",
        application_id="application-1",
        discipline=SessionDiscipline(
            commit_fn=AsyncMock(return_value=None),
            commits_transaction=True,
        ))
    runner.pause_ctl = SimpleNamespace(
        pause_requested=AsyncMock(return_value=None))
    emitted = []
    runner.emit = AsyncMock(
        side_effect=lambda _db, event_type, payload:
        emitted.append((event_type, payload)))
    runner._run_sub_agent = AsyncMock(
        side_effect=AssertionError("inline sub-agent path is forbidden"))
    executed = []

    async def _execute(
            _db, _run, _tools, _policy, _usage, call, *, evidence=None):
        executed.append(call.id)
        if evidence is not None:
            evidence.tool_calls.append(runner_mod.ToolCallEvidence(
                name=call.name,
                version=1,
                args=dict(call.args),
                result={"raw": f"result-{call.id}"},
                approval_required=False,
                approval_obtained=False,
            ))
        return f"result-{call.id}"

    runner._execute_tool = AsyncMock(side_effect=_execute)
    versions = iter(range(1, 20))
    monkeypatch.setattr(
        runner_mod.StateService,
        "checkpoint",
        AsyncMock(side_effect=lambda *_args, **_kwargs:
                  SimpleNamespace(version=next(versions))),
    )
    monkeypatch.setattr(
        runner_mod.ModelRouter,
        "get",
        lambda: _Router(),
    )
    monkeypatch.setattr(
        runner_mod.BillingService,
        "get_tenant_newapi_token",
        AsyncMock(return_value=""),
    )
    monkeypatch.setattr(
        runner_mod.BillingService,
        "check_monthly_quota",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        runner_mod.BudgetGuard,
        "reserve",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.BudgetGuard,
        "settle",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.CostTimeseries,
        "record",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.redis_client,
        "get",
        AsyncMock(return_value=None),
    )
    start = AsyncMock(return_value=AgentDelegationResult(
        parent_run_id=run.id,
        child_run_id="child-run",
        child_invocation_id="child-invocation",
        wait_id="child-wait",
        outbox_id="child-outbox",
        resume_generation=1,
        checkpoint_version=5,
    ))
    monkeypatch.setattr(AgentDelegationService, "start", start)

    outcome = await runner._agent_loop(
        db_session, run, agents, current, tools, {}, _Usage(), history, 0)

    assert outcome == RunOutcome.WAITING
    assert executed == ["call-before"]
    runner._run_sub_agent.assert_not_awaited()
    start.assert_awaited_once()
    kwargs = start.await_args.kwargs
    assert kwargs["assistant_message"] == result.as_message()
    assert kwargs["ordered_calls"] == [
        {"id": call.id, "name": call.name, "args": call.args}
        for call in calls
    ]
    assert kwargs["caller_agent_name"] == "planner"
    assert kwargs["commit_transaction"] is False
    assert kwargs["cursor"] == 2
    assert kwargs["prior_results"] == {
        "call-before": {
            "role": "tool",
            "tool_call_id": "call-before",
            "content": "result-call-before",
        },
        "call-handoff": {
            "role": "tool",
            "tool_call_id": "call-handoff",
            "content": json.dumps({"handoff": "planner", "ok": True}),
        },
    }
    assert runner._pending_tool_batch["cursor"] == 2
    assert runner._pending_tool_batch["calls"][2]["state"] == "waiting"
    assert [event for event, _payload in emitted
            if event.startswith("agent.delegation.")] == [
                "agent.delegation.created",
                "agent.delegation.waiting",
            ]
    compat_start = [payload for event, payload in emitted
                    if event == "agent.tool.start"]
    assert compat_start == [{
        "agent": "researcher",
        "question": "[delegated]",
        "call_id": "call-child",
        "child_run_id": "child-run",
    }]
    assert "Research safely." not in str(emitted)


@pytest.mark.asyncio
async def test_parent_resume_with_pending_wait_does_not_requery_model_or_advance(
        db_session, monkeypatch) -> None:
    parent, _child, wait = await _seed_child_graph(db_session)
    assistant_message = ModelResult(
        content="",
        tool_calls=[
            ToolCall("call-before", "before", {"value": 1}),
            ToolCall(
                "call-child", "ask_agent_researcher",
                {"question": "Research safely."}),
        ],
    ).as_message()
    completed_message = {
        "role": "tool",
        "tool_call_id": "call-before",
        "content": "before-result",
    }
    batch = {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": assistant_message,
        "calls": [
            {
                "id": "call-before",
                "name": "before",
                "args": {"value": 1},
                "state": "completed",
                "result": completed_message,
            },
            {
                "id": "call-child",
                "name": "ask_agent_researcher",
                "args": {"question": "Research safely."},
                "state": "waiting",
                "result": None,
            },
        ],
        "cursor": 1,
        "evidence": [],
    }
    caller = ResolvedAgent(
        name="caller",
        instructions="Delegate.",
        model="test-model",
        definition_id="caller-id",
    )
    researcher = ResolvedAgent(
        name="researcher",
        instructions="Research.",
        model="test-model",
        definition_id="researcher-id",
    )
    agents = AgentRegistry(
        {"caller": caller, "researcher": researcher}, ["researcher"])
    agents.default_name = "caller"
    runner = Runner(
        "tenant-1", parent.id, "workspace-1",
        application_id="application-1")
    runner._pending_tool_batch = batch
    runner._execute_tool = AsyncMock(
        side_effect=AssertionError(
            "completed calls must not repeat after restart"))
    runner.pause_ctl = SimpleNamespace(
        pause_requested=AsyncMock(return_value=None))
    monkeypatch.setattr(
        runner_mod.ModelRouter,
        "get",
        lambda: (_ for _ in ()).throw(
            AssertionError("pending wait must not requery the model")),
    )
    monkeypatch.setattr(
        runner_mod.redis_client,
        "get",
        AsyncMock(return_value=None),
    )
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = SimpleNamespace(
        snapshot=lambda: {},
        cost_usd=0.0,
    )
    history = [
        {"role": "user", "content": "do the work"},
        assistant_message,
        completed_message,
    ]

    outcome = await runner._agent_loop(
        db_session, parent, agents, caller, tools, {}, usage, history, 2)

    assert outcome == RunOutcome.WAITING
    assert wait.status == "pending"
    assert runner._pending_tool_batch == batch
    runner._execute_tool.assert_not_awaited()
    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation,
    )) == 1


@pytest.mark.asyncio
async def test_parent_resume_revalidates_ready_result_even_with_outbox(
        db_session) -> None:
    from thor.execution.waits import (
        ExecutionWaitError,
        ExecutionWaitService,
    )

    parent, child, wait = await _seed_child_graph(
        db_session, child_status=RunStatus.completed)
    child.output_payload = {
        "schema_version": 1,
        "status": "completed",
        "content": "trusted child output",
        "error": {},
    }
    wait.status = "ready"
    wait.result_status = "completed"
    wait.result = {
        "schema_version": 1,
        "status": "completed",
        "content": "poisoned wait output",
        "error": {},
    }
    wait.settled_at = datetime.utcnow()
    await ExecutionWaitService._enqueue_run_parent_resume(
        db_session, parent)
    await db_session.commit()

    call = ToolCall(
        "call-child", "ask_agent_researcher",
        {"question": "Research safely."})
    runner = Runner(
        "tenant-1", parent.id, "workspace-1",
        application_id="application-1")
    runner._pending_tool_batch = {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": ModelResult(
            content="", tool_calls=[call]).as_message(),
        "calls": [{
            "id": call.id,
            "name": call.name,
            "args": dict(call.args),
            "state": "waiting",
            "result": None,
        }],
        "cursor": 0,
        "evidence": [],
    }
    caller = ResolvedAgent(
        name="caller", instructions="Delegate.", model="test-model",
        definition_id="caller-id")
    agents = AgentRegistry({"caller": caller}, [])

    with pytest.raises(ExecutionWaitError, match="ready wait result"):
        await runner._resume_pending_delegation(
            db_session, parent, agents, caller, SimpleNamespace(), {},
            SimpleNamespace(), [])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "result_status,content,error",
    [
        ("completed", "delegated answer", {}),
        (
            "failed",
            "",
            {"code": "delegation_failed", "message": "child failed"},
        ),
        (
            "cancelled",
            "",
            {"code": "delegation_cancelled", "message": "child cancelled"},
        ),
        (
            "timed_out",
            "",
            {
                "code": "agent_delegation_timeout",
                "message": "delegated agent timed out",
            },
        ),
    ],
)
async def test_parent_resume_consumes_ready_result_then_finishes_saved_batch(
        db_session, monkeypatch, result_status, content, error) -> None:
    parent, child, wait = await _seed_child_graph(db_session)
    calls = [
        ToolCall(
            "call-child", "ask_agent_researcher",
            {"question": "Research safely."}),
        ToolCall(
            "call-handoff", "transfer_to_planner",
            {"reason": "plan the result"}),
        ToolCall("call-after", "after", {"value": 2}),
    ]
    assistant_message = ModelResult(
        content="", tool_calls=calls).as_message()
    batch = {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": assistant_message,
        "calls": [
            {
                "id": "call-child",
                "name": "ask_agent_researcher",
                "args": {"question": "Research safely."},
                "state": "waiting",
                "result": None,
            },
            {
                "id": "call-handoff",
                "name": "transfer_to_planner",
                "args": {"reason": "plan the result"},
                "state": "pending",
                "result": None,
            },
            {
                "id": "call-after",
                "name": "after",
                "args": {"value": 2},
                "state": "pending",
                "result": None,
            },
        ],
        "cursor": 0,
        "evidence": [],
    }
    history = [
        {"role": "user", "content": "do the work"},
        assistant_message,
    ]
    checkpoint = await runner_mod.StateService.checkpoint(
        db_session,
        "tenant-1",
        parent.id,
        current_agent="caller",
        turn=2,
        history=history,
        pending_tool_batch=batch,
    )
    wait.status = "ready"
    wait.result_status = result_status
    wait.result = {
        "schema_version": 1,
        "status": result_status,
        "content": content,
        "error": error,
    }
    wait.error = str(error.get("message", ""))
    wait.settled_at = datetime.utcnow()
    if result_status == "timed_out":
        wait.deadline_at = wait.settled_at - timedelta(seconds=1)
    else:
        child.status = RunStatus(result_status)
        child.output_payload = dict(wait.result)
    await db_session.commit()

    caller = ResolvedAgent(
        name="caller",
        instructions="Delegate.",
        model="test-model",
        definition_id="caller-id",
    )
    researcher = ResolvedAgent(
        name="researcher",
        instructions="Research.",
        model="test-model",
        definition_id="researcher-id",
    )
    planner = ResolvedAgent(
        name="planner",
        instructions="Plan.",
        model="test-model",
        definition_id="planner-id",
    )
    agents = AgentRegistry(
        {
            "caller": caller,
            "planner": planner,
            "researcher": researcher,
        },
        ["researcher"],
    )
    agents.default_name = "caller"
    model_calls = []

    class _Router:
        @staticmethod
        def estimate_tokens(_history):
            return 1, 1

        @staticmethod
        def estimate_cost_usd(*_args):
            return 0.01

        async def chat(self, _model, messages, *_args, **_kwargs):
            model_calls.append(list(messages))
            return ModelResult(
                content="parent done",
                tool_calls=[],
                usage={"prompt": 1, "completion": 1},
                provider="test",
                cost_usd=0.01,
            )

    class _Usage:
        cost_usd = 0.0

        def add_tokens(self, *_args, **_kwargs):
            pass

        async def check_token_quota(self, _policy):
            pass

        def snapshot(self):
            return {"total_tokens": 3}

    runner = Runner(
        "tenant-1", parent.id, "workspace-1",
        application_id="application-1")
    runner._pending_tool_batch = batch
    runner._checkpoint_version = checkpoint.version
    runner.pause_ctl = SimpleNamespace(
        pause_requested=AsyncMock(return_value=None))
    runner._finish = AsyncMock(return_value=None)
    emitted = []
    runner.emit = AsyncMock(
        side_effect=lambda _db, event_type, payload:
        emitted.append((event_type, payload)))
    executed = []

    async def _execute(
            _db, _run, _tools, _policy, _usage, call, *, evidence=None):
        assert runner._loop_ctx["current"].name == "planner"
        assert runner._loop_ctx["turn"] == 2
        executed.append(call.id)
        if evidence is not None:
            evidence.tool_calls.append(runner_mod.ToolCallEvidence(
                name=call.name,
                version=1,
                args=dict(call.args),
                result={"raw": "after-result"},
                approval_required=False,
                approval_obtained=False,
            ))
        return "after-result"

    runner._execute_tool = AsyncMock(side_effect=_execute)
    runner._record_evidence = AsyncMock(return_value=None)
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    monkeypatch.setattr(runner_mod.ModelRouter, "get", lambda: _Router())
    monkeypatch.setattr(
        runner_mod.BillingService,
        "get_tenant_newapi_token",
        AsyncMock(return_value=""),
    )
    monkeypatch.setattr(
        runner_mod.BillingService,
        "check_monthly_quota",
        AsyncMock(return_value=True),
    )
    monkeypatch.setattr(
        runner_mod.BudgetGuard,
        "reserve",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.BudgetGuard,
        "settle",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.CostTimeseries,
        "record",
        AsyncMock(return_value=None),
    )
    monkeypatch.setattr(
        runner_mod.redis_client,
        "get",
        AsyncMock(return_value=None),
    )
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )

    outcome = await runner._agent_loop(
        db_session, parent, agents, caller, tools, {}, _Usage(), history, 2)

    assert outcome == RunOutcome.COMPLETED
    assert executed == ["call-after"]
    assert len(model_calls) == 1
    assert runner._loop_ctx["turn"] == 3
    tool_messages = [
        message for message in model_calls[0]
        if message.get("role") == "tool"
    ]
    assert [message["tool_call_id"] for message in tool_messages] == [
        "call-child", "call-handoff", "call-after"]
    assert json.loads(tool_messages[0]["content"]) == wait.result
    assert json.loads(tool_messages[1]["content"]) == {
        "handoff": "planner", "ok": True}
    assert tool_messages[2]["content"] == "after-result"
    refreshed_wait = await db_session.get(ExecutionWait, wait.id)
    assert refreshed_wait.status == "consumed"
    assert refreshed_wait.consumed_at is not None
    assert runner._pending_tool_batch is None
    assert runner._completed_tool_batch_receipt is None
    persisted_state = await runner_mod.StateService.load(
        db_session, "tenant-1", parent.id)
    assert persisted_state.state.get("pending_tool_batch") is None
    assert persisted_state.state.get("completed_tool_batch_receipt") is None
    assert [event for event, _payload in emitted
            if event.startswith("agent.delegation.")] == [
                "agent.delegation.resumed",
                "agent.delegation.result",
            ]
    compat_end = [payload for event, payload in emitted
                  if event == "agent.tool.end"]
    assert compat_end == [{
        "agent": "researcher",
        "answer": result_status,
        "call_id": "call-child",
        "child_run_id": "child-run",
    }]
    if content:
        assert content not in str(emitted)
    assert runner._record_evidence.await_count == 2
    resumed_record = runner._record_evidence.await_args_list[0]
    resumed_collector = resumed_record.args[4]
    assert [item.name for item in resumed_collector.tool_calls] == [
        "ask_agent_researcher", "transfer_to_planner", "after"]


async def _seed_completed_batch_receipt(db_session):
    parent, _child, _wait = await _seed_child_graph(db_session)
    parent.status = RunStatus.running
    assistant_message = ModelResult(
        content="batch reasoning",
        tool_calls=[ToolCall("call-done", "done", {"value": 1})],
    ).as_message()
    tool_message = {
        "role": "tool",
        "tool_call_id": "call-done",
        "content": "done-result",
    }
    completed_batch = {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": assistant_message,
        "calls": [{
            "id": "call-done",
            "name": "done",
            "args": {"value": 1},
            "state": "completed",
            "result": tool_message,
        }],
        "cursor": 1,
        "evidence": [],
    }
    receipt = {"schema_version": 1, "batch": completed_batch}
    history = [
        {"role": "user", "content": "do the work"},
        assistant_message,
        tool_message,
    ]
    checkpoint = await runner_mod.StateService.checkpoint(
        db_session,
        "tenant-1",
        parent.id,
        current_agent="caller",
        turn=2,
        history=history,
        completed_tool_batch_receipt=receipt,
    )
    return parent, receipt, history, checkpoint


@pytest.mark.asyncio
async def test_completed_receipt_clear_persists_next_turn_before_model_setup(
        db_session, monkeypatch) -> None:
    parent, receipt, history, checkpoint = await _seed_completed_batch_receipt(
        db_session)
    caller = ResolvedAgent(
        name="caller",
        instructions="Continue.",
        model="test-model",
        definition_id="caller-id",
    )
    agents = AgentRegistry({"caller": caller}, [])
    agents.default_name = "caller"
    runner = Runner("tenant-1", parent.id, "workspace-1")
    runner._completed_tool_batch_receipt = receipt
    runner._checkpoint_version = checkpoint.version
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", False)
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_TERMINATION_ENABLED", False)
    monkeypatch.setattr(
        runner_mod.ModelRouter,
        "get",
        lambda: (_ for _ in ()).throw(RuntimeError("model setup crash")),
    )
    tools = SimpleNamespace(schemas=lambda only=None: [])
    usage = SimpleNamespace(snapshot=lambda: {}, cost_usd=0.0)

    with pytest.raises(RuntimeError, match="model setup crash"):
        await runner._agent_loop(
            db_session, parent, agents, caller, tools, {}, usage, history, 2)

    persisted = await runner_mod.StateService.load(
        db_session, "tenant-1", parent.id)
    assert persisted.turn == 3
    assert persisted.state.get("completed_tool_batch_receipt") is None


@pytest.mark.asyncio
async def test_completed_resumed_batch_applies_termination_before_next_model(
        db_session, monkeypatch) -> None:
    parent, receipt, history, checkpoint = await _seed_completed_batch_receipt(
        db_session)
    caller = ResolvedAgent(
        name="caller",
        instructions="Continue.",
        model="test-model",
        definition_id="caller-id",
    )
    agents = AgentRegistry({"caller": caller}, [])
    agents.default_name = "caller"
    runner = Runner("tenant-1", parent.id, "workspace-1")
    runner._completed_tool_batch_receipt = receipt
    runner._checkpoint_version = checkpoint.version
    runner._finish = AsyncMock(return_value=None)
    runner.emit = AsyncMock(return_value=None)
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", False)
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_TERMINATION_ENABLED", True)
    monkeypatch.setattr(
        runner_mod.settings, "LOOP_ENGINE_MAX_COST_USD", 0.5)
    monkeypatch.setattr(
        runner_mod.ModelRouter,
        "get",
        lambda: (_ for _ in ()).throw(
            AssertionError("termination must precede the next model call")),
    )
    tools = SimpleNamespace(schemas=lambda only=None: [])
    usage = SimpleNamespace(snapshot=lambda: {}, cost_usd=1.0)

    outcome = await runner._agent_loop(
        db_session, parent, agents, caller, tools, {}, usage, history, 2)

    assert outcome == RunOutcome.COMPLETED
    runner._finish.assert_awaited_once_with(
        db_session, parent, "batch reasoning", usage)
    assert any(
        call.args[1] == "loop.terminated"
        for call in runner.emit.await_args_list
    )


@pytest.mark.asyncio
async def test_execute_accepts_only_exact_system_resume_generation_and_batch(
        db_session, monkeypatch) -> None:
    parent, _child, wait = await _seed_child_graph(db_session)
    assistant_message = ModelResult(
        content="",
        tool_calls=[
            ToolCall(
                "call-child", "ask_agent_researcher",
                {"question": "Research safely."}),
            ToolCall("call-after", "after", {"value": 2}),
        ],
    ).as_message()
    batch = {
        "schema_version": 1,
        "turn": 2,
        "assistant_message": assistant_message,
        "calls": [
            {
                "id": "call-child",
                "name": "ask_agent_researcher",
                "args": {"question": "Research safely."},
                "state": "waiting",
                "result": None,
            },
            {
                "id": "call-after",
                "name": "after",
                "args": {"value": 2},
                "state": "pending",
                "result": None,
            },
        ],
        "cursor": 0,
        "evidence": [],
    }
    await runner_mod.StateService.checkpoint(
        db_session,
        "tenant-1",
        parent.id,
        current_agent="caller",
        turn=2,
        history=[
            {"role": "user", "content": "do the work"},
            assistant_message,
        ],
        pending_tool_batch=batch,
    )
    wait.status = "ready"
    wait.result_status = "completed"
    wait.result = {
        "schema_version": 1,
        "status": "completed",
        "content": "delegated answer",
        "error": {},
    }
    db_session.add(RunEvent(
        tenant_id="tenant-1",
        run_id=parent.id,
        seq=1,
        type="agent.delegation.waiting",
        payload={
            "child_run_id": "child-run",
            "wait_id": "child-wait",
            "generation": 1,
        },
    ))
    await db_session.commit()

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
            self.restored = None

        def restore(self, value):
            self.restored = dict(value)

        def snapshot(self):
            return {}

        async def flush(self, _db):
            pass

    caller = ResolvedAgent(
        name="caller",
        instructions="Delegate.",
        model="test-model",
        definition_id="caller-id",
    )
    researcher = ResolvedAgent(
        name="researcher",
        instructions="Research.",
        model="test-model",
        definition_id="researcher-id",
    )
    agents = AgentRegistry(
        {"caller": caller, "researcher": researcher}, ["researcher"])
    agents.default_name = "caller"
    observed = []

    async def _loop(_db, run, _agents, _current, _tools, _policy,
                    _usage, _history, _turn):
        observed.append((run.status, runner._pending_tool_batch))
        run.status = RunStatus.completed
        return RunOutcome.COMPLETED

    monkeypatch.setattr(runner_mod, "tenant_session", _tenant_session)
    monkeypatch.setattr(runner_mod, "PauseController", _PauseController)
    monkeypatch.setattr(runner_mod, "UsageMeter", _Usage)
    monkeypatch.setattr(
        runner_mod.PolicyService, "get", AsyncMock(return_value={}))
    monkeypatch.setattr(
        runner_mod, "resolve_tool_registry",
        AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(
        runner_mod.SandboxManager,
        "release_for_run",
        AsyncMock(return_value=None),
    )
    runner = Runner(
        "tenant-1", parent.id, "workspace-1",
        application_id="application-1")
    runner._load_agent_registry = AsyncMock(return_value=agents)
    runner._agent_loop = AsyncMock(side_effect=_loop)

    stale = await runner.execute(
        resume=True,
        manual_resume=False,
        dispatch_generation=2,
    )
    assert stale == RunOutcome.STALE
    runner._agent_loop.assert_not_awaited()

    outcome = await runner.execute(
        resume=True,
        manual_resume=False,
        dispatch_generation=1,
    )

    assert outcome == RunOutcome.COMPLETED
    assert observed == [(RunStatus.running, batch)]

    child_tool_message = {
        "role": "tool",
        "tool_call_id": "call-child",
        "content": json.dumps(wait.result, ensure_ascii=False, sort_keys=True),
    }
    advanced_batch = {
        **batch,
        "calls": [
            {
                **batch["calls"][0],
                "state": "completed",
                "result": child_tool_message,
            },
            batch["calls"][1],
        ],
        "cursor": 1,
        "evidence": [{
            "tool_call_id": "call-child",
            "kind": "agent_delegation_result",
        }],
    }
    parent.status = RunStatus.running
    parent.finished_at = None
    wait.status = "consumed"
    wait.consumed_at = runner_mod.datetime.utcnow()
    await db_session.commit()
    await runner_mod.StateService.checkpoint(
        db_session,
        "tenant-1",
        parent.id,
        current_agent="caller",
        turn=2,
        history=[
            {"role": "user", "content": "do the work"},
            assistant_message,
            child_tool_message,
        ],
        pending_tool_batch=advanced_batch,
    )

    crash_retry = await runner.execute(
        resume=True,
        manual_resume=False,
        dispatch_generation=1,
    )

    assert crash_retry == RunOutcome.COMPLETED
    assert observed[-1] == (RunStatus.running, advanced_batch)


@pytest.mark.asyncio
async def test_execute_waiting_preserves_checkpoint_and_has_no_finished_at(
        db_session, monkeypatch) -> None:
    parent, _child, _wait = await _seed_child_graph(db_session)
    parent.status = RunStatus.running
    parent.dispatch_generation = 0
    parent.finished_at = None
    await db_session.commit()
    await runner_mod.StateService.checkpoint(
        db_session,
        "tenant-1",
        parent.id,
        current_agent="caller",
        turn=1,
        history=[{"role": "user", "content": "delegate"}],
    )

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
        flushed = 0

        def __init__(self, *_args, **_kwargs):
            pass

        def restore(self, _value):
            pass

        def snapshot(self):
            return {}

        async def flush(self, _db):
            type(self).flushed += 1

    caller = ResolvedAgent(
        name="caller",
        instructions="Delegate.",
        model="test-model",
        definition_id="caller-id",
    )
    agents = AgentRegistry({"caller": caller}, [])
    agents.default_name = "caller"

    async def _wait(_db, run, *_args, **_kwargs):
        run.status = RunStatus.waiting_children
        await _db.flush()
        return RunOutcome.WAITING

    release = AsyncMock(return_value=None)
    monkeypatch.setattr(runner_mod, "tenant_session", _tenant_session)
    monkeypatch.setattr(runner_mod, "PauseController", _PauseController)
    monkeypatch.setattr(runner_mod, "UsageMeter", _Usage)
    monkeypatch.setattr(
        runner_mod.PolicyService, "get", AsyncMock(return_value={}))
    monkeypatch.setattr(
        runner_mod, "resolve_tool_registry",
        AsyncMock(return_value=SimpleNamespace()))
    monkeypatch.setattr(
        runner_mod.SandboxManager, "release_for_run", release)
    runner = Runner(
        "tenant-1", parent.id, "workspace-1",
        application_id="application-1")
    runner._load_agent_registry = AsyncMock(return_value=agents)
    runner._agent_loop = AsyncMock(side_effect=_wait)

    outcome = await runner.execute()

    assert outcome == RunOutcome.WAITING
    persisted_parent = await db_session.get(Run, parent.id)
    persisted_state = await runner_mod.StateService.load(
        db_session, "tenant-1", parent.id)
    assert persisted_parent.status == RunStatus.waiting_children
    assert persisted_parent.finished_at is None
    assert persisted_state is not None
    assert persisted_state.history == [
        {"role": "user", "content": "delegate"}]
    release.assert_awaited_once()
    assert _Usage.flushed == 1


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
