"""渠道连接器框架：统一对接『各个平台体系』（自有 shop + 1688/阿里供货源 + 外部销售平台）。

设计原则（与 payout_gateway 一致，桩先行、安全可扩展）：
- 默认/未知渠道走 ``StubConnector``：不触网并 fail closed，并把
  ``unavailable`` 状态及未注册的渠道名交给 ERP 状态层；不能把桩当作已接入平台。
- ``self`` 渠道走 ``SelfConnector``：通过 Catalog/Order owner RPC 双向打通自有商城
  （已校验的多语上架 / 订单回流 / 可审计库存快照）。
- ``1688``/``alibaba``/``factory``/``wholesaler`` 供货源走 ``Ali1688SupplyConnector``：
  凭据齐全时发起真实 1688/Alibaba 开放平台抓取并经 ``_1688Adapter`` normalize；
  未配置或真实请求失败均 fail closed。确定性 fixture 仅在显式测试模式或注入
  ``offer_fetcher`` 时可用；供货源数据只能走「拉取 → 冻结预览 → 显式 apply」
  的电商导入流程，绝不经 Agent Run 旁路写入商城。
- ``shopify``/``amazon``/``temu``/``tiktok`` 外部销售平台走 ``ExternalMarketplaceConnector`` 子类：
  各自凭据齐全时按平台签名规范发起真实 API 调用（刊登/拉单/库存同步），否则
  fail closed（不出单、不触网）。

所有连接器还提供只读 ``pull_products`` 契约，返回统一商品行；该方法不会
直接写 Catalog，供上层导入审批流程调用。

拿到真实凭据后，框架与 ``get_connector()`` 注册表无需改动；真实分支集中在各
Connector 的 ``_do_*`` / ``_fetch_real_*`` 方法，HTTP 层统一走 ``_http_json``。
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import inspect
import json as _json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

import urllib.error as _ue
import urllib.parse as _up
import urllib.request as _ur
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from MAPstore.core.config import settings
from MAPstore.core.database import session_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpChannelListing
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.runtime.order_client import OrderClient
from MAPstore.services.shop_erp.source_adapters import get_source_adapter

log = logging.getLogger("shop.erp.connectors")


# Provider endpoints are intentionally fixed.  Configurable 1688/Temu gateways
# and tenant Shopify store domains are constrained to provider-owned hosts
# below; this prevents a tenant/configuration typo from turning an ERP sync
# into SSRF.
_ALLOWED_PROVIDER_HOSTS = {
    "api.amazon.com",
    "sellingpartnerapi-na.amazon.com",
    "sellingpartnerapi-eu.amazon.com",
    "sellingpartnerapi-fe.amazon.com",
    "open-api.temu.com",
    "openapi-b-global.temu.com",
    "openapi-b-us.temu.com",
    "openapi-b-eu.temu.com",
    "open-api.tiktokshop.com",
    "open-api.tiktokglobalshop.com",
    "gw.open.1688.com",
    "gw.open.alibaba.com",
}
_SECRET_FIELD_RE = re.compile(
    r"(?i)((?:access[_-]?token|api[_-]?key|client[_-]?secret|password|secret|token)=)[^&\s,}]+"
)


class ConnectorHTTPError(RuntimeError):
    """A provider request failed without retaining a response/credential."""


class ConnectorResponseError(RuntimeError):
    """The provider returned a malformed or incomplete response."""


def _safe_error(exc: Exception | str, *, max_length: int = 200) -> str:
    """Return a useful error while keeping credentials out of state/logs."""
    text = str(exc)
    for key in (
            "SUPPLY_1688_APP_KEY", "SUPPLY_1688_API_SECRET",
            "SUPPLY_1688_ACCESS_TOKEN", "AMAZON_CLIENT_ID",
            "AMAZON_CLIENT_SECRET", "AMAZON_REFRESH_TOKEN",
            "TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN",
            "TIKTOK_SHOP_APP_KEY", "TIKTOK_SHOP_APP_SECRET",
            "TIKTOK_SHOP_ACCESS_TOKEN", "TIKTOK_SHOP_SHOP_ID",
            "SHOPIFY_ACCESS_TOKEN", "SHOPIFY_ADMIN_ACCESS_TOKEN"):
        value = str(getattr(settings, key, "") or os.getenv(key, "") or "")
        if value:
            text = text.replace(value, "[REDACTED]")
    text = _SECRET_FIELD_RE.sub(r"\1[REDACTED]", text)
    return text[:max_length]


def _provider_url(url: str, *, allowed_hosts: set[str] | None = None) -> str:
    """Validate provider URLs before opening a socket.

    urllib follows redirects by default; the opener in ``_http_json`` also
    disables that behavior, so both the initial URL and redirect target are
    constrained.  No HTTP/local endpoint is accepted outside explicit tests.
    """
    if not isinstance(url, str) or any(
            char.isspace() or ord(char) < 0x20 or ord(char) == 0x7f
            for char in url):
        raise ConnectorHTTPError("provider URL is invalid")
    try:
        parsed = _up.urlsplit(url)
        host = parsed.hostname
        _ = parsed.port  # force malformed-port validation
    except (TypeError, ValueError):
        raise ConnectorHTTPError("provider URL is invalid") from None
    if parsed.scheme.lower() != "https" or not host or parsed.username is not None \
            or parsed.password is not None or parsed.fragment:
        raise ConnectorHTTPError("provider URL must be HTTPS without userinfo/fragment")
    try:
        host = host.encode("idna").decode("ascii").lower().rstrip(".")
    except UnicodeError:
        raise ConnectorHTTPError("provider URL host is invalid") from None
    hosts = allowed_hosts or _ALLOWED_PROVIDER_HOSTS
    # Shopify stores are tenant-provided subdomains, but the API hostname is
    # still constrained to Shopify's managed namespace.  Custom domains are
    # intentionally rejected until an explicit verified allow-list exists.
    shopify_host = host.endswith(".myshopify.com") and host.count(".") == 2
    if host not in hosts and not shopify_host:
        raise ConnectorHTTPError("provider URL host is not allowlisted")
    return url


def _test_mode_enabled() -> bool:
    """Allow fixtures only in an explicit non-production test process."""
    runtime_env = str(getattr(settings, "ENV", "production")).strip().lower()
    override = (os.getenv("ERP_CONNECTOR_TEST_MODE") or "").strip().lower()
    if override:
        return (override in {"1", "true", "yes", "on"} and
                runtime_env in {"test", "testing", "dev", "development"})
    if runtime_env in {"test", "testing"}:
        return True
    return (runtime_env in {"dev", "development"} and
            bool(getattr(settings, "ERP_CONNECTOR_TEST_MODE", False)))

# 供货源渠道集合（与 api.py 中 _SUPPLIER_CHANNELS 保持一致）
_SUPPLY_CHANNELS = {"1688", "alibaba", "factory", "wholesaler"}
# 外部销售平台集合（拉单/刊登/库存同步）
_EXTERNAL_CHANNELS = {"amazon", "temu", "tiktok", "shopify"}


def _now() -> datetime:
    return datetime.utcnow()


def _publish_operation_id(tenant_id: str, channel: str,
                          product_id: str) -> str:
    """Stable create-listing key; retries for one product/channel reuse it."""
    raw = f"{tenant_id}\x00{channel}\x00{product_id}".encode("utf-8")
    return f"listing-create:{hashlib.sha256(raw).hexdigest()}"


def _listing_payload_hash(payload: dict) -> str:
    raw = _json.dumps(payload, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


# ---------------------------------------------------------------------------
# 平台签名工具（参考实现；接真实账号时按平台最新规范微调即可）
# ---------------------------------------------------------------------------
def _sign_alibaba(params: dict, secret: str) -> str:
    """1688/Alibaba 开放平台 MD5 签名：secret + 排序后 k+v 拼接 + secret，转大写。"""
    raw = "".join(f"{k}{v}" for k, v in sorted(params.items()))
    return hashlib.md5(f"{secret}{raw}{secret}".encode("utf-8")).hexdigest().upper()


def _sign_temu(params: dict, secret: str) -> str:
    """Temu 开放平台 MD5 签名：secret + 排序后 k+v（排除 sign）+ secret，转大写。"""
    raw = "".join(f"{k}{v}" for k, v in sorted(params.items()) if k != "sign")
    return hashlib.md5(f"{secret}{raw}{secret}".encode("utf-8")).hexdigest().upper()


def _sign_tiktok(params: dict, secret: str) -> str:
    """TikTok Shop 开放平台 SHA256 签名：secret + 排序后 k+v（排除 sign）+ secret。"""
    raw = "".join(f"{k}{v}" for k, v in sorted(params.items()) if k != "sign")
    return hashlib.sha256(f"{secret}{raw}{secret}".encode("utf-8")).hexdigest()


def _sign_tiktok_v202309(params: dict, secret: str, path: str,
                         body: dict | None = None) -> str:
    """TikTok Shop v202309 HMAC signature (path + exact JSON body).

    The legacy helper above is retained for existing non-product operations;
    v202309 product reads must include the documented request path and body,
    while excluding ``access_token`` and ``sign`` from query parameters.
    """
    raw_params = "".join(
        f"{key}{params[key]}" for key in sorted(params)
        if key not in {"sign", "access_token"})
    raw = f"{path}{raw_params}"
    if body:
        raw += _json.dumps(body, ensure_ascii=False)
    wrapped = f"{secret}{raw}{secret}".encode("utf-8")
    return hmac.new(secret.encode("utf-8"), wrapped, hashlib.sha256).hexdigest()


def _amazon_offer_price(item: dict):
    """Extract a display price from Catalog Items' optional offers dataset."""
    offers = item.get("offers") or []
    if not isinstance(offers, list):
        raise ConnectorResponseError("Amazon catalog offers are invalid")
    for offer in offers:
        if not isinstance(offer, dict):
            raise ConnectorResponseError("Amazon catalog offer is invalid")
        price = offer.get("price")
        if isinstance(price, dict) and price.get("amount") not in (None, ""):
            return price["amount"]
    return 0


def _amazon_offer_currency(item: dict) -> str:
    for offer in item.get("offers") or []:
        price = offer.get("price") if isinstance(offer, dict) else None
        if isinstance(price, dict) and price.get("currency"):
            return str(price["currency"])
    return ""


