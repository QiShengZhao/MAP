from __future__ import annotations

import asyncio
from copy import deepcopy

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (
    AgentDef,
    ExecutionDispatchOutbox,
    ExecutionInvocation,
    Run,
    RunExecutionMode,
    RunState,
    RunStatus,
    Session,
)
from thor.runtime.agents import AgentRegistry
from thor_platform.config import settings


async def _seed_parent(db_session, *, with_invocation: bool = True):
    session = Session(
        id="delegation-session",
        tenant_id="tenant-1",
        workspace_id="workspace-1",
        user_id="user-1",
        application_id="application-1",
    )
    caller = AgentDef(
        id="caller-agent-id",
        tenant_id="tenant-1",
        application_id="application-1",
        name="caller",
        instructions="Coordinate work.",
        model="gpt-4o-mini",
        tools=["search"],
        as_tool=False,
        is_default=True,
        enabled=True,
    )
    target = AgentDef(
        id="target-agent-id",
        tenant_id="tenant-1",
        application_id="application-1",
        name="researcher",
        instructions="Research one question.",
        model="gpt-4o-mini",
        tools=["search"],
        as_tool=True,
        enabled=True,
    )
    parent = Run(
        id="parent-delegation-run",
        tenant_id="tenant-1",
        session_id=session.id,
        user_id="user-1",
        application_id="application-1",
        status=RunStatus.running,
        dispatch_generation=0,
        execution_mode=RunExecutionMode.interactive,
        agent_config={"agent": "caller"},
    )
    rows = [session, caller, target, parent]
    invocation = None
    if with_invocation:
        invocation = ExecutionInvocation(
            id="parent-delegation-invocation",
            tenant_id="tenant-1",
            root_invocation_id="parent-delegation-invocation",
            execution_kind="run",
            execution_id=parent.id,
            application_id="application-1",
            environment="test",
            task_revision=7,
            target_kind="agent",
            target_id=caller.id,
            target_version="legacy:unversioned",
            definition_digest="sha256:caller",
            callsite_id="api:create_message",
        )
        parent.invocation_id = invocation.id
        rows.append(invocation)
    db_session.add_all(rows)
    await db_session.commit()
    return session, caller, target, parent, invocation


def _start_kwargs(parent, invocation, **overrides):
    values = {
        "tenant_id": "tenant-1",
        "workspace_id": "workspace-1",
        "parent_run_id": parent.id,
        "caller_invocation_id": invocation.id,
        "caller_agent_name": "caller",
        "target_agent_name": "researcher",
        "question": "  Find the durable answer.  ",
        "tool_call_id": "call-researcher",
        "turn": 3,
        "assistant_message": {
            "role": "assistant",
            "content": "",
            "tool_calls": [{
                "id": "call-researcher",
                "type": "function",
                "function": {
                    "name": "ask_agent_researcher",
                    "arguments": '{"question":"Find the durable answer."}',
                },
            }, {
                "id": "call-after",
                "type": "function",
                "function": {
                    "name": "search",
                    "arguments": '{"q":"follow-up"}',
                },
            }],
        },
        "ordered_calls": [
            {
                "id": "call-researcher",
                "name": "ask_agent_researcher",
                "args": {"question": "Find the durable answer."},
            },
            {
                "id": "call-after",
                "name": "search",
                "args": {"q": "follow-up"},
            },
        ],
        "cursor": 0,
        "prior_results": {},
        "prior_evidence": [],
        "history": [{"role": "user", "content": "Do the work."}],
        "seq": 4,
        "usage_partial": {"prompt_tokens": 12},
        "tool_results": {},
    }
    values.update(overrides)
    return values


@pytest.mark.asyncio
async def test_registry_exact_lookup_never_uses_default(db_session) -> None:
    await _seed_parent(db_session)
    registry = await AgentRegistry.load(
        db_session, "tenant-1", application_id="application-1")

    assert registry.get("unknown").name == "caller"
    assert registry.get_exact("unknown") is None
    assert registry.get_exact("researcher").name == "researcher"


