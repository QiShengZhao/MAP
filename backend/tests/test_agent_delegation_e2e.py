"""HTTP cancellation boundary for durable Agent-to-Agent delegation."""

from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (
    AgentDef,
    ExecutionDispatchOutbox,
    ExecutionInvocation,
    MemoryItem,
    Message,
    Run,
    RunExecutionMode,
    RunEvent,
    RunState,
    RunStatus,
    Session,
    SessionSummary,
)
from thor.execution.delegation import (
    AgentDelegationError,
    AgentDelegationService,
)
from thor.execution.run_creation import create_root_run
from thor.execution.runner import Runner
from thor.llm_runtime.model_provider import ModelResult, ToolCall
from thor.runtime.agents import AgentRegistry, ResolvedAgent
from thor_platform.config import settings


@pytest.fixture
async def delegation_cancel_ctx(client):
    credentials = {
        "email": "delegation-cancel@x.com",
        "password": "Str0ng!Passw0rd",
    }
    registration = (await client.post("/v1/auth/register", json={
        **credentials, "tenant_name": "delegation-cancel",
    })).json()
    token = (await client.post(
        "/v1/auth/login", json=credentials)).json()["access_token"]
    headers = {"Authorization": f"Bearer {token}"}
    workspace_id = (await client.post(
        "/v1/workspaces", headers=headers,
        json={"name": "Delegation Cancel WS"})).json()["workspace_id"]
    return registration, headers, workspace_id


async def _seed_waiting_delegation(
        db, *, tenant_id: str, user_id: str, workspace_id: str):
    session = Session(
        id="cancel-delegation-session", tenant_id=tenant_id,
        workspace_id=workspace_id, user_id=user_id,
        application_id="cancel-application")
    parent = Run(
        id="cancel-parent-run", tenant_id=tenant_id,
        session_id=session.id, user_id=user_id,
        application_id=session.application_id,
        invocation_id="cancel-parent-invocation",
        status=RunStatus.waiting_children, dispatch_generation=1)
    parent_invocation = ExecutionInvocation(
        id=parent.invocation_id, tenant_id=tenant_id,
        root_invocation_id=parent.invocation_id,
        execution_kind="run", execution_id=parent.id,
        application_id=session.application_id,
        target_kind="agent", target_id="parent-agent")
    child = Run(
        id="cancel-child-run", tenant_id=tenant_id,
        session_id=session.id, user_id=user_id,
        application_id=session.application_id,
        invocation_id="cancel-child-invocation",
        status=RunStatus.running,
        execution_mode=RunExecutionMode.delegation)
    child_invocation = ExecutionInvocation(
        id=child.invocation_id, tenant_id=tenant_id,
        root_invocation_id=parent.invocation_id,
        parent_invocation_id=parent.invocation_id,
        execution_kind="run", execution_id=child.id,
        application_id=session.application_id,
        target_kind="agent", target_id="child-agent",
        callsite_id="agent-tool:cancel-child-call")
    wait = ExecutionWait(
        id="cancel-child-wait", tenant_id=tenant_id,
        invocation_id=child_invocation.id,
        parent_execution_kind="run",
        parent_execution_id=parent.id,
        parent_node_id="cancel-child-call",
        child_execution_kind="run",
        child_execution_id=child.id,
        status="pending", resume_generation=1)
    db.add_all([
        session, parent, parent_invocation, child, child_invocation, wait,
    ])
    await db.commit()
    return parent, child, wait


async def _seed_root_application(db, *, suffix: str = "lifecycle"):
    session = Session(
        id=f"{suffix}-session", tenant_id="tenant-1",
        workspace_id="workspace-1", user_id="user-1",
        application_id="application-1")
    caller = AgentDef(
        id=f"{suffix}-caller-id", tenant_id="tenant-1",
        application_id="application-1", name="caller",
        instructions="Coordinate without leaking context.",
        model="test-model", tools=[], as_tool=False,
        is_default=True, enabled=True)
    researcher = AgentDef(
        id=f"{suffix}-researcher-id", tenant_id="tenant-1",
        application_id="application-1", name="researcher",
        instructions="Return one durable answer.",
        model="test-model", tools=[], as_tool=True, enabled=True)
    reviewer = AgentDef(
        id=f"{suffix}-reviewer-id", tenant_id="tenant-1",
        application_id="application-1", name="reviewer",
        instructions="Review one delegated answer.",
        model="test-model", tools=[], as_tool=True, enabled=True)
    db.add_all([session, caller, researcher, reviewer])
    await db.commit()
    return session, caller, researcher, reviewer


