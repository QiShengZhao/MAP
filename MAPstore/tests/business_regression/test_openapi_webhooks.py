"""批次 D · D4 开放 API Key 与 Webhook 投递。"""
from datetime import datetime, timedelta

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.backend.domain.d4_openapi_models import (MerchantApiKey,
                                           WebhookDelivery,
                                           WebhookSubscription)
from MAPstore.backend.domain.erp_models import ErpOutboxEvent
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.core.secret_box import SecretBoxError
from MAPstore.services.shop_erp.openapi import (
    KEY_PREFIX, _hash_key, _mask, _validate_scopes, check_merchant_rate,
    new_api_key_plain, verify_merchant_api_key)
from MAPstore.services.shop_erp.webhooks import (
    MAX_ATTEMPTS, WebhookSSRFError, _canonical_json, _delivery_event_id,
    create_subscription, deliver_webhook, resolve_webhook_addresses,
    sign_payload, validate_webhook_url, verify_signature)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-d4"


def test_new_key_has_prefix_and_mask_hides_secret():
    plain = new_api_key_plain()
    assert plain.startswith(KEY_PREFIX)
    assert _mask(plain).startswith(plain[:8])
    assert plain[-4:] == _mask(plain)[-4:]
    assert plain not in _mask(plain)
    assert _hash_key(plain) == _hash_key(plain)
    assert len(_hash_key(plain)) == 64


def test_validate_scopes_rejects_unknown_and_dedupes():
    assert _validate_scopes(["order.read", "order.read"]) == ["order.read"]
    with pytest.raises(HTTPException) as exc:
        _validate_scopes(["product.read", "admin.god"])
    assert exc.value.status_code == 422


async def test_verify_api_key_only_matches_enabled_hash(db_session):
    plain = new_api_key_plain()
    db_session.add(MerchantApiKey(
        tenant_id=TENANT, name="shop", key_hash=_hash_key(plain),
        key_prefix=plain[:8], secret_masked=_mask(plain),
        scopes=["order.read"]))
    await db_session.flush()

    hit = await verify_merchant_api_key(
        db_session, tenant_id=TENANT, plain=plain)
    assert hit is not None
    assert hit.last_used_at is not None
    miss = await verify_merchant_api_key(
        db_session, tenant_id=TENANT, plain=plain + "x")
    assert miss is None


async def test_rate_limit_blocks_after_window_limit(db_session):
    class _Req:
        class _URL:
            path = "/v1/merchant/orders"
        url = _URL()

    key_id = f"k-{new_api_key_plain()[-8:]}"
    for _ in range(3):
        await check_merchant_rate(_Req(), tenant_id=TENANT, key_id=key_id,
                                  limit=3)
    with pytest.raises(HTTPException) as exc:
        await check_merchant_rate(_Req(), tenant_id=TENANT, key_id=key_id,
                                  limit=3)
    assert exc.value.status_code == 429


async def test_distributed_rate_limit_shares_redis_counter(monkeypatch):
    class FakeRedis:
        def __init__(self):
            self.values = {}

        async def incr(self, key):
            self.values[key] = self.values.get(key, 0) + 1
            return self.values[key]

        async def expire(self, key, seconds):
            return True

        async def ttl(self, key):
            return 17

    from MAPstore.core import security as ratelimit
    redis = FakeRedis()
    monkeypatch.setattr(ratelimit, "get_redis", lambda: _resolved_redis(redis))
    first = await ratelimit.allow_distributed("merchant:tenant:key:path",
                                             limit=1, window=60)
    second = await ratelimit.allow_distributed("merchant:tenant:key:path",
                                              limit=1, window=60)
    assert first == (True, 0)
    assert second == (False, 17)
    assert set(redis.values) == {"commerce:rl:merchant:tenant:key:path"}


async def _resolved_redis(client):
    return client


def test_signature_roundtrip_and_reject():
    body = b'{"x":1}'
    sig = sign_payload("secret", body)
    assert verify_signature("secret", body, sig)
    assert not verify_signature("other", body, sig)
    assert not verify_signature("secret", b'{"x":2}', sig)
    # 空 secret：双方都空才通过
    assert verify_signature("", body, "")
    assert not verify_signature("", body, sig)


