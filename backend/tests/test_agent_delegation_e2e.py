"""HTTP cancellation boundary for durable Agent-to-Agent delegation."""

from __future__ import annotations

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import (
    ExecutionInvocation,
    Run,
    RunExecutionMode,
    RunStatus,
    Session,
)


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
