"""`PaymentProvider` 的 Stripe 实现：组合包装既有 `StripeShopClient`。

不重写 Stripe 调用逻辑本身（那些 httpx 细节已经跑在生产上），只做接口适配：
参数从关键字翻译成 `StripeShopClient.create_checkout_session()` 的位置/关键字
组合，返回值从 Stripe 原始 dict 包成 `CheckoutResult`，异常从
`StripeShopError` 翻译成通用的 `PaymentError`（调用方不应该知道 Stripe 专有
的异常类型——这正是接口存在的意义）。
"""
from __future__ import annotations

import json

from app.config import settings

from .base import CheckoutResult, PaymentError, PaymentProvider


class StripePaymentProvider(PaymentProvider):
    provider = "stripe"
    env_required = ("STRIPE_SHOP_KEY",)

    def available(self) -> bool:
        return bool(settings.STRIPE_SHOP_KEY)

    async def create_checkout(
            self, *, order_no: str, currency: str, items: list[dict],
            success_url: str, cancel_url: str = "", country: str = "",
            method: str = "", shipping_fee_cents: int = 0,
            tax_cents: int = 0, allowed_countries: list[str] | None = None,
            customer_email: str | None = None,
            metadata: dict | None = None) -> CheckoutResult:
        # 不在这里用 available() 短路——StripeShopClient() 构造期已经会在
        # 未配置时抛 StripeShopError，交给下面统一的 except 转译。提前用
        # settings.STRIPE_SHOP_KEY 判断会绕开测试对 StripeShopClient.__init__
        # 的 monkeypatch（那正是既有测试模拟「已配置」的方式）。
        from app.platform_services.stripe_shop import (StripeShopClient,
                                                       StripeShopError)
        try:
            session = await StripeShopClient().create_checkout_session(
                order_no, currency, items,
                shipping_fee_cents=shipping_fee_cents,
                allowed_countries=allowed_countries,
                customer_email=customer_email,
                success_url=success_url, cancel_url=cancel_url,
                metadata=metadata, tax_cents=tax_cents)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e
        return CheckoutResult(ok=True, provider=self.provider,
                              checkout_url=session.get("url", ""),
                              provider_ref=session.get("id", ""),
                              raw=session)

    async def retrieve(self, provider_ref: str) -> dict:
        if not provider_ref:
            return {}
        from app.platform_services.stripe_shop import (StripeShopClient,
                                                       StripeShopError)
        try:
            return await StripeShopClient().get_session(provider_ref)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e

    async def refund(self, provider_ref: str, amount_cents: int = 0) -> dict:
        if not provider_ref:
            return {"ok": False, "error": "empty provider_ref"}
        from app.platform_services.stripe_shop import (StripeShopClient,
                                                       StripeShopError)
        try:
            return await StripeShopClient().create_refund(
                provider_ref, amount_cents=amount_cents)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e

    def verify_webhook(self, payload: bytes, sig: str) -> dict:
        """签名无效抛 ``PaymentError``（调用方应回 400，Stripe 侧会重投）；
        签名有效但报文损坏返回空 dict（调用方应回 200，重投也无法自愈）。
        两者不能合并成同一种返回——会让「该重试」和「不该重试」的 webhook
        收到同样的处理，这正是原实现两段式校验的用意。"""
        from app.platform_services.stripe_shop import verify_webhook_signature
        if not verify_webhook_signature(payload, sig):
            raise PaymentError("invalid webhook signature")
        try:
            return json.loads(payload) if payload else {}
        except Exception:
            return {}

    def supported_methods(self, country: str) -> list[str]:
        return ["card"]