@pytest.mark.asyncio
async def test_invocation_depth_validates_complete_tenant_scoped_chain(
        db_session) -> None:
    from thor.execution.invocations import invocation_depth

    _, _, _, parent, root = await _seed_parent(db_session)
    child = ExecutionInvocation(
        id="depth-child",
        tenant_id="tenant-1",
        root_invocation_id=root.id,
        parent_invocation_id=root.id,
        execution_kind="run",
        execution_id="depth-child-run",
        application_id="application-1",
        environment="test",
        task_revision=7,
        target_kind="agent",
        target_id="target-agent-id",
        target_version="v1",
        definition_digest="sha256:child",
    )
    db_session.add(child)
    await db_session.flush()

    assert await invocation_depth(
        db_session, tenant_id="tenant-1", invocation_id=root.id) == 0
    assert await invocation_depth(
        db_session, tenant_id="tenant-1", invocation_id=child.id) == 1

    child.parent_invocation_id = "missing-parent"
    await db_session.flush()
    with pytest.raises(ValueError, match="missing"):
        await invocation_depth(
            db_session, tenant_id="tenant-1", invocation_id=child.id)

    child.parent_invocation_id = child.id
    await db_session.flush()
    with pytest.raises(ValueError, match="cycle"):
        await invocation_depth(
            db_session, tenant_id="tenant-1", invocation_id=child.id)


@pytest.mark.asyncio
async def test_invocation_depth_rejects_cross_tenant_and_inconsistent_root(
        db_session) -> None:
    from thor.execution.invocations import invocation_depth

    _, _, _, _, root = await _seed_parent(db_session)
    child = ExecutionInvocation(
        id="bad-depth-child",
        tenant_id="tenant-1",
        root_invocation_id="another-root",
        parent_invocation_id=root.id,
        execution_kind="run",
        execution_id="bad-depth-run",
        application_id="application-1",
        environment="test",
        task_revision=7,
        target_kind="agent",
        target_id="target-agent-id",
        target_version="v1",
        definition_digest="sha256:bad-child",
    )
    db_session.add(child)
    await db_session.flush()

    with pytest.raises(ValueError, match="root"):
        await invocation_depth(
            db_session, tenant_id="tenant-1", invocation_id=child.id)
    with pytest.raises(ValueError, match="missing"):
        await invocation_depth(
            db_session, tenant_id="tenant-2", invocation_id=root.id)


@pytest.mark.asyncio
async def test_start_atomically_creates_child_lineage_wait_outbox_checkpoint(
        db_session) -> None:
    from thor.execution.delegation import AgentDelegationService

    session, caller, target, parent, invocation = await _seed_parent(db_session)
    result = await AgentDelegationService.start(
        db_session, **_start_kwargs(parent, invocation))

    child = await db_session.get(Run, result.child_run_id)
    child_invocation = await db_session.get(
        ExecutionInvocation, result.child_invocation_id)
    wait = await db_session.get(ExecutionWait, result.wait_id)
    outbox = await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_kind == "run",
        ExecutionDispatchOutbox.execution_id == child.id,
        ExecutionDispatchOutbox.dispatch_generation == 0,
    ))
    checkpoint = await db_session.get(RunState, parent.id)
    await db_session.refresh(parent)

    assert child.execution_mode == RunExecutionMode.delegation
    assert child.status == RunStatus.queued
    assert child.session_id == session.id
    assert child.user_id == parent.user_id
    assert child.application_id == parent.application_id
    assert child.agent_config == {"agent": "researcher"}
    assert child.input_payload == {
        "schema_version": 1,
        "question": "Find the durable answer.",
        "caller": {
            "run_id": parent.id,
            "tool_call_id": "call-researcher",
            "agent_name": "caller",
            "turn": 3,
        },
        "max_turns": 8,
    }
    assert child.output_payload == {}
    assert child_invocation.root_invocation_id == invocation.id
    assert child_invocation.parent_invocation_id == invocation.id
    assert child_invocation.application_id == invocation.application_id
    assert child_invocation.environment == invocation.environment
    assert child_invocation.task_revision == invocation.task_revision
    assert child_invocation.target_id == target.id
    assert child_invocation.callsite_id == "agent-tool:call-researcher"
    assert wait.child_execution_id == child.id
    assert wait.parent_execution_id == parent.id
    assert wait.parent_node_id == "call-researcher"
    assert wait.resume_generation == 1
    assert wait.deadline_at is not None
    assert outbox is not None and outbox.resume is False
    assert checkpoint.state["pending_tool_batch"]["cursor"] == 0
    assert checkpoint.state["pending_tool_batch"]["calls"][0]["state"] == "waiting"
    assert checkpoint.state["pending_tool_batch"]["calls"][1]["state"] == "pending"
    assert parent.status == RunStatus.waiting_children
    assert parent.dispatch_generation == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("target_case", ["unknown", "hidden", "disabled"])