# ---------------------------------------------------------------------------
# 结果载体
# ---------------------------------------------------------------------------
@dataclass
class ConnectorResult:
    success: bool
    provider: str
    action: str
    data: dict = field(default_factory=dict)
    error: str = ""


# ---------------------------------------------------------------------------
# 连接器基类
# ---------------------------------------------------------------------------
class ChannelConnector:
    """各平台体系连接器的统一接口。所有方法均为协程，便于真实 IO。"""

    provider: str = "base"
    channel: str = ""
    http_timeout: float = 20.0

    async def publish_product(self, *, db, auth, product_id: str,
                              channel: str = "", langs: list[str] | None = None
                              ) -> ConnectorResult:
        raise NotImplementedError

    async def pull_orders(self, *, db, auth, since=None,
                          limit: int = 50) -> ConnectorResult:
        raise NotImplementedError

    async def pull_products(self, *, db, auth, limit: int = 50,
                            cursor: str | None = None) -> ConnectorResult:
        """Read products from the connected source; never mutates Catalog.

        ``cursor`` is an opaque provider cursor returned in ``next_cursor``.
        Implementations must enforce the tenant/channel boundary before any
        import caller persists these rows.
        """
        raise NotImplementedError

    async def sync_inventory(self, *, db, auth,
                             product_id: str | None = None) -> ConnectorResult:
        raise NotImplementedError

    async def fetch_offers(self, *, db, auth,
                           limit: int = 20) -> ConnectorResult:
        """供货源拉取原始 offer（仅供货源连接器实现）。"""
        raise NotImplementedError

    async def ingest_offers(self, *, db, auth,
                            limit: int = 20) -> ConnectorResult:
        """拉取供货源并创建冻结预览；调用方必须显式 apply 才会写 Catalog。"""
        raise NotImplementedError

    async def health(self, *, db, auth) -> ConnectorResult:
        return ConnectorResult(success=True, provider=self.provider,
                               action="health", data={"channel": self.channel})

    # --- 共享 HTTP 工具：用标准库 urllib 走异步线程，无额外依赖、可被测试 monkeypatch ---
    async def _http_json(self, method: str, url: str, *, params: dict | None = None,
                         json_body: dict | None = None, data: dict | None = None,
                         headers: dict | None = None) -> dict:
        """发起受限 HTTP 请求并返回 JSON。

        Provider failures are raised instead of being converted to an empty
        object (which callers could mistake for a successful mutation).
        Redirects are rejected so credentials never follow an untrusted host.
        """
        _provider_url(url)
        timeout = max(1.0, min(float(getattr(self, "http_timeout", 20.0)), 60.0))

        def _do():
            class _NoRedirect(_ur.HTTPRedirectHandler):
                def redirect_request(self, req, fp, code, msg, headers, newurl):
                    return None

            hdrs = dict(headers or {})
            body = None
            if json_body is not None:
                body = _json.dumps(json_body).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/json")
            elif data is not None:
                body = _up.urlencode(data).encode("utf-8")
                hdrs.setdefault("Content-Type", "application/x-www-form-urlencoded")
            full = url
            if params:
                sep = "&" if "?" in full else "?"
                full = full + sep + _up.urlencode(params)
            req = _ur.Request(full, data=body, method=method.upper(), headers=hdrs)
            try:
                opener = _ur.build_opener(_NoRedirect)
                with opener.open(req, timeout=timeout) as resp:
                    raw = resp.read().decode("utf-8")
            except _ue.HTTPError as e:
                # Do not retain provider response bodies: they may contain
                # access tokens or sensitive order/customer data.
                raise ConnectorHTTPError(
                    f"provider HTTP failure (status={e.code})") from None
            except (_ue.URLError, TimeoutError, OSError) as exc:
                raise ConnectorHTTPError("provider network failure") from None
            try:
                parsed = _json.loads(raw)
            except _json.JSONDecodeError:
                raise ConnectorResponseError("provider returned invalid JSON") from None
            if not isinstance(parsed, dict):
                raise ConnectorResponseError("provider returned a non-object JSON response")
            return parsed

        return await asyncio.to_thread(_do)


class StubConnector(ChannelConnector):
    """Unknown channels fail closed without touching a remote service.

    ``channel`` is deliberately retained instead of using an anonymous generic
    stub.  The ERP API can therefore show the operator that this is an
    unsupported channel, rather than looking like an ordinary connection that
    merely has no recent data.
    """

    provider = "stub"

    def __init__(self, channel: str = ""):
        self.channel = (channel or "").strip().lower()

    def _unavailable(self, action: str) -> ConnectorResult:
        channel = self.channel or "unknown"
        return ConnectorResult(
            False, self.provider, action,
            data={"channel": self.channel, "connector_state": "unavailable",
                  "sync_enabled": False, "registered": False},
            error=f"{channel} 渠道未注册连接器，无法执行 {action}")

    async def publish_product(self, *, db, auth, product_id, channel="",
                              langs=None) -> ConnectorResult:
        return self._unavailable("publish_product")

    async def pull_orders(self, *, db, auth, since=None, limit=50) -> ConnectorResult:
        return self._unavailable("pull_orders")

    async def pull_products(self, *, db, auth, limit=50, cursor=None) -> ConnectorResult:
        return self._unavailable("pull_products")

    async def sync_inventory(self, *, db, auth, product_id=None) -> ConnectorResult:
        return self._unavailable("sync_inventory")

    async def fetch_offers(self, *, db, auth, limit=20) -> ConnectorResult:
        return self._unavailable("fetch_offers")

    async def health(self, *, db, auth) -> ConnectorResult:
        return self._unavailable("health")


class ManualWebhookConnector(ChannelConnector):
    """Explicit service-only connector for supplier follow-up webhooks.

    This is intentionally *not* a marketplace connector.  It is registered so
    a persisted ``manual`` supplier callback is never silently represented by
    ``StubConnector``; product, order and inventory synchronization remain
    unavailable and are blocked by the ERP API.
    """

    provider = "manual_webhook"
    channel = "manual"

    def __init__(self, channel: str = "manual"):
        self.channel = "manual"

    def _service_only(self, action: str) -> ConnectorResult:
        return ConnectorResult(
            False, self.provider, action,
            data={"channel": self.channel, "connector_state": "service_only",
                  "sync_enabled": False, "registered": True},
            error="manual 渠道仅支持供应商跟进回调，不支持商品、订单或库存同步")

    async def publish_product(self, *, db, auth, product_id, channel="",
                              langs=None) -> ConnectorResult:
        return self._service_only("publish_product")

    async def pull_orders(self, *, db, auth, since=None, limit=50) -> ConnectorResult:
        return self._service_only("pull_orders")

    async def pull_products(self, *, db, auth, limit=50, cursor=None) -> ConnectorResult:
        return self._service_only("pull_products")

    async def sync_inventory(self, *, db, auth, product_id=None) -> ConnectorResult:
        return self._service_only("sync_inventory")

    async def fetch_offers(self, *, db, auth, limit=20) -> ConnectorResult:
        return self._service_only("fetch_offers")

    async def health(self, *, db, auth) -> ConnectorResult:
        return ConnectorResult(
            True, self.provider, "health",
            data={"channel": self.channel, "connector_state": "service_only",
                  "sync_enabled": False, "registered": True})


