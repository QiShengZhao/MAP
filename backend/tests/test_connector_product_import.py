"""Read-only marketplace product connector contract tests."""

import pytest

from MAPstore.services.shop_erp.connectors import (
    AmazonConnector,
    ShopifyConnector,
    TemuConnector,
    TikTokConnector,
    _provider_url,
    ConnectorHTTPError,
)
from MAPstore.services.shop_erp.source_adapters import get_source_adapter
from thor_platform.config import settings


class _Auth:
    tenant_id = "product-read-tenant"


def test_product_adapter_emits_stable_minimum_row_and_rejects_bad_shape():
    row = get_source_adapter("shopify").normalize_product({
        "id": "gid://shopify/Product/1", "title": "Mug",
        "descriptionHtml": "<p>Tea</p>",
        "images": ["https://cdn.example/mug.jpg"],
        "variants": [{"id": "v1", "price": "12.50"}],
        "price": "12.50", "currency": "usd", "productType": "Kitchen",
    })
    assert row["external_id"] == "gid://shopify/Product/1"
    assert row["price_cents"] == 1250
    assert set(("external_id", "name", "description", "images", "variants",
                "price", "price_cents", "currency", "category", "source_url",
                "certifications")).issubset(row)
    with pytest.raises(ValueError, match="missing name"):
        get_source_adapter("amazon").normalize_product({"asin": "A1"})


def test_shopify_host_is_constrained_to_managed_namespace():
    assert _provider_url("https://demo.myshopify.com/admin/api/2026-01/graphql.json")
    assert _provider_url("https://openapi-b-global.temu.com/openapi/router")
    with pytest.raises(ConnectorHTTPError):
        _provider_url("https://demo.myshopify.com.evil.example/graphql")


