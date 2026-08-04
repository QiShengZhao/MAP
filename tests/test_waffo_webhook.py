import base64
import json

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


def _sign(key, data: bytes) -> str:
    return base64.b64encode(
        key.sign(data, padding.PKCS1v15(), hashes.SHA256())).decode()


async def test_waffo_webhook_valid_signature(client, monkeypatch):
    from app.config import settings
    waffo_key, _, waffo_pub = _keypair()
    _, merchant_priv, merchant_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)
    monkeypatch.setattr(settings, "WAFFO_MERCHANT_PRIVATE_KEY", merchant_priv)

    payload = json.dumps({
        "eventType": "PAYMENT_NOTIFICATION",
        "result": {"orderId": "ord-1", "status": "SUCCESS"},
    }).encode()
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-SIGNATURE": _sign(waffo_key, payload),
                                   "Content-Type": "application/json"})
    assert r.status_code == 200
    assert r.text == '{"message":"success"}'

    # 响应必须带 X-SIGNATURE，且能用商户公钥验证
    resp_sig = r.headers.get("x-signature")
    assert resp_sig
    pub = serialization.load_pem_public_key(merchant_pub.encode())
    pub.verify(base64.b64decode(resp_sig), r.text.encode(),
               padding.PKCS1v15(), hashes.SHA256())


async def test_waffo_webhook_bad_signature(client, monkeypatch):
    from app.config import settings
    _, _, waffo_pub = _keypair()
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", waffo_pub)

    payload = json.dumps({"eventType": "PAYMENT_NOTIFICATION"}).encode()
    r = await client.post("/v1/billing/waffo-webhook", content=payload,
                          headers={"X-SIGNATURE": base64.b64encode(b"junk").decode()})
    assert r.status_code == 200
    assert r.text == '{"message":"failed"}'


async def test_waffo_webhook_missing_key(client, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "WAFFO_PUBLIC_KEY", "")
    r = await client.post("/v1/billing/waffo-webhook", content=b"{}",
                          headers={"X-SIGNATURE": "x"})
    assert r.status_code == 200
    assert r.text == '{"message":"failed"}'
