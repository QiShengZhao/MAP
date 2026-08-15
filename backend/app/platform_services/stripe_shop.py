"""Stripe Checkout 客户端（跨境商城实体商品收款通道）。

Waffo Pancake 税类白名单不含实体商品（仅 digital_goods/saas 等），
商城实体商品改走 Stripe Checkout：按订单实付总额动态建 Checkout Session
（mode=payment，line_items 动态定价），webhook checkout.session.completed
确认订单。官方 stripe SDK 为同步实现，这里用 httpx 异步直调 REST API。
"""
import hashlib
import hmac
import logging
import time

import httpx

from app.config import settings

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.stripe.com"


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

    async def create_checkout_session(
            self, order_no: str, currency: str, items: list[dict],
            shipping_fee_cents: int, shipping_name: str = "国际运费",
            allowed_countries: list[str] | None = None,
            customer_email: str | None = None,
            success_url: str = "", cancel_url: str = "",
            metadata: dict | None = None,
            tax_cents: int = 0, tax_name: str = "Tax & duties") -> dict:
        """创建一次性付款 Checkout Session。

        items: [{"name": 商品名, "unit_amount": 分, "quantity": n}]
        tax_cents: DDP 代收的税费与关税合计，作为独立行项目收取（0 则不加）。
        """
        data: dict = {
            "mode": "payment",
            "success_url": success_url,
            "cancel_url": cancel_url or success_url,
            # 新账户默认启用 Managed Payments，与 shipping 参数互斥，需显式关闭
            "managed_payments[enabled]": "false",
            "payment_intent_data[metadata][order_no]": order_no,
            "metadata[order_no]": order_no,
        }
        for idx, cc in enumerate((allowed_countries or [])[:20]):
            data[f"shipping_address_collection[allowed_countries][{idx}]"] = cc
        for key, val in (metadata or {}).items():
            data[f"metadata[{key}]"] = val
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
                auth=(self.api_key, ""))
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
                auth=(self.api_key, ""))
        return self._check(resp)

    async def create_refund(self, payment_intent: str,
                            reason: str = "requested_by_customer",
                            amount_cents: int = 0) -> dict:
        """按 payment_intent 退款；amount_cents > 0 时为部分退款，否则全额。"""
        if not payment_intent:
            raise StripeShopError("empty payment intent")
        data = {"payment_intent": payment_intent, "reason": reason}
        if amount_cents and amount_cents > 0:
            data["amount"] = str(int(amount_cents))
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.post(f"{self.base_url}/v1/refunds",
                                   data=data, auth=(self.api_key, ""))
        return self._check(resp)

    async def ping(self) -> dict:
        """用一把密钥打 ``GET /v1/balance``——Stripe 官方的「这把 key 还能用吗」。

        管理端连通性自测走这里，不创建任何收款对象。
        """
        async with httpx.AsyncClient(timeout=self.timeout) as http:
            resp = await http.get(f"{self.base_url}/v1/balance",
                                  auth=(self.api_key, ""))
        return self._check(resp)


def verify_webhook_signature(payload: bytes, sig_header: str,
                             secret: str = "", tolerance: int = 300) -> bool:
    """Stripe-Signature 头验签（t=...,v1=...），HMAC-SHA256 + 防重放窗口。"""
    secret = secret or settings.STRIPE_SHOP_WEBHOOK_SECRET
    if not secret or not sig_header:
        return False
    parts = dict(p.split("=", 1) for p in sig_header.split(",")
                 if "=" in p)
    t, v1 = parts.get("t", "").strip(), parts.get("v1", "").strip()
    if not t or not v1:
        return False
    try:
        if abs(time.time() - int(t)) > tolerance:
            return False
        expected = hmac.new(
            secret.encode(), f"{t}.".encode() + payload,
            hashlib.sha256).hexdigest()
        return any(hmac.compare_digest(expected, v)
                   for v in v1.split(" "))
    except Exception:
        log.exception("stripe webhook signature verification failed")
        return False
