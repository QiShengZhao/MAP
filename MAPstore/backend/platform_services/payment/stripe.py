"""`PaymentProvider` 的 Stripe 实现：组合包装既有 `StripeShopClient`。

不重写 Stripe 调用逻辑本身（那些 httpx 细节已经跑在生产上），只做接口适配：
参数从关键字翻译成 `StripeShopClient.create_checkout_session()` 的位置/关键字
组合，返回值从 Stripe 原始 dict 包成 `CheckoutResult`，异常从
`StripeShopError` 翻译成通用的 `PaymentError`（调用方不应该知道 Stripe 专有
的异常类型——这正是接口存在的意义）。
"""
from __future__ import annotations

import json
import re
from urllib.parse import urlsplit

from MAPstore.core.config import settings

from .base import CheckoutResult, PaymentError, PaymentProvider


_STRIPE_CHECKOUT_HOST = "checkout.stripe.com"
_STRIPE_CHECKOUT_PATH = re.compile(r"/c/pay/cs_[A-Za-z0-9_-]+\Z")


def _is_valid_stripe_checkout_url(value: object) -> bool:
    """Accept only the hosted Checkout URL shape returned by Stripe.

    Stripe's hosted Checkout response uses the stable ``checkout.stripe.com``
    host and ``/c/pay/cs_...`` path.  The returned URL may contain a frontend
    fragment, as in Stripe's documented test-mode response, but a query is not
    part of the Checkout Session URL contract.  Custom domains are deliberately
    not accepted until this provider has an explicit verified-domain model.
    """
    if not isinstance(value, str) or not value or value != value.strip():
        return False
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in value):
        return False
    try:
        parsed = urlsplit(value)
        port = parsed.port
    except ValueError:
        return False
    if (parsed.scheme != "https"
            or parsed.hostname is None
            or parsed.hostname.casefold() != _STRIPE_CHECKOUT_HOST
            or "@" in parsed.netloc
            or port is not None
            or "?" in value
            or not _STRIPE_CHECKOUT_PATH.fullmatch(parsed.path)):
        return False
    return True