def test_webhook_url_requires_https_and_rejects_ambiguous_urls(monkeypatch):
    for url in (
            "http://example.com/hook", "ftp://example.com/hook",
            "https://user:pass@example.com/hook",
            "https://example.com/hook#fragment", "javascript:alert(1)"):
        with pytest.raises(ValueError):
            validate_webhook_url(url)

    monkeypatch.setattr("MAPstore.services.shop_erp.webhooks.settings.ENV",
                        "test")
    monkeypatch.setenv("WEBHOOK_ALLOW_LOCAL_HTTP", "true")
    assert validate_webhook_url("http://localhost:8000/hook") \
        == "http://localhost:8000/hook"


async def test_dns_resolution_rejects_mixed_public_and_private_answers(
        monkeypatch):
    def fake_getaddrinfo(*_args, **_kwargs):
        return [
            (2, 1, 6, "", ("93.184.216.34", 443)),
            (2, 1, 6, "", ("169.254.169.254", 443)),
        ]

    monkeypatch.setattr("MAPstore.services.shop_erp.webhooks.socket.getaddrinfo",
                        fake_getaddrinfo)
    with pytest.raises(WebhookSSRFError):
        await resolve_webhook_addresses("https://example.com/hook")


async def test_delivery_blocks_private_dns_before_http_call(db_session,
                                                              monkeypatch):
    sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/hook",
        events=["order.paid"])
    calls = []

    async def resolve_private(_url):
        raise WebhookSSRFError("private")

    monkeypatch.setattr(
        "MAPstore.services.shop_erp.webhooks.resolve_webhook_addresses",
        resolve_private)

    def handler(_request):
        calls.append(True)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        status = await deliver_webhook(
            db_session, subscription=sub, event_type="order.paid",
            event_id="ssrf-1", payload={"ok": True}, client=c)
    assert status == "dead"
    assert calls == []
    row = await db_session.scalar(select(WebhookDelivery).where(
        WebhookDelivery.event_id == "ssrf-1"))
    assert "SSRF blocked" in row.last_error


async def test_signature_is_over_actual_canonical_body(db_session, monkeypatch):
    sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/hook",
        events=["order.paid"])
    monkeypatch.setattr(
        "MAPstore.services.shop_erp.webhooks._decrypt_secret",
        lambda _sub: "webhook-secret")

    async def resolve_public(_url):
        return ("93.184.216.34",)

    monkeypatch.setattr(
        "MAPstore.services.shop_erp.webhooks.resolve_webhook_addresses",
        resolve_public)
    seen = {}

    def handler(request):
        seen["body"] = request.content
        seen["signature"] = request.headers["X-Map-Signature"]
        return httpx.Response(204)

    payload = {"z": "中文", "a": 1}
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        status = await deliver_webhook(
            db_session, subscription=sub, event_type="order.paid",
            event_id="sig-1", payload=payload, client=c)
    assert status == "success"
    assert seen["body"] == _canonical_json(payload)
    assert verify_signature("webhook-secret", seen["body"],
                            seen["signature"])


async def test_create_subscription_refuses_plaintext_secret_without_master_key(
        db_session, monkeypatch):
    from MAPstore.core.config import settings
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", "")
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="https://example.com/hook",
                                    events=["order.paid"])
    assert sub.secret_ciphertext == ""
    with pytest.raises(SecretBoxError):
        await create_subscription(db_session, tenant_id=TENANT,
                                    url="https://example.com/hook2",
                                  events=["order.paid"], secret="plain")


async def test_deliver_webhook_success_then_idempotent(db_session, monkeypatch):
    import MAPstore.services.shop_erp.webhooks as webhooks
    async def _public_target(_url):
        return ("93.184.216.34",)
    monkeypatch.setattr(webhooks, "resolve_webhook_addresses", _public_target)
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="https://example.com/hook",
                                    events=["order.paid"])
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.content)
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        status = await deliver_webhook(
            db_session, subscription=sub, event_type="order.paid",
            event_id="ev-1", payload={"a": 1}, client=c)
    assert status == "success"
    assert len(calls) == 1

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as c:
        status = await deliver_webhook(
            db_session, subscription=sub, event_type="order.paid",
            event_id="ev-1", payload={"a": 1}, client=c)
    assert status == "success"
    assert len(calls) == 1   # 已成功，不重复投递
    row = await db_session.scalar(select(WebhookDelivery).where(
        WebhookDelivery.event_id == "ev-1"))
    assert row.status == "success"
    assert row.attempts == 1


