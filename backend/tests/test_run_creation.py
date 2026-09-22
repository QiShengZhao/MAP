from contextlib import asynccontextmanager
from dataclasses import FrozenInstanceError
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.agent_control_models import Application
from thor.domain.models import (
    AgentDef,
    ExecutionInvocation,
    Message,
    Run,
    RunExecutionMode,
    Session,
    Tenant,
    User,
    Workspace,
    WorkspaceMember,
)
from thor_platform.config import settings
from thor.runtime.agents import AgentRegistry, ResolvedAgent
from thor_platform.db_bindings import AGENT_CONTROL, PLATFORM
from thor.execution import run_creation
from thor.execution.run_creation import (
    RunCreationError,
    RootRunCreationResult,
    create_root_run,
)


def _application(
    application_id: str,
    *,
    tenant_id: str,
    env: str,
    status: str = "active",
) -> Application:
    return Application(
        application_id=application_id,
        tenant_id=tenant_id,
        env=env,
        version="1.0.0",
        name=f"{application_id} application",
        contract_version="1.0.0",
        status=status,
        manifest_json={
            "health": {"status": "healthy"},
            "connector_packs": [],
        },
        lineage={},
    )


async def _runtime_counts(db, tenant_id: str) -> tuple[int, int, int, int]:
    return tuple([
        int(await db.scalar(
            select(func.count()).select_from(model).where(
                model.tenant_id == tenant_id,
            )
        ) or 0)
        for model in (Session, Run, ExecutionInvocation, Message)
    ])


@pytest.fixture
async def root_identity(db_session):
    tenant = Tenant(name="run-creation", slug="run-creation-tenant")
    user = User(email="run-creation@example.com", display_name="Run Creator")
    db_session.add_all([tenant, user])
    await db_session.flush()
    workspace = Workspace(tenant_id=tenant.id, name="Run Creation Workspace")
    db_session.add(workspace)
    await db_session.flush()
    db_session.add(WorkspaceMember(
        tenant_id=tenant.id, workspace_id=workspace.id, user_id=user.id,
    ))
    session = Session(
        tenant_id=tenant.id,
        workspace_id=workspace.id,
        user_id=user.id,
        application_id="app-root",
        title="Root session",
    )
    db_session.add(session)
    await db_session.commit()
    return SimpleNamespace(
        tenant=tenant,
        user=user,
        workspace=workspace,
        session=session,
        agent=ResolvedAgent(
            name="analyst",
            instructions="Analyze the task.",
            model="gpt-test",
            definition_id="agent-analyst-v1",
            tool_names=["search"],
            handoffs=[],
        ),
    )


@pytest.mark.asyncio
async def test_shared_service_atomically_creates_consistent_root_facts(
    db_session, root_identity,
):
    identity = root_identity

    result = await create_root_run(
        db_session,
        tenant_id=identity.tenant.id,
        user_id=identity.user.id,
        application_id="app-root",
        workspace_id=identity.workspace.id,
        session=identity.session,
        agent=identity.agent,
        agent_config={"agent": "analyst", "temperature": 0},
        input_text="Create the root run.",
    )

    assert isinstance(result, RootRunCreationResult)
    assert result.execution_mode == RunExecutionMode.interactive.value
    assert result.workspace_id == identity.workspace.id
    assert result.tenant_id == identity.tenant.id
    assert result.user_id == identity.user.id
    assert result.application_id == "app-root"
    assert result.invocation_id

    run = await db_session.get(Run, result.run_id)
    message = await db_session.get(Message, result.message_id)
    invocation = await db_session.get(ExecutionInvocation, result.invocation_id)
    assert run is not None and message is not None and invocation is not None
    assert message.run_id == run.id == result.run_id
    assert run.session_id == identity.session.id
    assert run.application_id == result.application_id
    assert run.tenant_id == invocation.tenant_id == identity.tenant.id
    assert run.user_id == identity.user.id
    assert run.execution_mode == RunExecutionMode.interactive
    assert invocation.root_invocation_id == invocation.id
    assert invocation.parent_invocation_id is None
    assert invocation.execution_kind == "run"
    assert invocation.execution_id == run.id
    assert invocation.application_id == run.application_id
    assert invocation.target_kind == "agent"
    assert invocation.target_id == identity.agent.definition_id
    assert invocation.definition_digest == result.definition_digest

    with pytest.raises(FrozenInstanceError):
        result.run_id = "changed"