async def test_start_rejects_unexposed_target_without_child_facts(
        db_session, target_case) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, target, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    if target_case == "unknown":
        kwargs["target_agent_name"] = "missing"
    elif target_case == "hidden":
        target.as_tool = False
        await db_session.commit()
    else:
        target.enabled = False
        await db_session.commit()

    with pytest.raises(AgentDelegationError):
        await AgentDelegationService.start(db_session, **kwargs)

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0
    await db_session.refresh(parent)
    assert parent.status == RunStatus.running
    assert parent.dispatch_generation == 0


@pytest.mark.asyncio
async def test_cancel_waiting_parent_cancels_every_wait_before_late_result(
        db_session) -> None:
    from thor.execution.delegation import AgentDelegationService
    from thor.execution.waits import ExecutionWaitService

    session, _, _, parent, invocation = await _seed_parent(db_session)
    first = await AgentDelegationService.start(
        db_session, **_start_kwargs(parent, invocation))
    second_child = Run(
        id="second-delegated-run", tenant_id=parent.tenant_id,
        session_id=session.id, user_id=parent.user_id,
        application_id=parent.application_id, status=RunStatus.queued,
        execution_mode=RunExecutionMode.delegation,
        invocation_id="second-delegated-invocation",
        agent_config={"agent": "researcher"})
    second_invocation = ExecutionInvocation(
        id="second-delegated-invocation", tenant_id=parent.tenant_id,
        root_invocation_id=invocation.id,
        parent_invocation_id=invocation.id,
        execution_kind="run", execution_id=second_child.id,
        application_id=parent.application_id,
        environment=invocation.environment,
        task_revision=invocation.task_revision,
        target_kind="agent", target_id="target-agent-id",
        target_version="legacy:unversioned",
        definition_digest="sha256:researcher",
        callsite_id="agent-tool:call-second")
    db_session.add_all([second_child, second_invocation])
    await db_session.flush()
    second_wait = await ExecutionWaitService.create_run_wait(
        db_session, parent_run=parent,
        parent_tool_call_id="call-second", child_run=second_child,
        child_invocation=second_invocation, deadline_at=None,
        resume_generation=first.resume_generation)

    child_ids = await AgentDelegationService.cancel_waiting_parent(
        db_session, tenant_id=parent.tenant_id,
        parent_run_id=parent.id)
    await db_session.commit()

    await db_session.refresh(parent)
    waits = list((await db_session.scalars(select(ExecutionWait).where(
        ExecutionWait.parent_execution_id == parent.id,
    ).order_by(ExecutionWait.id))).all())
    assert parent.status == RunStatus.cancelled
    assert parent.finished_at is not None
    assert {wait.id for wait in waits} == {first.wait_id, second_wait.id}
    assert {wait.status for wait in waits} == {"cancelled"}
    assert set(child_ids) == {first.child_run_id, second_child.id}

    child = await db_session.get(Run, first.child_run_id)
    child.status = RunStatus.completed
    child.output_payload = {
        "schema_version": 1, "status": "completed",
        "content": "too late", "error": {},
    }
    assert await ExecutionWaitService.settle_run_child(
        db_session, child_run=child) == 0
    assert await db_session.scalar(select(ExecutionDispatchOutbox).where(
        ExecutionDispatchOutbox.execution_kind == "run",
        ExecutionDispatchOutbox.execution_id == parent.id,
        ExecutionDispatchOutbox.resume.is_(True),
    )) is None
    assert await AgentDelegationService.cancel_waiting_parent(
        db_session, tenant_id=parent.tenant_id,
        parent_run_id=parent.id) == sorted(child_ids)