# ---------------------------------------------------------------------------
# 自有 shop 连接器（Catalog / Order owner RPC 双向打通）
# ---------------------------------------------------------------------------
class SelfConnector(ChannelConnector):
    provider = "catalog_order_rpc"
    channel = "self"

    def __init__(self, channel: str = "self"):
        self.channel = channel or "self"

    async def publish_product(self, *, db, auth, product_id, channel="self",
                              langs: list[str] | None = None) -> ConnectorResult:
        """Publish existing Catalog translations without generating substitutes."""
        catalog = CatalogClient()
        p = (await catalog.products_brief([product_id], db=db)).get(product_id)
        if not p or getattr(p, "tenant_id", "") != auth.tenant_id:
            return ConnectorResult(False, self.provider, "publish_product",
                                   error="product not found")
        langs = list(dict.fromkeys(
            str(lang or "").strip() for lang in (langs or ["en"])
        ))
        if not langs or any(not lang for lang in langs):
            return ConnectorResult(False, self.provider, "publish_product",
                                   error="at least one language is required")
        names_out: dict = dict(p.names or {})
        desc_out: dict = dict(p.descriptions or {})
        missing = []
        for lg in langs:
            title = str(names_out.get(lg) or "").strip()
            # ``Product.name`` is the verified default-storefront title, not
            # an invented translation.  It may populate the canonical English
            # entry only; every other requested locale must already be owned
            # by Catalog before this connector can claim a multilingual list.
            if not title and lg.lower() == "en":
                title = str(p.name or "").strip()
                if title:
                    names_out[lg] = title
            if not title:
                missing.append(lg)
        if missing:
            return ConnectorResult(
                False, self.provider, "publish_product",
                error="translation_unavailable:" + ",".join(missing))
        try:
            await catalog.update_product(
                tenant_id=auth.tenant_id, product_id=product_id,
                patch={"names": names_out, "descriptions": desc_out,
                       "active": True}, db=db)
        except Exception as exc:  # Catalog unavailable/validation failed: no fake publish.
            return ConnectorResult(False, self.provider, "publish_product",
                                   error=str(exc))
        listing = await db.scalar(select(ErpChannelListing).where(
            ErpChannelListing.tenant_id == auth.tenant_id,
            ErpChannelListing.product_id == product_id,
            ErpChannelListing.channel == "self"))
        if listing is None:
            listing = ErpChannelListing(tenant_id=auth.tenant_id,
                                        product_id=product_id, channel="self")
            db.add(listing)
        listing.status = "published"
        listing.last_synced_at = _now()
        listing.last_error = ""
        await db.flush()
        return ConnectorResult(
            True, self.provider, "publish_product",
            data={"product_id": product_id, "active": True, "langs": langs,
                  "translation_source": "catalog"})

    async def pull_orders(self, *, db, auth, since=None,
                          limit: int = 50) -> ConnectorResult:
        try:
            orders = await OrderClient().tenant_orders(
                auth.tenant_id, since=since, limit=limit, db=db)
        except Exception as exc:
            return ConnectorResult(False, self.provider, "pull_orders",
                                   error=str(exc))
        return ConnectorResult(True, self.provider, "pull_orders",
                               data={"orders": orders, "count": len(orders)})

    async def sync_inventory(self, *, db, auth,
                             product_id: str | None = None) -> ConnectorResult:
        """Project Catalog's SKU-level inventory into self-channel snapshots.

        Catalog remains the stock authority.  ERP stores an explicitly marked
        read projection in the channel listing so "sync succeeded" means a
        real stock/SKU snapshot was read and persisted, not merely that an
        active flag happened to match.
        """
        catalog = CatalogClient()
        rows: list[dict] = []
        page = 1
        while True:
            result = await catalog.inventory_page(
                auth.tenant_id, page=page, page_size=100,
                include_inactive=True, db=db)
            batch = list(result.get("inventory") or result.get("items") or [])
            rows.extend(row for row in batch if isinstance(row, dict))
            if not result.get("has_more"):
                break
            page += 1
            if page > 10_000:
                return ConnectorResult(False, self.provider, "sync_inventory",
                                       error="catalog inventory pagination exceeded limit")
        if product_id:
            rows = [row for row in rows if row.get("product_id") == product_id]
            if not rows:
                return ConnectorResult(False, self.provider, "sync_inventory",
                                       error="product not found")

        existing_rows = (await db.scalars(select(ErpChannelListing).where(
            ErpChannelListing.tenant_id == auth.tenant_id,
            ErpChannelListing.channel == "self"))).all()
        existing = {row.product_id: row for row in existing_rows}
        observed: set[str] = set()
        created = updated = unchanged = 0
        spu_stock = variant_stock = available_stock = variant_count = 0
        observed_at = _now().isoformat()
        for raw in rows:
            pid = str(raw.get("product_id") or "")
            if not pid:
                continue
            observed.add(pid)
            variants = [{
                "variant_id": str(item.get("variant_id") or ""),
                "sku": str(item.get("sku") or ""),
                "stock": int(item.get("stock") or 0),
                "reserved_stock": int(item.get("reserved_stock") or 0),
                "available_stock": int(item.get("available_stock") or 0),
                "safety_stock": int(item.get("safety_stock") or 0),
                "active": bool(item.get("active")),
            } for item in (raw.get("variants") or []) if isinstance(item, dict)]
            snapshot = {
                "source": "catalog",
                "stock": int(raw.get("stock") or 0),
                "reserved_stock": int(raw.get("reserved_stock") or 0),
                "available_stock": int(raw.get("available_stock") or 0),
                "safety_stock": int(raw.get("safety_stock") or 0),
                "active": bool(raw.get("active")),
                "variants": variants,
            }
            spu_stock += snapshot["stock"]
            available_stock += snapshot["available_stock"]
            variant_stock += sum(item["stock"] for item in variants)
            variant_count += len(variants)
            listing = existing.get(pid)
            if listing is None:
                listing = ErpChannelListing(tenant_id=auth.tenant_id,
                                            product_id=pid, channel="self")
                db.add(listing)
                created += 1
                prior_snapshot = None
            else:
                previous = (listing.metadata_json or {}).get("inventory_snapshot")
                prior_snapshot = ({key: value for key, value in previous.items()
                                   if key != "observed_at"}
                                  if isinstance(previous, dict) else None)
            expected = "published" if snapshot["active"] else "unpublished"
            if listing.status != expected or prior_snapshot != snapshot:
                if listing.product_id in existing:
                    updated += 1
            else:
                unchanged += 1
            listing.status = expected
            listing.last_synced_at = _now()
            listing.last_error = ""
            listing.metadata_json = {
                **(listing.metadata_json or {}),
                "inventory_snapshot": {**snapshot, "observed_at": observed_at},
            }

        missing = 0
        if not product_id:
            for pid, listing in existing.items():
                if pid in observed:
                    continue
                missing += 1
                listing.status = "unpublished"
                listing.last_synced_at = _now()
                listing.last_error = "catalog product no longer exists"
                listing.metadata_json = {
                    **(listing.metadata_json or {}),
                    "inventory_snapshot": {"source": "catalog", "missing": True,
                                           "observed_at": observed_at},
                }
        await db.flush()
        return ConnectorResult(
            True, self.provider, "sync_inventory",
            data={"checked": len(rows), "synced": len(rows) + missing,
                  "created": created, "updated": updated,
                  "unchanged": unchanged, "missing": missing,
                  "spu_stock": spu_stock, "variant_stock": variant_stock,
                  "available_stock": available_stock,
                  "variant_count": variant_count,
                  "source": "catalog_inventory_snapshot"})


