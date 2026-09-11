import base64
import json
import time

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

pytestmark = pytest.mark.asyncio


def _keypair():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    priv = key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.PKCS8,
        serialization.NoEncryption()).decode()
    pub = key.public_key().public_bytes(
        serialization.Encoding.PEM,
        serialization.PublicFormat.SubjectPublicKeyInfo).decode()
    return key, priv, pub


def _sig_header(key, payload: bytes, ts_ms: int | None = None) -> str:
    """构造 Pancake http 通道签名头：t=<ms>,v1=<sign(t.rawBody)>"""
    t = str(ts_ms if ts_ms is not None else int(time.time() * 1000))
    sig = base64.b64encode(
        key.sign(f"{t}.{payload.decode()}".encode(),
                 padding.PKCS1v15(), hashes.SHA256())).decode()
    return f"t={t},v1={sig}"


async def test_waffo_webhook_valid_signature(client, monkeypatch):
    from thor_platform.config import settings
    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)

    payload = json.dumps({"id": "dlv-1", "eventType": "order.completed",
                          "data": {"orderId": "ord-1"}}).encode()
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig_header(waffo_key, payload),
                                   "Content-Type": "application/json"})
    assert r.status_code == 200
    assert r.text == "OK"


async def test_waffo_webhook_bad_signature(client, monkeypatch):
    from thor_platform.config import settings
    _, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)

    payload = json.dumps({"eventType": "order.completed"}).encode()
    t = str(int(time.time() * 1000))
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature":
                                   f"t={t},v1={base64.b64encode(b'junk').decode()}"})
    assert r.status_code == 401


async def test_waffo_webhook_missing_key(client, monkeypatch):
    from thor_platform.config import settings
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", "")
    r = await client.post("/v1/billing/waffo-webhook", content=b"{}",
                          headers={"X-Waffo-Signature": "t=1,v1=x"})
    assert r.status_code == 401


async def test_waffo_webhook_replay_rejected(client, monkeypatch):
    from thor_platform.config import settings
    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)

    payload = json.dumps({"eventType": "order.completed"}).encode()
    old_ts = int(time.time() * 1000) - 10 * 60 * 1000  # 10 分钟前
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature":
                                   _sig_header(waffo_key, payload, old_ts)})
    assert r.status_code == 401


async def test_waffo_subscription_lifecycle(client, monkeypatch):
    """subscription.activated 开通 pro；subscription.canceled 降回 free。"""
    from sqlalchemy import func, select
    from thor_platform.config import settings
    from thor_platform import db as db_mod
    from thor.domain.billing_webhook_models import BillingWebhookReceipt
    from thor.domain.models import BillingAccount

    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)
    monkeypatch.setattr(settings, "WAFFO_PRODUCT_TEAM_MONTH", "PROD_team")

    def event(dlv, etype, product="MAP Pro Monthly", pid="PROD_pro"):
        return json.dumps({
            "id": dlv, "eventType": etype, "mode": "test",
            "data": {"orderId": "ORD_1", "productName": product,
                     "productId": pid, "amount": 14.99, "currency": "USD",
                     "orderMerchantExternalId": "tenant-waffo"},
        }).encode()

    payload = event("dlv-a", "subscription.activated")
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 200

    async with db_mod.session_factory() as db:
        acc = (await db.execute(select(BillingAccount).where(
            BillingAccount.tenant_id == "tenant-waffo"))).scalar_one()
        assert acc.plan == "pro"
        assert acc.status == "active"
        assert acc.waffo_order_id == "ORD_1"
        first_period_end = acc.current_period_end

    # 重复投递（同 delivery id）从 durable receipt 命中；即使进程重启，
    # current_period_end 也不会再次按「当前时间 + 31 天」向后漂移。
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 200
    async with db_mod.session_factory() as db:
        acc = (await db.execute(select(BillingAccount).where(
            BillingAccount.tenant_id == "tenant-waffo"))).scalar_one()
        receipts = await db.scalar(select(func.count()).select_from(
            BillingWebhookReceipt).where(
                BillingWebhookReceipt.event_id == "dlv-a"))
        assert acc.current_period_end == first_period_end
        assert receipts == 1

    # 团队版商品映射到 enterprise 配额档
    payload = event("dlv-b", "subscription.payment_succeeded",
                    product="MAP Team Monthly", pid="PROD_team")
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 200
    async with db_mod.session_factory() as db:
        acc = (await db.execute(select(BillingAccount).where(
            BillingAccount.tenant_id == "tenant-waffo"))).scalar_one()
        assert acc.plan == "enterprise"

    payload = event("dlv-c", "subscription.canceled")
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 200
    async with db_mod.session_factory() as db:
        acc = (await db.execute(select(BillingAccount).where(
            BillingAccount.tenant_id == "tenant-waffo"))).scalar_one()
        assert acc.plan == "free"
        assert acc.status == "canceled"


