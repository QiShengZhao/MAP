"""渠道连接器框架：统一对接『各个平台体系』（自有 shop + 1688/阿里供货源 + 外部销售平台）。

设计原则（与 payout_gateway 一致，桩先行、安全可扩展）：
- 默认/未知渠道走 ``StubConnector``：不触网并 fail closed，不伪报成功。
- ``self`` 渠道走 ``SelfConnector``：通过 Catalog/Order owner RPC 双向打通自有商城
  （商品上架+多语文案 / 订单回流 / 库存一致性核对）。
- ``1688``/``alibaba``/``factory``/``wholesaler`` 供货源走 ``Ali1688SupplyConnector``：
  凭据齐全时发起真实 1688/Alibaba 开放平台抓取并经 ``_1688Adapter`` normalize；
  未配置或真实请求失败均 fail closed。确定性 fixture 仅在显式测试模式或注入
  ``offer_fetcher`` 时可用；``ingest_offers`` 复用 ``start_source_import`` 完成
  「供货源拉取 → AI 选品入库（带人工审批闸）」闭环。
- ``amazon``/``temu``/``tiktok`` 外部销售平台走 ``ExternalMarketplaceConnector`` 子类：
  各自凭据齐全时按平台签名规范发起真实 API 调用（刊登/拉单/库存同步），否则
  fail closed（不出单、不触网）。

拿到真实凭据后，框架与 ``get_connector()`` 注册表无需改动；真实分支集中在各
Connector 的 ``_do_*`` / ``_fetch_real_*`` 方法，HTTP 层统一走 ``_http_json``。
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json as _json
import logging
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime
from types import SimpleNamespace
from typing import Any

import urllib.error as _ue
import urllib.parse as _up
import urllib.request as _ur
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from app.config import settings
from app.infra.db import session_for
from app.infra.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpAgentAction, ErpAgentApproval, ErpChannelListing
from app.infra.service_client import CatalogClient, OrderClient
from MAPstore.services.shop_erp import erp_ai
from MAPstore.services.shop_erp.agent_runtime import start_source_import
from MAPstore.services.shop_erp.source_adapters import get_source_adapter

log = logging.getLogger("shop.erp.connectors")

# Provider endpoints are intentionally fixed.  The only configurable endpoint
# is the 1688 gateway, which is constrained to the provider-owned hosts below;
# this prevents a tenant/configuration typo from turning an ERP sync into SSRF.
_ALLOWED_PROVIDER_HOSTS = {
    "api.amazon.com",
    "sellingpartnerapi-na.amazon.com",
    "sellingpartnerapi-eu.amazon.com",
    "sellingpartnerapi-fe.amazon.com",
    "open-api.temu.com",
    "open-api.tiktokshop.com",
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
            "TIKTOK_SHOP_ACCESS_TOKEN", "TIKTOK_SHOP_SHOP_ID"):
        value = str(getattr(settings, key, "") or "")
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
    if host not in hosts:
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
_EXTERNAL_CHANNELS = {"amazon", "temu", "tiktok"}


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

    async def sync_inventory(self, *, db, auth,
                             product_id: str | None = None) -> ConnectorResult:
        raise NotImplementedError

    async def fetch_offers(self, *, db, auth,
                           limit: int = 20) -> ConnectorResult:
        """供货源拉取原始 offer（仅供货源连接器实现）。"""
        raise NotImplementedError

    async def ingest_offers(self, *, db, auth,
                            limit: int = 20) -> ConnectorResult:
        """拉取 → AI 选品入库（仅供货源连接器实现）。"""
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
    """Unknown channels fail closed without touching a remote service."""

    provider = "stub"

    async def publish_product(self, *, db, auth, product_id, channel="",
                              langs=None) -> ConnectorResult:
        return ConnectorResult(False, self.provider, "publish_product",
                               error="channel connector is not configured")

    async def pull_orders(self, *, db, auth, since=None, limit=50) -> ConnectorResult:
        return ConnectorResult(False, self.provider, "pull_orders",
                               error="channel connector is not configured")

    async def sync_inventory(self, *, db, auth, product_id=None) -> ConnectorResult:
        return ConnectorResult(False, self.provider, "sync_inventory",
                               error="channel connector is not configured")

    async def fetch_offers(self, *, db, auth, limit=20) -> ConnectorResult:
        return ConnectorResult(False, self.provider, "fetch_offers",
                               error="channel connector is not configured")

    async def health(self, *, db, auth) -> ConnectorResult:
        return ConnectorResult(False, self.provider, "health",
                               error="channel connector is not configured")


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
        """生成多语 listing，并由 Catalog owner 原子写回商品主档。"""
        catalog = CatalogClient()
        p = (await catalog.products_brief([product_id], db=db)).get(product_id)
        if not p or getattr(p, "tenant_id", "") != auth.tenant_id:
            return ConnectorResult(False, self.provider, "publish_product",
                                   error="product not found")
        langs = langs or ["en"]
        cat_name = ""
        if p.category_id:
            # Category names are catalog-owned; listing generation accepts the
            # snapshot without opening a catalog ORM session.
            cat_name = ""
        names_out: dict = dict(p.names or {})
        desc_out: dict = dict(p.descriptions or {})
        for lg in langs:
            ai = await erp_ai.generate_listing_text(
                auth.tenant_id, db, p.name, cat_name,
                {"price": p.price_cents, "stock": p.stock}, lang=lg)
            title = (ai.get("title") if ai and ai.get("title") else p.name)
            names_out[lg] = title
            if ai and ai.get("bullets"):
                desc_out[lg] = "\n".join(f"• {b}" for b in ai["bullets"])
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
            data={"product_id": product_id, "active": True, "langs": langs})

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
        """从 Catalog owner 读取库存/上架状态并对齐 ERP 渠道投影。"""
        catalog = CatalogClient()
        if product_id:
            prods = list((await catalog.products_brief(
                [product_id], db=db)).values())
        else:
            prods = []
            page = 1
            while True:
                result = await catalog.list_products(
                    tenant_id=auth.tenant_id, page=page, page_size=100, db=db)
                rows = list(result.get("products", []))
                prods.extend(SimpleNamespace(**row) for row in rows)
                if not rows or len(prods) >= int(result.get("total", 0)):
                    break
                page += 1
        prods = [p for p in prods
                 if getattr(p, "tenant_id", "") == auth.tenant_id]
        synced = 0
        for p in prods:
            listing = await db.scalar(select(ErpChannelListing).where(
                ErpChannelListing.tenant_id == auth.tenant_id,
                ErpChannelListing.product_id == p.id,
                ErpChannelListing.channel == "self"))
            expected = "published" if p.active else "unpublished"
            if listing and listing.status != expected:
                listing.status = expected
                synced += 1
        await db.flush()
        return ConnectorResult(
            True, self.provider, "sync_inventory",
            data={"checked": len(prods), "synced": synced})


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
        """拉取 → 逐条 AI 选品入库（复用 start_source_import，自带人工审批闸）。"""
        res = await self.fetch_offers(db=db, auth=auth, limit=limit)
        if not res.success:
            return ConnectorResult(False, self.provider, "ingest_offers",
                                   error=res.error,
                                   data={"runs": [], "count": 0,
                                         "channel": self.channel})
        offers = res.data.get("offers", [])
        runs: list[dict] = []
        for off in offers:
            try:
                out = await start_source_import(db, auth, off)
                runs.append({
                    "external_product_id": off["external_product_id"],
                    "status": out.get("status"), "run_id": out.get("run_id"),
                })
            except Exception as ex:  # 单条失败不影响其余
                log.warning("ingest offer failed channel=%s", self.channel)
                runs.append({
                    "external_product_id": off.get("external_product_id"),
                    "error": _safe_error(ex),
                })
        failures = [run for run in runs if run.get("error")]
        return ConnectorResult(
            not failures, self.provider, "ingest_offers",
            data={"runs": runs, "count": len(runs), "channel": self.channel},
            error=(f"{len(failures)} offer imports failed" if failures else ""))


# ---------------------------------------------------------------------------
# 外部销售平台连接器（Amazon / Temu / TikTok）—— 真实 API 门控，未配置即 fail closed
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
            "timestamp": str(int(_now().timestamp() * 1000)),
            "access_token": settings.TEMU_ACCESS_TOKEN,
            "type": api_name,
        }
        params.update(data)
        params["sign"] = _sign_temu(params, settings.TEMU_APP_SECRET)
        resp = await self._http_json(
            "POST",
            f"https://open-api.temu.com/api/{self.api_version}/{api_name}",
            json_body=params)
        error_code = (resp or {}).get("error_code")
        if error_code not in (None, 0, "0", ""):
            raise RuntimeError("Temu provider rejected request")
        result = (resp or {}).get("result", {})
        if result is None:
            result = {}
        if not isinstance(result, dict):
            raise ConnectorResponseError("Temu response result is not an object")
        return result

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
    "1688": Ali1688SupplyConnector,
    "alibaba": Ali1688SupplyConnector,
    "factory": Ali1688SupplyConnector,
    "wholesaler": Ali1688SupplyConnector,
    "amazon": AmazonConnector,
    "temu": TemuConnector,
    "tiktok": TikTokConnector,
}


def get_connector(channel: str) -> ChannelConnector:
    """按渠道名返回连接器实例；未知渠道返回 fail-closed StubConnector。"""
    ch = (channel or "").strip().lower()
    cls = _REGISTRY.get(ch)
    return cls(channel=ch) if cls else StubConnector()


def channel_kind(channel: str) -> str:
    """返回渠道类别：supply（供货源）/ self（自有）/ external（外部销售平台）/ other。"""
    ch = (channel or "").strip().lower()
    if ch in _SUPPLY_CHANNELS:
        return "supply"
    if ch == "self":
        return "self"
    if ch in _EXTERNAL_CHANNELS:
        return "external"
    return "other"