async def test_deliver_webhook_retries_then_dead(db_session, monkeypatch):
    import MAPstore.services.shop_erp.webhooks as webhooks
    async def _public_target(_url):
        return ("93.184.216.34",)
    monkeypatch.setattr(webhooks, "resolve_webhook_addresses", _public_target)
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="https://example.com/hook",
                                    events=["order.paid"])

    async with httpx.AsyncClient(transport=httpx.MockTransport(
            lambda r: httpx.Response(500))) as c:
        for _ in range(MAX_ATTEMPTS):
            status = await deliver_webhook(
                db_session, subscription=sub, event_type="order.paid",
                event_id="ev-2", payload={}, client=c)
            if status == "dead":
                break
    assert status == "dead"
    row = await db_session.scalar(select(WebhookDelivery).where(
        WebhookDelivery.event_id == "ev-2"))
    assert row.attempts == MAX_ATTEMPTS
    assert row.status == "dead"
    assert row.next_retry_at is None


async def test_merchant_business_api_enforces_key_and_scope(
        client, db_session):
    plain = new_api_key_plain()
    product = Product(tenant_id=TENANT, name="Merchant product",
                      price_cents=1000, stock=3, active=True)
    db_session.add_all([
        MerchantApiKey(tenant_id=TENANT, name="merchant-read",
                       key_hash=_hash_key(plain), key_prefix=plain[:8],
                       secret_masked=_mask(plain), scopes=["product.read"]),
        product,
    ])
    await db_session.commit()

    headers = {"Authorization": f"Bearer {plain}"}
    products = await client.get("/v1/merchant/products", headers=headers)
    assert products.status_code == 200, products.text
    assert products.json()["products"][0]["id"] == product.id

    denied = await client.post("/v1/merchant/webhooks", headers=headers,
                               json={"url": "https://example.com/hook"})
    assert denied.status_code == 403

    missing = await client.get("/v1/merchant/products")
    assert missing.status_code == 401


async def test_merchant_product_detail_cannot_cross_tenants(
        client, db_session):
    plain = new_api_key_plain()
    foreign = Product(tenant_id="tenant-d4-foreign", name="Foreign product",
                      price_cents=1000, stock=3, active=True)
    db_session.add_all([
        MerchantApiKey(tenant_id=TENANT, name="merchant-tenant-guard",
                       key_hash=_hash_key(plain), key_prefix=plain[:8],
                       secret_masked=_mask(plain), scopes=["product.read"]),
        foreign,
    ])
    await db_session.commit()

    response = await client.get(
        f"/v1/merchant/products/{foreign.id}",
        headers={"Authorization": f"Bearer {plain}"})
    assert response.status_code == 404


async def test_webhook_dispatcher_delivers_matching_published_outbox(
        db_session, monkeypatch):
    sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/hook",
        events=["order.paid"])
    second_sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/second",
        events=["order.paid"])
    event = ErpOutboxEvent(
        tenant_id=TENANT, event_type="order.paid", aggregate_type="order",
        aggregate_id="order-1", idempotency_key="order-1:paid",
        payload={"order_id": "order-1"}, status="published")
    db_session.add(event)
    await db_session.commit()

    calls = []

    async def fake_deliver(db, **kwargs):
        calls.append(kwargs["event_id"])
        return "success"

    import MAPstore.services.shop_erp.webhooks as webhooks
    monkeypatch.setattr(webhooks, "deliver_webhook", fake_deliver)
    delivered = await webhooks.dispatch_outbox_webhooks(db_session)

    assert delivered == 2
    assert calls == [_delivery_event_id(event.id, sub.id),
                     _delivery_event_id(event.id, second_sub.id)]