# ---------------------------------------------------------------------------
# 1688 / 阿里 供货源连接器（真实抓取门控 + AI 选品入库）
# ---------------------------------------------------------------------------
class Ali1688SupplyConnector(ChannelConnector):
    provider = "1688"
    channel = "1688"

    def __init__(self, channel: str = "1688", *, offer_fetcher=None,
                 test_mode: bool | None = None):
        self.channel = (channel or "1688").strip().lower()
        # ``offer_fetcher`` is deliberately dependency injection, never a
        # production fallback.  It lets tests exercise normalization without
        # making a network call or manufacturing a provider success.
        self._offer_fetcher = offer_fetcher
        if test_mode is None:
            self._test_mode = _test_mode_enabled()
        else:
            # An explicit fixture flag still cannot enable fake provider data
            # in a production process.
            self._test_mode = bool(test_mode) and str(
                getattr(settings, "ENV", "production")).lower() in {
                    "test", "testing", "dev", "development"}

    def _real_enabled(self) -> bool:
        return bool(settings.SUPPLY_1688_APP_KEY and settings.SUPPLY_1688_API_SECRET)

    async def fetch_offers(self, *, db, auth,
                           limit: int = 20) -> ConnectorResult:
        """Fetch offers from a real provider or an explicitly injected fixture."""
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return ConnectorResult(False, self.provider, "fetch_offers",
                                   error="limit must be an integer")
        if limit < 1 or limit > 100:
            return ConnectorResult(False, self.provider, "fetch_offers",
                                   error="limit must be between 1 and 100")
        adapter = get_source_adapter(self.channel)
        if self._offer_fetcher is not None:
            if not self._test_mode:
                return ConnectorResult(
                    False, self.provider, "fetch_offers",
                    data={"offers": [], "channel": self.channel,
                          "injected": False},
                    error="injected offer provider requires explicit test/dev mode")
            try:
                fetched = self._offer_fetcher(limit=limit)
                raw_offers = await fetched if inspect.isawaitable(fetched) else fetched
                if not isinstance(raw_offers, list):
                    raise ConnectorResponseError("injected offer provider returned a non-list")
                offers = self._normalize_offers(adapter, raw_offers[:limit])
                return ConnectorResult(
                    True, self.provider, "fetch_offers",
                    data={"offers": offers, "stub": True, "injected": True,
                          "count": len(offers), "channel": self.channel})
            except Exception as ex:  # noqa: BLE001 - boundary reports safe error
                return ConnectorResult(False, self.provider, "fetch_offers",
                                       error=_safe_error(ex))

        # There is no represented API contract for generic factory/wholesaler
        # channels.  Never route those names to 1688 and claim provider data.
        if self.channel not in {"1688", "alibaba"}:
            if self._test_mode:
                return ConnectorResult(
                    True, self.provider, "fetch_offers",
                    data={"offers": self._fixture_offers(limit, self.channel), "stub": True,
                          "injected": True, "channel": self.channel})
            return ConnectorResult(
                False, self.provider, "fetch_offers",
                error=f"{self.channel} provider contract is not configured")
        if self._real_enabled():
            try:
                raw_offers = await self._fetch_real_1688_offers(limit=limit)
                offers = self._normalize_offers(adapter, raw_offers)
                return ConnectorResult(
                    True, self.provider, "fetch_offers",
                    data={"offers": offers, "stub": False,
                          "count": len(offers), "channel": self.channel})
            except Exception as ex:  # Never turn provider failure into fake data.
                log.warning("%s real fetch failed", self.channel)
                return ConnectorResult(False, self.provider, "fetch_offers",
                                       error=_safe_error(ex))
        if not self._test_mode:
            missing = [name for name in ("SUPPLY_1688_APP_KEY",
                                         "SUPPLY_1688_API_SECRET")
                       if not getattr(settings, name, "")]
            return ConnectorResult(
                False, self.provider, "fetch_offers",
                error=f"{self.channel} 未配置凭据（缺少 {', '.join(missing)}）")
        return ConnectorResult(
            True, self.provider, "fetch_offers",
            data={"offers": self._fixture_offers(limit, self.channel), "stub": True,
                  "injected": True, "channel": self.channel})

    async def pull_products(self, *, db, auth, limit: int = 50,
                            cursor: str | None = None) -> ConnectorResult:
        """Read 1688/Alibaba offers as import rows without Catalog writes."""
        if cursor not in (None, ""):
            return ConnectorResult(False, self.provider, "pull_products",
                                   error="1688 product cursor is not supported")
        result = await self.fetch_offers(db=db, auth=auth, limit=limit)
        if not result.success:
            return ConnectorResult(False, self.provider, "pull_products",
                                   error=result.error,
                                   data={"products": [], "channel": self.channel})
        adapter = get_source_adapter(self.channel)
        try:
            products = [adapter.normalize_product(row)
                        for row in result.data.get("offers", [])]
        except Exception as exc:
            return ConnectorResult(False, self.provider, "pull_products",
                                   error=_safe_error(exc),
                                   data={"products": [], "channel": self.channel})
        return ConnectorResult(True, self.provider, "pull_products",
                               data={"products": products, "count": len(products),
                                     "next_cursor": None,
                                     "channel": self.channel,
                                     "stub": bool(result.data.get("stub"))})

    @staticmethod
    def _normalize_offers(adapter, raw_offers: list[dict]) -> list[dict]:
        normalized: list[dict] = []
        for item in raw_offers:
            if not isinstance(item, dict):
                raise ConnectorResponseError("provider offer is not an object")
            offer = adapter.normalize(item)
            if not offer.get("external_product_id") or not offer.get("title"):
                raise ConnectorResponseError("provider offer is missing its id/title")
            normalized.append(offer)
        return normalized

    @staticmethod
    def _fixture_offers(limit: int, channel: str = "1688") -> list[dict]:
        """Deterministic fixture catalog, reachable only in test mode."""
        offers: list[dict] = []
        # 确定性 mock 目录：12 个差异化品类，供 AI 选品 / 铺货演示
        catalog = [
            ("便携蓝牙音箱", 2990, 1290, 4.8),
            ("无线充电器 15W", 1990, 790, 4.6),
            ("智能手环 运动版", 3990, 1890, 4.7),
            ("迷你便携投影仪", 12990, 6990, 4.5),
            ("声波电动牙刷", 2590, 1090, 4.6),
            ("车载手机支架", 1590, 590, 4.4),
            ("真无线蓝牙耳机", 4590, 2190, 4.7),
            ("桌面收纳整理盒", 1290, 390, 4.3),
            ("宠物自动喂食器", 8990, 4590, 4.5),
            ("便携榨汁杯 USB", 3490, 1590, 4.4),
            ("智能体脂秤", 2490, 990, 4.6),
            ("折叠旅行双肩包", 5990, 2990, 4.7),
        ]
        for i, (title, price, cost, qs) in enumerate(catalog[:limit], start=1):
            offers.append({
                "source_channel": channel,
                "external_product_id": f"{channel}-SKU-{i:04d}",
                "seller_id": f"seller-{i:03d}",
                "title": f"{title}（{channel} 测试供货）",
                "description": "测试用示例商品；不代表真实供应商库存或价格。",
                "currency": "USD",
                "price_cents": price,
                "supplier_cost_cents": cost,
                "shipping_cost_cents": 200,
                "tax_cost_cents": 0,
                "moq": 5,
                "lead_time_days": 7,
                "available_qty": 500,
                "quality_score": qs,
                "category_id": "",
                "images": [],
                "variants": [{
                    "sku": f"{channel}-SKU-{i:04d}-A",
                    "price_cents": price, "stock": 0,
                }],
            })
        return offers

    async def _fetch_real_1688_offers(self, *, limit: int = 20) -> list[dict]:
        """真实 1688/Alibaba 开放平台搜索（system 风格 + MD5 签名）。

        参考：https://open.1688.com/api/ …… ``alibaba.product.search``。
        返回经 adapter.normalize 可直接消费的原始 offer 列表（键名用开放平台字段）。
        """
        app_key = settings.SUPPLY_1688_APP_KEY
        secret = settings.SUPPLY_1688_API_SECRET
        api_name = "alibaba.product.search"
        out: list[dict] = []
        page_size = min(limit, 50)
        seen_ids: set[str] = set()
        max_pages = (limit + page_size - 1) // page_size
        for page_no in range(1, max_pages + 1):
            params: dict[str, str] = {
                "method": api_name,
                "app_key": app_key,
                "timestamp": _now().strftime("%Y-%m-%d %H:%M:%S"),
                "format": "json",
                "v": "2",
                "sign_method": "md5",
                "keywords": "cross border hot sale",
                "pageSize": str(page_size),
                "pageNo": str(page_no),
            }
            if settings.SUPPLY_1688_ACCESS_TOKEN:
                params["session"] = settings.SUPPLY_1688_ACCESS_TOKEN
            params["sign"] = _sign_alibaba(params, secret)
            url = f"{settings.SUPPLY_1688_GATEWAY}/2/{api_name}"
            resp = await self._http_json("POST", url, data=params)
            result = (resp or {}).get("alibaba_product_search_response")
            if not isinstance(result, dict):
                raise ConnectorResponseError("1688 response missing search result")
            returned = result.get("result_to_return")
            if not isinstance(returned, dict):
                raise ConnectorResponseError("1688 response missing result_to_return")
            arr = returned.get("offeringArray")
            if arr is None:
                raise ConnectorResponseError("1688 response missing offeringArray")
            if not isinstance(arr, list):
                raise ConnectorResponseError("1688 offeringArray is not a list")
            page_ids: set[str] = set()
            for o in arr:
                if not isinstance(o, dict):
                    raise ConnectorResponseError("1688 offer is not an object")
                offer_id = str(o.get("id") or o.get("offerId") or "").strip()
                if not offer_id:
                    raise ConnectorResponseError("1688 offer is missing offerId")
                if offer_id in seen_ids:
                    continue
                page_ids.add(offer_id)
                out.append({
                    "offerId": offer_id,
                    "subject": o.get("subject"),
                    "detail": o.get("detail"),
                    "price": o.get("price"),
                    "moq": o.get("moq"),
                    "sellerId": o.get("sellerId") or o.get("memberId"),
                    "image": (o.get("image") or (o.get("imageList") or [None])[0]),
                    "skus": o.get("skuArray") or [],
                })
            seen_ids.update(page_ids)
            total_raw = (returned.get("totalCount") or returned.get("total") or
                         returned.get("total_count") or 0)
            try:
                total = int(total_raw or 0)
            except (TypeError, ValueError):
                total = 0
            if (len(out) >= limit or not arr or not page_ids or
                    (len(arr) < page_size and (not total or len(out) >= total))):
                break
        return out

    async def ingest_offers(self, *, db, auth,
                            limit: int = 20) -> ConnectorResult:
        """拉取 → 冻结导入预览；不触发 Agent 或直接写入 Catalog。"""
        res = await self.fetch_offers(db=db, auth=auth, limit=limit)
        if not res.success:
            return ConnectorResult(False, self.provider, "ingest_offers",
                                   error=res.error,
                                   data={"rows": [], "count": 0,
                                         "channel": self.channel})
        offers = res.data.get("offers", [])
        # Import lazily to avoid the connector <-> data-transfer registration
        # cycle.  The preview is immutable and apply requires its one-time
        # token plus an explicit operation key.
        from MAPstore.services.shop_erp.data_transfer import preview_import_products
        try:
            preview = await preview_import_products(
                db, tenant_id=auth.tenant_id, shop_id=auth.tenant_id,
                source=self.channel, rows=offers, auth=auth,
                operation_key=(
                    f"supplier-preview:{auth.tenant_id}:{self.channel}:"
                    f"{int(time.time() * 1000)}"),
            )
        except Exception as exc:  # do not imply a source import succeeded
            return ConnectorResult(
                False, self.provider, "ingest_offers",
                data={"rows": [], "count": len(offers),
                      "channel": self.channel},
                error=_safe_error(exc),
            )
        return ConnectorResult(
            True, self.provider, "ingest_offers",
            data={"mode": "import_preview", "requires_apply": True,
                  "apply_endpoint": "/v1/erp/data-transfer/import/apply",
                  "count": len(offers), "channel": self.channel,
                  **preview},
        )