def _delegation_start_kwargs(
        *, parent: Run, caller_name: str, target_name: str,
        tool_call_id: str, question: str, turn: int = 1) -> dict:
    call_name = f"ask_agent_{target_name}"
    call = {
        "id": tool_call_id,
        "name": call_name,
        "args": {"question": question},
    }
    return {
        "tenant_id": parent.tenant_id,
        "workspace_id": "workspace-1",
        "parent_run_id": parent.id,
        "caller_invocation_id": parent.invocation_id,
        "caller_agent_name": caller_name,
        "target_agent_name": target_name,
        "question": question,
        "tool_call_id": tool_call_id,
        "turn": turn,
        "assistant_message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": tool_call_id,
                "type": "function",
                "function": {
                    "name": call_name,
                    "arguments": (
                        '{"question":"' + question + '"}'),
                },
            }],
        },
        "ordered_calls": [call],
        "cursor": 0,
        "prior_results": {},
        "prior_evidence": [],
        "history": [{"role": "user", "content": "root request"}],
        "seq": 0,
        "usage_partial": {},
        "tool_results": {},
    }


@pytest.mark.asyncio
async def test_complete_a2a_lifecycle_survives_both_commit_boundaries(
        db_session, db_engine, redis, monkeypatch, client) -> None:
    from thor.execution import runner as runner_mod
    from thor.execution import worker
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxRelay
    from thor.execution.waits import ExecutionWaitService
    from thor.memory.service import MemoryService
    from thor.scheduling import lock as lock_mod
    from thor.scheduling import queue as queue_mod
    from thor.scheduling.queue import RunQueue

    session, caller, _, _ = await _seed_root_application(db_session)
    root = await create_root_run(
        db_session,
        tenant_id=session.tenant_id,
        user_id=session.user_id,
        application_id=session.application_id,
        workspace_id=session.workspace_id,
        session=session,
        agent=ResolvedAgent(
            name=caller.name,
            instructions=caller.instructions,
            model=caller.model,
            definition_id=caller.id),
        agent_config={"agent": caller.name},
        input_text="root request",
    )
    db_session.add_all([
        SessionSummary(
            session_id=session.id, tenant_id=session.tenant_id,
            workspace_id=session.workspace_id,
            summary="PARENT SUMMARY SECRET"),
        MemoryItem(
            tenant_id=session.tenant_id,
            application_id=session.application_id,
            workspace_id=session.workspace_id,
            session_id=session.id, run_id=root.run_id,
            user_id=session.user_id, scope="session", kind="note",
            title="private", content="PARENT MEMORY SECRET"),
    ])
    await db_session.commit()

    model_calls = []
    delegation_histories = []

    class _Router:
        @staticmethod
        def estimate_tokens(_history):
            return 1, 1

        @staticmethod
        def estimate_cost_usd(*_args):
            return 0.01

        async def chat(self, _model, messages, *_args, **_kwargs):
            captured = deepcopy(messages)
            model_calls.append(captured)
            if captured[0]["content"] == "Return one durable answer.":
                delegation_histories.append(captured)
                if not any(
                        item.get("role") == "tool" for item in captured):
                    return ModelResult(
                        content="",
                        tool_calls=[ToolCall(
                            "call-reviewer", "ask_agent_reviewer",
                            {"question": "review durable answer"})],
                        usage={"prompt": 1, "completion": 1},
                        provider="test", cost_usd=0.01)
                return ModelResult(
                    content="durable answer", tool_calls=[],
                    usage={"prompt": 1, "completion": 1},
                    provider="test", cost_usd=0.01)
            if captured[0]["content"] == "Review one delegated answer.":
                delegation_histories.append(captured)
                return ModelResult(
                    content="reviewed answer", tool_calls=[],
                    usage={"prompt": 1, "completion": 1},
                    provider="test", cost_usd=0.01)
            if any(item.get("role") == "tool" for item in captured):
                return ModelResult(
                    content="parent complete", tool_calls=[],
                    usage={"prompt": 1, "completion": 1},
                    provider="test", cost_usd=0.01)
            return ModelResult(
                content="",
                tool_calls=[ToolCall(
                    "call-researcher", "ask_agent_researcher",
                    {"question": "durable question"})],
                usage={"prompt": 1, "completion": 1},
                provider="test", cost_usd=0.01)

    class _PauseController:
        def __init__(self, *_args, **_kwargs):
            pass

        async def start(self):
            pass

        async def stop(self):
            pass

        async def pause_requested(self):
            return None

    class _Usage:
        cost_usd = 0.0

        def __init__(self, *_args, **_kwargs):
            self.restored = {}

        def restore(self, value):
            self.restored = dict(value or {})

        def add_tokens(self, *_args, **_kwargs):
            pass

        async def check_token_quota(self, _policy):
            pass

        def snapshot(self):
            return {"total_tokens": 2}

        async def flush(self, _db):
            pass

    memory_summary = AsyncMock(return_value=None)
    memory_candidates = AsyncMock(return_value=None)
    monkeypatch.setattr(queue_mod, "redis_client", redis)
    monkeypatch.setattr(lock_mod, "redis_client", redis)
    monkeypatch.setattr(runner_mod, "redis_client", redis)
    monkeypatch.setattr(runner_mod.ModelRouter, "get", lambda: _Router())
    monkeypatch.setattr(runner_mod, "PauseController", _PauseController)
    monkeypatch.setattr(runner_mod, "UsageMeter", _Usage)
    monkeypatch.setattr(
        runner_mod.PolicyService, "get", AsyncMock(return_value={}))
    monkeypatch.setattr(
        runner_mod, "resolve_tool_registry",
        AsyncMock(return_value=SimpleNamespace(
            schemas=lambda only=None: [],
            requires_approval=lambda name, policy: False)))
    monkeypatch.setattr(
        runner_mod.BillingService, "get_tenant_newapi_token",
        AsyncMock(return_value=""))
    monkeypatch.setattr(
        runner_mod.BillingService, "check_monthly_quota",
        AsyncMock(return_value=True))
    monkeypatch.setattr(
        runner_mod.BudgetGuard, "reserve", AsyncMock(return_value=None))
    monkeypatch.setattr(
        runner_mod.BudgetGuard, "settle", AsyncMock(return_value=None))
    monkeypatch.setattr(
        runner_mod.CostTimeseries, "record", AsyncMock(return_value=None))
    monkeypatch.setattr(
        runner_mod.SandboxManager, "release_for_run",
        AsyncMock(return_value=None))
    monkeypatch.setattr(
        MemoryService, "update_session_summary", memory_summary)
    monkeypatch.setattr(
        MemoryService, "capture_candidates", memory_candidates)

    async def _next_delivery(consumer: str):
        deliveries = RunQueue.consume(consumer)
        try:
            return await anext(deliveries)
        finally:
            await deliveries.aclose()

    async def _handle_without_wake(entry_id, task):
        with monkeypatch.context() as process_exit:
            process_exit.setattr(
                ExecutionDispatchOutboxRelay, "dispatch_due",
                AsyncMock(return_value=0))
            await worker.handle(entry_id, task, asyncio.Semaphore(1))

    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=10) == 1
    parent_entry, parent_task = await _next_delivery("e2e-parent-initial")
    assert parent_task == {
        "tenant_id": session.tenant_id,
        "run_id": root.run_id,
        "workspace_id": session.workspace_id,
        "resume": False,
        "kind": "run",
        "application_id": session.application_id,
        "dispatch_generation": 0,
        "manual_resume": False,
    }
    await worker.handle(parent_entry, parent_task, asyncio.Semaphore(1))

    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as after_wait_commit:
        parent = await after_wait_commit.get(Run, root.run_id)
        child = await after_wait_commit.scalar(select(Run).where(
            Run.execution_mode == RunExecutionMode.delegation))
        wait = await after_wait_commit.scalar(select(ExecutionWait).where(
            ExecutionWait.parent_execution_id == parent.id))
        parent_invocation = await after_wait_commit.get(
            ExecutionInvocation, root.invocation_id)
        child_invocation = await after_wait_commit.get(
            ExecutionInvocation, child.invocation_id)
        assert parent.status == RunStatus.waiting_children
        assert child.status == RunStatus.queued
        assert wait.status == "pending"
        assert child.session_id == parent.session_id == session.id
        assert child.user_id == parent.user_id == session.user_id
        assert child.application_id == parent.application_id
        assert child_invocation.parent_invocation_id == parent_invocation.id
        assert child_invocation.root_invocation_id == parent_invocation.id
        assert child_invocation.callsite_id == "agent-tool:call-researcher"
        assert await after_wait_commit.scalar(select(func.count()).select_from(
            Run).where(Run.execution_mode == RunExecutionMode.delegation)) == 1
        assert await after_wait_commit.scalar(select(func.count()).select_from(
            ExecutionWait).where(
                ExecutionWait.parent_execution_id == parent.id)) == 1
        child_outbox = await after_wait_commit.scalar(select(
            ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.execution_id == child.id,
                ExecutionDispatchOutbox.dispatch_generation == 0))
        state = await after_wait_commit.scalar(select(RunState).where(
            RunState.run_id == parent.id))
        batch = state.state["pending_tool_batch"]
        retry = await AgentDelegationService.start(
            after_wait_commit,
            tenant_id=parent.tenant_id,
            workspace_id=session.workspace_id,
            parent_run_id=parent.id,
            caller_invocation_id=parent.invocation_id,
            caller_agent_name="caller",
            target_agent_name="researcher",
            question="durable question",
            tool_call_id="call-researcher",
            turn=batch["turn"],
            assistant_message=batch["assistant_message"],
            ordered_calls=[{
                "id": item["id"], "name": item["name"],
                "args": item["args"],
            } for item in batch["calls"]],
            cursor=batch["cursor"], prior_results={},
            prior_evidence=batch["evidence"], history=state.history)
        assert retry.child_run_id == child.id
        assert retry.child_invocation_id == child.invocation_id
        assert retry.wait_id == wait.id
        assert retry.outbox_id == child_outbox.id
        child_id, wait_id = child.id, wait.id

    child_marker = RunQueue.dispatch_key(child_id)
    lost_entry = await redis.get(child_marker)
    assert lost_entry
    await redis.xdel(queue_mod.STREAM, lost_entry)
    await redis.delete(child_marker)
    assert await ExecutionDispatchOutboxRelay.rearm_missing_deliveries(
        limit=10) == 1
    assert await ExecutionDispatchOutboxRelay.dispatch_due(limit=10) == 1
    child_entry, child_task = await _next_delivery("e2e-child")
    real_dispatch_due = ExecutionDispatchOutboxRelay.dispatch_due
    await _handle_without_wake(child_entry, child_task)

    async with factory() as nested_wait_commit:
        child = await nested_wait_commit.get(Run, child_id)
        grandchild = await nested_wait_commit.scalar(select(Run).where(
            Run.execution_mode == RunExecutionMode.delegation,
            Run.id != child_id))
        nested_wait = await nested_wait_commit.scalar(select(
            ExecutionWait).where(
                ExecutionWait.parent_execution_id == child_id))
        assert child.status == RunStatus.waiting_children
        assert grandchild.status == RunStatus.queued
        assert nested_wait.child_execution_id == grandchild.id
        grandchild_id = grandchild.id

    assert await real_dispatch_due(limit=10) == 1
    grandchild_entry, grandchild_task = await _next_delivery(
        "e2e-grandchild")
    await _handle_without_wake(grandchild_entry, grandchild_task)

    assert await real_dispatch_due(limit=10) == 1
    child_resume_entry, child_resume_task = await _next_delivery(
        "e2e-child-resume")
    assert child_resume_task["run_id"] == child_id
    assert child_resume_task["resume"] is True
    assert child_resume_task["dispatch_generation"] == 1
    await _handle_without_wake(child_resume_entry, child_resume_task)

    async with factory() as after_child_commit:
        parent = await after_child_commit.get(Run, root.run_id)
        child = await after_child_commit.get(Run, child_id)
        wait = await after_child_commit.get(ExecutionWait, wait_id)
        resume_intents = list((await after_child_commit.scalars(select(
            ExecutionDispatchOutbox).where(
                ExecutionDispatchOutbox.execution_kind == "run",
                ExecutionDispatchOutbox.execution_id == parent.id,
                ExecutionDispatchOutbox.resume.is_(True),
                ExecutionDispatchOutbox.dispatch_generation
                == parent.dispatch_generation,
            ))).all())
        assert child.output_payload == {
            "schema_version": 1,
            "status": "completed",
            "content": "durable answer",
            "error": {},
        }
        assert wait.status == "ready"
        assert wait.result == child.output_payload
        assert len(resume_intents) == 1

    assert await real_dispatch_due(limit=10) == 1
    resume_entry, resume_task = await _next_delivery("e2e-parent-resume")
    assert resume_task["resume"] is True
    assert resume_task["manual_resume"] is False
    assert resume_task["dispatch_generation"] == 1
    await worker.handle(resume_entry, resume_task, asyncio.Semaphore(1))

    async with factory() as verified:
        parent = await verified.get(Run, root.run_id)
        child = await verified.get(Run, child_id)
        wait = await verified.get(ExecutionWait, wait_id)
        assert parent.status == RunStatus.completed
        assert wait.status == "consumed"
        assert wait.consumed_at is not None
        messages = list((await verified.scalars(select(Message).where(
            Message.session_id == session.id))).all())
        assert len(messages) == 2
        assert all(message.run_id == parent.id for message in messages)
        assert not any(message.run_id == child.id for message in messages)
        assert not any(message.run_id == grandchild_id for message in messages)
        assistant_messages = [
            message for message in messages if message.role == "assistant"]
        assert len(assistant_messages) == 1
        assert assistant_messages[0].content == {"text": "parent complete"}
        summary = await verified.get(SessionSummary, session.id)
        memory = await verified.scalar(select(MemoryItem).where(
            MemoryItem.session_id == session.id))
        assert summary.summary == "PARENT SUMMARY SECRET"
        assert memory.content == "PARENT MEMORY SECRET"
        parent_events = list((await verified.scalars(select(RunEvent).where(
            RunEvent.run_id == parent.id).order_by(RunEvent.seq))).all())
        delegation_rows = [
            event for event in parent_events
            if event.type.startswith("agent.delegation.")]
        assert [event.type for event in delegation_rows] == [
            "agent.delegation.created", "agent.delegation.waiting",
            "agent.delegation.resumed", "agent.delegation.result",
        ]
        delegation_events = {
            event.type: event.payload for event in delegation_rows}
        assert set(delegation_events["agent.delegation.created"]) == {
            "child_run_id", "child_invocation_id", "wait_id", "target",
            "generation",
        }
        assert set(delegation_events["agent.delegation.waiting"]) == {
            "child_run_id", "wait_id", "target", "generation",
        }
        assert set(delegation_events["agent.delegation.resumed"]) == {
            "child_run_id", "wait_id", "target", "generation",
        }
        assert set(delegation_events["agent.delegation.result"]) == {
            "child_run_id", "wait_id", "target", "status", "generation",
        }
        compatibility_rows = [
            event for event in parent_events
            if event.type in {"agent.tool.start", "agent.tool.end"}]
        assert [event.type for event in compatibility_rows] == [
            "agent.tool.start", "agent.tool.end"]
        compatibility = {
            event.type: event.payload for event in compatibility_rows}
        assert compatibility["agent.tool.start"]["question"] == "[delegated]"
        assert compatibility["agent.tool.end"]["answer"] == "completed"
        child_invocation = await verified.get(
            ExecutionInvocation, child.invocation_id)
        grandchild = await verified.get(Run, grandchild_id)
        grandchild_invocation = await verified.get(
            ExecutionInvocation, grandchild.invocation_id)
        assert grandchild_invocation.parent_invocation_id == child_invocation.id
        assert grandchild_invocation.root_invocation_id == root.invocation_id
        baseline_message_ids = [message.id for message in messages]
        baseline_parent_events = [
            (event.seq, event.type, deepcopy(event.payload))
            for event in parent_events]
        baseline_child_output = deepcopy(child.output_payload)

    assert delegation_histories[0] == [
        {"role": "system", "content": "Return one durable answer."},
        {"role": "user", "content": "durable question"},
    ]
    assert delegation_histories[1] == [
        {"role": "system", "content": "Review one delegated answer."},
        {"role": "user", "content": "review durable answer"},
    ]
    assert len(delegation_histories) == 3
    assert any(
        item.get("role") == "tool"
        for item in delegation_histories[2])
    assert "PARENT SUMMARY SECRET" not in str(delegation_histories)
    assert "PARENT MEMORY SECRET" not in str(delegation_histories)
    memory_summary.assert_awaited_once()
    memory_candidates.assert_awaited_once()
    baseline_model_call_count = len(model_calls)

    async with factory() as settlement_replay:
        terminal_child = await settlement_replay.get(Run, child_id)
        assert await ExecutionWaitService.settle_run_child(
            settlement_replay, child_run=terminal_child) == 0
        await settlement_replay.commit()

    assert await RunQueue.enqueue(
        session.tenant_id, child_id, session.workspace_id,
        application_id=session.application_id,
        dispatch_generation=0) is True
    duplicate_child_entry, duplicate_child_task = await _next_delivery(
        "e2e-child-redelivery")
    await worker.handle(
        duplicate_child_entry, duplicate_child_task, asyncio.Semaphore(1))
    assert await RunQueue.enqueue(
        session.tenant_id, root.run_id, session.workspace_id,
        application_id=session.application_id,
        resume=True, dispatch_generation=1) is True
    duplicate_parent_entry, duplicate_parent_task = await _next_delivery(
        "e2e-parent-redelivery")
    await worker.handle(
        duplicate_parent_entry, duplicate_parent_task, asyncio.Semaphore(1))

    async with factory() as redelivery_verified:
        redelivered_parent = await redelivery_verified.get(Run, root.run_id)
        redelivered_child = await redelivery_verified.get(Run, child_id)
        assert redelivered_parent.status == RunStatus.completed
        assert redelivered_child.output_payload == baseline_child_output
        assert (await redelivery_verified.get(
            Run, grandchild_id)).output_payload["content"] == "reviewed answer"
        assert (await redelivery_verified.get(
            ExecutionWait, wait_id)).status == "consumed"
        assert await redelivery_verified.scalar(select(func.count()).select_from(
            Run).where(Run.execution_mode == RunExecutionMode.delegation)) == 2
        redelivered_messages = list((await redelivery_verified.scalars(
            select(Message).where(
                Message.session_id == session.id))).all())
        assert [message.id for message in redelivered_messages] == (
            baseline_message_ids)
        redelivered_events = list((await redelivery_verified.scalars(
            select(RunEvent).where(
                RunEvent.run_id == root.run_id).order_by(
                    RunEvent.seq))).all())
        assert [
            (event.seq, event.type, event.payload)
            for event in redelivered_events
        ] == baseline_parent_events
    assert len(model_calls) == baseline_model_call_count
    memory_summary.assert_awaited_once()
    memory_candidates.assert_awaited_once()


