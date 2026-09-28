"""支付通道 CRUD（二期批次 B · B6-4）。

钉住 batchB-plan §8.2 的三条硬规则在 API 层的表现：

1. 写入即加密：密文入库、可解回；主密钥未配置 → 503 拒绝存储，不降级。
2. 明文永不出库：任何响应、任何审计快照里都找不到明文，密文也不出 API。
3. 读写记审计：list/create/update/delete 各留一条 ErpAuditEvent。

外加生产启动自检：启用通道存了密文但主密钥缺失 → 生产环境拒绝启动。
"""
import json

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.erp_models import ErpAuditEvent
from thor.domain.models import User
from MAPstore.backend.domain.commerce_order_models import PaymentChannel

pytestmark = pytest.mark.asyncio

SECRET = "sk_live_abcdefghijklmnop4242"


async def _make_admin(client, db_session, email="paychan@x.com"):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "pay-boss"})
    u = await db_session.scalar(select(User).where(User.email == cred["email"]))
    u.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login",
                             json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


@pytest.fixture
def master_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", key)
    return key


def _payload(**over):
    base = {"provider": "adyen", "display_name": "Adyen", "enabled": False,
            "countries": ["us", "de"], "currencies": ["usd", "eur"],
            "priority": 10, "capabilities": {"refund": True},
            "secret": SECRET}
    base.update(over)
    return base


# ---------- 规则 1 + 2：写入即加密、明文永不出库 ----------

async def test_create_encrypts_and_never_echoes_plaintext(
        client, db_session, master_key):
    hdr = await _make_admin(client, db_session)
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(), headers=hdr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["secret_masked"] == "sk_live_••••4242"
    assert body["key_version"] == "v1"
    assert body["has_secret"] is True
    assert SECRET not in json.dumps(body)
    assert "secret_ciphertext" not in body

    # 库里是可解回的密文，不是明文
    row = await db_session.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == "adyen"))
    assert row.secret_ciphertext.startswith("v1:")
    assert SECRET not in row.secret_ciphertext
    from MAPstore.core.secret_box import require_secret_box
    assert require_secret_box().decrypt(row.secret_ciphertext) == SECRET

    # 列表同样只有掩码：明文、密文都不出 API
    r = await client.get("/v1/platform/payment-channels", headers=hdr)
    dump = json.dumps(r.json())
    assert SECRET not in dump
    assert row.secret_ciphertext not in dump
    assert r.json()["secret_box_configured"] is True


async def test_missing_master_key_refuses_secret_not_degrades(
        client, db_session):
    # 未配置 Commerce keyring：带密钥的写入必须 503 拒绝
    hdr = await _make_admin(client, db_session)
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(), headers=hdr)
    assert r.status_code == 503
    # 不带密钥的通道仍可建（接口先行：通道未获批时 enabled=false 占位）
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(secret=""), headers=hdr)
    assert r.status_code == 200
    assert r.json()["has_secret"] is False
    r = await client.get("/v1/platform/payment-channels", headers=hdr)
    assert r.json()["secret_box_configured"] is False


async def test_update_keeps_then_clears_secret(client, db_session, master_key):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(), headers=hdr)
    # secret 空串 = 保持现有密文（UI 掩码回显后原样提交的场景）
    r = await client.put("/v1/platform/payment-channels/adyen",
                         json=_payload(secret="", display_name="Adyen EU"),
                         headers=hdr)
    assert r.status_code == 200
    assert r.json()["has_secret"] is True
    assert r.json()["secret_masked"] == "sk_live_••••4242"
    # 显式清除才抹掉
    r = await client.put("/v1/platform/payment-channels/adyen",
                         json=_payload(secret="", clear_secret=True),
                         headers=hdr)
    assert r.json()["has_secret"] is False
    assert r.json()["secret_masked"] == ""
    assert r.json()["key_version"] == ""


# ---------- CRUD 语义 ----------

async def test_provider_identity_rules(client, db_session, master_key):
    hdr = await _make_admin(client, db_session)
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(), headers=hdr)
    assert r.status_code == 200
    # 重名 409
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(), headers=hdr)
    assert r.status_code == 409
    # provider 不可改名：订单按它路由退款
    r = await client.put("/v1/platform/payment-channels/adyen",
                         json=_payload(provider="adyen2"), headers=hdr)
    assert r.status_code == 400
    # 大写/非法标识符直接 422
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(provider="Adyen"), headers=hdr)
    assert r.status_code == 422