@pytest.mark.asyncio
async def test_invocation_flush_failure_rolls_back_run_and_message(
    db_session, db_engines, root_identity, monkeypatch,
):
    from thor.execution import invocations

    identity = root_identity
    tenant_id = identity.tenant.id
    collision = ExecutionInvocation(
        id="invocation-id-collision",
        tenant_id=tenant_id,
        root_invocation_id="invocation-id-collision",
        execution_kind="run",
        execution_id="already-used",
        application_id="app-root",
        environment="test",
        task_revision=0,
        target_kind="agent",
        target_id="agent-existing",
        target_version="legacy:unversioned",
        definition_digest="sha256:existing",
    )
    db_session.add(collision)
    await db_session.commit()
    db_session.expunge(collision)
    monkeypatch.setattr(invocations, "uid", lambda: collision.id)

    with pytest.raises(IntegrityError):
        await create_root_run(
            db_session,
            tenant_id=identity.tenant.id,
            user_id=identity.user.id,
            application_id="app-root",
            workspace_id=identity.workspace.id,
            session=identity.session,
            agent=identity.agent,
            agent_config={"agent": "analyst"},
            input_text="This must roll back.",
        )

    factory = async_sessionmaker(db_engines["platform"], expire_on_commit=False)
    async with factory() as fresh_db:
        assert await fresh_db.scalar(
            select(func.count()).select_from(Run).where(
                Run.tenant_id == tenant_id,
            )
        ) == 0
        assert await fresh_db.scalar(
            select(func.count()).select_from(Message).where(
                Message.tenant_id == tenant_id,
                Message.content["text"].as_string() == "This must roll back.",
            )
        ) == 0


@pytest.mark.asyncio
async def test_shared_service_rejects_missing_or_cross_tenant_identity(
    db_session, root_identity,
):
    identity = root_identity

    with pytest.raises(RunCreationError, match="workspace id is required"):
        await create_root_run(
            db_session,
            tenant_id=identity.tenant.id,
            user_id=identity.user.id,
            application_id="app-root",
            workspace_id="",
            session=identity.session,
            agent=identity.agent,
            agent_config={},
            input_text="Reject missing workspace.",
        )

    with pytest.raises(RunCreationError, match="session identity"):
        await create_root_run(
            db_session,
            tenant_id="different-tenant",
            user_id=identity.user.id,
            application_id="app-root",
            workspace_id=identity.workspace.id,
            session=identity.session,
            agent=identity.agent,
            agent_config={},
            input_text="Reject cross-tenant identity.",
        )


@pytest.mark.asyncio
async def test_application_resolution_uses_agent_control_authority(
    db_engines, monkeypatch,
):
    from thor_platform import db as db_mod

    platform_factory = async_sessionmaker(
        db_engines[PLATFORM], expire_on_commit=False,
    )
    control_factory = async_sessionmaker(
        db_engines[AGENT_CONTROL], expire_on_commit=False,
    )
    active = _application(
        "app-root", tenant_id="tenant-exact", env="sim",
    )
    async with control_factory() as control_db:
        control_db.add(active)
        await control_db.commit()
    async with platform_factory() as platform_db:
        assert await platform_db.get(Application, active.id) is None

    factories = {
        PLATFORM: platform_factory,
        AGENT_CONTROL: control_factory,
    }
    opened = []

    def exact_factory(db_name):
        opened.append(db_name)
        return factories[db_name]

    monkeypatch.setattr(db_mod, "session_maker", exact_factory)
    resolved = await run_creation.resolve_active_application(
        "app-root",
        tenant_id="tenant-exact",
        env="sim",
    )

    assert resolved.id == active.id
    assert resolved.tenant_id == "tenant-exact"
    assert resolved.env == "sim"
    assert opened == [AGENT_CONTROL]


@pytest.mark.asyncio
async def test_agent_registry_selects_same_name_from_exact_application(
    db_session, root_identity,
):
    identity = root_identity
    app_a = AgentDef(
        id="agent-app-a",
        tenant_id=identity.tenant.id,
        application_id="app-a",
        name="analyst",
        instructions="Analyze only for application A.",
        model="gpt-a",
        tools=[],
        enabled=True,
        is_default=True,
    )
    app_b = AgentDef(
        id="agent-app-b",
        tenant_id=identity.tenant.id,
        application_id="app-b",
        name="analyst",
        instructions="Analyze only for application B.",
        model="gpt-b",
        tools=[],
        enabled=True,
        is_default=True,
    )
    db_session.add_all([app_a, app_b])
    await db_session.commit()

    registry_a = await AgentRegistry.load(
        db_session, identity.tenant.id, application_id="app-a",
    )
    registry_b = await AgentRegistry.load(
        db_session, identity.tenant.id, application_id="app-b",
    )
    resolved_a = registry_a.get("analyst")
    resolved_b = registry_b.get("analyst")
    facts_a = run_creation._agent_invocation_facts(
        resolved_a, {"agent": "analyst"},
    )
    facts_b = run_creation._agent_invocation_facts(
        resolved_b, {"agent": "analyst"},
    )

    assert resolved_a.definition_id == app_a.id
    assert resolved_b.definition_id == app_b.id
    assert facts_a[0] == app_a.id
    assert facts_b[0] == app_b.id
    assert facts_a[2] != facts_b[2]