@pytest.mark.asyncio
async def test_multilevel_a2a_tree_honors_root_lineage_and_depth_limit(
        db_session, monkeypatch) -> None:
    session, caller, _, _ = await _seed_root_application(
        db_session, suffix="multilevel")
    root = await create_root_run(
        db_session,
        tenant_id=session.tenant_id,
        user_id=session.user_id,
        application_id=session.application_id,
        workspace_id=session.workspace_id,
        session=session,
        agent=ResolvedAgent(
            name=caller.name,
            instructions=caller.instructions,
            model=caller.model,
            definition_id=caller.id),
        agent_config={"agent": caller.name},
        input_text="build a two-level delegation tree",
    )
    parent = await db_session.get(Run, root.run_id)
    parent.status = RunStatus.running
    await db_session.commit()
    monkeypatch.setattr(settings, "AGENT_DELEGATION_MAX_DEPTH", 2)

    first = await AgentDelegationService.start(
        db_session, **_delegation_start_kwargs(
            parent=parent, caller_name="caller", target_name="researcher",
            tool_call_id="call-researcher", question="research first"))
    child_one = await db_session.get(Run, first.child_run_id)
    child_one.status = RunStatus.running
    await db_session.commit()
    second = await AgentDelegationService.start(
        db_session, **_delegation_start_kwargs(
            parent=child_one, caller_name="researcher",
            target_name="reviewer", tool_call_id="call-reviewer",
            question="review second", turn=2))

    child_two = await db_session.get(Run, second.child_run_id)
    root_invocation = await db_session.get(
        ExecutionInvocation, root.invocation_id)
    first_invocation = await db_session.get(
        ExecutionInvocation, first.child_invocation_id)
    second_invocation = await db_session.get(
        ExecutionInvocation, second.child_invocation_id)
    assert first_invocation.parent_invocation_id == root_invocation.id
    assert second_invocation.parent_invocation_id == first_invocation.id
    assert first_invocation.root_invocation_id == root_invocation.id
    assert second_invocation.root_invocation_id == root_invocation.id
    assert child_one.session_id == child_two.session_id == session.id
    assert await db_session.scalar(select(func.count()).select_from(
        ExecutionWait).where(
            ExecutionWait.parent_execution_kind == "run")) == 2

    child_two.status = RunStatus.running
    await db_session.commit()
    with pytest.raises(AgentDelegationError, match="depth limit"):
        await AgentDelegationService.start(
            db_session, **_delegation_start_kwargs(
                parent=child_two, caller_name="reviewer",
                target_name="researcher", tool_call_id="call-too-deep",
                question="must be rejected", turn=3))

    assert await db_session.scalar(select(func.count()).select_from(
        Run).where(Run.execution_mode == RunExecutionMode.delegation)) == 2


