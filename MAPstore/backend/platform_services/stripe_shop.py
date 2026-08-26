"""Stripe Checkout 客户端（跨境商城实体商品收款通道）。

Waffo Pancake 税类白名单不含实体商品（仅 digital_goods/saas 等），
商城实体商品改走 Stripe Checkout：按订单实付总额动态建 Checkout Session
（mode=payment，line_items 动态定价），webhook checkout.session.completed
确认订单。官方 stripe SDK 为同步实现，这里用 httpx 异步直调 REST API。
"""
import hashlib
import hmac
import logging
import string
import time

import httpx

from app.config import settings

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.stripe.com"
# Keep the API contract explicit. Relying on the account default version makes
# a deploy change behaviour when an operator upgrades the Stripe workbench.
STRIPE_API_VERSION = "2026-07-29.dahlia"

# Stripe Checkout's shipping-address enum is narrower than ISO 3166-1. Keep
# this fail-closed list synchronized with the pinned Checkout Sessions API
# contract instead of letting Stripe reject a session after stock is reserved.
STRIPE_UNSUPPORTED_SHIPPING_COUNTRIES = frozenset({
    "AS", "CC", "CU", "CX", "FM", "HM", "IR", "KP", "MH", "MP", "NF",
    "PW", "SY", "UM", "VI",
})
STRIPE_MAX_ALLOWED_COUNTRIES = 200


def _integration_suffix(stable_key: str) -> str:
    """Return eight letters stable for one checkout attempt.

    Stripe requires an integration_identifier suffix of eight letters on
    current API versions. It must remain stable when the same Idempotency-Key
    is retried, otherwise Stripe rejects the retry as a parameter mismatch.
    """
    digest = hashlib.sha256(stable_key.encode("utf-8")).digest()
    alphabet = string.ascii_lowercase
    return "".join(alphabet[b % len(alphabet)] for b in digest[:8])


class StripeShopError(RuntimeError):
    """Stripe API 返回错误或未配置。"""