@pytest.mark.asyncio
async def test_websocket_message_handler_delegates_to_shared_service(
    db_session, root_identity, monkeypatch,
):
    from thor.api.deps import AuthContext
    from thor.platform.api import routes_ws

    calls = []
    queued = []
    resolved = []

    async def fake_resolve(application_id, *, tenant_id, env):
        resolved.append((application_id, tenant_id, env))
        return SimpleNamespace(status="active")

    class RecordingAgentRegistry:
        @classmethod
        async def load(cls, db, tenant_id, *, application_id):
            resolved.append(("agent", tenant_id, application_id))
            return SimpleNamespace(
                default_name="analyst",
                get=lambda name: identity.agent,
            )

    async def fake_create(db, **kwargs):
        calls.append(kwargs)
        return RootRunCreationResult(
            tenant_id=kwargs["tenant_id"], user_id=kwargs["user_id"],
            workspace_id=kwargs["workspace_id"],
            application_id=kwargs["application_id"],
            session_id=kwargs["session"].id, run_id="run-ws",
            message_id="message-ws", invocation_id="invocation-ws",
            execution_mode=RunExecutionMode.interactive.value,
            target_id=kwargs["agent"].definition_id,
            target_version="legacy:unversioned",
            definition_digest="sha256:ws",
        )

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    monkeypatch.setattr(routes_ws, "create_root_run", fake_create)
    monkeypatch.setattr(routes_ws, "resolve_active_application", fake_resolve)
    monkeypatch.setattr(routes_ws, "AgentRegistry", RecordingAgentRegistry)
    monkeypatch.setattr(routes_ws.RunQueue, "enqueue", fake_enqueue)
    monkeypatch.setattr(settings, "ENV", "sim")
    frames = []

    async def send_json(frame):
        frames.append(frame)

    identity = root_identity
    await routes_ws.handle_message_create(
        {
            "type": "message.create",
            "workspace_id": identity.workspace.id,
            "session_id": identity.session.id,
            "application_id": "app-root",
            "agent_config": {"agent": "analyst"},
            "content": "From WebSocket",
        },
        auth=AuthContext(
            user_id=identity.user.id, tenant_id=identity.tenant.id,
            role="owner",
        ),
        db=db_session,
        send_json=send_json,
    )

    assert len(calls) == 1
    assert calls[0]["tenant_id"] == identity.tenant.id
    assert calls[0]["user_id"] == identity.user.id
    assert calls[0]["workspace_id"] == identity.workspace.id
    assert calls[0]["application_id"] == "app-root"
    assert calls[0]["input_text"] == "From WebSocket"
    assert resolved == [
        ("app-root", identity.tenant.id, settings.ENV),
        ("agent", identity.tenant.id, "app-root"),
    ]
    assert queued == [
        ((identity.tenant.id, "run-ws", identity.workspace.id),
         {"application_id": "app-root"}),
    ]
    assert frames == [{
        "type": "run.created", "run_id": "run-ws",
        "session_id": identity.session.id,
    }]


