import pytest
from sqlalchemy import select

from thor.domain.models import AgentDef, ExecutionInvocation, Run


async def _auth_and_workspace(client, email: str) -> tuple[dict, dict, str]:
    credentials = {"email": email, "password": "Str0ng!Passw0rd"}
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": "invocation-run-test"},
    )
    assert registration.status_code == 201
    registered = registration.json()
    login = await client.post("/v1/auth/login", json=credentials)
    assert login.status_code == 200
    access_token = login.json()["access_token"]
    headers = {"Authorization": f"Bearer {access_token}"}
    workspace = await client.post(
        "/v1/workspaces", headers=headers, json={"name": "Invocation tests"}
    )
    assert workspace.status_code == 200
    return registered, headers, workspace.json()["workspace_id"]


@pytest.mark.asyncio
async def test_new_agent_run_has_one_matching_root_invocation(
    client,
    db_session,
    monkeypatch,
) -> None:
    from thor.scheduling.queue import RunQueue

    async def _no_enqueue(*args, **kwargs):
        return True

    monkeypatch.setattr(RunQueue, "enqueue", _no_enqueue)
    registered, headers, workspace_id = await _auth_and_workspace(
        client, "run-invocation@example.com"
    )
    agent = AgentDef(
        tenant_id=registered["tenant_id"],
        name="analyst",
        instructions="Analyze the submitted task.",
        model="gpt-4o-mini",
        tools=[],
        is_default=True,
        enabled=True,
    )
    db_session.add(agent)
    await db_session.commit()

    response = await client.post(
        "/v1/messages",
        headers=headers,
        json={
            "workspace_id": workspace_id,
            "content": "Analyze this.",
            "application_id": "application-a",
            "agent_config": {"agent": "analyst"},
        },
    )

    assert response.status_code == 200
    run_id = response.json()["run_id"]
    run = await db_session.get(Run, run_id)
    assert run is not None
    assert run.invocation_id is not None
    invocation = await db_session.get(ExecutionInvocation, run.invocation_id)
    assert invocation is not None
    assert invocation.execution_kind == "run"
    assert invocation.execution_id == run.id
    assert invocation.root_invocation_id == invocation.id
    assert invocation.parent_invocation_id is None
    assert invocation.target_kind == "agent"
    assert invocation.target_id == agent.id
    assert invocation.application_id == run.application_id
    assert invocation.definition_digest
    assert (
        await db_session.scalar(
            select(ExecutionInvocation.id).where(
                ExecutionInvocation.tenant_id == registered["tenant_id"],
                ExecutionInvocation.execution_kind == "run",
                ExecutionInvocation.execution_id == run.id,
            )
        )
        == invocation.id
    )