@pytest.mark.asyncio
async def test_cancel_waiting_parent_rejects_cross_tenant_child_fact(
        db_session) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    result = await AgentDelegationService.start(
        db_session, **_start_kwargs(parent, invocation))
    parent_id = parent.id
    child = await db_session.get(Run, result.child_run_id)
    child.tenant_id = "tenant-2"
    await db_session.flush()

    with pytest.raises(AgentDelegationError, match="child identity"):
        await AgentDelegationService.cancel_waiting_parent(
            db_session, tenant_id="tenant-1",
            parent_run_id=parent_id)
    await db_session.rollback()

    parent = await db_session.get(Run, parent_id)
    wait = await db_session.get(ExecutionWait, result.wait_id)
    assert parent.status == RunStatus.waiting_children
    assert wait.status == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", [
    "missing_session",
    "parent_application",
    "child_root",
    "child_target_kind",
    "child_callsite",
])
async def test_cancel_waiting_parent_revalidates_complete_durable_identity(
        db_session, drift) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    session, _, _, parent, invocation = await _seed_parent(db_session)
    result = await AgentDelegationService.start(
        db_session, **_start_kwargs(parent, invocation))
    child_invocation = await db_session.get(
        ExecutionInvocation, result.child_invocation_id)
    if drift == "missing_session":
        await db_session.delete(session)
    elif drift == "parent_application":
        invocation.application_id = "different-application"
    elif drift == "child_root":
        child_invocation.root_invocation_id = "different-root"
    elif drift == "child_target_kind":
        child_invocation.target_kind = "workflow"
    else:
        child_invocation.callsite_id = "agent-tool:different-call"
    await db_session.flush()

    with pytest.raises(AgentDelegationError, match="child identity"):
        await AgentDelegationService.cancel_waiting_parent(
            db_session, tenant_id=parent.tenant_id,
            parent_run_id=parent.id)


@pytest.mark.asyncio
async def test_start_rejects_depth_limit_before_creating_child(
        db_session, monkeypatch) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    ancestor = ExecutionInvocation(
        id="ancestor-invocation",
        tenant_id="tenant-1",
        root_invocation_id="ancestor-invocation",
        execution_kind="run",
        execution_id="ancestor-run",
        application_id="application-1",
        environment="test",
        task_revision=7,
        target_kind="agent",
        target_id="caller-agent-id",
        target_version="v1",
        definition_digest="sha256:ancestor",
    )
    db_session.add(ancestor)
    invocation.root_invocation_id = ancestor.id
    invocation.parent_invocation_id = ancestor.id
    await db_session.commit()
    monkeypatch.setattr(settings, "AGENT_DELEGATION_MAX_DEPTH", 1)

    with pytest.raises(AgentDelegationError, match="depth"):
        await AgentDelegationService.start(
            db_session, **_start_kwargs(parent, invocation))

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0