class StripeShopClient:
    def __init__(self, api_key: str = "", base_url: str = "",
                 timeout: float = 20.0):
        self.api_key = api_key or settings.STRIPE_SHOP_KEY
        self.base_url = (base_url or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        if not self.api_key:
            raise StripeShopError("STRIPE_SHOP_KEY not configured")

    @staticmethod
    def _headers(idempotency_key: str = "") -> dict[str, str]:
        headers = {"Stripe-Version": STRIPE_API_VERSION}
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        return headers

    @staticmethod
    def _allowed_countries(values: list[str] | None) -> list[str]:
        countries: list[str] = []
        for raw in values or []:
            country = str(raw or "").strip().upper()
            if (len(country) != 2 or not country.isalpha()
                    or country in STRIPE_UNSUPPORTED_SHIPPING_COUNTRIES):
                raise StripeShopError(
                    f"Stripe Checkout does not support shipping country {country or '<empty>'}")
            if country not in countries:
                countries.append(country)
        if len(countries) > STRIPE_MAX_ALLOWED_COUNTRIES:
            raise StripeShopError(
                "Stripe Checkout allowed_countries exceeds the provider limit")
        return countries

    async def create_checkout_session(
            self, order_no: str, currency: str, items: list[dict],
            shipping_fee_cents: int, shipping_name: str = "国际运费",
            allowed_countries: list[str] | None = None,
            customer_email: str | None = None,
            success_url: str = "", cancel_url: str = "",
            metadata: dict | None = None,
            tax_cents: int = 0, tax_name: str = "Tax & duties",
            idempotency_key: str = "") -> dict:
        """创建一次性付款 Checkout Session。

        items: [{"name": 商品名, "unit_amount": 分, "quantity": n}]
        tax_cents: DDP 代收的税费与关税合计，作为独立行项目收取（0 则不加）。
        """
        data: dict = {
            "mode": "payment",
            "success_url": success_url,
            "cancel_url": cancel_url or success_url,
            "integration_identifier": (
                "map-shop-" + _integration_suffix(idempotency_key or order_no)),
            # 新账户默认启用 Managed Payments，与 shipping 参数互斥，需显式关闭
            "managed_payments[enabled]": "false",
            "payment_intent_data[metadata][order_no]": order_no,
        }
        # order_no is a routing/security field. Apply caller metadata first,
        # then write the reserved value so a collision cannot redirect a
        # verified payment to another order.
        for key, val in (metadata or {}).items():
            if key != "order_no":
                data[f"metadata[{key}]"] = val
        data["metadata[order_no]"] = order_no
        for idx, cc in enumerate(self._allowed_countries(allowed_countries)):
            data[f"shipping_address_collection[allowed_countries][{idx}]"] = cc
        if customer_email:
            data["customer_email"] = customer_email
        i = 0
        for it in items:
            p = f"line_items[{i}]"
            data[f"{p}[quantity]"] = str(it["quantity"])
            data[f"{p}[price_data][currency]"] = currency.lower()
            data[f"{p}[price_data][unit_amount]"] = str(it["unit_amount"])
            data[f"{p}[price_data][product_data][name]"] = it["name"]
            i += 1
        if shipping_fee_cents > 0:
            p = f"line_items[{i}]"
            data[f"{p}[quantity]"] = "1"
            data[f"{p}[price_data][currency]"] = currency.lower()
            data[f"{p}[price_data][unit_amount]"] = str(shipping_fee_cents)
            data[f"{p}[price_data][product_data][name]"] = shipping_name
            i += 1
        if tax_cents > 0:
            p = f"line_items[{i}]"
            data[f"{p}[quantity]"] = "1"
            data[f"{p}[price_data][currency]"] = currency.lower()
            data[f"{p}[price_data][unit_amount]"] = str(int(tax_cents))
            data[f"{p}[price_data][product_data][name]"] = tax_name
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.post(
                f"{self.base_url}/v1/checkout/sessions", data=data,
                auth=(self.api_key, ""),
                headers=self._headers(idempotency_key))
        return self._check(resp)

    @staticmethod
    def _check(resp: httpx.Response) -> dict:
        try:
            body = resp.json()
        except Exception:
            body = {}
        if resp.status_code >= 300 or "error" in body:
            msg = (body.get("error") or {}).get("message", resp.text[:200])
            raise StripeShopError(f"stripe api error {resp.status_code}: {msg}")
        return body

    async def get_session(self, session_id: str) -> dict:
        """查询 Checkout Session 真实状态（对账/继续支付用）。"""
        if not session_id:
            raise StripeShopError("empty session id")
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.get(
                f"{self.base_url}/v1/checkout/sessions/{session_id}",
                auth=(self.api_key, ""),
                headers=self._headers())
        return self._check(resp)

    async def expire_checkout_session(self, session_id: str) -> dict:
        """Expire an unpaid Checkout Session so an orphan cannot be paid later."""
        if not session_id:
            raise StripeShopError("empty session id")
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.post(
                f"{self.base_url}/v1/checkout/sessions/{session_id}/expire",
                auth=(self.api_key, ""), headers=self._headers())
        return self._check(resp)

    async def create_refund(self, payment_intent: str,
                            reason: str = "requested_by_customer",
                            amount_cents: int = 0,
                            idempotency_key: str = "") -> dict:
        """按 payment_intent 退款；amount_cents > 0 时为部分退款，否则全额。"""
        if not payment_intent:
            raise StripeShopError("empty payment intent")
        data = {"payment_intent": payment_intent, "reason": reason}
        if amount_cents and amount_cents > 0:
            data["amount"] = str(int(amount_cents))
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.post(f"{self.base_url}/v1/refunds",
                                   data=data, auth=(self.api_key, ""),
                                   headers=self._headers(idempotency_key))
        return self._check(resp)

    async def ping(self) -> dict:
        """用一把密钥打 ``GET /v1/balance``——Stripe 官方的「这把 key 还能用吗」。

        管理端连通性自测走这里，不创建任何收款对象。
        """
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.get(f"{self.base_url}/v1/balance",
                                  auth=(self.api_key, ""),
                                  headers=self._headers())
        return self._check(resp)


def verify_webhook_signature(payload: bytes, sig_header: str,
                             secret: str = "", tolerance: int = 300) -> bool:
    """Stripe-Signature 头验签（t=...,v1=...），HMAC-SHA256 + 防重放窗口。

    ``secret``/配置可在轮换窗口用逗号分隔新旧 endpoint secret；任一密钥
    命中即通过。Stripe secret 本身不含逗号，单值配置保持完全兼容。
    """
    configured = secret or settings.STRIPE_SHOP_WEBHOOK_SECRET
    secrets = [item.strip() for item in configured.split(",") if item.strip()]
    if not secrets or not sig_header:
        return False
    timestamp = ""
    signatures: list[str] = []
    for raw_part in sig_header.split(","):
        if "=" not in raw_part:
            continue
        key, value = raw_part.split("=", 1)
        key, value = key.strip(), value.strip()
        if key == "t":
            # Stripe emits one timestamp. Reject duplicates rather than
            # silently selecting one attacker-controlled value.
            if timestamp:
                return False
            timestamp = value
        elif key == "v1" and value:
            # Secret rotation can produce multiple v1 signatures; all are
            # valid candidates for comparison.
            signatures.append(value)
    if not timestamp or not signatures:
        return False
    try:
        if abs(time.time() - int(timestamp)) > tolerance:
            return False
        signed = f"{timestamp}.".encode() + payload
        expected = [hmac.new(item.encode(), signed, hashlib.sha256).hexdigest()
                    for item in secrets]
        return any(hmac.compare_digest(candidate, value)
                   for candidate in expected for value in signatures)
    except Exception:
        log.exception("stripe webhook signature verification failed")
        return False