async def test_dispatch_skips_old_successes_and_reaches_new_event_over_limit(
        db_session, monkeypatch):
    sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/hook",
        events=["order.paid"])
    old_events = []
    for i in range(105):
        event = ErpOutboxEvent(
            tenant_id=TENANT, event_type="order.paid", aggregate_type="order",
            aggregate_id=f"old-{i}", idempotency_key=f"old-{i}",
            payload={"n": i}, status="published")
        db_session.add(event)
        old_events.append(event)
    await db_session.flush()
    for event in old_events:
        db_session.add(WebhookDelivery(
            tenant_id=TENANT, subscription_id=sub.id, event_type="order.paid",
            event_id=_delivery_event_id(event.id, sub.id), status="success",
            attempts=1, payload=event.payload))
    newest = ErpOutboxEvent(
        tenant_id=TENANT, event_type="order.paid", aggregate_type="order",
        aggregate_id="new", idempotency_key="new", payload={"n": 999},
        status="published")
    db_session.add(newest)
    await db_session.commit()

    calls = []

    async def fake_deliver(db, **kwargs):
        calls.append(kwargs["event_id"])
        return "success"

    import MAPstore.services.shop_erp.webhooks as webhooks
    monkeypatch.setattr(webhooks, "deliver_webhook", fake_deliver)
    assert await webhooks.dispatch_outbox_webhooks(db_session, limit=1) == 1
    assert calls == [_delivery_event_id(newest.id, sub.id)]


async def test_dispatch_retries_only_due_delivery(db_session, monkeypatch):
    sub = await create_subscription(
        db_session, tenant_id=TENANT, url="https://example.com/hook",
        events=["order.paid"])
    due = WebhookDelivery(
        tenant_id=TENANT, subscription_id=sub.id, event_type="order.paid",
        event_id="due-1", status="failed", attempts=1,
        next_retry_at=datetime.utcnow() - timedelta(seconds=1), payload={"x": 1})
    future = WebhookDelivery(
        tenant_id=TENANT, subscription_id=sub.id, event_type="order.paid",
        event_id="future-1", status="failed", attempts=1,
        next_retry_at=datetime.utcnow() + timedelta(hours=1), payload={"x": 2})
    db_session.add_all([due, future])
    await db_session.commit()
    calls = []

    async def fake_deliver(db, **kwargs):
        calls.append(kwargs["event_id"])
        return "success"

    import MAPstore.services.shop_erp.webhooks as webhooks
    monkeypatch.setattr(webhooks, "deliver_webhook", fake_deliver)
    assert await webhooks.dispatch_outbox_webhooks(db_session, limit=10) == 1
    assert calls == ["due-1"]


@pytest.fixture
async def merchant_catalog_rpc(monkeypatch):
    """Registered Catalog DTO transport backed only by committed Catalog rows."""
    from sqlalchemy import func
    from MAPstore.core import database
    from MAPstore.core.config import settings
    from MAPstore.core.db_bindings import CATALOG
    from MAPstore.runtime.catalog_client import CommerceCatalogClient
    from MAPstore.services.shop_catalog.snapshots import product_snapshot

    calls = []

    async def call(_client, method, path, **kwargs):
        calls.append((method, path))
        async with database.session_for(CATALOG) as db:
            if method == "GET" and path == "/internal/catalog/products":
                params = kwargs["params"]
                query = select(Product).where(
                    Product.tenant_id == params["tenant_id"])
                if not params["include_inactive"]:
                    query = query.where(Product.active.is_(True))
                total = await db.scalar(select(func.count()).select_from(query.subquery()))
                rows = (await db.scalars(query.order_by(Product.id)
                        .offset(params["offset"]).limit(params["limit"]))).all()
                return {"products": [product_snapshot(row) for row in rows],
                        "total": total, "limit": params["limit"],
                        "offset": params["offset"]}
            if method == "POST" and path == "/internal/catalog/products-brief":
                rows = (await db.scalars(select(Product).where(
                    Product.id.in_(kwargs["json"]["product_ids"])))).all()
                # Return the foreign tenant DTO too: the real merchant route
                # must enforce its own 404 rather than receiving a fake miss.
                assert rows, "merchant detail fixture must reach the actual Catalog row"
                return {"products": [product_snapshot(row) for row in rows]}
            raise AssertionError(f"unregistered fixture Catalog RPC: {method} {path}")

    monkeypatch.setattr(settings, "COMMERCE_CATALOG_SERVICE_URL", "http://catalog.fixture")
    monkeypatch.setattr(CommerceCatalogClient, "_call", call)
    yield
    assert calls, "merchant HTTP assertions must reach the registered Catalog DTO transport"


@pytest.fixture
async def client(merchant_catalog_rpc):
    """Only the Commerce ERP merchant router, with real API-key auth."""
    from fastapi import FastAPI
    from MAPstore.services.shop_erp.merchant_api import router

    app = FastAPI()
    app.include_router(router)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://merchant.fixture") as merchant_client:
        yield merchant_client
