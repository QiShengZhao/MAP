"""The optional Commerce→Thor agent connector has exactly three capabilities."""
import importlib
import importlib.util

import httpx
import pytest
from fastapi import HTTPException

from MAPstore.core.config import settings


TOKEN = "commerce-thor-agent-connector-000000000001"


def connector():
    name = "MAPstore.runtime.thor_agent_connector"
    assert importlib.util.find_spec(name) is not None, "Optional Thor agent integration needs its own narrow connector"
    return importlib.import_module(name).ThorAgentConnector()


@pytest.fixture(autouse=True)
def connector_environment(monkeypatch):
    monkeypatch.setenv("ENV", "test")
    monkeypatch.setenv("COMMERCE_THOR_CONNECTOR_TOKEN", TOKEN)
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-internal-0000000000000000000001")
    monkeypatch.setenv("INTERNAL_TOKEN", "thor-internal-00000000000000000000000001")
    monkeypatch.setattr(settings, "THOR_PLATFORM_SERVICE_URL", "http://thor.test")


@pytest.mark.asyncio
async def test_connector_emits_only_registered_agent_calls_with_dedicated_identity(monkeypatch):
    client = connector()
    actual = httpx.AsyncClient
    seen, options = [], []
    claims = {"sub": "a-1", "tid": "t-1", "typ": "mcp_agent", "jti": "j-1",
              "role": "member", "scopes": ["catalog:read"], "exp": 123456789}

    def owner(request):
        seen.append(request)
        if request.url.path.endswith("/verify"):
            return httpx.Response(200, json=claims)
        if request.url.path.endswith("/resolve"):
            return httpx.Response(200, json={"id": "a-1", "tenant_id": "t-1", "role": "member", "scopes": ["catalog:read"]})
        return httpx.Response(200, json={"ok": True})

    def http_client(**kwargs):
        options.append(kwargs)
        return actual(transport=httpx.MockTransport(owner), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", http_client)
    assert await client.verify_agent_assertion("assertion") == claims
    assert (await client.resolve_agent_account("a-1"))["id"] == "a-1"
    assert await client.record_usage({"tenant_id": "t-1", "kind": "tokens", "quantity": 1}) is True
    assert [request.url.path for request in seen] == [
        "/internal/agent/assertions/verify", "/internal/agent/resolve", "/internal/platform/usage-records"]
    for request in seen:
        assert request.method == "POST"
        assert request.headers["x-internal-token"] == TOKEN
        assert request.headers["x-service-identity"] == "commerce-agent-connector"
    assert seen[1].headers["x-agent-account-id"] == "a-1"
    assert all(option.get("trust_env") is False for option in options)


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["COMMERCE_THOR_CONNECTOR_TOKEN", "THOR_PLATFORM_SERVICE_URL"])
async def test_optional_connector_fails_closed_without_own_configuration(monkeypatch, field):
    client = connector()
    if field == "THOR_PLATFORM_SERVICE_URL":
        monkeypatch.setattr(settings, field, "")
    else:
        monkeypatch.delenv(field)
    with pytest.raises(HTTPException) as error:
        await client.verify_agent_assertion("assertion")
    assert error.value.status_code == 503


@pytest.mark.asyncio
async def test_connector_cannot_be_used_as_general_thor_rpc(monkeypatch):
    client = connector()
    with pytest.raises(HTTPException) as error:
        await client._call("POST", "/internal/platform/model/chat", json={})
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_connector_never_retries_post_on_lost_response(monkeypatch):
    client = connector()
    actual = httpx.AsyncClient
    seen = []

    def owner(request):
        seen.append(request)
        raise httpx.ReadTimeout("response lost", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: actual(transport=httpx.MockTransport(owner), **kwargs))
    with pytest.raises(HTTPException) as error:
        await client.record_usage({"tenant_id": "t-1", "kind": "tokens", "quantity": 1})
    assert error.value.status_code == 503
    assert len(seen) == 1
