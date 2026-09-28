"""Waffo Pancake 支付平台客户端（Python 等效实现 @waffo/pancake-ts）。

官方仅提供 TypeScript SDK；本项目为 FastAPI，按官方文档「Manual Integration」
规范实现 RSA-SHA256 请求签名与 Action/GraphQL 调用：

    canonicalRequest = METHOD + "\n" + PATH + "\n" + TIMESTAMP + "\n"
                       + BASE64(SHA256(BODY))
    X-Signature      = Base64(RSA-SHA256(canonicalRequest, merchantPrivateKey))

时间戳窗口：允许落后服务器 5 分钟、超前 1 分钟。
"""
import base64
import hashlib
import json
import logging
import time

import httpx

from MAPstore.core.config import settings

log = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://api.waffo.ai"


class WaffoError(RuntimeError):
    """Waffo API 返回非 2xx 或 GraphQL errors。"""

    def __init__(self, status: int, errors, raw=None):
        self.status = status
        self.errors = errors or []
        self.raw = raw
        msgs = "; ".join(
            e.get("message", "") if isinstance(e, dict) else str(e)
            for e in self.errors) or str(raw)[:200]
        super().__init__(f"waffo api error {status}: {msgs}")


def _pem(raw: str) -> bytes:
    """兼容 .env 中将换行写成 \\n 的 PEM 内容。"""
    return raw.replace("\\n", "\n").strip().encode()


