"""Focused safety tests for source and external-channel connector edges."""
import pytest

from MAPstore.services.shop_erp.connectors import (
    Ali1688SupplyConnector,
    ConnectorHTTPError,
    ConnectorResponseError,
    StubConnector,
    TemuConnector,
    _provider_url,
)
from MAPstore.services.shop_erp.source_adapters import get_source_adapter
from MAPstore.services.shop_erp.supplier_follow_up import send_follow_up
from MAPstore.services.shop_erp.webhooks import WebhookURLValidationError
from thor_platform.config import settings


class _Auth:
    tenant_id = "connector-hardening"


class _Task:
    request_json = {"kind": "follow-up"}


class _Connection:
    channel = "supplier"

    def __init__(self, url):
        self.config_json = {"follow_up_url": url}


def test_provider_urls_are_https_and_allowlisted():
    assert _provider_url("https://gw.open.1688.com/openapi")
    for url in ("http://localhost:8080", "https://evil.example/api",
                "https://gw.open.1688.com/api#redirect"):
        with pytest.raises(ConnectorHTTPError):
            _provider_url(url)


def test_source_adapter_rejects_non_object_payloads():
    with pytest.raises(ValueError, match="unsupported source channel"):
        get_source_adapter(None)
    with pytest.raises(ValueError, match="source offer must be an object"):
        get_source_adapter("1688").normalize([])


@pytest.mark.asyncio
async def test_unknown_channel_and_unconfigured_supplier_fail_closed(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setenv("ERP_CONNECTOR_TEST_MODE", "true")
    monkeypatch.setattr(settings, "SUPPLY_1688_APP_KEY", "")
    monkeypatch.setattr(settings, "SUPPLY_1688_API_SECRET", "")
    auth = _Auth()
    assert not (await StubConnector().health(db=None, auth=auth)).success
    result = await Ali1688SupplyConnector(test_mode=True).fetch_offers(
        db=None, auth=auth, limit=1)
    assert not result.success
    assert "未配置凭据" in result.error


@pytest.mark.asyncio
async def test_real_supplier_failure_does_not_fabricate_fixture(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    monkeypatch.setattr(settings, "SUPPLY_1688_APP_KEY", "app")
    monkeypatch.setattr(settings, "SUPPLY_1688_API_SECRET", "secret")
    connector = Ali1688SupplyConnector()

    async def fail(*args, **kwargs):
        raise RuntimeError("provider unavailable")

    monkeypatch.setattr(connector, "_fetch_real_1688_offers", fail)
    result = await connector.fetch_offers(db=None, auth=_Auth(), limit=1)
    assert not result.success
    assert result.data == {}
    assert "provider unavailable" in result.error


@pytest.mark.asyncio
async def test_injected_supplier_adapter_is_explicit_and_bounded(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "test")

    async def provider(*, limit):
        return [{"offerId": "o-1", "subject": "Injected", "price": "1.25"}]

    result = await Ali1688SupplyConnector(
        offer_fetcher=provider, test_mode=True).fetch_offers(
        db=None, auth=_Auth(), limit=1)
    assert result.success and result.data["injected"]
    assert result.data["offers"][0]["external_product_id"] == "o-1"


@pytest.mark.asyncio
async def test_injected_supplier_adapter_is_rejected_in_production(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    calls = 0

    async def provider(*, limit):
        nonlocal calls
        calls += 1
        return [{"offerId": "must-not-run", "subject": "Injected", "price": "1.25"}]

    result = await Ali1688SupplyConnector(
        offer_fetcher=provider, test_mode=True).fetch_offers(
        db=None, auth=_Auth(), limit=1)
    assert not result.success
    assert result.data == {"offers": [], "channel": "1688", "injected": False}
    assert "explicit test/dev mode" in result.error
    assert calls == 0


@pytest.mark.asyncio
async def test_temu_create_requires_provider_id(monkeypatch):
    monkeypatch.setattr(settings, "TEMU_APP_KEY", "key")
    monkeypatch.setattr(settings, "TEMU_APP_SECRET", "secret")
    monkeypatch.setattr(settings, "TEMU_ACCESS_TOKEN", "token")
    connector = TemuConnector()

    async def empty_response(*args, **kwargs):
        return {"result": {}}

    monkeypatch.setattr(connector, "_http_json", empty_response)
    with pytest.raises(ConnectorResponseError, match="goods_id"):
        await connector._do_publish({"title": "x", "description": "",
                                     "price_cents": 100, "currency": "USD",
                                     "sku": "sku-1"})


@pytest.mark.asyncio
async def test_supplier_follow_up_rejects_local_ssrf_target(monkeypatch):
    monkeypatch.setattr(settings, "ENV", "production")
    with pytest.raises(WebhookURLValidationError):
        await send_follow_up(_Task(), _Connection("http://127.0.0.1:8080/admin"))
