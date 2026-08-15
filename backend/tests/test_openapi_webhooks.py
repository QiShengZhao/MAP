"""批次 D · D4 开放 API Key 与 Webhook 投递。"""
import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import select

from app.domain.d4_openapi_models import (MerchantApiKey,
                                          WebhookDelivery,
                                          WebhookSubscription)
from app.security.secret_box import SecretBoxError
from services.shop_erp.openapi import (
    KEY_PREFIX, _hash_key, _mask, _validate_scopes, check_merchant_rate,
    new_api_key_plain, verify_merchant_api_key)
from services.shop_erp.webhooks import (
    MAX_ATTEMPTS, create_subscription, deliver_webhook, sign_payload,
    verify_signature)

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

    for _ in range(3):
        await check_merchant_rate(_Req(), tenant_id=TENANT, key_id="k",
                                  limit=3)
    with pytest.raises(HTTPException) as exc:
        await check_merchant_rate(_Req(), tenant_id=TENANT, key_id="k",
                                  limit=3)
    assert exc.value.status_code == 429


def test_signature_roundtrip_and_reject():
    body = b'{"x":1}'
    sig = sign_payload("secret", body)
    assert verify_signature("secret", body, sig)
    assert not verify_signature("other", body, sig)
    assert not verify_signature("secret", b'{"x":2}', sig)
    # 空 secret：双方都空才通过
    assert verify_signature("", body, "")
    assert not verify_signature("", body, sig)


async def test_create_subscription_refuses_plaintext_secret_without_master_key(
        db_session, monkeypatch):
    from app import config
    monkeypatch.setattr(config.settings, "SECRET_ENCRYPTION_KEYS", "")
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="http://example.com/hook",
                                    events=["order.paid"])
    assert sub.secret_ciphertext == ""
    with pytest.raises(SecretBoxError):
        await create_subscription(db_session, tenant_id=TENANT,
                                  url="http://example.com/hook2",
                                  events=["order.paid"], secret="plain")


async def test_deliver_webhook_success_then_idempotent(db_session):
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="http://example.com/hook",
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


async def test_deliver_webhook_retries_then_dead(db_session):
    sub = await create_subscription(db_session, tenant_id=TENANT,
                                    url="http://example.com/hook",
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
