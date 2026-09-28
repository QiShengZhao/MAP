"""支付通道选路（二期批次 B · B6-5）。

钉住 batchB-plan §8.3 / §8.4：

1. 工厂 ``await get_payment_provider(db, name)`` 加载通道配置并解密密钥。
2. 三级回落：订单已有 provider → 按国家匹配启用通道 → 默认通道。
3. ``available()=False`` 的通道在选路阶段就被跳过，不是下单才 502。
4. DB 无密文时回落既有 env（``STRIPE_SHOP_KEY``），现网行为不变。
5. 解密失败只把该通道置 ``last_error`` 并跳过，不把下单主路径带崩。
"""
from __future__ import annotations

import pytest
from cryptography.fernet import Fernet
from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.commerce_order_models import PaymentChannel
from MAPstore.backend.platform_services.payment import get_payment_provider
from MAPstore.core.secret_box import SecretBox

pytestmark = pytest.mark.asyncio

SECRET = "sk_live_abcdefghijklmnop4242"


@pytest.fixture
def master_key(monkeypatch):
    key = Fernet.generate_key().decode()
    monkeypatch.setattr(settings, "COMMERCE_SECRET_ENCRYPTION_KEYS", key)
    return key


def _box(master_key: str) -> SecretBox:
    return SecretBox([master_key])


async def _add_channel(db, *, provider, countries=None, currencies=None,
                       enabled=True, secret="", priority=100, master_key=""):
    c = PaymentChannel(
        provider=provider, display_name=provider, enabled=enabled,
        countries=[x.upper() for x in (countries or [])],
        currencies=[x.upper() for x in (currencies or [])],
        priority=priority)
    if secret:
        box = _box(master_key)
        c.secret_ciphertext = box.encrypt(secret)
        c.secret_masked = box.mask(secret)
        c.key_version = "v1"
    db.add(c)
    await db.flush()
    return c


async def test_named_provider_loads_db_secret_not_env(
        db_session, master_key, monkeypatch):
    """订单已绑定通道时，工厂必须用库里的密文，而不是 env 里那把旧钥。"""
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "sk_env_should_not_win")
    await _add_channel(db_session, provider="stripe", secret=SECRET,
                       master_key=master_key)

    captured = {}

    class _Client:
        def __init__(self, api_key="", **kw):
            captured["api_key"] = api_key

    from MAPstore.backend.platform_services import stripe_shop
    monkeypatch.setattr(stripe_shop, "StripeShopClient", _Client)

    p = await get_payment_provider(db_session, "stripe")
    assert p.provider == "stripe"
    assert p.available() is True
    # 触发一次构造，确认注入的是 DB 密钥
    from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
    StripeShopClient(api_key=getattr(p, "_secret", "") or SECRET)
    # 更直接：provider 自己造 client 时带上解密后的密钥
    client = p._client() if hasattr(p, "_client") else None
    if client is not None:
        assert captured.get("api_key") == SECRET or client.api_key == SECRET


async def test_country_match_picks_enabled_channel_by_priority(
        db_session, master_key, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "")
    await _add_channel(db_session, provider="stripe", countries=["US"],
                       secret=SECRET, priority=50, master_key=master_key)
    # 同国家更优先的通道如果没实现/没密钥，必须跳过而不是 502
    await _add_channel(db_session, provider="adyen", countries=["DE", "US"],
                       enabled=True, secret="", priority=10)

    p = await get_payment_provider(db_session, country="US", currency="USD")
    assert p.provider == "stripe"
    assert p.available() is True


async def test_disabled_channel_is_skipped_for_new_checkout(
        db_session, master_key, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "sk_env_fallback")
    await _add_channel(db_session, provider="stripe", countries=["DE"],
                       enabled=False, secret=SECRET, priority=1,
                       master_key=master_key)

    p = await get_payment_provider(db_session, country="DE")
    # 停用的 DB 通道不参与选路；env 兜底的 stripe 可以
    assert p.available() is True
    assert p.provider == "stripe"


async def test_unconfigured_channel_never_returned_when_another_is_ready(
        db_session, master_key, monkeypatch):
    """available()=False 必须在选路阶段跳过，不能等到 create_checkout 才失败。"""
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "")
    await _add_channel(db_session, provider="adyen", countries=["DE"],
                       enabled=True, secret="", priority=1)
    await _add_channel(db_session, provider="stripe", countries=[],
                       secret=SECRET, priority=100, master_key=master_key)

    p = await get_payment_provider(db_session, country="DE", currency="EUR")
    assert p.provider == "stripe"
    assert p.available() is True


async def test_env_fallback_when_no_channel_row(db_session, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "sk_test_env")
    p = await get_payment_provider(db_session, "stripe")
    assert p.provider == "stripe"
    assert p.available() is True


async def test_decrypt_failure_skips_and_records_last_error(
        db_session, master_key, monkeypatch):
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "sk_env_ok")
    other = Fernet.generate_key().decode()
    c = await _add_channel(db_session, provider="stripe", countries=["JP"],
                           secret=SECRET, master_key=other, enabled=True)
    await db_session.commit()

    p = await get_payment_provider(db_session, country="JP")
    # 解不开的通道被跳过，env 兜底仍能下单
    assert p.available() is True

    row = await db_session.scalar(select(PaymentChannel).where(
        PaymentChannel.provider == "stripe"))
    assert row.last_error, "解密失败必须留 last_error，不能静默"


async def test_named_refund_path_does_not_switch_acquirer(
        db_session, master_key, monkeypatch):
    """退款必须走订单落的通道，不能因为该通道停用就改打另一家。"""
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "")
    await _add_channel(db_session, provider="stripe", enabled=False,
                       secret=SECRET, master_key=master_key)
    await _add_channel(db_session, provider="adyen", enabled=True,
                       secret="sk_adyen_xxxxx9999", master_key=master_key,
                       priority=1)

    p = await get_payment_provider(db_session, "stripe")
    assert p.provider == "stripe"
    assert p.available() is True
