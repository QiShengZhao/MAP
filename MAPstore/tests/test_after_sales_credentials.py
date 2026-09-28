"""High-risk Commerce RPCs cannot silently reuse Thor credentials."""

import hashlib
import hmac

import pytest
import fakeredis.aioredis
from fastapi import HTTPException

from MAPstore.runtime import internal_service_auth as auth
from MAPstore.core import after_sales_security as security


def _headers():
    return auth.build_internal_context_headers(
        method="POST", path="/internal/orders/return-requests/r1/reject",
        tenant_id="seller-1", operator_id="operator-1", now=1_800_000_000,
        nonce="0123456789abcdef0123456789abcdef")


def test_signer_refuses_legacy_token_fallback(monkeypatch):
    monkeypatch.delenv("COMMERCE_AFTER_SALES_HMAC_KEY", raising=False)
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", "legacy-thor-token-32-bytes-long!!!")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "legacy-thor-token-32-bytes-long!!!")
    with pytest.raises(HTTPException) as error:
        _headers()
    assert error.value.status_code == 503


def test_signer_uses_distinct_commerce_key(monkeypatch):
    legacy = "legacy-thor-token-32-bytes-long!!!"
    commerce = "commerce-after-sales-key-32-bytes!!"
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", legacy)
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", legacy)
    monkeypatch.setenv("COMMERCE_AFTER_SALES_HMAC_KEY", commerce)
    headers = _headers()
    payload = auth._canonical(
        service="shop-erp", tenant_id="seller-1", operator_id="operator-1",
        issued_at=1_800_000_000, nonce="0123456789abcdef0123456789abcdef",
        method="POST", path="/internal/orders/return-requests/r1/reject")
    assert headers[auth.INTERNAL_SIGNATURE_HEADER] == hmac.new(
        commerce.encode(), payload, hashlib.sha256).hexdigest()
    assert headers[auth.INTERNAL_SIGNATURE_HEADER] != hmac.new(
        legacy.encode(), payload, hashlib.sha256).hexdigest()


def test_signer_refuses_same_or_short_key(monkeypatch):
    legacy = "legacy-thor-token-32-bytes-long!!!"
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", legacy)
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", legacy)
    for key in (legacy, "short"):
        monkeypatch.setenv("COMMERCE_AFTER_SALES_HMAC_KEY", key)
        with pytest.raises(HTTPException) as error:
            _headers()
        assert error.value.status_code == 503


def test_signer_handles_non_ascii_key_without_crashing(monkeypatch):
    monkeypatch.setattr(auth.settings, "COMMERCE_INTERNAL_TOKEN", "legacy-thor-token-32-bytes-long!!!")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "legacy-thor-token-32-bytes-long!!!")
    monkeypatch.setenv("COMMERCE_AFTER_SALES_HMAC_KEY", "商" * 16)
    assert _headers()[auth.INTERNAL_SIGNATURE_HEADER]


async def test_replay_refuses_legacy_redis_fallback(monkeypatch):
    monkeypatch.delenv("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL", raising=False)
    monkeypatch.setenv("COMMERCE_REDIS_URL", "redis://commerce-cache:6379/0")
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def legacy_redis():
        return redis

    monkeypatch.setattr(auth, "get_redis", legacy_redis, raising=False)
    try:
        with pytest.raises(HTTPException) as error:
            await auth._consume_nonce("shop-erp", "0123456789abcdef0123456789abcdef")
        assert error.value.status_code == 503
    finally:
        await redis.aclose()


async def test_replay_client_uses_dedicated_redis_url(monkeypatch):
    monkeypatch.setenv("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL",
                       "redis://commerce-replay.invalid:6380/4")
    client = await security.get_replay_redis()
    try:
        connection = client.connection_pool.connection_kwargs
        assert connection["host"] == "commerce-replay.invalid"
        assert connection["port"] == 6380
        assert connection["db"] == 4
    finally:
        await client.aclose()
        security._replay_client.cache_clear()


@pytest.mark.parametrize("url", [
    "", "http://commerce-replay.invalid", "redis://",
    "redis://commerce-replay.invalid/not-a-db",
])
def test_replay_url_rejects_missing_or_non_redis_target(monkeypatch, url):
    monkeypatch.setenv("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL", url)
    with pytest.raises(HTTPException) as error:
        security.replay_redis_url()
    assert error.value.status_code == 503


@pytest.mark.parametrize("shared,replay", [
    ("redis://redis.internal:6379/0", "redis://redis.internal:6379/0"),
    ("redis://redis.internal:6379", "redis://redis.internal:6379/0"),
    ("redis://:thor@redis.internal:6379/0", "redis://:commerce@redis.internal:6379/0"),
    ("redis://redis.internal:6379/0", "redis://redis.internal:6379?db=0"),
])
def test_replay_rejects_same_logical_store_as_shared_redis(monkeypatch, shared, replay):
    monkeypatch.setenv("COMMERCE_REDIS_URL", shared)
    monkeypatch.setenv("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL", replay)
    with pytest.raises(HTTPException) as error:
        security.replay_redis_url()
    assert error.value.status_code == 503


def test_replay_allows_separate_local_db_for_dev(monkeypatch):
    monkeypatch.setenv("COMMERCE_REDIS_URL", "redis://redis.internal:6379/0")
    monkeypatch.setenv("COMMERCE_AFTER_SALES_REPLAY_REDIS_URL",
                       "redis://redis.internal:6379/1")
    assert security.replay_redis_url() == "redis://redis.internal:6379/1"