@pytest.mark.asyncio
async def test_http_message_route_delegates_to_same_shared_service(
    client, root_identity, monkeypatch,
):
    from thor.api import routes_run
    from thor.scheduling.queue import RunQueue

    calls = []
    queued = []
    resolved = []

    async def fake_resolve(application_id, *, tenant_id, env):
        resolved.append((application_id, tenant_id, env))
        return SimpleNamespace(status="active")

    class RecordingAgentRegistry:
        @classmethod
        async def load(cls, db, tenant_id, *, application_id):
            resolved.append(("agent", tenant_id, application_id))
            return SimpleNamespace(
                default_name="default",
                get=lambda name: ResolvedAgent(
                    name="default",
                    instructions="Default scoped agent.",
                    model="gpt-test",
                ),
            )

    async def fake_create(db, **kwargs):
        calls.append(kwargs)
        return RootRunCreationResult(
            tenant_id=kwargs["tenant_id"], user_id=kwargs["user_id"],
            workspace_id=kwargs["workspace_id"],
            application_id=kwargs["application_id"],
            session_id=kwargs["session"].id, run_id="run-http",
            message_id="message-http", invocation_id="invocation-http",
            execution_mode=RunExecutionMode.interactive.value,
            target_id=kwargs["agent"].definition_id,
            target_version="legacy:unversioned",
            definition_digest="sha256:http",
        )

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    monkeypatch.setattr(routes_run, "create_root_run", fake_create)
    monkeypatch.setattr(routes_run, "resolve_active_application", fake_resolve)
    monkeypatch.setattr(routes_run, "AgentRegistry", RecordingAgentRegistry)
    monkeypatch.setattr(RunQueue, "enqueue", fake_enqueue)
    monkeypatch.setattr(settings, "ENV", "sim")
    credentials = {"email": "route-run@example.com", "password": "Str0ng!Passw0rd"}
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": "route-run-tenant"},
    )
    assert registration.status_code == 201
    login = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    workspace = await client.post(
        "/v1/workspaces", headers=headers, json={"name": "Route workspace"},
    )
    workspace_id = workspace.json()["workspace_id"]

    response = await client.post(
        "/v1/messages",
        headers=headers,
        json={
            "workspace_id": workspace_id,
            "application_id": "app-root",
            "content": "From HTTP",
        },
    )

    assert response.status_code == 200
    assert response.json() == {
        "session_id": calls[0]["session"].id,
        "message_id": "message-http",
        "run_id": "run-http",
        "application_id": "app-root",
    }
    assert calls[0]["input_text"] == "From HTTP"
    tenant_id = registration.json()["tenant_id"]
    assert resolved == [
        ("app-root", tenant_id, "sim"),
        ("agent", tenant_id, "app-root"),
    ]
    assert queued[0][0][1:] == ("run-http", workspace_id)
    assert queued[0][1] == {"application_id": "app-root"}


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "unregistered", "cross_tenant", "wrong_env", "inactive", "retired",
])
async def test_http_rejects_unavailable_application_before_mutation_or_queue(
    case, client, db_session, monkeypatch,
):
    from thor.api import routes_run

    monkeypatch.setattr(settings, "ENV", "sim")
    queued = []

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    monkeypatch.setattr(routes_run.RunQueue, "enqueue", fake_enqueue)
    credentials = {
        "email": f"route-app-{case}@example.com",
        "password": "Str0ng!Passw0rd",
    }
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": f"route-app-{case}"},
    )
    assert registration.status_code == 201
    tenant_id = registration.json()["tenant_id"]
    login = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    workspace = await client.post(
        "/v1/workspaces", headers=headers, json={"name": "Guarded workspace"},
    )
    application_id = f"guarded-{case}"
    if case != "unregistered":
        app_tenant = "different-tenant" if case == "cross_tenant" else tenant_id
        app_env = "prod" if case == "wrong_env" else "sim"
        app_status = case if case in {"inactive", "retired"} else "active"
        db_session.add(_application(
            application_id,
            tenant_id=app_tenant,
            env=app_env,
            status=app_status,
        ))
        await db_session.commit()
    before = await _runtime_counts(db_session, tenant_id)

    response = await client.post(
        "/v1/messages",
        headers=headers,
        json={
            "workspace_id": workspace.json()["workspace_id"],
            "application_id": application_id,
            "content": f"Reject {case}",
        },
    )

    assert response.status_code == 404
    body = response.json()
    assert body["detail"] == "application not found"
    assert body["error"]["code"] == "not_found"
    assert body["error"]["message"] == "application not found"
    assert await _runtime_counts(db_session, tenant_id) == before
    assert queued == []


@pytest.mark.asyncio
@pytest.mark.parametrize("case", [
    "unregistered", "cross_tenant", "wrong_env", "inactive", "retired",
])
async def test_websocket_rejects_unavailable_application_before_mutation_or_queue(
    case, client, db_session, root_identity, monkeypatch,
):
    from thor.api.deps import AuthContext
    from thor.platform.api import routes_ws

    monkeypatch.setattr(settings, "ENV", "sim")
    identity = root_identity
    application_id = f"guarded-{case}"
    if case != "unregistered":
        app_tenant = (
            "different-tenant" if case == "cross_tenant" else identity.tenant.id
        )
        app_env = "prod" if case == "wrong_env" else "sim"
        app_status = case if case in {"inactive", "retired"} else "active"
        db_session.add(_application(
            application_id,
            tenant_id=app_tenant,
            env=app_env,
            status=app_status,
        ))
        await db_session.commit()
    queued = []

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    monkeypatch.setattr(routes_ws.RunQueue, "enqueue", fake_enqueue)
    frames = []

    async def send_json(frame):
        frames.append(frame)

    before = await _runtime_counts(db_session, identity.tenant.id)
    result = await routes_ws.handle_message_create(
        {
            "type": "message.create",
            "workspace_id": identity.workspace.id,
            "application_id": application_id,
            "agent_config": {"agent": "analyst"},
            "content": f"Reject {case}",
        },
        auth=AuthContext(
            user_id=identity.user.id,
            tenant_id=identity.tenant.id,
            role="owner",
        ),
        db=db_session,
        send_json=send_json,
    )

    assert result is None
    assert frames == [{"type": "error", "error": "application not found"}]
    assert await _runtime_counts(db_session, identity.tenant.id) == before
    assert queued == []


