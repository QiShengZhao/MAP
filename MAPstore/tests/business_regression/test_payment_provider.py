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
    from MAPstore.core.config import settings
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


@pytest.mark.asyncio
async def test_stripe_provider_forwards_checkout_idempotency_key(monkeypatch):
    """The order attempt key must survive the provider abstraction."""
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)

    async def create(self, *args, **kwargs):
        captured.update(kwargs)
        return {"id": "cs_idempotent",
                "url": "https://checkout.stripe.com/c/pay/cs_test_idempotent"}

    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", create)
    result = await instantiate_provider("stripe").create_checkout(
        order_no="SHOP-TEST-3", currency="EUR", items=_ITEMS,
        success_url="https://example.test/ok", idempotency_key="checkout-123")

    assert result.ok and captured["idempotency_key"] == "checkout-123"


@pytest.mark.asyncio
@pytest.mark.parametrize("session", [
    {},
    {"id": "cs_missing_url"},
    {"url": "https://checkout.stripe.com/c/pay/cs_test_missing_id"},
    {"id": "cs_empty_url", "url": ""},
    {"id": "cs_evil_host", "url": "https://evil.example/c/pay/cs_test_evil"},
    {"id": "cs_similar_host",
     "url": "https://checkout.stripe.com.evil/c/pay/cs_test_evil"},
    {"id": "cs_userinfo",
     "url": "https://attacker:secret@checkout.stripe.com/c/pay/cs_test_userinfo"},
    {"id": "cs_port",
     "url": "https://checkout.stripe.com:443/c/pay/cs_test_port"},
    {"id": "cs_query",
     "url": "https://checkout.stripe.com/c/pay/cs_test_query?session=1"},
    {"id": "cs_empty_query",
     "url": "https://checkout.stripe.com/c/pay/cs_test_query?"},
    {"id": "cs_bad_path", "url": "https://checkout.stripe.com/c/cs_test_bad_path"},
    {"id": "cs_bad_path_suffix",
     "url": "https://checkout.stripe.com/c/pay/cs_test_bad_path/extra"},
    {"id": "cs_bad_scheme", "url": "http://checkout.stripe.com/c/pay/cs_test_http"},
])
async def test_stripe_checkout_malformed_success_response_fails_closed(
        monkeypatch, session):
    from MAPstore.backend.platform_services import stripe_shop

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)

    async def create(self, *args, **kwargs):
        return session

    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", create)
    with pytest.raises(PaymentError, match="checkout response"):
        await instantiate_provider("stripe").create_checkout(
            order_no="SHOP-MALFORMED", currency="EUR", items=_ITEMS,
            success_url="https://example.test/ok")


@pytest.mark.asyncio
async def test_stripe_checkout_accepts_official_hosted_test_url_shape(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)

    async def create(self, *args, **kwargs):
        return {
            "id": "cs_test_a11YYufWQzNY63zpQ6QSNRQhkUpVph4WRmzW0zWJO2znZKdVujZ0N0S22u",
            "url": "https://checkout.stripe.com/c/pay/"
                   "cs_test_a11YYufWQzNY63zpQ6QSNRQhkUpVph4WRmzW0zWJO2znZKdVujZ0N0S22u"
                   "#fidkdWxOYHwnPyd1blpxYHZxWjA0SDdPUW5JbmFMck1wMmx9",
        }

    monkeypatch.setattr(stripe_shop.StripeShopClient,
                        "create_checkout_session", create)
    result = await instantiate_provider("stripe").create_checkout(
        order_no="SHOP-OFFICIAL", currency="USD", items=_ITEMS,
        success_url="https://example.test/ok")

    assert result.ok
    assert result.checkout_url.startswith("https://checkout.stripe.com/c/pay/cs_test_")


@pytest.mark.asyncio
@pytest.mark.parametrize("refund", [{}, {"id": "re_1"},
                                     {"id": "re_1", "status": "unknown"}])
async def test_stripe_refund_malformed_success_response_fails_closed(
        monkeypatch, refund):
    from MAPstore.backend.platform_services import stripe_shop

    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)

    async def create(self, *args, **kwargs):
        return refund

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund", create)
    with pytest.raises(PaymentError, match="refund response"):
        await instantiate_provider("stripe").refund(
            "pi_malformed", amount_cents=100,
            idempotency_key="refund-malformed")


@pytest.mark.asyncio
async def test_stripe_client_sends_http_idempotency_header(monkeypatch):
    """A crash before local commit must replay the same Stripe HTTP request."""
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}

    class Response:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "cs_http", "url": "https://checkout.test/c"}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return Response()

    monkeypatch.setattr(stripe_shop.httpx, "AsyncClient",
                        lambda **kwargs: Client())
    client = stripe_shop.StripeShopClient(api_key="sk_test", base_url="https://stripe.test")
    result = await client.create_checkout_session(
        "SHOP-TEST-4", "USD", [{"name": "Kit", "unit_amount": 1999,
                                   "quantity": 1}], 0,
        success_url="https://example.test/orders",
        idempotency_key="checkout-456")

    assert result["id"] == "cs_http"
    assert captured["headers"] == {
        "Stripe-Version": stripe_shop.STRIPE_API_VERSION,
        "Idempotency-Key": "checkout-456",
    }