# ---------------------------------------------------------------------------
# 外部销售平台连接器——真实 API 门控，未配置即 fail closed
# ---------------------------------------------------------------------------
class ExternalMarketplaceConnector(ChannelConnector):
    """外部销售平台连接器基类：真实 API 调用（受配置凭据门控），未配置即失败。

    子类只需实现 ``_do_publish`` / ``_do_pull_orders`` / ``_do_sync_inventory``
    三个平台专属方法；门控、商品读取、listing 落库、错误包裹统一在此处理。
    """

    provider = "external"
    channel = "external"
    env_required: tuple[str, ...] = ()
    # Server-side create idempotency is explicit for TikTok and inherent in
    # Amazon's stable-SKU PUT.  Temu create has no documented request key, so
    # an ambiguous transport failure is held for reconciliation instead of
    # risking a duplicate create.
    publish_request_idempotent = False

    def __init__(self, channel: str):
        self.channel = channel

    @property
    def enabled(self) -> bool:
        return all(getattr(settings, k, "") for k in self.env_required)

    def _not_configured(self, action: str) -> ConnectorResult:
        missing = [k for k in self.env_required if not getattr(settings, k, "")]
        return ConnectorResult(
            False, self.provider, action,
            error=f"{self.channel} 未配置凭据（缺少 {', '.join(missing)}）")

    @staticmethod
    def _sku_for(p) -> str:
        return (getattr(p, "sku", "") or p.id)

    def _listing_payload(self, p, langs=None) -> dict:
        names = getattr(p, "names", None) or {}
        lang = (langs or ["en"])[0] if langs else "en"
        title = (names.get(lang) if isinstance(names, dict) else None) or p.name
        descs = getattr(p, "descriptions", None) or {}
        desc = (descs.get(lang) if isinstance(descs, dict) else None) or p.description or ""
        return {
            "sku": self._sku_for(p),
            "title": title,
            "description": desc,
            "price_cents": int(getattr(p, "price_cents", 0) or 0),
            "currency": (getattr(p, "currency", "") or "USD"),
            "images": [getattr(p, "image_url", "") or ""]
            if getattr(p, "image_url", "") else [],
        }

    async def _upsert_listing(self, db, auth, product_id, external_id):
        listing = await db.scalar(select(ErpChannelListing).where(
            ErpChannelListing.tenant_id == auth.tenant_id,
            ErpChannelListing.product_id == product_id,
            ErpChannelListing.channel == self.channel))
        if listing is None:
            listing = ErpChannelListing(tenant_id=auth.tenant_id,
                                        product_id=product_id, channel=self.channel)
            db.add(listing)
        listing.status = "published"
        listing.external_id = str(external_id or "")
        listing.last_synced_at = _now()
        listing.last_error = ""
        await db.flush()

    async def _reserve_publish(self, *, tenant_id: str, product_id: str,
                               operation_id: str,
                               payload_hash: str) -> tuple[str, str]:
        """Durably serialize a create-listing side effect in the ERP owner.

        The reservation commits before the network call and the completion is
        committed immediately afterwards.  Therefore a later failure in the
        caller's wider transaction cannot cause a second remote create.
        """
        for attempt in range(2):
            async with session_for(ERP) as owned:
                listing = await owned.scalar(select(ErpChannelListing).where(
                    ErpChannelListing.tenant_id == tenant_id,
                    ErpChannelListing.product_id == product_id,
                    ErpChannelListing.channel == self.channel).with_for_update())
                if listing is not None:
                    meta = dict(listing.metadata_json or {})
                    existing_key = str(meta.get("publish_operation_id") or "")
                    if listing.status == "published":
                        if str(meta.get("publish_payload_hash") or "") != payload_hash:
                            return "payload_conflict", ""
                        return "published", str(listing.external_id or "")
                    if listing.status == "publishing":
                        return "in_flight", ""
                    if listing.status == "reconcile_required":
                        return "reconcile_required", ""
                    if existing_key and existing_key != operation_id:
                        return "conflict", ""
                else:
                    listing = ErpChannelListing(
                        tenant_id=tenant_id, product_id=product_id,
                        channel=self.channel)
                    owned.add(listing)
                listing.status = "publishing"
                listing.last_error = ""
                listing.metadata_json = {
                    **(listing.metadata_json or {}),
                    "publish_operation_id": operation_id,
                    "publish_payload_hash": payload_hash,
                    "publish_started_at": _now().isoformat(),
                    "publish_attempts": int((listing.metadata_json or {}).get(
                        "publish_attempts", 0)) + 1,
                }
                try:
                    await owned.commit()
                    return "reserved", ""
                except IntegrityError:
                    await owned.rollback()
                    if attempt == 0:
                        continue
                    raise
        return "conflict", ""  # pragma: no cover - loop always returns/raises

    async def _complete_publish(self, *, tenant_id: str, product_id: str,
                                operation_id: str, external_id: str) -> None:
        async with session_for(ERP) as owned:
            listing = await owned.scalar(select(ErpChannelListing).where(
                ErpChannelListing.tenant_id == tenant_id,
                ErpChannelListing.product_id == product_id,
                ErpChannelListing.channel == self.channel).with_for_update())
            if listing is None or str((listing.metadata_json or {}).get(
                    "publish_operation_id") or "") != operation_id:
                raise RuntimeError("publish reservation was lost")
            listing.status = "published"
            listing.external_id = str(external_id or "")
            listing.last_synced_at = _now()
            listing.last_error = ""
            listing.metadata_json = {
                **(listing.metadata_json or {}),
                "publish_completed_at": _now().isoformat(),
            }
            await owned.commit()

    async def _fail_publish(self, *, tenant_id: str, product_id: str,
                            operation_id: str, error: str,
                            ambiguous: bool) -> None:
        async with session_for(ERP) as owned:
            listing = await owned.scalar(select(ErpChannelListing).where(
                ErpChannelListing.tenant_id == tenant_id,
                ErpChannelListing.product_id == product_id,
                ErpChannelListing.channel == self.channel).with_for_update())
            if listing is None or str((listing.metadata_json or {}).get(
                    "publish_operation_id") or "") != operation_id:
                return
            listing.status = "reconcile_required" if ambiguous else "failed"
            listing.last_error = _safe_error(error, max_length=2000)
            listing.metadata_json = {
                **(listing.metadata_json or {}),
                "publish_failed_at": _now().isoformat(),
                "publish_failure_ambiguous": ambiguous,
            }
            await owned.commit()

    async def publish_product(self, *, db, auth, product_id, channel="",
                              langs=None) -> ConnectorResult:
        if not self.enabled:
            return self._not_configured("publish_product")
        p = (await CatalogClient().products_brief([product_id], db=db)).get(product_id)
        if not p or getattr(p, "tenant_id", "") != auth.tenant_id:
            return ConnectorResult(False, self.provider, "publish_product",
                                   error="product not found")
        payload = self._listing_payload(p, langs)
        operation_id = _publish_operation_id(
            auth.tenant_id, self.channel, product_id)
        payload_hash = _listing_payload_hash(payload)
        state, external = await self._reserve_publish(
            tenant_id=auth.tenant_id, product_id=product_id,
            operation_id=operation_id, payload_hash=payload_hash)
        if state == "published":
            return ConnectorResult(
                True, self.provider, "publish_product",
                data={"product_id": product_id, "external_id": external,
                      "channel": self.channel, "deduplicated": True,
                      "operation_id": operation_id})
        if state != "reserved":
            errors = {
                "in_flight": "publish already in progress",
                "reconcile_required": (
                    "previous publish result is ambiguous; reconciliation required"),
                "conflict": "publish operation conflict",
                "payload_conflict": (
                    "published payload changed; use an explicit listing update"),
            }
            return ConnectorResult(False, self.provider, "publish_product",
                                   error=errors.get(state, state))
        payload["operation_id"] = operation_id
        try:
            external = await self._do_publish(payload)
        except Exception as ex:
            ambiguous = (not self.publish_request_idempotent and
                         isinstance(ex, (ConnectorHTTPError, _ue.URLError,
                                         TimeoutError, ConnectionError)))
            try:
                await self._fail_publish(
                    tenant_id=auth.tenant_id, product_id=product_id,
                    operation_id=operation_id, error=_safe_error(ex),
                    ambiguous=ambiguous)
            except Exception:  # noqa: BLE001 - preserve platform error
                log.exception("%s publish failure persistence failed", self.channel)
            return ConnectorResult(False, self.provider, "publish_product",
                                   error=f"publish failed: {_safe_error(ex)}")
        try:
            await self._complete_publish(
                tenant_id=auth.tenant_id, product_id=product_id,
                operation_id=operation_id, external_id=external)
        except Exception as ex:
            # A remote create succeeded but local reconciliation did not.  Do
            # not report success or permit an automatic duplicate create.
            log.exception("%s publish completion persistence failed", self.channel)
            try:
                await self._fail_publish(
                    tenant_id=auth.tenant_id, product_id=product_id,
                    operation_id=operation_id, error="completion persistence failed",
                    ambiguous=True)
            except Exception:  # noqa: BLE001
                log.exception("%s publish reconciliation persistence failed",
                              self.channel)
            return ConnectorResult(False, self.provider, "publish_product",
                                   error="publish result requires reconciliation")
        return ConnectorResult(
            True, self.provider, "publish_product",
            data={"product_id": product_id, "external_id": external,
                  "channel": self.channel,
                  "operation_id": operation_id})

    async def _do_publish(self, payload: dict) -> str:
        raise NotImplementedError

    async def pull_orders(self, *, db, auth, since=None,
                          limit: int = 50) -> ConnectorResult:
        if not self.enabled:
            return self._not_configured("pull_orders")
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return ConnectorResult(False, self.provider, "pull_orders",
                                   error="limit must be an integer")
        if limit < 1 or limit > 500:
            return ConnectorResult(False, self.provider, "pull_orders",
                                   error="limit must be between 1 and 500")
        try:
            orders = await self._do_pull_orders(since=since, limit=limit)
        except Exception as ex:
            return ConnectorResult(False, self.provider, "pull_orders",
                                   error=f"pull failed: {_safe_error(ex)}")
        if not isinstance(orders, list):
            return ConnectorResult(False, self.provider, "pull_orders",
                                   error="provider returned an invalid order list")
        return ConnectorResult(
            True, self.provider, "pull_orders",
            data={"orders": orders, "count": len(orders), "channel": self.channel})

    async def _do_pull_orders(self, since=None, limit=50) -> list[dict]:
        raise NotImplementedError

    async def pull_products(self, *, db, auth, limit: int = 50,
                            cursor: str | None = None) -> ConnectorResult:
        if not self.enabled:
            return self._not_configured("pull_products")
        if not getattr(auth, "tenant_id", ""):
            return ConnectorResult(False, self.provider, "pull_products",
                                   error="tenant context is required")
        try:
            limit = int(limit)
        except (TypeError, ValueError):
            return ConnectorResult(False, self.provider, "pull_products",
                                   error="limit must be an integer")
        if limit < 1 or limit > 1000:
            return ConnectorResult(False, self.provider, "pull_products",
                                   error="limit must be between 1 and 1000")
        if cursor is not None and (not isinstance(cursor, str) or len(cursor) > 4096):
            return ConnectorResult(False, self.provider, "pull_products",
                                   error="cursor is invalid")
        try:
            raw = await self._do_pull_products(limit=limit, cursor=cursor)
            if not isinstance(raw, dict):
                raise ConnectorResponseError("provider product result is not an object")
            items = raw.get("items")
            if not isinstance(items, list):
                raise ConnectorResponseError("provider product result is missing items")
            adapter = get_source_adapter(self.channel)
            products = [adapter.normalize_product(item) for item in items]
            next_cursor = raw.get("next_cursor")
            if next_cursor not in (None, "") and (
                    not isinstance(next_cursor, str) or len(next_cursor) > 4096):
                raise ConnectorResponseError("provider product cursor is invalid")
            if cursor and next_cursor == cursor:
                raise ConnectorResponseError("product pagination did not advance")
        except Exception as ex:
            return ConnectorResult(False, self.provider, "pull_products",
                                   error=_safe_error(ex),
                                   data={"products": [], "count": 0,
                                         "channel": self.channel})
        return ConnectorResult(True, self.provider, "pull_products",
                               data={"products": products, "count": len(products),
                                     "next_cursor": next_cursor or None,
                                     "channel": self.channel})

    async def _do_pull_products(self, *, limit: int = 50,
                                cursor: str | None = None) -> dict:
        raise NotImplementedError

    async def sync_inventory(self, *, db, auth,
                             product_id: str | None = None) -> ConnectorResult:
        if not self.enabled:
            return self._not_configured("sync_inventory")
        if product_id:
            ids = [product_id]
        else:
            ids = list((await db.scalars(select(
                ErpChannelListing.product_id).where(
                    ErpChannelListing.tenant_id == auth.tenant_id,
                    ErpChannelListing.channel == self.channel,
                    ErpChannelListing.status == "published"))).all())
        prods = []
        catalog = CatalogClient()
        for offset in range(0, len(ids), 200):
            prods.extend((await catalog.products_brief(
                ids[offset:offset + 200], db=db)).values())
        prods = [p for p in prods
                 if getattr(p, "tenant_id", "") == auth.tenant_id]
        synced: list[dict] = []
        failed: list[dict] = []
        for p in prods:
            try:
                ext = await self._do_sync_inventory(
                    self._sku_for(p), int(getattr(p, "stock", 0) or 0))
                synced.append({"product_id": p.id, "external_id": ext})
            except Exception as ex:
                log.warning("%s sync_inventory failed product=%s",
                            self.channel, p.id)
                failed.append({"product_id": p.id, "error": _safe_error(ex)})
        return ConnectorResult(
            not failed, self.provider, "sync_inventory",
            data={"synced": synced, "failed": failed, "count": len(synced),
                  "channel": self.channel},
            error=(f"{len(failed)} inventory updates failed" if failed else ""))

    async def _do_sync_inventory(self, sku: str, qty: int) -> str:
        raise NotImplementedError