@pytest.mark.asyncio
async def test_cancel_api_commits_parent_and_wait_before_child_signal(
        client, delegation_cancel_ctx, db_session, db_engine, redis,
        monkeypatch) -> None:
    from thor.api import routes_run as routes_run_mod

    registration, headers, workspace_id = delegation_cancel_ctx
    parent, child, wait = await _seed_waiting_delegation(
        db_session, tenant_id=registration["tenant_id"],
        user_id=registration["user_id"], workspace_id=workspace_id)
    observer_factory = async_sessionmaker(
        db_engine, expire_on_commit=False)
    observed_statuses = []

    class _CommitObservingRedis:
        def __getattr__(self, name):
            return getattr(redis, name)

        async def set(self, key, value, **kwargs):
            if key == f"cancel:run:{child.id}":
                async with observer_factory() as observer:
                    stored_parent = await observer.get(Run, parent.id)
                    stored_wait = await observer.get(ExecutionWait, wait.id)
                    observed_statuses.append(
                        (stored_parent.status, stored_wait.status))
            return await redis.set(key, value, **kwargs)

    monkeypatch.setattr(
        routes_run_mod, "redis_client", _CommitObservingRedis())

    response = await client.post(
        f"/v1/runs/{parent.id}/cancel", headers=headers)

    assert response.status_code == 200
    assert response.json() == {"ok": True}
    assert observed_statuses == [(RunStatus.cancelled, "cancelled")]
    assert await redis.get(f"cancel:run:{parent.id}") == "1"
    assert await redis.get(f"cancel:run:{child.id}") == "1"