@pytest.mark.asyncio
async def test_shopify_pull_products_normalizes_and_returns_cursor(monkeypatch):
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", "demo.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "shop-token")
    connector = ShopifyConnector()
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return {"data": {"products": {
            "nodes": [{"id": "p1", "title": "Mug", "descriptionHtml": "desc",
                       "productType": "Kitchen", "onlineStoreUrl": "https://demo.myshopify.com/products/mug",
                       "images": {"nodes": [{"url": "https://cdn.example/mug.jpg"}]},
                       "variants": {"nodes": [{"id": "v1", "sku": "MUG-1",
                                                  "title": "Default", "price": "12.50",
                                                  "selectedOptions": []}]}}],
            "pageInfo": {"hasNextPage": True, "endCursor": "cursor-2"},
        }}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert result.success
    assert result.data["next_cursor"] == "cursor-2"
    assert result.data["products"][0]["price_cents"] == 1250
    assert calls[0][0] == "POST"
    assert "admin/api/" in calls[0][1]


@pytest.mark.asyncio
async def test_shopify_graphql_error_is_fail_closed(monkeypatch):
    monkeypatch.setenv("SHOPIFY_STORE_DOMAIN", "demo.myshopify.com")
    monkeypatch.setenv("SHOPIFY_ACCESS_TOKEN", "shop-token")
    connector = ShopifyConnector()

    async def fake_http(method, url, **kwargs):
        return {"errors": [{"message": "access denied"}]}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success
    assert result.data["products"] == []
    assert "Shopify GraphQL" in result.error


@pytest.mark.asyncio
async def test_shopify_missing_credentials_is_fail_closed(monkeypatch):
    monkeypatch.delenv("SHOPIFY_STORE_DOMAIN", raising=False)
    monkeypatch.delenv("SHOPIFY_ACCESS_TOKEN", raising=False)
    result = await ShopifyConnector().pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and "未配置凭据" in result.error


@pytest.mark.asyncio
async def test_amazon_pull_requires_seller_id_and_does_not_enumerate_catalog(monkeypatch):
    for key, value in {
        "AMAZON_CLIENT_ID": "cid", "AMAZON_CLIENT_SECRET": "secret",
        "AMAZON_REFRESH_TOKEN": "refresh", "AMAZON_MARKETPLACE_ID": "ATVPDKIKX0DER",
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.delenv("AMAZON_SELLER_ID", raising=False)
    connector = AmazonConnector()

    async def fake_http(method, url, **kwargs):
        return {"access_token": "lwa"}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success
    assert "AMAZON_SELLER_ID" in result.error


@pytest.mark.asyncio
async def test_amazon_pull_uses_seller_listings_endpoint_and_pagination(monkeypatch):
    for key, value in {
        "AMAZON_CLIENT_ID": "cid", "AMAZON_CLIENT_SECRET": "secret",
        "AMAZON_REFRESH_TOKEN": "refresh", "AMAZON_MARKETPLACE_ID": "ATVPDKIKX0DER",
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setenv("AMAZON_SELLER_ID", "SELLER-1")
    connector = AmazonConnector()
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        if "auth/o2/token" in url:
            return {"access_token": "lwa"}
        return {"items": [{"sku": "MUG-1", "summaries": [{
            "itemName": "Mug", "asin": "B0001"}],
            "offers": [{"price": {"amount": "12.50", "currency": "USD"}}],
            "productTypes": [{"displayName": "Kitchen"}]}],
            "pagination": ({"nextToken": "amazon-next"}
                            if not kwargs.get("params", {}).get("pageToken") else {})}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=25)
    assert result.success
    assert result.data["next_cursor"] == "amazon-next"
    assert result.data["products"][0]["external_id"] == "MUG-1"
    method, url, kwargs = calls[1]
    assert method == "GET"
    assert "/listings/2021-08-01/items/SELLER-1" in url
    assert kwargs["params"]["marketplaceIds"] == "ATVPDKIKX0DER"
    assert kwargs["params"]["pageSize"] == "20"
    assert "summaries" in kwargs["params"]["includedData"]
    second = await connector.pull_products(db=None, auth=_Auth(), limit=1,
                                           cursor="amazon-next")
    assert second.success
    assert calls[-1][2]["params"]["pageToken"] == "amazon-next"


@pytest.mark.asyncio
async def test_amazon_malformed_product_response_returns_no_rows(monkeypatch):
    for key, value in {
        "AMAZON_CLIENT_ID": "cid", "AMAZON_CLIENT_SECRET": "secret",
        "AMAZON_REFRESH_TOKEN": "refresh", "AMAZON_MARKETPLACE_ID": "ATVPDKIKX0DER",
    }.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setenv("AMAZON_SELLER_ID", "SELLER-1")
    connector = AmazonConnector()

    async def fake_http(method, url, **kwargs):
        if "auth/o2/token" in url:
            return {"access_token": "lwa"}
        return {"items": {"not": "a list"}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and result.data["products"] == []


@pytest.mark.asyncio
async def test_temu_pull_products_uses_official_router_and_cursor(monkeypatch):
    for key, value in {"TEMU_APP_KEY": "app", "TEMU_APP_SECRET": "secret",
                       "TEMU_ACCESS_TOKEN": "access"}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setenv("TEMU_API_HOST", "openapi-b-global.temu.com")
    connector = TemuConnector()
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return {"result": {"goodsList": [{
            "goodsId": "G1", "goodsName": "Cable", "goodsDesc": "USB cable",
            "thumbUrl": "https://img.example/cable.jpg",
            "retailPrice": {"amount": "4.50", "currency": "EUR"},
            "catId": 123}], "hasMore": True, "nextPage": 2}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert result.success
    assert result.data["next_cursor"] == "page:2"
    assert result.data["products"][0]["currency"] == "EUR"
    method, url, kwargs = calls[0]
    assert method == "POST"
    assert url == "https://openapi-b-global.temu.com/openapi/router"
    assert kwargs["json_body"]["type"] == "bg.local.goods.list.query"
    assert kwargs["json_body"]["pageSize"] == 1
    assert _provider_url(url)


@pytest.mark.asyncio
async def test_temu_product_error_is_fail_closed(monkeypatch):
    for key, value in {"TEMU_APP_KEY": "app", "TEMU_APP_SECRET": "secret",
                       "TEMU_ACCESS_TOKEN": "access"}.items():
        monkeypatch.setattr(settings, key, value)
    connector = TemuConnector()

    async def fake_http(method, url, **kwargs):
        return {"error_code": 10001, "result": {}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and result.data["products"] == []


@pytest.mark.asyncio
async def test_temu_missing_credentials_is_fail_closed(monkeypatch):
    for key in ("TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN"):
        monkeypatch.setattr(settings, key, "")
    result = await TemuConnector().pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and "未配置凭据" in result.error


@pytest.mark.asyncio
async def test_tiktok_pull_products_uses_v202309_host_header_and_cursor(monkeypatch):
    for key, value in {"TIKTOK_SHOP_APP_KEY": "app", "TIKTOK_SHOP_APP_SECRET": "secret",
                       "TIKTOK_SHOP_ACCESS_TOKEN": "access"}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setenv("TIKTOK_SHOP_CIPHER", "cipher")
    connector = TikTokConnector()
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append((method, url, kwargs))
        return {"code": 0, "data": {"products": [{
            "id": "P1", "title": "Bag", "description": "A bag",
            "main_images": [{"url": "https://img.example/bag.jpg"}],
            "skus": [{"id": "S1", "price": {"sale_price": {
                "amount": "8.00", "currency": "USD"}}}],
            "category_id": "cat-1", "detail_link": "https://shop.tiktok.com/p/P1"
        }], "next_page_token": (
            "tt-next" if not kwargs.get("json_body", {}).get("page_token") else None)}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert result.success
    assert result.data["next_cursor"] == "tt-next"
    assert result.data["products"][0]["external_id"] == "P1"
    method, url, kwargs = calls[0]
    assert method == "POST"
    assert url == "https://open-api.tiktokglobalshop.com/product/202309/products/search"
    assert kwargs["headers"]["x-tts-access-token"] == "access"
    assert kwargs["params"]["shop_cipher"] == "cipher"
    assert len(kwargs["params"]["sign"]) == 64
    second = await connector.pull_products(db=None, auth=_Auth(), limit=1,
                                           cursor="tt-next")
    assert second.success and calls[-1][2]["json_body"]["page_token"] == "tt-next"


@pytest.mark.asyncio
async def test_tiktok_missing_shop_cipher_and_bad_response_fail_closed(monkeypatch):
    for key, value in {"TIKTOK_SHOP_APP_KEY": "app", "TIKTOK_SHOP_APP_SECRET": "secret",
                       "TIKTOK_SHOP_ACCESS_TOKEN": "access"}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.delenv("TIKTOK_SHOP_CIPHER", raising=False)
    connector = TikTokConnector()
    calls = []

    async def fake_http(method, url, **kwargs):
        calls.append(1)
        return {"code": 0, "data": {"products": []}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and "shop_cipher" in result.error and not calls


@pytest.mark.asyncio
async def test_tiktok_malformed_product_response_returns_no_rows(monkeypatch):
    for key, value in {"TIKTOK_SHOP_APP_KEY": "app", "TIKTOK_SHOP_APP_SECRET": "secret",
                       "TIKTOK_SHOP_ACCESS_TOKEN": "access"}.items():
        monkeypatch.setattr(settings, key, value)
    monkeypatch.setenv("TIKTOK_SHOP_CIPHER", "cipher")
    connector = TikTokConnector()

    async def fake_http(method, url, **kwargs):
        return {"code": 0, "data": {"products": {"wrong": "shape"}}}

    monkeypatch.setattr(connector, "_http_json", fake_http)
    result = await connector.pull_products(db=None, auth=_Auth(), limit=1)
    assert not result.success and result.data["products"] == []