class ShopifyConnector(ExternalMarketplaceConnector):
    """Shopify Admin GraphQL product reader.

    Shopify's official Admin API is a per-store GraphQL endpoint.  The store
    domain is accepted only in the ``*.myshopify.com`` namespace by
    ``_provider_url``; arbitrary domains from tenant configuration are not
    allowed.  Access tokens are process/secret-manager values, never
    ``config_json`` values.
    """

    provider = "shopify_admin_graphql"
    channel = "shopify"

    def __init__(self, channel: str = "shopify"):
        super().__init__(channel)

    @property
    def _store_domain(self) -> str:
        value = (getattr(settings, "SHOPIFY_STORE_DOMAIN", "") or
                 getattr(settings, "SHOPIFY_SHOP_DOMAIN", "") or
                 os.getenv("SHOPIFY_STORE_DOMAIN", "") or
                 os.getenv("SHOPIFY_SHOP_DOMAIN", ""))
        return str(value).strip().lower().rstrip("/")

    @property
    def _access_token(self) -> str:
        return str(getattr(settings, "SHOPIFY_ACCESS_TOKEN", "") or
                   getattr(settings, "SHOPIFY_ADMIN_ACCESS_TOKEN", "") or
                   os.getenv("SHOPIFY_ACCESS_TOKEN", "") or
                   os.getenv("SHOPIFY_ADMIN_ACCESS_TOKEN", "") or "")

    @property
    def enabled(self) -> bool:
        # Do not accept a URL here: only a host is valid and _provider_url is
        # the final SSRF/host check before the request.
        return bool(self._store_domain and self._access_token)

    def _not_configured(self, action: str) -> ConnectorResult:
        missing = []
        if not self._store_domain:
            missing.append("SHOPIFY_STORE_DOMAIN")
        if not self._access_token:
            missing.append("SHOPIFY_ACCESS_TOKEN")
        return ConnectorResult(False, self.provider, action,
                               error=f"shopify 未配置凭据（缺少 {', '.join(missing)}）")

    async def _do_pull_products(self, *, limit: int = 50,
                                cursor: str | None = None) -> dict:
        domain = self._store_domain
        # A host-only value avoids accepting https://userinfo@host or a path.
        if "://" in domain or any(ch in domain for ch in "@/?#"):
            raise ConnectorHTTPError("Shopify store domain is invalid")
        version = str(getattr(settings, "SHOPIFY_API_VERSION", "") or
                     os.getenv("SHOPIFY_API_VERSION", "") or "2026-07").strip()
        if not re.fullmatch(r"\d{4}-\d{2}", version):
            raise ConnectorResponseError("Shopify API version is invalid")
        query = """
        query GetProducts($first: Int!, $after: String) {
          products(first: $first, after: $after) {
            nodes {
              id title descriptionHtml productType onlineStoreUrl
              images(first: 250) { nodes { url } }
              variants(first: 250) {
                nodes { id sku title price selectedOptions { name value } }
              }
            }
            pageInfo { hasNextPage endCursor }
          }
        }
        """
        payload = await self._http_json(
            "POST", f"https://{domain}/admin/api/{version}/graphql.json",
            json_body={"query": query, "variables": {
                "first": min(limit, 250), "after": cursor or None}},
            headers={"X-Shopify-Access-Token": self._access_token,
                     "Accept": "application/json"})
        if payload.get("errors"):
            raise ConnectorResponseError("Shopify GraphQL returned errors")
        data = payload.get("data")
        products = data.get("products") if isinstance(data, dict) else None
        if not isinstance(products, dict) or not isinstance(products.get("nodes"), list):
            raise ConnectorResponseError("Shopify response missing data.products.nodes")
        page_info = products.get("pageInfo")
        if not isinstance(page_info, dict) or not isinstance(page_info.get("hasNextPage"), bool):
            raise ConnectorResponseError("Shopify response missing products.pageInfo")
        items = []
        for product in products["nodes"]:
            if not isinstance(product, dict):
                raise ConnectorResponseError("Shopify product is not an object")
            image_nodes = (product.get("images") or {}).get("nodes")
            variant_nodes = (product.get("variants") or {}).get("nodes")
            if not isinstance(image_nodes, list) or not isinstance(variant_nodes, list):
                raise ConnectorResponseError("Shopify product media/variants shape is invalid")
            items.append({
                "external_id": product.get("id"), "name": product.get("title"),
                "description": product.get("descriptionHtml", ""),
                "images": [img.get("url") for img in image_nodes
                            if isinstance(img, dict)],
                "variants": variant_nodes, "price": ((variant_nodes[0] or {}).get("price", 0)
                                                        if variant_nodes else 0),
                "currency": "USD", "category": product.get("productType", ""),
                "source_url": product.get("onlineStoreUrl", ""),
            })
        next_cursor = page_info.get("endCursor") if page_info.get("hasNextPage") else None
        if next_cursor is not None and not isinstance(next_cursor, str):
            raise ConnectorResponseError("Shopify pageInfo.endCursor is invalid")
        return {"items": items, "next_cursor": next_cursor}


class AmazonConnector(ExternalMarketplaceConnector):
    """Amazon SP-API 连接器：LWA 换取 access token，再调 Selling Partner API。"""

    provider = "amazon_sp_api"
    channel = "amazon"
    env_required = ("AMAZON_CLIENT_ID", "AMAZON_CLIENT_SECRET",
                    "AMAZON_REFRESH_TOKEN", "AMAZON_MARKETPLACE_ID")
    publish_request_idempotent = True

    def __init__(self, channel: str = "amazon"):
        super().__init__(channel)

    def _region_host(self) -> str:
        region = (settings.AMAZON_SP_API_REGION or "").lower().strip()
        try:
            return {
            "na": "sellingpartnerapi-na.amazon.com",
            "eu": "sellingpartnerapi-eu.amazon.com",
            "fe": "sellingpartnerapi-fe.amazon.com",
            }[region]
        except KeyError:
            raise ConnectorResponseError("unsupported Amazon SP-API region") from None

    async def _lwa_token(self) -> str:
        if (getattr(self, "_lwa", "") and
                time.monotonic() < getattr(self, "_lwa_expires_at", 0.0)):
            return self._lwa
        resp = await self._http_json(
            "POST", "https://api.amazon.com/auth/o2/token",
            data={"grant_type": "refresh_token",
                  "refresh_token": settings.AMAZON_REFRESH_TOKEN,
                  "client_id": settings.AMAZON_CLIENT_ID,
                  "client_secret": settings.AMAZON_CLIENT_SECRET})
        tok = (resp or {}).get("access_token") or ""
        if not isinstance(tok, str) or not tok.strip():
            raise ConnectorResponseError("Amazon LWA response missing access_token")
        self._lwa = tok
        # Leave a safety margin before the provider's advertised expiry.
        expires = int((resp or {}).get("expires_in") or 3600)
        self._lwa_expires_at = time.monotonic() + max(1, min(expires, 86400)) - 30
        return tok

    async def _do_publish(self, payload: dict) -> str:
        token = await self._lwa_token()
        sku = _up.quote(str(payload["sku"]), safe="")
        url = (f"https://{self._region_host()}/listings/2021-08-01/items/"
               f"{sku}?marketplaceIds={_up.quote(settings.AMAZON_MARKETPLACE_ID, safe='')}")
        body = {
            "productType": "PRODUCT",
            "patches": [
                {"op": "replace", "path": "/attributes/title",
                 "value": [{"value": payload["title"]}]},
                {"op": "replace", "path": "/attributes/description",
                 "value": [{"value": payload["description"]}]},
                {"op": "replace", "path": "/attributes/list_price",
                 "value": [{"currencyCode": payload["currency"],
                            "amount": round(payload["price_cents"] / 100, 2)}]},
            ],
        }
        resp = await self._http_json("PUT", url, json_body=body,
                                     headers={"x-amz-access-token": token,
                                              "Accept": "application/json"})
        errs = (resp or {}).get("errors")
        if errs:
            raise RuntimeError("Amazon provider rejected listing")
        remote_sku = (resp or {}).get("sku")
        if not isinstance(remote_sku, str) or not remote_sku.strip():
            raise ConnectorResponseError("Amazon listing response missing sku")
        return remote_sku

    async def _do_pull_products(self, *, limit: int = 50,
                                cursor: str | None = None) -> dict:
        seller_id = str(getattr(settings, "AMAZON_SELLER_ID", "") or
                        os.getenv("AMAZON_SELLER_ID", "")).strip()
        if not seller_id:
            # Catalog Items search is a public-catalog discovery API and
            # cannot enumerate a seller's inventory.  Seller listings must
            # use searchListingsItems with an explicit sellerId.
            raise ConnectorResponseError("Amazon product read requires AMAZON_SELLER_ID")
        token = await self._lwa_token()
        params = {
            "marketplaceIds": settings.AMAZON_MARKETPLACE_ID,
            "includedData": "summaries,attributes,offers,fulfillmentAvailability,productTypes",
            "pageSize": str(min(limit, 20)),
        }
        if cursor:
            params["pageToken"] = cursor
        resp = await self._http_json(
            "GET", f"https://{self._region_host()}/listings/2021-08-01/items/{_up.quote(seller_id, safe='')}",
            params=params, headers={"x-amz-access-token": token,
                                    "Accept": "application/json"})
        items = resp.get("items")
        if not isinstance(items, list):
            raise ConnectorResponseError("Amazon catalog response missing items")
        out = []
        for item in items:
            if not isinstance(item, dict):
                raise ConnectorResponseError("Amazon catalog item is not an object")
            sku = item.get("sku")
            summaries = item.get("summaries")
            if not isinstance(sku, str) or not sku.strip() or not isinstance(summaries, list):
                raise ConnectorResponseError("Amazon listing item is missing sku/summaries")
            summary = summaries[0] if summaries else {}
            if not isinstance(summary, dict):
                raise ConnectorResponseError("Amazon listing summary is invalid")
            type_rows = item.get("productTypes") or []
            if not isinstance(type_rows, list):
                raise ConnectorResponseError("Amazon catalog productTypes are invalid")
            category = ""
            if type_rows:
                if not isinstance(type_rows[0], dict):
                    raise ConnectorResponseError("Amazon catalog productType is invalid")
                category = type_rows[0].get("displayName") or type_rows[0].get("productType") or ""
            out.append({
                "external_id": sku,
                "name": summary.get("itemName") or summary.get("brandName") or sku,
                "description": "",
                "images": [],
                "variants": [],
                "price": _amazon_offer_price(item),
                "currency": _amazon_offer_currency(item) or "USD",
                "category": category,
                "source_url": (f"https://www.amazon.com/dp/{_up.quote(str(summary.get('asin')), safe='')}"
                                if summary.get("asin") else ""),
                "certifications": [],
            })
        return {"items": out, "next_cursor": resp.get("pagination", {}).get("nextToken")
                if isinstance(resp.get("pagination"), dict) else None}

    async def _do_pull_orders(self, since=None, limit=50) -> list[dict]:
        token = await self._lwa_token()
        orders: list[dict] = []
        next_token = ""
        seen_tokens: set[str] = set()
        while len(orders) < limit:
            params = {"MarketplaceIds": settings.AMAZON_MARKETPLACE_ID,
                      "MaxResults": str(min(limit - len(orders), 100))}
            if next_token:
                params = {"NextToken": next_token}
            elif since is not None:
                params["CreatedAfter"] = since.strftime("%Y-%m-%dT%H:%M:%SZ")
            resp = await self._http_json(
                "GET", f"https://{self._region_host()}/orders/v0/orders",
                params=params, headers={"x-amz-access-token": token})
            payload = (resp or {}).get("payload")
            if not isinstance(payload, dict):
                raise ConnectorResponseError("Amazon orders response missing payload")
            arr = payload.get("Orders")
            if arr is None or not isinstance(arr, list):
                raise ConnectorResponseError("Amazon orders response missing Orders")
            for o in arr:
                if not isinstance(o, dict) or not o.get("AmazonOrderId"):
                    raise ConnectorResponseError(
                        "Amazon orders response contains an invalid order")
                orders.append({"order_id": o.get("AmazonOrderId"),
                               "status": o.get("OrderStatus"),
                               "total": (o.get("OrderTotal") or {}).get("Amount", 0),
                               "currency": (o.get("OrderTotal") or {}).get("CurrencyCode", ""),
                               "purchased_at": o.get("PurchaseDate")})
            next_token = str(payload.get("NextToken") or "")
            if not next_token or not arr:
                break
            if next_token in seen_tokens:
                raise ConnectorResponseError(
                    "Amazon orders pagination did not advance")
            seen_tokens.add(next_token)
        return orders[:limit]

    async def _do_sync_inventory(self, sku: str, qty: int) -> str:
        token = await self._lwa_token()
        encoded_sku = _up.quote(str(sku), safe="")
        url = (f"https://{self._region_host()}/listings/2021-08-01/items/{encoded_sku}"
               f"?marketplaceIds={_up.quote(settings.AMAZON_MARKETPLACE_ID, safe='')}")
        body = {"productType": "PRODUCT",
                "patches": [{"op": "replace",
                             "path": "/attributes/fulfillable_quantity",
                             "value": [{"value": qty}]}]}
        resp = await self._http_json("PATCH", url, json_body=body,
                                     headers={"x-amz-access-token": token})
        errs = (resp or {}).get("errors")
        if errs:
            raise RuntimeError("Amazon provider rejected inventory update")
        if not isinstance(resp, dict):
            raise ConnectorResponseError("Amazon inventory response is invalid")
        return sku


