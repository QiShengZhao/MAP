"""二期批次 A · T-PAY：收单侧 PaymentProvider 抽象。

验收要点（docs/phase2/batch0-plan.md §5.5）：未配置凭据的 provider 一律
「明确失败」而不是抛异常/500——批次 B/E 要挂 Adyen、Airwallex 等多个通道，
其中任何一个没配好都不能把下单主路径带崩。
"""
import pytest

from MAPstore.backend.platform_services.payment import (CheckoutResult, PaymentError,
                                           PaymentProvider,
                                           instantiate_provider)

_ITEMS = [{"name": "Kit", "amount_cents": 1999, "qty": 1}]


@pytest.mark.asyncio
async def test_unconfigured_provider_fails_soft_without_raising():
    p = PaymentProvider()
    assert p.available() is False
    r = await p.create_checkout(order_no="SHOP-TEST-1", currency="EUR",
                                items=_ITEMS,
                                success_url="https://example.test/ok")
    assert isinstance(r, CheckoutResult)
    assert r.ok is False and r.error and not r.checkout_url


@pytest.mark.asyncio
async def test_unconfigured_provider_read_paths_are_inert():
    """取消前预检与退款在未配置时必须安静返回，不能抛。

    scheduler 的超时取消会对每个待付订单调 retrieve()——一个没配好的通道
    在这里抛异常会连带打断整批订单的取消，而不只是它自己那一单。
    """
    p = PaymentProvider()
    assert await p.retrieve("cs_test_x") == {}
    assert (await p.refund("cs_test_x", 100))["ok"] is False
    assert p.verify_webhook(b"{}", "sig") == {}
    assert p.supported_methods("DE") == []


def test_unknown_provider_name_degrades_to_stub():
    """未知通道名返回安全桩而不是 KeyError——配错名字不该是 500。"""
    p = instantiate_provider("adyen")       # 批次 B 才实现
    assert p.available() is False
    assert instantiate_provider("").available() is False


def test_stripe_provider_is_registered():
    p = instantiate_provider("stripe")
    assert p.provider == "stripe"
    assert p.env_required == ("STRIPE_SHOP_KEY",)


def test_stripe_available_follows_credentials(monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "", raising=False)
    assert instantiate_provider("stripe").available() is False
    monkeypatch.setattr(settings, "STRIPE_SHOP_KEY", "sk_test_x",
                        raising=False)
    assert instantiate_provider("stripe").available() is True


def test_stripe_webhook_separates_bad_signature_from_bad_payload(monkeypatch):
    """验签失败要抛（Stripe 会重投），报文损坏返回空（重投也没用）。

    合并成同一种返回会让「该重试」和「不该重试」的 webhook 得到相同处理，
    这正是原实现两段式校验的用意——签名对但 JSON 坏掉的报文若也回 400，
    Stripe 会一直重投一份永远解析不了的报文。
    """
    from MAPstore.backend.platform_services import stripe_shop
    p = instantiate_provider("stripe")

    monkeypatch.setattr(stripe_shop, "verify_webhook_signature",
                        lambda payload, sig: False)
    with pytest.raises(PaymentError):
        p.verify_webhook(b'{"type":"x"}', "bad-sig")

    monkeypatch.setattr(stripe_shop, "verify_webhook_signature",
                        lambda payload, sig: True)
    assert p.verify_webhook(b"not-json{{", "ok-sig") == {}
    assert p.verify_webhook(b'{"type":"ping"}', "ok-sig") == {"type": "ping"}


@pytest.mark.asyncio
async def test_stripe_errors_are_translated_to_payment_error(monkeypatch):
    """调用方不应该看见 StripeShopError——那是接口存在的意义。"""
    from MAPstore.backend.platform_services import stripe_shop

    def boom(self, *a, **kw):
        raise stripe_shop.StripeShopError("stripe down")

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)
    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", boom)
    with pytest.raises(PaymentError):
        await instantiate_provider("stripe").create_checkout(
            order_no="SHOP-TEST-2", currency="EUR", items=_ITEMS,
            success_url="https://example.test/ok")
