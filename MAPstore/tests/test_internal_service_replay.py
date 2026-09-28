"""Signed Commerce service calls must reject replay across Order replicas."""

from collections import OrderedDict

import fakeredis.aioredis
from fastapi import Depends, FastAPI
from httpx import ASGITransport, AsyncClient

from MAPstore.runtime import internal_service_auth as auth


def _app():
    app = FastAPI()

    @app.post("/internal/order-decision")
    async def decision(context: auth.InternalServiceContext = Depends(
            auth.verify_after_sales_internal)):
        return {"tenant": context.tenant_id}

    return app


async def test_replay_rejected_after_another_replica_loses_local_state(monkeypatch):
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)
    async def get_replay_store():
        return redis
    monkeypatch.setattr(auth, "get_replay_redis", get_replay_store)
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", "test-commerce-internal-secret")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "test-commerce-internal-secret")
    monkeypatch.setenv("COMMERCE_AFTER_SALES_HMAC_KEY", "test-commerce-after-sales-key-32-bytes")
    headers = auth.build_internal_context_headers(
        method="POST", path="/internal/order-decision",
        tenant_id="seller-1", operator_id="operator-1",
        nonce="0123456789abcdef0123456789abcdef")
    headers["X-Internal-Token"] = auth.settings.INTERNAL_TOKEN
    try:
        async with AsyncClient(transport=ASGITransport(app=_app()),
                               base_url="http://shop-order") as client:
            first = await client.post("/internal/order-decision", headers=headers)
            assert first.status_code == 200
            keys = await redis.keys("commerce:internal:after-sales:v1:*")
            assert len(keys) == 1
            # A future-dated assertion may remain valid for almost two skew
            # windows after its first acceptance, not just one.
            assert 600 <= await redis.ttl(keys[0]) <= 601
            # A second process has a fresh in-memory nonce map. The shared
            # atomic replay authority must still reject the same assertion.
            monkeypatch.setattr(auth, "_used_nonces", OrderedDict(), raising=False)
            replay = await client.post("/internal/order-decision", headers=headers)
            assert replay.status_code == 401
    finally:
        await redis.aclose()


async def test_replay_store_outage_fails_closed(monkeypatch):
    server = fakeredis.FakeServer()
    server.connected = False
    redis = fakeredis.aioredis.FakeRedis(server=server, decode_responses=True)
    async def get_replay_store():
        return redis
    monkeypatch.setattr(auth, "get_replay_redis", get_replay_store)
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", "test-commerce-internal-secret")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "test-commerce-internal-secret")
    monkeypatch.setenv("COMMERCE_AFTER_SALES_HMAC_KEY", "test-commerce-after-sales-key-32-bytes")
    headers = auth.build_internal_context_headers(
        method="POST", path="/internal/order-decision",
        tenant_id="seller-2", operator_id="operator-2")
    headers["X-Internal-Token"] = auth.settings.INTERNAL_TOKEN
    try:
        async with AsyncClient(transport=ASGITransport(app=_app()),
                               base_url="http://shop-order") as client:
            response = await client.post("/internal/order-decision", headers=headers)
        assert response.status_code == 503
    finally:
        await redis.aclose()