@pytest.mark.asyncio
@pytest.mark.parametrize("status", [
    RunStatus.queued,
    RunStatus.running,
    RunStatus.awaiting_approval,
    RunStatus.paused,
])
async def test_cancel_api_preserves_legacy_non_waiting_status_behavior(
        client, delegation_cancel_ctx, db_session, redis, status,
        monkeypatch) -> None:
    from thor.api import routes_run as routes_run_mod

    monkeypatch.setattr(routes_run_mod, "redis_client", redis)
    registration, headers, workspace_id = delegation_cancel_ctx
    session = Session(
        id=f"legacy-cancel-session-{status.value}",
        tenant_id=registration["tenant_id"], workspace_id=workspace_id,
        user_id=registration["user_id"], application_id="legacy-app")
    run = Run(
        id=f"legacy-cancel-run-{status.value}",
        tenant_id=registration["tenant_id"], session_id=session.id,
        user_id=registration["user_id"], application_id="legacy-app",
        status=status)
    db_session.add_all([session, run])
    await db_session.commit()

    response = await client.post(
        f"/v1/runs/{run.id}/cancel", headers=headers)

    assert response.status_code == 200
    await db_session.refresh(run)
    assert run.status == status
    assert await redis.get(f"cancel:run:{run.id}") == "1"