class TemuConnector(ExternalMarketplaceConnector):
    """Temu 开放平台连接器：MD5 签名 + access_token。"""

    provider = "temu_open_api"
    channel = "temu"
    env_required = ("TEMU_APP_KEY", "TEMU_APP_SECRET", "TEMU_ACCESS_TOKEN")
    api_version = "202309"

    def __init__(self, channel: str = "temu"):
        super().__init__(channel)

    async def _temu_call(self, api_name: str, data: dict) -> dict:
        params = {
            "app_key": settings.TEMU_APP_KEY,
            "timestamp": str(int(_now().timestamp())),
            "access_token": settings.TEMU_ACCESS_TOKEN,
            "type": api_name,
        }
        params.update(data)
        params["sign"] = _sign_temu(params, settings.TEMU_APP_SECRET)
        resp = await self._http_json(
            "POST",
            # Temu Partner Platform's documented router endpoint.  The
            # region host can be selected per deployment; default GLOBAL is
            # explicit rather than silently guessing a seller region.
            f"https://{getattr(settings, 'TEMU_API_HOST', '') or os.getenv('TEMU_API_HOST', '') or 'openapi-b-global.temu.com'}/openapi/router",
            json_body=params)
        error_code = (resp or {}).get("error_code", (resp or {}).get("errorCode"))
        if error_code not in (None, 0, "0", ""):
            raise RuntimeError("Temu provider rejected request")
        if (resp or {}).get("success") is False:
            raise RuntimeError("Temu provider rejected request")
        result = (resp or {}).get("result", {})
        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise ConnectorResponseError("Temu response result is not an object")
        return result

    async def _do_pull_products(self, *, limit: int = 50,
                                cursor: str | None = None) -> dict:
        # Official Partner Platform operation: bg.local.goods.list.query.
        # The cursor is intentionally local/opaque; provider page numbers are
        # not exposed to callers as mutable state.
        page = 1
        if cursor:
            match = re.fullmatch(r"page:(\d+)", cursor)
            if not match or int(match.group(1)) < 1:
                raise ConnectorResponseError("Temu product cursor is invalid")
            page = int(match.group(1))
        result = await self._temu_call("bg.local.goods.list.query", {
            "goodsStatusFilterType": 1,
            "pageNo": page,
            "pageSize": min(limit, 100),
        })
        rows = result.get("goodsList") or result.get("productList")
        if not isinstance(rows, list):
            raise ConnectorResponseError("Temu product response missing goodsList")
        items = []
        for row in rows:
            if not isinstance(row, dict):
                raise ConnectorResponseError("Temu product is not an object")
            images = row.get("images") or row.get("imageList") or (
                [row.get("thumbUrl")] if row.get("thumbUrl") else [])
            if isinstance(images, list):
                images = [img.get("url") if isinstance(img, dict) else img
                          for img in images]
            price = row.get("retailPrice") or row.get("listPrice") or row.get("price", 0)
            currency = row.get("currency")
            if not currency and isinstance(price, dict):
                currency = price.get("currency") or price.get("currencyCode")
            items.append({
                "external_id": row.get("goodsId") or row.get("goods_id"),
                "name": row.get("goodsName") or row.get("goods_name"),
                "description": row.get("goodsDesc") or row.get("goods_desc", ""),
                "images": images,
                "variants": row.get("skuList") or row.get("skus") or [],
                "price": price,
                "currency": currency or "USD",
                "category": row.get("catId") or row.get("category", ""),
                "source_url": row.get("sourceUrl") or "",
                "certifications": row.get("certifications") or [],
            })
        has_more = result.get("hasMore", result.get("has_more", False))
        if isinstance(has_more, str):
            has_more = has_more.lower() in {"1", "true", "yes"}
        next_page = result.get("nextPage") or result.get("next_page")
        if has_more and next_page in (None, ""):
            next_page = page + 1
        if has_more:
            if isinstance(next_page, bool):
                raise ConnectorResponseError("Temu product next page is invalid")
            try:
                next_page = int(next_page)
            except (TypeError, ValueError):
                raise ConnectorResponseError("Temu product next page is invalid") from None
            if next_page < 1:
                raise ConnectorResponseError("Temu product next page is invalid")
        next_cursor = f"page:{next_page}" if has_more and next_page != page else None
        return {"items": items, "next_cursor": next_cursor}

    async def _do_publish(self, payload: dict) -> str:
        data = await self._temu_call("bg.product.create", {
            "goods_name": payload["title"],
            "goods_desc": payload["description"],
            "sale_price": payload["price_cents"],
            "currency": payload["currency"],
            "skc_list": [{"out_sku_id": payload["sku"],
                          "sku_price": payload["price_cents"]}],
        })
        goods_id = data.get("goods_id")
        if not isinstance(goods_id, (str, int)) or not str(goods_id).strip():
            raise ConnectorResponseError("Temu create response missing goods_id")
        return str(goods_id)

    async def _do_pull_orders(self, since=None, limit=50) -> list[dict]:
        orders: list[dict] = []
        page = 1
        seen_pages: set[int] = set()
        while len(orders) < limit:
            if page in seen_pages:
                raise ConnectorResponseError("Temu orders pagination did not advance")
            seen_pages.add(page)
            data = await self._temu_call("bg.order.list.get",
                                         {"page_no": page,
                                          "page_size": min(limit - len(orders), 100),
                                          "order_status": 0})
            arr = data.get("order_list")
            if arr is None or not isinstance(arr, list):
                raise ConnectorResponseError("Temu orders response missing order_list")
            for o in arr:
                if not isinstance(o, dict) or not o.get("order_sn"):
                    raise ConnectorResponseError(
                        "Temu orders response contains an invalid order")
                orders.append({"order_id": o.get("order_sn"),
                               "status": o.get("order_status_desc"),
                               "total": o.get("pay_amount"),
                               "currency": o.get("currency"),
                               "purchased_at": o.get("created_time")})
            next_page = data.get("next_page") or data.get("nextPage")
            has_more = data.get("has_more", data.get("hasMore", False))
            if isinstance(has_more, str):
                has_more = has_more.strip().lower() in {"1", "true", "yes"}
            try:
                next_page_number = int(next_page) if next_page not in (None, "") else 0
            except (TypeError, ValueError):
                raise ConnectorResponseError("Temu orders pagination token is invalid")
            if next_page_number in (0, page) and not has_more:
                break
            if next_page_number in (0, page):
                page += 1
            else:
                page = next_page_number
            if not arr:
                break
        return orders[:limit]

    async def _do_sync_inventory(self, sku: str, qty: int) -> str:
        await self._temu_call("bg.stock.update",
                              {"out_sku_id": sku, "stock_num": qty})
        return sku