class PancakeClient:
    """商户 API 客户端：自动签名所有请求（私钥不出服务器）。"""

    def __init__(self, merchant_id: str = "", private_key_pem: str = "",
                 base_url: str = "", timeout: float = 20.0):
        self.merchant_id = merchant_id or settings.COMMERCE_WAFFO_MERCHANT_ID
        self.private_key_pem = private_key_pem or settings.COMMERCE_WAFFO_MERCHANT_PRIVATE_KEY
        self.base_url = (base_url or settings.COMMERCE_WAFFO_API_BASE
                         or DEFAULT_BASE_URL).rstrip("/")
        self.timeout = timeout
        if not self.merchant_id or not self.private_key_pem:
            raise WaffoError(0, [{"message":
                "COMMERCE_WAFFO_MERCHANT_ID / COMMERCE_WAFFO_MERCHANT_PRIVATE_KEY not configured"}])

    # ---------- 签名 ----------
    def sign_headers(self, method: str, path: str, body_str: str) -> dict:
        from cryptography.hazmat.primitives import hashes, serialization
        from cryptography.hazmat.primitives.asymmetric import padding
        timestamp = str(int(time.time()))
        body_hash = base64.b64encode(
            hashlib.sha256(body_str.encode()).digest()).decode()
        canonical = f"{method}\n{path}\n{timestamp}\n{body_hash}"
        key = serialization.load_pem_private_key(
            _pem(self.private_key_pem), password=None)
        sig = key.sign(canonical.encode(), padding.PKCS1v15(), hashes.SHA256())
        return {
            "Content-Type": "application/json",
            "X-Merchant-Id": self.merchant_id,
            "X-Timestamp": timestamp,
            "X-Signature": base64.b64encode(sig).decode(),
        }

    # ---------- 基础调用 ----------
    @staticmethod
    def _unwrap(payload: dict, key: str) -> dict:
        """Action 响应可能为 {key: ...} 或 {data: {key: ...}}，统一解包。"""
        if isinstance(payload.get(key), dict):
            return payload[key]
        data = payload.get("data")
        if isinstance(data, dict) and isinstance(data.get(key), dict):
            return data[key]
        return {}

    async def action(self, path: str, body: dict | None = None) -> dict:
        """POST /v1/actions/... 并返回 JSON 响应。"""
        body = body or {}
        # 与签名哈希保持一致：紧凑序列化
        body_str = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
        headers = self.sign_headers("POST", path, body_str)
        try:
            async with httpx.AsyncClient(timeout=self.timeout) as cli:
                resp = await cli.post(self.base_url + path,
                                      headers=headers, content=body_str)
        except httpx.HTTPError as exc:
            # Checkout callers handle WaffoError by compensating any already
            # reserved stock.  Letting a transport exception escape would
            # bypass that recovery branch and strand a pending checkout.
            raise WaffoError(0, [{"message": "waffo transport unavailable"}]) from exc
        try:
            data = resp.json()
        except Exception:
            data = None
        if resp.status_code >= 300:
            errors = (data or {}).get("errors") if isinstance(data, dict) else None
            raise WaffoError(resp.status_code, errors, data or resp.text)
        return data or {}

    async def graphql(self, query: str, variables: dict | None = None) -> dict:
        """POST /v1/graphql，返回 data；有 errors 时抛错。"""
        result = await self.action(
            "/v1/graphql", {"query": query, "variables": variables or {}})
        if result.get("errors"):
            raise WaffoError(200, result["errors"], result)
        return result.get("data") or {}

    # ---------- Stores ----------
    async def list_stores(self) -> list:
        data = await self.graphql("query { stores { id name slug status } }")
        return data.get("stores") or []

    async def create_store(self, name: str) -> dict:
        return self._unwrap(await self.action(
            "/v1/actions/store/create-store", {"name": name}), "store")

    async def update_store(self, store_id: str, **fields) -> dict:
        return self._unwrap(await self.action(
            "/v1/actions/store/update-store",
            {"id": store_id, **fields}), "store")

    # ---------- 订阅商品 ----------
    async def list_subscription_products(self, store_id: str) -> list:
        # storeId 为顶层查询参数（非 filter）
        q = ("query($s: String!) { subscriptionProducts(storeId: $s) "
             "{ id name billingPeriod status } }")
        data = await self.graphql(q, {"s": store_id})
        return data.get("subscriptionProducts") or []

    async def create_subscription_product(self, store_id: str, name: str,
                                          billing_period: str, amount: str,
                                          currency: str = "USD",
                                          metadata: dict | None = None) -> dict:
        body = {
            "storeId": store_id,
            "name": name,
            "billingPeriod": billing_period,
            "prices": {currency: {"amount": amount, "taxIncluded": True,
                                  "taxCategory": "saas"}},
        }
        if metadata:
            body["metadata"] = metadata
        return self._unwrap(await self.action(
            "/v1/actions/subscription-product/create-product",
            body), "product")

    # ---------- 一次性商品（数字商品 / 动态定价底座） ----------
    async def list_onetime_products(self, store_id: str) -> list:
        q = ("query($s: String!) { onetimeProducts(storeId: $s) "
             "{ id name status metadata } }")
        data = await self.graphql(q, {"s": store_id})
        return data.get("onetimeProducts") or []

    async def get_onetime_product(self, product_id: str) -> dict:
        q = ("query($id: String!) { onetimeProduct(id: $id) "
             "{ id name status metadata prices } }")
        data = await self.graphql(q, {"id": product_id})
        return data.get("onetimeProduct") or {}

    async def create_onetime_product(self, store_id: str, name: str,
                                     amount: str, currency: str = "USD",
                                     metadata: dict | None = None,
                                     description: str = "") -> dict:
        body = {
            "storeId": store_id,
            "name": name,
            "prices": {currency: {"amount": amount, "taxIncluded": False,
                                  "taxCategory": "digital_goods"}},
        }
        if description:
            body["description"] = description
        if metadata:
            body["metadata"] = metadata
        return self._unwrap(await self.action(
            "/v1/actions/onetime-product/create-product", body), "product")

    async def publish_onetime_product(self, product_id: str) -> dict:
        return self._unwrap(await self.action(
            "/v1/actions/onetime-product/publish-product",
            {"id": product_id}), "product")

    # ---------- 收银台 ----------
    async def create_checkout_session(self, product_id: str, currency: str,
                                      buyer_email: str | None = None,
                                      success_url: str | None = None,
                                      metadata: dict | None = None,
                                      external_order_id: str | None = None,
                                      language: str = "zh-Hans",
                                      expires_in_seconds: int = 3600,
                                      price_snapshot: dict | None = None) -> dict:
        body: dict = {"productId": product_id, "currency": currency,
                      "expiresInSeconds": expires_in_seconds,
                      "language": language}
        if buyer_email:
            body["buyerEmail"] = buyer_email
        if success_url:
            body["successUrl"] = success_url
        if metadata:
            body["metadata"] = metadata
        if external_order_id:
            body["orderMerchantExternalId"] = external_order_id
        if price_snapshot:  # 动态定价：{"amount": "19.99", "taxCategory": ...}
            body["priceSnapshot"] = price_snapshot
        result = await self.action(
            "/v1/actions/checkout/create-session", body)
        # 响应可能包 {data: {...}} 信封；外层直接返回 checkoutUrl 也兼容
        return result.get("data") if isinstance(result.get("data"), dict) \
            else result

    # ---------- 订阅订单 ----------
    async def cancel_subscription(self, order_id: str) -> dict:
        result = await self.action(
            "/v1/actions/subscription-order/cancel-order",
            {"orderId": order_id})
        # 响应可能包 {data: {...}} 信封
        return result.get("data") if isinstance(result.get("data"), dict) \
            else result

    # ---------- Webhooks ----------
    async def list_webhooks(self, store_id: str) -> list:
        q = ("query($id: String!) { store(id: $id) { storeWebhooks "
             "{ id channel url events testMode } } }")
        data = await self.graphql(q, {"id": store_id})
        return ((data.get("store") or {}).get("storeWebhooks")) or []

    async def add_webhook(self, store_id: str, url: str, events: list,
                          test_mode: bool = True) -> dict:
        return self._unwrap(await self.action(
            "/v1/actions/store/add-webhook",
            {"storeId": store_id, "channel": "http", "url": url,
             "events": events, "testMode": test_mode}), "webhook")