async def test_waffo_receipt_rolls_back_with_failed_billing_mutation(
        client, monkeypatch):
    from sqlalchemy import select
    from thor.platform.api import routes_billing
    from thor_platform.config import settings
    from thor.domain.billing_webhook_models import BillingWebhookReceipt
    from thor_platform import db as db_mod

    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)
    payload = json.dumps({
        "id": "dlv-retry", "eventType": "subscription.activated",
        "data": {"orderId": "ORD_retry",
                 "orderMerchantExternalId": "tenant-retry"},
    }).encode()
    original = routes_billing._handle_waffo_event

    async def fail(_db, _event):
        raise RuntimeError("injected billing failure")

    monkeypatch.setattr(routes_billing, "_handle_waffo_event", fail)
    r = await client.post(
        "/v1/billing/waffo-webhook", content=payload,
        headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 500
    async with db_mod.session_factory() as db:
        assert await db.get(BillingWebhookReceipt, {
            "provider": "waffo", "event_id": "dlv-retry"}) is None

    monkeypatch.setattr(routes_billing, "_handle_waffo_event", original)
    r = await client.post(
        "/v1/billing/waffo-webhook", content=payload,
        headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 200
    async with db_mod.session_factory() as db:
        assert await db.scalar(select(BillingWebhookReceipt).where(
            BillingWebhookReceipt.event_id == "dlv-retry")) is not None


async def test_waffo_delivery_id_conflict_is_rejected(client, monkeypatch):
    from thor_platform.config import settings

    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)

    def event(order_id: str) -> bytes:
        return json.dumps({
            "id": "dlv-conflict", "eventType": "order.completed",
            "data": {"orderId": order_id},
        }).encode()

    first = event("ORD_original")
    assert (await client.post(
        "/v1/billing/waffo-webhook", content=first,
        headers={"X-Waffo-Signature": _sig_header(waffo_key, first)}
    )).status_code == 200
    changed = event("ORD_tampered")
    r = await client.post(
        "/v1/billing/waffo-webhook", content=changed,
        headers={"X-Waffo-Signature": _sig_header(waffo_key, changed)})
    assert r.status_code == 409


async def test_waffo_webhook_requires_delivery_id(client, monkeypatch):
    from thor_platform.config import settings

    waffo_key, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)
    payload = json.dumps({
        "eventType": "subscription.activated", "data": {},
    }).encode()
    r = await client.post(
        "/v1/billing/waffo-webhook", content=payload,
        headers={"X-Waffo-Signature": _sig_header(waffo_key, payload)})
    assert r.status_code == 400


async def test_billing_webhook_receipt_is_platform_owned_and_append_only(
        db_session):
    from thor.domain.billing_webhook_models import BillingWebhookReceipt
    from thor_platform.db_bindings import PLATFORM, TABLE_DB

    assert TABLE_DB["billing_webhook_receipts"] == PLATFORM
    receipt = BillingWebhookReceipt(
        provider="waffo", event_id="dlv-immutable", tenant_id="tenant-1",
        event_type="subscription.activated", payload_digest="a" * 64,
    )
    db_session.add(receipt)
    await db_session.commit()

    receipt.event_type = "subscription.canceled"
    with pytest.raises(ValueError, match="append-only"):
        await db_session.commit()
    await db_session.rollback()
    await db_session.refresh(receipt)

    await db_session.delete(receipt)
    with pytest.raises(ValueError, match="cannot be deleted"):
        await db_session.commit()
    await db_session.rollback()


async def test_pancake_client_sign_headers(monkeypatch):
    """客户端请求签名可被商户公钥按 canonical 格式验证。"""
    from thor_platform.config import settings
    from thor.platform.infra.waffo import PancakeClient

    key, priv, _ = _keypair()
    monkeypatch.setattr(settings, "WAFFO_MERCHANT_ID", "MER_test")
    monkeypatch.setattr(settings, "WAFFO_MERCHANT_PRIVATE_KEY", priv)
    monkeypatch.setattr(settings, "WAFFO_API_BASE", "https://api.waffo.ai")

    cli = PancakeClient()
    body = json.dumps({"name": "My Store"}, separators=(",", ":"))
    path = "/v1/actions/store/create-store"
    headers = cli.sign_headers("POST", path, body)

    import hashlib
    body_hash = base64.b64encode(
        hashlib.sha256(body.encode()).digest()).decode()
    canonical = f"POST\n{path}\n{headers['X-Timestamp']}\n{body_hash}"
    key.public_key().verify(base64.b64decode(headers["X-Signature"]),
                            canonical.encode(),
                            padding.PKCS1v15(), hashes.SHA256())
    assert headers["X-Merchant-Id"] == "MER_test"


async def test_pancake_client_normalizes_transport_failure(monkeypatch):
    """Checkout recovery must receive WaffoError, never a raw httpx error."""
    import httpx
    from thor_platform.config import settings
    from thor.platform.infra import waffo

    _, private_key, _ = _keypair()
    monkeypatch.setattr(settings, "WAFFO_MERCHANT_ID", "MER_test")
    monkeypatch.setattr(settings, "WAFFO_MERCHANT_PRIVATE_KEY", private_key)

    class OfflineClient:
        def __init__(self, *args, **kwargs):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, *args, **kwargs):
            raise httpx.ConnectError("offline")

    monkeypatch.setattr(waffo.httpx, "AsyncClient", OfflineClient)
    with pytest.raises(waffo.WaffoError, match="transport unavailable"):
        await waffo.PancakeClient().action("/v1/actions/checkout/create-session")