class TikTokConnector(ExternalMarketplaceConnector):
    """TikTok Shop 开放平台连接器：SHA256 签名 + access_token。"""

    provider = "tiktok_shop"
    channel = "tiktok"
    env_required = ("TIKTOK_SHOP_APP_KEY", "TIKTOK_SHOP_APP_SECRET",
                    "TIKTOK_SHOP_ACCESS_TOKEN")
    publish_request_idempotent = True
    api_version = "202312"

    def __init__(self, channel: str = "tiktok"):
        super().__init__(channel)

    async def _tiktok_call(self, api_path: str, data: dict,
                           method: str = "POST") -> dict:
        params = {
            "app_key": settings.TIKTOK_SHOP_APP_KEY,
            "timestamp": str(int(_now().timestamp())),
            "access_token": settings.TIKTOK_SHOP_ACCESS_TOKEN,
        }
        if settings.TIKTOK_SHOP_SHOP_ID:
            params["shop_id"] = settings.TIKTOK_SHOP_SHOP_ID
        params.update(data)
        params["sign"] = _sign_tiktok(params, settings.TIKTOK_SHOP_APP_SECRET)
        resp = await self._http_json(
            method,
            f"https://open-api.tiktokshop.com/api/{self.api_version}/{api_path}",
            params=params, json_body=data if method == "POST" else None)
        code = (resp or {}).get("code")
        if code not in (0, None, "0", ""):
            raise RuntimeError("TikTok Shop provider rejected request")
        result = (resp or {}).get("data", {})
        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise ConnectorResponseError("TikTok response data is not an object")
        return result

    async def _do_publish(self, payload: dict) -> str:
        data = await self._tiktok_call("product/create", {
            "idempotency_key": payload["operation_id"],
            "title": payload["title"],
            "description": payload["description"],
            "price": payload["price_cents"],
            "currency": payload["currency"],
            "skus": [{"outer_sku_id": payload["sku"],
                      "price": payload["price_cents"]}],
        })
        product_id = data.get("product_id")
        if not isinstance(product_id, (str, int)) or not str(product_id).strip():
            raise ConnectorResponseError("TikTok create response missing product_id")
        return str(product_id)

    async def _do_pull_products(self, *, limit: int = 50,
                                cursor: str | None = None) -> dict:
        # Official v202309 endpoint: POST /product/202309/products/search.
        # ``shop_cipher`` is mandatory for cross-border shops and is kept in
        # the secret/connection mechanism rather than emitted in row data.
        shop_cipher = str(getattr(settings, "TIKTOK_SHOP_CIPHER", "") or
                          os.getenv("TIKTOK_SHOP_CIPHER", "") or "")
        if not shop_cipher:
            raise ConnectorResponseError("TikTok Shop product read requires shop_cipher")
        request = {"page_size": min(limit, 100),
                   "return_draft_version": False,
                   "shop_cipher": shop_cipher}
        if cursor:
            request["page_token"] = cursor
        params = {"app_key": settings.TIKTOK_SHOP_APP_KEY,
                  "timestamp": str(int(_now().timestamp())),
                  "shop_cipher": shop_cipher}
        params.update({k: v for k, v in request.items() if k != "shop_cipher"})
        path = "/product/202309/products/search"
        body = {k: v for k, v in request.items() if k != "shop_cipher"}
        params["sign"] = _sign_tiktok_v202309(
            params, settings.TIKTOK_SHOP_APP_SECRET, path, body)
        resp = await self._http_json(
            "POST", f"https://open-api.tiktokglobalshop.com{path}",
            params=params, json_body=body,
            headers={"x-tts-access-token": settings.TIKTOK_SHOP_ACCESS_TOKEN,
                     "Accept": "application/json"})
        code = resp.get("code")
        if code not in (0, None, "0", ""):
            raise ConnectorResponseError("TikTok Shop product search was rejected")
        data = resp.get("data")
        if not isinstance(data, dict) or not isinstance(data.get("products"), list):
            raise ConnectorResponseError("TikTok Shop response missing data.products")
        items = []
        for product in data["products"]:
            if not isinstance(product, dict):
                raise ConnectorResponseError("TikTok Shop product is not an object")
            images = product.get("main_images") or product.get("images") or []
            if isinstance(images, list):
                images = [image.get("url") if isinstance(image, dict) else image
                          for image in images]
            items.append({
                "external_id": product.get("id") or product.get("product_id"),
                "name": product.get("title"),
                "description": product.get("description", ""),
                "images": images,
                "variants": product.get("skus") or [],
                "price": product.get("price", 0),
                "currency": product.get("currency") or "USD",
                "category": product.get("category_id") or "",
                "source_url": product.get("detail_link") or "",
                "certifications": product.get("certifications") or [],
            })
        next_cursor = data.get("next_page_token") or data.get("nextPageToken")
        if next_cursor is not None and not isinstance(next_cursor, str):
            raise ConnectorResponseError("TikTok Shop page token is invalid")
        return {"items": items, "next_cursor": next_cursor}

    async def _do_pull_orders(self, since=None, limit=50) -> list[dict]:
        orders: list[dict] = []
        page_token = ""
        while len(orders) < limit:
            request = {"page_size": min(limit - len(orders), 100)}
            if page_token:
                request["page_token"] = page_token
            data = await self._tiktok_call("order/list", request)
            arr = data.get("orders")
            if arr is None or not isinstance(arr, list):
                raise ConnectorResponseError("TikTok orders response missing orders")
            for o in arr:
                if not isinstance(o, dict) or not o.get("order_id"):
                    raise ConnectorResponseError(
                        "TikTok orders response contains an invalid order")
                orders.append({"order_id": o.get("order_id"),
                               "status": o.get("order_status"),
                               "total": o.get("total_amount"),
                               "currency": o.get("currency"),
                               "purchased_at": o.get("create_time")})
            next_page = data.get("next_page_token") or data.get("nextPageToken")
            if not next_page or not arr:
                break
            next_page = str(next_page)
            if next_page == page_token:
                raise ConnectorResponseError("TikTok orders pagination did not advance")
            page_token = next_page
        return orders[:limit]

    async def _do_sync_inventory(self, sku: str, qty: int) -> str:
        await self._tiktok_call("product/stock/update",
                                {"skus": [{"outer_sku_id": sku, "stock": qty}]})
        return sku


# ---------------------------------------------------------------------------
# 注册表
# ---------------------------------------------------------------------------
_REGISTRY: dict[str, type[ChannelConnector]] = {
    "self": SelfConnector,
    # A manual supplier callback is a service-only integration.  Register it
    # explicitly so it cannot be mistaken for an unknown marketplace channel.
    "manual": ManualWebhookConnector,
    "1688": Ali1688SupplyConnector,
    "alibaba": Ali1688SupplyConnector,
    "factory": Ali1688SupplyConnector,
    "wholesaler": Ali1688SupplyConnector,
    "shopify": ShopifyConnector,
    "amazon": AmazonConnector,
    "temu": TemuConnector,
    "tiktok": TikTokConnector,
}


def get_connector(channel: str) -> ChannelConnector:
    """按渠道名返回连接器实例；未知渠道返回 fail-closed StubConnector。"""
    ch = (channel or "").strip().lower()
    cls = _REGISTRY.get(ch)
    return cls(channel=ch) if cls else StubConnector(channel=ch)


def channel_kind(channel: str) -> str:
    """返回渠道类别：supply/self/external/service/other。"""
    ch = (channel or "").strip().lower()
    if ch in _SUPPLY_CHANNELS:
        return "supply"
    if ch == "self":
        return "self"
    if ch == "manual":
        return "service"
    if ch in _EXTERNAL_CHANNELS:
        return "external"
    return "other"


def connector_channels(*, include_service: bool = False) -> tuple[str, ...]:
    """Return channels that may be displayed as commerce integrations.

    The manual supplier callback is intentionally omitted from the default
    list: it only appears when an existing callback record needs to be shown,
    because it cannot sync a marketplace catalog, orders or stock.
    """
    channels = tuple(sorted(_REGISTRY))
    if include_service:
        return channels
    return tuple(channel for channel in channels if channel_kind(channel) != "service")


def connector_runtime_status(channel: str) -> dict[str, Any]:
    """Describe the locally configured connector without making network I/O.

    ``ready`` only means that this process has a registered connector and the
    minimum runtime credentials.  It is *not* proof that a tenant has
    connected the provider or that a remote synchronization succeeded; the API
    adds that state from ``ErpChannelConnection``.
    """
    ch = (channel or "").strip().lower()
    connector = get_connector(ch)
    kind = channel_kind(ch)
    base = {
        "channel": ch,
        "kind": kind,
        "provider": connector.provider,
        "registered": not isinstance(connector, StubConnector),
    }
    if isinstance(connector, StubConnector):
        return {
            **base,
            "availability": "unavailable",
            "sync_enabled": False,
            "reason": f"{ch or 'unknown'} 渠道未注册连接器",
        }
    if isinstance(connector, ManualWebhookConnector):
        return {
            **base,
            "availability": "service_only",
            "sync_enabled": False,
            "reason": "仅支持供应商跟进回调，不支持商品、订单或库存同步",
        }
    if kind == "self":
        return {
            **base,
            "availability": "ready",
            "sync_enabled": True,
            "reason": "由 Catalog/Order owner RPC 提供",
        }
    if isinstance(connector, Ali1688SupplyConnector):
        if ch not in {"1688", "alibaba"}:
            return {
                **base,
                "availability": "unavailable",
                "sync_enabled": False,
                "reason": f"{ch} 尚无真实供货源 API 合约",
            }
        if connector._test_mode:
            return {
                **base,
                "availability": "ready",
                "sync_enabled": True,
                "reason": "显式测试模式；生产环境不会使用测试供货数据",
            }
        if not connector._real_enabled():
            missing = [name for name in ("SUPPLY_1688_APP_KEY",
                                         "SUPPLY_1688_API_SECRET")
                       if not getattr(settings, name, "")]
            return {
                **base,
                "availability": "not_configured",
                "sync_enabled": False,
                "reason": f"{ch} 未配置凭据（缺少 {', '.join(missing)}）",
            }
        return {**base, "availability": "ready", "sync_enabled": True,
                "reason": "运行时凭据已就绪，仍需完成商户连接并同步验证"}
    if isinstance(connector, ExternalMarketplaceConnector):
        if not connector.enabled:
            missing = [name for name in connector.env_required
                       if not getattr(settings, name, "")]
            return {
                **base,
                "availability": "not_configured",
                "sync_enabled": False,
                "reason": f"{ch} 未配置凭据（缺少 {', '.join(missing)}）",
            }
        return {**base, "availability": "ready", "sync_enabled": True,
                "reason": "运行时凭据已就绪，仍需完成商户连接并同步验证"}
    # Future registered connectors must opt in to a known readiness contract;
    # do not silently make them syncable merely because they exist in a map.
    return {
        **base,
        "availability": "unavailable",
        "sync_enabled": False,
        "reason": f"{ch or 'unknown'} 连接器缺少可验证的运行时状态",
    }