@pytest.mark.asyncio
async def test_stripe_checkout_does_not_truncate_or_accept_unsupported_countries(
        monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}

    class Response:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "cs_countries", "url": "https://checkout.test/c"}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured.update(kwargs)
            return Response()

    monkeypatch.setattr(stripe_shop.httpx, "AsyncClient",
                        lambda **kwargs: Client())
    client = stripe_shop.StripeShopClient(api_key="sk_test",
                                          base_url="https://stripe.test")
    supported = ["US", "CA", "GB", "DE", "JP", "SG", "AU", "BR", "ZA", "AE"]
    await client.create_checkout_session(
        "SHOP-COUNTRIES", "USD",
        [{"name": "Kit", "unit_amount": 1999, "quantity": 1}], 0,
        allowed_countries=supported, success_url="https://checkout.test/ok")
    assert [captured["data"][
        f"shipping_address_collection[allowed_countries][{idx}]"]
            for idx in range(len(supported))] == supported

    with pytest.raises(stripe_shop.StripeShopError,
                       match="does not support shipping country"):
        await client.create_checkout_session(
            "SHOP-BLOCKED", "USD",
            [{"name": "Kit", "unit_amount": 1999, "quantity": 1}], 0,
            allowed_countries=["IR"], success_url="https://checkout.test/ok")


@pytest.mark.asyncio
async def test_stripe_client_sends_refund_idempotency_header(monkeypatch):
    """A refund retry must replay the same Stripe operation."""
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}

    class Response:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "re_http"}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured["url"] = url
            captured.update(kwargs)
            return Response()

    monkeypatch.setattr(stripe_shop.httpx, "AsyncClient",
                        lambda **kwargs: Client())
    client = stripe_shop.StripeShopClient(api_key="sk_test",
                                          base_url="https://stripe.test")
    result = await client.create_refund(
        "pi_refund", amount_cents=500,
        idempotency_key="map-refund-position-1")

    assert result["id"] == "re_http"
    assert captured["headers"] == {
        "Stripe-Version": stripe_shop.STRIPE_API_VERSION,
        "Idempotency-Key": "map-refund-position-1",
    }


@pytest.mark.asyncio
async def test_stripe_provider_forwards_refund_idempotency_key(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}
    monkeypatch.setattr(stripe_shop.StripeShopClient, "__init__",
                        lambda self: None)

    async def create_refund(self, *args, **kwargs):
        captured.update(kwargs)
        return {"id": "re_provider", "status": "succeeded"}

    monkeypatch.setattr(stripe_shop.StripeShopClient, "create_refund",
                        create_refund)
    result = await instantiate_provider("stripe").refund(
        "pi_refund", amount_cents=500,
        idempotency_key="map-refund-position-1")

    assert result["id"] == "re_provider"
    assert captured == {
        "amount_cents": 500,
        "idempotency_key": "map-refund-position-1",
    }


def test_refund_idempotency_key_is_stable_per_cumulative_position():
    from types import SimpleNamespace

    from MAPstore.services.shop_order.refund_service import (
        refund_idempotency_key,
    )

    order = SimpleNamespace(id="order-123", order_no="SHOP-123")
    first = refund_idempotency_key(order, 500)
    retry = refund_idempotency_key(order, 500)
    next_position = refund_idempotency_key(order, 1000)

    assert first == retry
    assert first != next_position


@pytest.mark.asyncio
async def test_stripe_checkout_pins_api_contract_and_reserved_metadata(monkeypatch):
    from MAPstore.backend.platform_services import stripe_shop

    captured = {}

    class Response:
        status_code = 200
        text = ""

        @staticmethod
        def json():
            return {"id": "cs_contract", "url": "https://checkout.test/c"}

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *args):
            return False

        async def post(self, url, **kwargs):
            captured.update(kwargs)
            return Response()

    monkeypatch.setattr(stripe_shop.httpx, "AsyncClient",
                        lambda **kwargs: Client())
    client = stripe_shop.StripeShopClient(api_key="sk_test",
                                          base_url="https://stripe.test")
    await client.create_checkout_session(
        "SHOP-42", "USD",
        [{"name": "Kit", "unit_amount": 1999, "quantity": 1}],
        0, success_url="https://checkout.test/ok",
        metadata={"order_no": "SHOP-ATTACK", "kind": "shop"},
        idempotency_key="checkout-stable")

    assert captured["data"]["integration_identifier"].startswith("map-shop-")
    assert len(captured["data"]["integration_identifier"].rsplit("-", 1)[-1]) == 8
    assert captured["data"]["metadata[order_no]"] == "SHOP-42"
    assert captured["data"]["metadata[kind]"] == "shop"

    # A retry must reproduce the same integration identifier, otherwise Stripe
    # treats the same Idempotency-Key as a parameter mismatch.
    first = captured["data"]["integration_identifier"]
    await client.create_checkout_session(
        "SHOP-42", "USD",
        [{"name": "Kit", "unit_amount": 1999, "quantity": 1}],
        0, success_url="https://checkout.test/ok",
        idempotency_key="checkout-stable")
    assert captured["data"]["integration_identifier"] == first


def test_stripe_webhook_accepts_rotated_v1_signatures_and_rejects_duplicate_t():
    import hashlib
    import hmac
    import time

    from MAPstore.backend.platform_services.stripe_shop import (
        verify_webhook_signature,
    )

    payload = b'{"type":"checkout.session.completed"}'
    old_secret = "whsec_old_test"
    new_secret = "whsec_new_test"
    timestamp = str(int(time.time()))
    valid = hmac.new(new_secret.encode(), f"{timestamp}.".encode() + payload,
                     hashlib.sha256).hexdigest()
    assert verify_webhook_signature(
        payload, f"t={timestamp},v1=old-signature,v1={valid}",
        f"{old_secret},{new_secret}")
    assert not verify_webhook_signature(
        payload, f"t={timestamp},t={timestamp},v1={valid}",
        f"{old_secret},{new_secret}")
