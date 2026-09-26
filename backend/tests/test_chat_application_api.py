"""The chat application catalog is derived from authenticated server scope."""

import pytest

from thor.domain.agent_control_models import Application
from thor_platform.config import settings


def _application(application_id: str, tenant_id: str, env: str, status: str):
    return Application(
        application_id=application_id,
        tenant_id=tenant_id,
        env=env,
        version="1.0.0",
        name=f"Name of {application_id}",
        contract_version="1.0.0",
        status=status,
        manifest_json={"health": {"status": "healthy"}},
        lineage={},
    )


@pytest.mark.asyncio
async def test_chat_catalog_shows_only_active_apps_in_authenticated_scope(
    client, db_session, monkeypatch,
):
    monkeypatch.setattr(settings, "ENV", "dev")
    monkeypatch.setattr(settings, "THOR_AGENT_ENV", "sim")
    credentials = {"email": "chat-catalog@example.com", "password": "Str0ng!Passw0rd"}
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": "chat-catalog"},
    )
    assert registration.status_code == 201
    tenant_id = registration.json()["tenant_id"]
    login = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    db_session.add_all([
        _application("active", tenant_id, "sim", "active"),
        _application("inactive", tenant_id, "sim", "inactive"),
        _application("retired", tenant_id, "sim", "retired"),
        _application("other-env", tenant_id, "prod", "active"),
        _application("other-tenant", "different-tenant", "sim", "active"),
    ])
    await db_session.commit()

    response = await client.get("/v1/applications", headers=headers)
    assert response.status_code == 200
    assert response.json() == {
        "applications": [{"application_id": "active", "name": "Name of active"}],
    }


@pytest.mark.asyncio
async def test_chat_catalog_fails_closed_when_registry_unavailable(
    client, monkeypatch,
):
    from thor.control_plane.registry import ControlPlaneRegistry

    credentials = {"email": "chat-registry@example.com", "password": "Str0ng!Passw0rd"}
    registration = await client.post(
        "/v1/auth/register",
        json={**credentials, "tenant_name": "chat-registry"},
    )
    assert registration.status_code == 201
    login = await client.post("/v1/auth/login", json=credentials)
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    async def broken_registry(self, *, tenant_id, env):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(ControlPlaneRegistry, "list_applications", broken_registry)
    response = await client.get("/v1/applications", headers=headers)
    assert response.status_code == 503
    assert response.json()["detail"] == "application registry unavailable"
