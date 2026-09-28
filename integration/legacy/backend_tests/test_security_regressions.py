import pytest
from fastapi import HTTPException

from thor.api.deps import (AuthContext, check_run_access,
                          check_session_access)
from thor.platform.api.routes_ws import authenticate_websocket, validate_workspace_access
from thor.domain.models import (ApprovalRequest, Artifact, Run, SandboxSession,
                               Session, Workspace, WorkspaceMember)
from thor.security.jwt_keys import issue_access, issue_refresh


async def test_websocket_rejects_refresh_token(db_session, redis, monkeypatch):
    from thor.platform.api import routes_ws

    monkeypatch.setattr(routes_ws, "redis_client", redis)
    token = issue_refresh("user-1", "tenant-1")

    with pytest.raises(ValueError, match="access token"):
        await authenticate_websocket(token, "tenant-1", db_session)


async def test_websocket_rejects_client_tenant_mismatch(
        db_session, redis, monkeypatch):
    from thor.platform.api import routes_ws

    monkeypatch.setattr(routes_ws, "redis_client", redis)
    token = issue_access("user-1", "tenant-1", "member")

    with pytest.raises(ValueError, match="tenant mismatch"):
        await authenticate_websocket(token, "tenant-2", db_session)


async def test_websocket_rejects_shared_disabled_user_marker(
        db_session, redis, monkeypatch):
    from thor.platform.api import routes_ws

    monkeypatch.setattr(routes_ws, "redis_client", redis)
    await redis.set("auth:deny:user:user-1", "1")
    token = issue_access("user-1", "tenant-1", "member")

    with pytest.raises(ValueError, match="account disabled"):
        await authenticate_websocket(token, "tenant-1", db_session)


async def test_websocket_requires_workspace_membership(db_session):
    workspace = Workspace(
        id="workspace-1", tenant_id="tenant-1", name="Private")
    db_session.add(workspace)
    await db_session.commit()

    auth = AuthContext(
        user_id="user-1", tenant_id="tenant-1", role="member")
    with pytest.raises(ValueError, match="workspace access denied"):
        await validate_workspace_access(workspace.id, auth, db_session)


async def test_websocket_admin_can_access_tenant_workspace(db_session):
    workspace = Workspace(
        id="workspace-1", tenant_id="tenant-1", name="Ops")
    db_session.add(workspace)
    await db_session.commit()

    auth = AuthContext(
        user_id="admin-1", tenant_id="tenant-1", role="admin")
    result = await validate_workspace_access(workspace.id, auth, db_session)

    assert result.id == workspace.id


async def test_session_and_run_access_require_workspace_membership(db_session):
    workspace = Workspace(
        id="workspace-private", tenant_id="tenant-1", name="Private")
    session = Session(
        id="session-private", tenant_id="tenant-1",
        workspace_id=workspace.id, user_id="user-owner", title="Secret")
    run = Run(
        id="run-private", tenant_id="tenant-1", session_id=session.id,
        user_id="user-owner")
    db_session.add_all([workspace, session, run])
    await db_session.commit()

    outsider = AuthContext(
        user_id="user-outsider", tenant_id="tenant-1", role="member")
    with pytest.raises(HTTPException) as session_denied:
        await check_session_access(session.id, outsider, db_session)
    assert session_denied.value.status_code == 404
    with pytest.raises(HTTPException) as run_denied:
        await check_run_access(run.id, outsider, db_session)
    assert run_denied.value.status_code == 404

    db_session.add(WorkspaceMember(
        tenant_id="tenant-1", workspace_id=workspace.id,
        user_id=outsider.user_id, role="member"))
    await db_session.commit()
    assert (await check_session_access(
        session.id, outsider, db_session)).id == session.id
    assert (await check_run_access(run.id, outsider, db_session)).id == run.id


async def test_tenant_admin_may_access_run_without_workspace_membership(
        db_session):
    workspace = Workspace(
        id="workspace-admin-visible", tenant_id="tenant-1", name="Ops")
    session = Session(
        id="session-admin-visible", tenant_id="tenant-1",
        workspace_id=workspace.id, user_id="user-owner", title="Ops")
    run = Run(
        id="run-admin-visible", tenant_id="tenant-1", session_id=session.id,
        user_id="user-owner")
    db_session.add_all([workspace, session, run])
    await db_session.commit()

    admin = AuthContext(
        user_id="tenant-admin", tenant_id="tenant-1", role="admin")
    assert (await check_run_access(run.id, admin, db_session)).id == run.id


async def test_workspace_scoped_operational_lists_do_not_leak(db_session):
    from thor.api.routes_approval import list_pending
    from thor.api.routes_artifact import list_artifacts
    from thor.api.routes_sandbox import list_sandboxes

    workspace = Workspace(
        id="workspace-assets", tenant_id="tenant-1", name="Assets")
    session = Session(
        id="session-assets", tenant_id="tenant-1",
        workspace_id=workspace.id, user_id="user-owner", title="Assets")
    run = Run(
        id="run-assets", tenant_id="tenant-1", session_id=session.id,
        user_id="user-owner")
    artifact = Artifact(
        id="artifact-private", tenant_id="tenant-1", run_id=run.id,
        session_id=session.id, name="private.txt", storage_key="private/key")
    sandbox = SandboxSession(
        id="sandbox-private", tenant_id="tenant-1", session_id=session.id,
        namespace="private", pod_name="pod-private", status="running")
    approval = ApprovalRequest(
        id="approval-private", tenant_id="tenant-1", run_id=run.id,
        tool_call_id="call-1", tool_name="private.tool", tool_args={"x": 1},
        requested_by="user-owner")
    db_session.add_all(
        [workspace, session, run, artifact, sandbox, approval])
    await db_session.commit()

    outsider = AuthContext(
        user_id="user-outsider", tenant_id="tenant-1", role="member")
    assert await list_artifacts(
        run_id=None, session_id=None, auth=outsider, db=db_session) == []
    assert await list_sandboxes(auth=outsider, db=db_session) == []
    assert await list_pending(auth=outsider, db=db_session) == []

    db_session.add(WorkspaceMember(
        tenant_id="tenant-1", workspace_id=workspace.id,
        user_id=outsider.user_id, role="member"))
    await db_session.commit()
    assert len(await list_artifacts(
        run_id=None, session_id=None, auth=outsider, db=db_session)) == 1
    assert len(await list_sandboxes(auth=outsider, db=db_session)) == 1
    assert len(await list_pending(auth=outsider, db=db_session)) == 1
