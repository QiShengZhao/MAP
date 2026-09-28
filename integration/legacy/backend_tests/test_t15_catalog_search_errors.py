"""Real Catalog API coverage for T15 search-failure signal wiring."""
from __future__ import annotations

import logging

import pytest
from sqlalchemy import select
from sqlalchemy.exc import OperationalError

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from MAPstore.backend.domain.catalog_models import Product


pytestmark = pytest.mark.asyncio


def _signals(caplog):
    return [record for record in caplog.records
            if record.name == "shop.t15.exceptions"]


async def _platform_product(db_session) -> Product:
    tenant = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if tenant is None:
        tenant = Tenant(name="T15 Search Platform", slug=PLATFORM_TENANT_SLUG,
                        plan="enterprise")
        db_session.add(tenant)
        await db_session.flush()
    product = Product(tenant_id=tenant.id, name="T15 Search Fixture",
                      price_cents=1200, stock=5, currency="USD", active=True)
    db_session.add(product)
    await db_session.commit()
    return product


async def test_catalog_api_db_failure_emits_safe_search_signal(
        client, db_session, monkeypatch, caplog):
    """The real /v1/shop/products path emits only on a Catalog service failure."""
    await _platform_product(db_session)

    async def fail_search(*_args, **_kwargs):
        raise OperationalError("SELECT", {}, Exception("query=secret-pii"))

    monkeypatch.setattr("MAPstore.services.shop_catalog.api.apply_search",
                        fail_search)
    headers = {"X-Request-Id": "t15-search-db-failure",
               "X-Correlation-Id": "t15-search-correlation"}
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        response = await client.get("/v1/shop/products", headers=headers,
                                    params={"q": "secret customer query",
                                            "country": "de"})

    assert response.status_code == 503
    records = _signals(caplog)
    assert len(records) == 1
    message = records[0].message
    assert '"error_code":"search_error"' in message
    assert '"request_id":"t15-search-db-failure"' in message
    assert '"correlation_id":"t15-search-correlation"' in message
    assert '"market":"DE"' in message
    assert '"tenant_id":"' in message
    assert "secret customer query" not in message
    assert "secret-pii" not in message


async def test_catalog_api_retry_dedupes_search_failure(
        client, db_session, monkeypatch, caplog):
    await _platform_product(db_session)

    async def fail_search(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr("MAPstore.services.shop_catalog.api.apply_search",
                        fail_search)
    headers = {"X-Request-Id": "t15-search-retry",
               "X-Correlation-Id": "t15-search-retry-correlation"}
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        first = await client.get("/v1/shop/products", headers=headers,
                                 params={"q": "retryable", "zone_id": "zone-us"})
        second = await client.get("/v1/shop/products", headers=headers,
                                  params={"q": "retryable", "zone_id": "zone-us"})

    assert first.status_code == second.status_code == 503
    assert len(_signals(caplog)) == 1


async def test_catalog_api_empty_result_and_input_boundary_do_not_emit(
        client, db_session, caplog):
    await _platform_product(db_session)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        empty = await client.get("/v1/shop/products",
                                 headers={"X-Request-Id": "t15-search-empty"},
                                 params={"q": "no-product-can-match-this"})
        boundary = await client.get(
            "/v1/shop/products",
            headers={"X-Request-Id": "t15-search-input-boundary"},
            params={"q": "x" * 129})

    assert empty.status_code == 200
    assert empty.json()["total"] == 0
    assert boundary.status_code == 422
    assert _signals(caplog) == []