@pytest.mark.asyncio
async def test_handoff_caller_can_delegate_without_rewriting_root_invocation(
        db_session) -> None:
    from thor.execution.delegation import AgentDelegationService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    db_session.add(AgentDef(
        id="handoff-agent-id",
        tenant_id="tenant-1",
        application_id="application-1",
        name="handoff-agent",
        instructions="Continue the same run after handoff.",
        model="gpt-4o-mini",
        tools=[],
        as_tool=False,
        enabled=True,
    ))
    await db_session.commit()

    result = await AgentDelegationService.start(db_session, **_start_kwargs(
        parent,
        invocation,
        caller_agent_name="handoff-agent",
    ))

    child = await db_session.get(Run, result.child_run_id)
    assert child.input_payload["caller"]["agent_name"] == "handoff-agent"
    assert invocation.target_id == "caller-agent-id"


@pytest.mark.asyncio
@pytest.mark.parametrize("identity_case", [
    "workspace",
    "invocation_application",
    "session_tenant",
    "target_application",
])
async def test_start_rejects_cross_scope_identity_without_partial_graph(
        db_session, identity_case) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    session, _, target, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    if identity_case == "workspace":
        kwargs["workspace_id"] = "another-workspace"
    elif identity_case == "invocation_application":
        invocation.application_id = "application-2"
        await db_session.commit()
    elif identity_case == "session_tenant":
        session.tenant_id = "tenant-2"
        await db_session.commit()
    else:
        target.application_id = "application-2"
        await db_session.commit()

    with pytest.raises(AgentDelegationError):
        await AgentDelegationService.start(db_session, **kwargs)

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0


@pytest.mark.asyncio
async def test_identical_start_is_idempotent_and_drift_fails_closed(
        db_session) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    first = await AgentDelegationService.start(db_session, **kwargs)
    second = await AgentDelegationService.start(db_session, **kwargs)

    assert second == first
    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 1
    assert await db_session.scalar(select(func.count(ExecutionWait.id))) == 1
    assert await db_session.scalar(select(func.count(
        ExecutionDispatchOutbox.id))) == 1

    changed = deepcopy(kwargs)
    changed["question"] = "Different question"
    changed["ordered_calls"][0]["args"]["question"] = "Different question"
    changed["assistant_message"]["tool_calls"][0]["function"][
        "arguments"] = '{"question":"Different question"}'
    with pytest.raises(AgentDelegationError, match="conflict"):
        await AgentDelegationService.start(db_session, **changed)

    db_session.add(AgentDef(
        id="alternate-target-id",
        tenant_id="tenant-1",
        application_id="application-1",
        name="alternate",
        instructions="Alternate specialist.",
        model="gpt-4o-mini",
        tools=[],
        as_tool=True,
        enabled=True,
    ))
    await db_session.commit()
    changed_target = deepcopy(kwargs)
    changed_target["target_agent_name"] = "alternate"
    changed_target["ordered_calls"][0]["name"] = "ask_agent_alternate"
    changed_target["assistant_message"]["tool_calls"][0]["function"][
        "name"] = "ask_agent_alternate"
    with pytest.raises(AgentDelegationError, match="conflict"):
        await AgentDelegationService.start(db_session, **changed_target)


@pytest.mark.asyncio
@pytest.mark.parametrize("corruption", [
    "child_session",
    "invocation_root",
    "wait_kind",
    "outbox_identity",
    "checkpoint_batch",
])
async def test_idempotent_retry_rejects_incomplete_or_corrupt_durable_graph(
        db_session, corruption) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    result = await AgentDelegationService.start(db_session, **kwargs)
    child = await db_session.get(Run, result.child_run_id)
    child_invocation = await db_session.get(
        ExecutionInvocation, result.child_invocation_id)
    wait = await db_session.get(ExecutionWait, result.wait_id)
    outbox = await db_session.get(
        ExecutionDispatchOutbox, result.outbox_id)
    checkpoint = await db_session.get(RunState, parent.id)
    if corruption == "child_session":
        child.session_id = "another-session"
    elif corruption == "invocation_root":
        child_invocation.root_invocation_id = child_invocation.id
    elif corruption == "wait_kind":
        wait.child_execution_kind = "workflow_run"
    elif corruption == "outbox_identity":
        outbox.invocation_id = "another-invocation"
    else:
        checkpoint.state = {
            **checkpoint.state,
            "pending_tool_batch": {
                **checkpoint.state["pending_tool_batch"],
                "cursor": 1,
            },
        }
    await db_session.commit()

    with pytest.raises(AgentDelegationError, match="conflict"):
        await AgentDelegationService.start(db_session, **kwargs)