async def test_delete_requires_disabled_first(client, db_session, master_key):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(enabled=True), headers=hdr)
    r = await client.delete("/v1/platform/payment-channels/adyen",
                            headers=hdr)
    assert r.status_code == 409       # 在线通道不许直接删
    await client.put("/v1/platform/payment-channels/adyen",
                     json=_payload(enabled=False, secret=""), headers=hdr)
    r = await client.delete("/v1/platform/payment-channels/adyen",
                            headers=hdr)
    assert r.status_code == 200
    r = await client.get("/v1/platform/payment-channels", headers=hdr)
    assert r.json()["channels"] == []


async def test_country_currency_codes_normalized(client, db_session,
                                                 master_key):
    hdr = await _make_admin(client, db_session)
    r = await client.post(
        "/v1/platform/payment-channels",
        json=_payload(countries=["us", "US", " de "],
                      currencies=["usd", "eur", "eur"]), headers=hdr)
    assert r.status_code == 200
    assert r.json()["countries"] == ["US", "DE"]
    assert r.json()["currencies"] == ["USD", "EUR"]
    r = await client.post("/v1/platform/payment-channels",
                          json=_payload(provider="x2", countries=["usa"]),
                          headers=hdr)
    assert r.status_code == 400


# ---------- 规则 3：读写记审计（且快照里没有明文） ----------

async def test_audit_trail_written_without_plaintext(client, db_session,
                                                     master_key):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(), headers=hdr)
    await client.get("/v1/platform/payment-channels", headers=hdr)
    await client.put("/v1/platform/payment-channels/adyen",
                     json=_payload(secret="", priority=5), headers=hdr)
    await client.delete("/v1/platform/payment-channels/adyen", headers=hdr)

    rows = (await db_session.scalars(select(ErpAuditEvent).where(
        ErpAuditEvent.entity_type == "payment_channel"))).all()
    actions = {r.action for r in rows}
    assert {"payment_channel.created", "payment_channel.viewed",
            "payment_channel.updated",
            "payment_channel.deleted"} <= actions
    blob = json.dumps([[r.before_json, r.after_json, r.metadata_json]
                       for r in rows])
    assert SECRET not in blob
    assert "v1:" not in blob          # 密文同样不进审计


# ---------- 生产启动自检 ----------

async def test_startup_self_check_fails_production_without_key(
        client, db_session, master_key, monkeypatch):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(enabled=True), headers=hdr)

    from MAPstore.backend.platform_services.payment.channels import startup_self_check
    # 主密钥还在：自检通过
    await startup_self_check()
    # 主密钥丢了：生产拒绝启动，非生产降级为 warning
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", "")
    monkeypatch.setattr(settings, "ENV", "production")
    with pytest.raises(RuntimeError, match="COMMERCE_SECRET_ENCRYPTION_KEYS"):
        await startup_self_check()
    monkeypatch.setattr(settings, "ENV", "test")
    await startup_self_check()        # 不抛，只告警


# ---------- B6-6 连通性自测 ----------

async def test_probe_writes_last_error_and_never_echoes_secret(
        client, db_session, master_key, monkeypatch):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(provider="stripe", enabled=True),
                      headers=hdr)

    async def _fail(self):
        return {"ok": False, "error": "stripe down"}

    from MAPstore.backend.platform_services.payment.stripe import StripePaymentProvider
    monkeypatch.setattr(StripePaymentProvider, "ping", _fail)

    r = await client.post("/v1/platform/payment-channels/stripe/probe",
                          headers=hdr)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is False
    assert "stripe down" in (body.get("last_error") or body.get("error") or "")
    dump = json.dumps(body)
    assert SECRET not in dump
    assert "secret_ciphertext" not in body


async def test_probe_success_clears_last_error(
        client, db_session, master_key, monkeypatch):
    hdr = await _make_admin(client, db_session)
    await client.post("/v1/platform/payment-channels",
                      json=_payload(provider="stripe", enabled=True),
                      headers=hdr)
    # 先造一条失败记录
    row = await db_session.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == "stripe"))
    row.last_error = "old failure"
    await db_session.commit()

    async def _ok(self):
        return {"ok": True, "error": ""}

    from MAPstore.backend.platform_services.payment.stripe import StripePaymentProvider
    monkeypatch.setattr(StripePaymentProvider, "ping", _ok)

    r = await client.post("/v1/platform/payment-channels/stripe/probe",
                          headers=hdr)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    await db_session.refresh(row)
    assert row.last_error == ""
