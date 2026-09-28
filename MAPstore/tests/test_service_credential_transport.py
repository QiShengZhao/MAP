"""Commerce transport uses its own credential without write retries."""
import httpx
import pytest
from fastapi import HTTPException

from MAPstore.core.config import settings
from MAPstore.runtime.service_client import CommerceServiceClient


class OwnerClient(CommerceServiceClient):
    url_setting = "COMMERCE_ORDER_SERVICE_URL"


@pytest.mark.asyncio
async def test_commerce_transport_uses_only_owned_env_token_and_no_proxy(monkeypatch):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-owned")
    monkeypatch.setenv("INTERNAL_TOKEN", "thor-owned")
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "http://order.test")
    actual = httpx.AsyncClient
    seen, options = [], []

    def owner(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})

    def client(**kwargs):
        options.append(kwargs)
        return actual(transport=httpx.MockTransport(owner), **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", client)
    assert await OwnerClient()._call("GET", "/internal/orders/stats") == {"ok": True}
    assert seen[0].headers["x-internal-token"] == "commerce-owned"
    assert "x-service-identity" not in seen[0].headers
    assert options[0].get("trust_env") is False


@pytest.mark.asyncio
async def test_commerce_transport_missing_credentials_fails_before_network(monkeypatch):
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN", raising=False)
    monkeypatch.setenv("INTERNAL_TOKEN", "thor-owned")
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "http://order.test")

    def network_forbidden(**kwargs):
        pytest.fail("Missing Commerce credentials must fail before opening HTTP transport")

    monkeypatch.setattr(httpx, "AsyncClient", network_forbidden)
    with pytest.raises(HTTPException) as error:
        await OwnerClient()._call("POST", "/internal/orders/payment/confirm")
    assert error.value.status_code == 503


@pytest.mark.asyncio
@pytest.mark.parametrize("headers", [{"x-internal-token": "spoofed"}, {"X-Service-Identity": "thor-observer"}])
async def test_commerce_transport_rejects_authentication_header_overrides(monkeypatch, headers):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-owned")
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "http://order.test")

    def network_forbidden(**kwargs):
        pytest.fail("Caller authentication overrides must fail before transport")

    monkeypatch.setattr(httpx, "AsyncClient", network_forbidden)
    with pytest.raises(HTTPException) as error:
        await OwnerClient()._call("POST", "/internal/orders/payment/confirm", headers=headers)
    assert error.value.status_code == 403


@pytest.mark.asyncio
async def test_commerce_write_network_failure_is_not_retried(monkeypatch):
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-owned")
    monkeypatch.setattr(settings, "COMMERCE_ORDER_SERVICE_URL", "http://order.test")
    actual = httpx.AsyncClient
    seen = []

    def owner(request):
        seen.append(request)
        raise httpx.ReadTimeout("response lost", request=request)

    monkeypatch.setattr(httpx, "AsyncClient", lambda **kwargs: actual(transport=httpx.MockTransport(owner), **kwargs))
    with pytest.raises(HTTPException) as error:
        await OwnerClient()._call("POST", "/internal/orders/payment/confirm")
    assert error.value.status_code == 503
    assert len(seen) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("path,field,identity", [
    ("/internal/platform/analytics/query", "COMMERCE_THOR_ANALYTICS_TOKEN", "commerce-analytics-connector"),
    ("/internal/platform/model/chat", "COMMERCE_THOR_MODEL_TOKEN", "commerce-model-connector"),
])
async def test_thor_runtime_rpc_never_sends_commerce_internal_token(monkeypatch, path, field, identity):
    class ThorClient(CommerceServiceClient):
        url_setting = "THOR_PLATFORM_SERVICE_URL"
    monkeypatch.setattr(settings, "THOR_PLATFORM_SERVICE_URL", "http://thor.test")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "commerce-internal-only")
    monkeypatch.setenv(field, "distinct-cross-app-credential-0000000001")
    actual = httpx.AsyncClient
    seen, options = [], []
    def owner(request):
        seen.append(request)
        return httpx.Response(200, json={"ok": True})
    def client(**kwargs):
        options.append(kwargs)
        return actual(transport=httpx.MockTransport(owner), **kwargs)
    monkeypatch.setattr(httpx, "AsyncClient", client)
    await ThorClient()._call("POST", path)
    assert seen[0].headers["x-internal-token"] == "distinct-cross-app-credential-0000000001"
    assert seen[0].headers["x-service-identity"] == identity
    assert options[0]["trust_env"] is False
    monkeypatch.delenv(field)
    with pytest.raises(HTTPException) as error:
        await ThorClient()._call("POST", path)
    assert error.value.status_code == 503
    assert len(seen) == 1
    with pytest.raises(HTTPException):
        await ThorClient()._call("POST", "/internal/platform/users/unknown")
    assert len(seen) == 1