class StripePaymentProvider(PaymentProvider):
    provider = "stripe"
    env_required = ("STRIPE_SHOP_KEY",)

    def available(self) -> bool:
        return bool(self._secret or settings.STRIPE_SHOP_KEY)

    def _api_key(self) -> str:
        return self._secret or settings.STRIPE_SHOP_KEY

    def _client(self):
        """有注入密钥就显式传入；否则走 ``StripeShopClient()`` 的 env 回落。

        既有测试靠 monkeypatch ``StripeShopClient.__init__ = lambda self: None``
        假装已配置——那种补丁不接受 ``api_key=`` 关键字。没注入密钥时必须
        零参数构造，补丁才继续生效。
        """
        from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
        if self._secret:
            return StripeShopClient(api_key=self._secret)
        return StripeShopClient()

    async def ping(self) -> dict:
        if not self.available():
            return {"ok": False, "error": "provider not configured"}
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            await self._client().ping()
        except StripeShopError as e:
            return {"ok": False, "error": str(e)[:500]}
        return {"ok": True, "error": ""}

    async def create_checkout(
            self, *, order_no: str, currency: str, items: list[dict],
            success_url: str, cancel_url: str = "", country: str = "",
            method: str = "", shipping_fee_cents: int = 0,
            tax_cents: int = 0, allowed_countries: list[str] | None = None,
            customer_email: str | None = None,
            metadata: dict | None = None,
            idempotency_key: str = "") -> CheckoutResult:
        # 不在这里用 available() 短路——StripeShopClient() 构造期已经会在
        # 未配置时抛 StripeShopError，交给下面统一的 except 转译。提前用
        # settings.STRIPE_SHOP_KEY 判断会绕开测试对 StripeShopClient.__init__
        # 的 monkeypatch（那正是既有测试模拟「已配置」的方式）。
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            session = await self._client().create_checkout_session(
                order_no, currency, items,
                shipping_fee_cents=shipping_fee_cents,
                allowed_countries=allowed_countries,
                customer_email=customer_email,
                success_url=success_url, cancel_url=cancel_url,
                metadata=metadata, tax_cents=tax_cents,
                idempotency_key=idempotency_key)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e
        if not isinstance(session, dict):
            raise PaymentError("Stripe checkout response is invalid")
        provider_ref = session.get("id")
        checkout_url = session.get("url")
        if (not isinstance(provider_ref, str) or not provider_ref.strip()
                or not _is_valid_stripe_checkout_url(checkout_url)):
            raise PaymentError("Stripe checkout response is incomplete")
        return CheckoutResult(ok=True, provider=self.provider,
                              checkout_url=checkout_url,
                              provider_ref=provider_ref,
                              raw=session)

    async def retrieve(self, provider_ref: str) -> dict:
        if not provider_ref:
            return {}
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            return await self._client().get_session(provider_ref)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e

    async def expire_checkout(self, provider_ref: str) -> dict:
        if not provider_ref:
            return {"ok": False, "error": "empty provider_ref"}
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            return await self._client().expire_checkout_session(provider_ref)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e

    async def refund(self, provider_ref: str, amount_cents: int = 0,
                     idempotency_key: str = "") -> dict:
        if not provider_ref:
            return {"ok": False, "error": "empty provider_ref"}
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            refund = await self._client().create_refund(
                provider_ref, amount_cents=amount_cents,
                idempotency_key=idempotency_key)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e
        if not isinstance(refund, dict):
            raise PaymentError("Stripe refund response is invalid")
        refund_id = refund.get("id")
        status = refund.get("status")
        if (not isinstance(refund_id, str) or not refund_id.strip()
                or not isinstance(status, str)
                or status not in {"pending", "succeeded", "failed", "canceled"}):
            raise PaymentError("Stripe refund response is incomplete")
        return refund

    async def retrieve_refund(self, refund_ref: str) -> dict:
        if not refund_ref:
            return {}
        from MAPstore.backend.platform_services.stripe_shop import StripeShopError
        try:
            return await self._client().get_refund(refund_ref)
        except StripeShopError as e:
            raise PaymentError(str(e)) from e

    def verify_webhook(self, payload: bytes, sig: str) -> dict:
        """签名无效抛 ``PaymentError``（调用方应回 400，Stripe 侧会重投）；
        签名有效但报文损坏返回空 dict（调用方应回 200，重投也无法自愈）。
        两者不能合并成同一种返回——会让「该重试」和「不该重试」的 webhook
        收到同样的处理，这正是原实现两段式校验的用意。"""
        from MAPstore.backend.platform_services.stripe_shop import verify_webhook_signature
        if not verify_webhook_signature(payload, sig):
            raise PaymentError("invalid webhook signature")
        try:
            return json.loads(payload) if payload else {}
        except Exception:
            return {}

    def normalize_webhook_event(self, event: dict) -> dict:
        """Stripe 原生事件 → 规范形状（B6-1）。

        ``mode != "payment"`` 的 checkout 事件归为 ``kind=""``：商城与订阅
        账单共用一个 Stripe 账号，订阅事件会混进来——「这是不是一次性收款」
        是 Stripe 的概念，理应在 normalizer 里消化，不该让业务 handler 记得
        去查 ``mode`` 字段。
        """
        etype = event.get("type", "")
        obj = (event.get("data") or {}).get("object") or {}
        out = {"kind": "", "event_id": event.get("id") or "",
               "order_ref": "", "payment_ref": "", "amount_cents": 0,
               "currency": "", "total_cents": 0,
               "dispute_ref": "", "reason": "",
               "raw": event}
        if etype in ("checkout.session.completed",
                     "checkout.session.async_payment_succeeded"):
            # With dynamic payment methods, completed may precede an
            # asynchronous bank/redirect payment. Only a paid session with a
            # real PaymentIntent is safe to turn into an order payment; the
            # latter is also required for subsequent refunds.
            payment_intent = obj.get("payment_intent") or ""
            if (obj.get("mode") != "payment"
                    or obj.get("payment_status") != "paid"
                    or not payment_intent):
                return out
            out.update(
                kind="checkout_completed",
                order_ref=(obj.get("metadata") or {}).get("order_no", ""),
                payment_ref=payment_intent,
                amount_cents=int(obj.get("amount_total") or 0),
                currency=str(obj.get("currency") or "").upper())
        elif etype == "charge.refunded":
            out.update(
                kind="refund",
                payment_ref=obj.get("payment_intent") or "",
                amount_cents=int(obj.get("amount_refunded") or 0),
                total_cents=int(obj.get("amount") or 0))
        elif etype in {"refund.created", "refund.updated"}:
            if obj.get("status") == "succeeded":
                out.update(kind="refund_object", payment_ref=obj.get("payment_intent") or "")
        elif etype == "charge.dispute.created":
            out.update(
                kind="dispute",
                payment_ref=obj.get("payment_intent") or "",
                dispute_ref=obj.get("id") or "",
                reason=obj.get("reason") or "")
        return out

    def supported_methods(self, country: str) -> list[str]:
        return ["card"]