@pytest.mark.asyncio
async def test_idempotent_retry_revalidates_complete_parent_lineage(
        db_session) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    await AgentDelegationService.start(db_session, **kwargs)
    invocation.parent_invocation_id = invocation.id
    await db_session.commit()

    with pytest.raises(AgentDelegationError, match="lineage"):
        await AgentDelegationService.start(db_session, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure_boundary", [
    "child",
    "invocation",
    "wait",
    "outbox",
    "checkpoint",
    "parent_transition",
])
async def test_start_rolls_back_every_child_fact_on_failure(
        db_session, monkeypatch, failure_boundary) -> None:
    from thor.execution.delegation import AgentDelegationService
    from thor.execution.dispatch_outbox import ExecutionDispatchOutboxService
    from thor.execution.invocations import InvocationService
    from thor.execution.waits import ExecutionWaitService
    from thor.runtime.state import StateService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    parent_id = parent.id

    async def _fail(*args, **kwargs):
        raise RuntimeError(f"injected {failure_boundary} failure")

    original_flush = db_session.flush
    original_checkpoint = StateService.checkpoint
    transition_started = False

    async def _flush_with_boundary(*args, **kwargs):
        if failure_boundary == "child":
            raise RuntimeError("injected child failure")
        if failure_boundary == "parent_transition" and transition_started:
            raise RuntimeError("injected parent_transition failure")
        return await original_flush(*args, **kwargs)

    async def _checkpoint_then_mark(*args, **kwargs):
        nonlocal transition_started
        result = await original_checkpoint(*args, **kwargs)
        transition_started = True
        return result

    if failure_boundary in {"child", "parent_transition"}:
        monkeypatch.setattr(db_session, "flush", _flush_with_boundary)
    if failure_boundary == "parent_transition":
        monkeypatch.setattr(StateService, "checkpoint", _checkpoint_then_mark)
    elif failure_boundary == "invocation":
        monkeypatch.setattr(InvocationService, "create_child", _fail)
    elif failure_boundary == "wait":
        monkeypatch.setattr(ExecutionWaitService, "create_run_wait", _fail)
    elif failure_boundary == "outbox":
        monkeypatch.setattr(ExecutionDispatchOutboxService, "enqueue_run", _fail)
    else:
        monkeypatch.setattr(StateService, "checkpoint", _fail)

    with pytest.raises(RuntimeError, match=f"injected {failure_boundary}"):
        await AgentDelegationService.start(
            db_session, **_start_kwargs(parent, invocation))

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0
    assert await db_session.scalar(select(func.count(ExecutionWait.id))) == 0
    assert await db_session.scalar(select(func.count(
        ExecutionDispatchOutbox.id))) == 0
    assert await db_session.get(RunState, parent_id) is None
    refreshed = await db_session.get(Run, parent_id)
    assert refreshed.status == RunStatus.running
    assert refreshed.dispatch_generation == 0


@pytest.mark.asyncio
async def test_start_cancellation_rolls_back_flushed_child_facts(
        db_session, monkeypatch) -> None:
    from thor.execution.delegation import AgentDelegationService
    from thor.execution.waits import ExecutionWaitService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    parent_id = parent.id

    async def _cancel(*args, **kwargs):
        raise asyncio.CancelledError()

    monkeypatch.setattr(ExecutionWaitService, "create_run_wait", _cancel)

    with pytest.raises(asyncio.CancelledError):
        await AgentDelegationService.start(
            db_session, **_start_kwargs(parent, invocation))

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0
    refreshed = await db_session.get(Run, parent_id)
    assert refreshed.status == RunStatus.running
    assert refreshed.dispatch_generation == 0