@pytest.mark.asyncio
async def test_http_rejects_another_workspace_members_session_opaquely(
    client, db_session, monkeypatch,
):
    from thor.api import routes_run

    monkeypatch.setattr(settings, "ENV", "sim")
    queued = []

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    monkeypatch.setattr(routes_run.RunQueue, "enqueue", fake_enqueue)
    credentials = {
        "email": "session-owner-http@example.com",
        "password": "Str0ng!Passw0rd",
    }
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": "session-owner-http"},
    )
    assert registration.status_code == 201
    tenant_id = registration.json()["tenant_id"]
    login = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}
    workspace_response = await client.post(
        "/v1/workspaces", headers=headers, json={"name": "Shared workspace"},
    )
    workspace_id = workspace_response.json()["workspace_id"]
    other_user = User(
        email="other-http-member@example.com", display_name="Other Member",
    )
    db_session.add(other_user)
    await db_session.flush()
    db_session.add(WorkspaceMember(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        user_id=other_user.id,
    ))
    other_session = Session(
        tenant_id=tenant_id,
        workspace_id=workspace_id,
        user_id=other_user.id,
        application_id="app-owner-http",
        title="Another member's session",
    )
    db_session.add_all([
        other_session,
        _application("app-owner-http", tenant_id=tenant_id, env="sim"),
    ])
    await db_session.commit()
    before = await _runtime_counts(db_session, tenant_id)

    response = await client.post(
        "/v1/messages",
        headers=headers,
        json={
            "workspace_id": workspace_id,
            "session_id": other_session.id,
            "application_id": "app-owner-http",
            "content": "Do not attach this run.",
        },
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "session not found"
    assert await _runtime_counts(db_session, tenant_id) == before
    assert queued == []


@pytest.mark.asyncio
async def test_websocket_rejects_another_workspace_members_session_opaquely(
    client, db_session, root_identity, monkeypatch,
):
    from thor.api.deps import AuthContext
    from thor.platform.api import routes_ws

    monkeypatch.setattr(settings, "ENV", "sim")
    identity = root_identity
    other_user = User(
        email="other-ws-member@example.com", display_name="Other WS Member",
    )
    db_session.add(other_user)
    await db_session.flush()
    db_session.add(WorkspaceMember(
        tenant_id=identity.tenant.id,
        workspace_id=identity.workspace.id,
        user_id=other_user.id,
    ))
    other_session = Session(
        tenant_id=identity.tenant.id,
        workspace_id=identity.workspace.id,
        user_id=other_user.id,
        application_id="app-owner-ws",
        title="Another member's WS session",
    )
    db_session.add_all([
        other_session,
        _application(
            "app-owner-ws", tenant_id=identity.tenant.id, env="sim",
        ),
    ])
    await db_session.commit()
    queued = []
    frames = []

    async def fake_enqueue(*args, **kwargs):
        queued.append((args, kwargs))

    async def send_json(frame):
        frames.append(frame)

    monkeypatch.setattr(routes_ws.RunQueue, "enqueue", fake_enqueue)
    before = await _runtime_counts(db_session, identity.tenant.id)
    result = await routes_ws.handle_message_create(
        {
            "type": "message.create",
            "workspace_id": identity.workspace.id,
            "session_id": other_session.id,
            "application_id": "app-owner-ws",
            "agent_config": {"agent": "analyst"},
            "content": "Do not attach this WS run.",
        },
        auth=AuthContext(
            user_id=identity.user.id,
            tenant_id=identity.tenant.id,
            role="owner",
        ),
        db=db_session,
        send_json=send_json,
    )

    assert result is None
    assert frames == [{"type": "error", "error": "session not found"}]
    assert await _runtime_counts(db_session, identity.tenant.id) == before
    assert queued == []