@pytest.mark.asyncio
async def test_child_outbox_is_invisible_to_another_transaction_before_commit(
        db_session, db_engine, monkeypatch) -> None:
    from thor.execution.delegation import AgentDelegationService
    from thor.runtime.state import StateService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    observer_factory = async_sessionmaker(
        db_engine, expire_on_commit=False)
    original_checkpoint = StateService.checkpoint
    observed_counts = []

    async def _inspect_before_commit(*args, **kwargs):
        candidate = await original_checkpoint(*args, **kwargs)
        async with observer_factory() as observer:
            observed_counts.append(await observer.scalar(select(func.count(
                ExecutionDispatchOutbox.id))))
        return candidate

    monkeypatch.setattr(StateService, "checkpoint", _inspect_before_commit)

    result = await AgentDelegationService.start(
        db_session, **_start_kwargs(parent, invocation))

    assert observed_counts == [0]
    assert await db_session.get(
        ExecutionDispatchOutbox, result.outbox_id) is not None


@pytest.mark.asyncio
async def test_start_can_defer_commit_to_runner_fencing(
        db_session, db_engine) -> None:
    from thor.execution.delegation import AgentDelegationService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    observer_factory = async_sessionmaker(
        db_engine, expire_on_commit=False)

    result = await AgentDelegationService.start(
        db_session,
        **_start_kwargs(
            parent, invocation, commit_transaction=False),
    )

    async with observer_factory() as observer:
        assert await observer.get(
            ExecutionDispatchOutbox, result.outbox_id) is None

    await db_session.commit()

    async with observer_factory() as observer:
        assert await observer.get(
            ExecutionDispatchOutbox, result.outbox_id) is not None


@pytest.mark.asyncio
async def test_concurrent_identical_start_converges_on_one_child(
        db_session, db_engine) -> None:
    from thor.execution.delegation import AgentDelegationService

    _, _, _, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    async def _start_once():
        async with factory() as session:
            return await AgentDelegationService.start(session, **kwargs)

    first, second = await asyncio.gather(_start_once(), _start_once())

    assert first == second
    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 1
    assert await db_session.scalar(select(func.count(ExecutionWait.id))) == 1


@pytest.mark.asyncio
async def test_start_rejects_historical_parent_without_root_invocation(
        db_session) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, _ = await _seed_parent(
        db_session, with_invocation=False)

    with pytest.raises(AgentDelegationError):
        await AgentDelegationService.start(
            db_session,
            **_start_kwargs(parent, type("Missing", (), {"id": "missing"})()),
        )


@pytest.mark.asyncio
@pytest.mark.parametrize("drift", ["id", "name", "args"])
async def test_start_rejects_assistant_batch_identity_drift(
        db_session, drift) -> None:
    from thor.execution.delegation import (
        AgentDelegationError,
        AgentDelegationService,
    )

    _, _, _, parent, invocation = await _seed_parent(db_session)
    kwargs = _start_kwargs(parent, invocation)
    assistant_call = kwargs["assistant_message"]["tool_calls"][0]
    if drift == "id":
        assistant_call["id"] = "different-call"
    elif drift == "name":
        assistant_call["function"]["name"] = "search"
    else:
        assistant_call["function"]["arguments"] = '{"question":"different"}'

    with pytest.raises(AgentDelegationError, match="assistant"):
        await AgentDelegationService.start(db_session, **kwargs)

    assert await db_session.scalar(select(func.count(Run.id)).where(
        Run.execution_mode == RunExecutionMode.delegation)) == 0
