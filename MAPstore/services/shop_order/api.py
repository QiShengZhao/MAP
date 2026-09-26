"""跨境商城买家侧 API：商品浏览、运费试算、下单、订单与轨迹查询。

平台自营单商家模式：商品与运费分区挂在平台租户（slug=platform）下，
订单归属买家租户；买家只能看到自己的订单。
支持单商品直购与购物车多商品合并下单（多行仅限 Stripe 渠道实体商品）。"""
from __future__ import annotations
import base64
import hashlib
import hmac
import json
import logging
import random
import secrets
import time
from datetime import datetime
from urllib.parse import urlsplit

from fastapi import (APIRouter, Depends, Header, HTTPException, Query, Request,
                     Response)
from pydantic import BaseModel, Field
from sqlalchemy import case, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError

from MAPstore.runtime.auth import AuthContext, get_auth, get_auth_optional
from thor_platform.config import settings
from MAPstore.backend.platform_services import shop_mail
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent, BuyerAddress, Order, OrderItem, RefundRequest, ShippingZone, Shipment, ShipmentItem, ReturnRequest, ShopAnalyticsConsentReceipt, ShopCoupon, ShopFunnelEvent, ShopSession, TaxRule, TrackingEvent
from MAPstore.backend.domain.e4_apac import PaymentMethod
from thor_platform.db import (get_db_for, session_for, set_service_context,
                          set_tenant_context)
from MAPstore.core.db_bindings import ORDER
from thor_platform.object_storage import object_storage
from thor.platform.infra.service_client import catalog_client, platform_client
from thor.security.hardening import rate_limit
from thor.platform.infra.trace import get_trace_id
from thor_platform.observability.shop_t15_signals import (
    emit_persisted_t15_exception,
)
from MAPstore.services.shop_common import ensure_platform_shop, resolve_shop_id
from MAPstore.services.shop_order import order_statemachine as osm
from MAPstore.services.shop_order.commerce_signal import (
    CommerceSignalError, build_commerce_signal,
)
from MAPstore.services.content_attribution import verify_content_attribution_token
from MAPstore.services.shop_order.promo_engine import PromoLine, apply_promos
from MAPstore.backend.domain.order_event_models import OrderDomainEvent
from MAPstore.backend.domain.order_models import CheckoutSaga

# 本服务只连自己的逻辑库；跨库数据一律走 RPC，不再直接 select 别人的表
get_db = get_db_for(ORDER)


def _queue_order_event(db, *, tenant_id: str, event_type: str,
                       idempotency_key: str, payload: dict,
                       aggregate_id: str, aggregate_type: str = "order") -> None:
    """Persist a domain event in the same ORDER transaction as its mutation."""
    from thor.platform.infra.trace import get_trace_id
    db.add(OrderDomainEvent(
        tenant_id=tenant_id,
        event_type=event_type,
        idempotency_key=idempotency_key,
        aggregate_type=aggregate_type,
        aggregate_id=aggregate_id,
        payload=payload,
        trace_id=get_trace_id(),
    ))

log = logging.getLogger("api.shop")
router = APIRouter(prefix="/v1/shop", tags=["shop"])


async def _emit_quote_signal(db, kind: str, *, tenant_id: str = "",
                             merchant_id: str = "") -> None:
    request_id = get_trace_id()
    await emit_persisted_t15_exception(
        db, kind, request_id=request_id, correlation_id=request_id,
        tenant_id=tenant_id, merchant_id=merchant_id,
        source_db=ORDER, trusted_tenant_id=tenant_id)

ADDRESS_FIELDS = ("name", "phone", "country", "state", "city", "line1", "zip")

# 转化漏斗事件白名单：前端只能上报这些，避免任意字符串污染 overview
FUNNEL_EVENTS = frozenset({
    "product_view", "add_to_cart", "begin_checkout",
    "payment_redirect", "payment_fail",
})

# 统一埋点白名单：漏斗事件 + 买家前台额外行为（旧漏斗表只写前者）
# search_click：搜索结果点击，回填 shop_search_queries.clicked_product_id（C0）
ANALYTICS_EVENTS = frozenset({
    "page_view", "search", "search_click", "product_view", "add_to_cart",
    "begin_checkout", "payment_redirect", "payment_fail", "compare",
    "return_reason",
})


class CheckoutTrackItem(BaseModel):
    product_id: str = Field(min_length=1, max_length=36)
    variant_id: str = Field(default="", max_length=64)
    content_source_token: str = Field(default="", max_length=2048)


class FunnelTrackIn(BaseModel):
    event: str = Field(min_length=1, max_length=32)
    session_id: str = Field(default="", max_length=64)
    product_id: str = Field(default="", max_length=36)
    product_ids: list[str] = Field(default_factory=list, max_length=50)
    checkout_items: list[CheckoutTrackItem] = Field(default_factory=list,
                                                    max_length=50)
    order_id: str = Field(default="", max_length=36)
    analytics_redirect_token: str = Field(default="", max_length=1024)
    content_source_token: str = Field(default="", max_length=2048)
    path: str = Field(default="", max_length=255)
    meta: dict = Field(default_factory=dict)
    # 二期批次 A · N1：归因字段（均可选，前端能拿到什么传什么）
    utm_source: str = Field(default="", max_length=128)
    utm_medium: str = Field(default="", max_length=128)
    utm_campaign: str = Field(default="", max_length=128)
    referrer: str = Field(default="", max_length=512)
    device: str = Field(default="", max_length=16)
    country: str = Field(default="", max_length=2)
    placement: str = Field(default="", max_length=64)
    variant_id: str = Field(default="", max_length=64)
    # Compatibility input only. The Order-owned receipt, never this client
    # claim, decides whether optional browser events can persist.
    consent: str | None = Field(default=None, max_length=24)
    idempotency_key: str = Field(default="", max_length=128)
    context: dict = Field(default_factory=dict)


class AnalyticsConsentIn(BaseModel):
    consent: str = Field(pattern="^(granted|denied)$")


ANALYTICS_CONSENT_COOKIE = "shop_analytics_consent"
ANALYTICS_CONSENT_POLICY_VERSION = "shop-analytics-v1"
MERCHANT_ATTRIBUTED_EVENT_VERSION = "shopfront:merchant-consent-v2"
ANALYTICS_REDIRECT_PURPOSE = "payment_redirect"
ANALYTICS_REDIRECT_TTL_SECONDS = 300


def _analytics_consent_token(request: Request) -> str:
    token = request.cookies.get(ANALYTICS_CONSENT_COOKIE, "")
    return token if 32 <= len(token) <= 128 else ""


def _analytics_consent_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def _analytics_consent_response(status: str) -> dict:
    return {"consent": status if status in {"granted", "denied"} else "unknown",
            "policy_version": ANALYTICS_CONSENT_POLICY_VERSION}


def _require_trusted_analytics_origin(request: Request) -> None:
    """Accept only configured public origins, never the internal proxy host."""
    origin = (request.headers.get("origin") or "").strip().rstrip("/")
    parsed = urlsplit(origin)
    allowed = {
        value.strip().rstrip("/") for value in settings.CORS_ORIGINS
        if value.strip() != "*" and urlsplit(value.strip()).scheme in {"http", "https"}
        and urlsplit(value.strip()).netloc and urlsplit(value.strip()).path in {"", "/"}
    }
    if (not origin or parsed.scheme not in {"http", "https"}
            or parsed.path not in {"", "/"} or parsed.query or parsed.fragment
            or origin not in allowed):
        raise HTTPException(403, "analytics consent write requires a trusted public origin")


async def _analytics_consent_receipt(db, request: Request, *, lock: bool):
    token = _analytics_consent_token(request)
    if not token:
        return None
    stmt = select(ShopAnalyticsConsentReceipt).where(
        ShopAnalyticsConsentReceipt.token_hash == _analytics_consent_hash(token))
    if lock:
        stmt = stmt.with_for_update()
    return await db.scalar(stmt)


def _redirect_tracking_idempotency_key(order: Order) -> str:
    digest = hashlib.sha256(
        (order.checkout_idempotency_key or order.id).encode("utf-8")).hexdigest()
    return f"shopfront:payment_redirect:{digest[:32]}"


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _analytics_redirect_proof(order: Order) -> tuple[str, str]:
    """Issue a short-lived capability for one analytics redirect event only."""
    secret = str(getattr(settings, "JWT_SECRET", "") or "")
    if not secret or not order.id or not order.seller_tenant_id or not order.checkout_url:
        return "", ""
    key = _redirect_tracking_idempotency_key(order)
    claims = {
        "v": 1, "purpose": ANALYTICS_REDIRECT_PURPOSE, "order_id": order.id,
        "seller_tenant_id": order.seller_tenant_id, "idempotency_key": key,
        "exp": int(time.time()) + ANALYTICS_REDIRECT_TTL_SECONDS,
    }
    encoded = _b64url(json.dumps(
        claims, sort_keys=True, separators=(",", ":")).encode("utf-8"))
    signature = hmac.new(secret.encode("utf-8"),
                         b"shop-analytics-redirect-v1." + encoded.encode("ascii"),
                         hashlib.sha256).digest()
    return f"{encoded}.{_b64url(signature)}", key


def _verified_analytics_redirect_claims(token: str) -> dict | None:
    secret = str(getattr(settings, "JWT_SECRET", "") or "")
    if not secret or not token or len(token) > 1024:
        return None
    try:
        encoded, signature = token.split(".", 1)
        expected = hmac.new(secret.encode("utf-8"),
                            b"shop-analytics-redirect-v1." + encoded.encode("ascii"),
                            hashlib.sha256).digest()
        if not hmac.compare_digest(expected, _b64url_decode(signature)):
            return None
        claims = json.loads(_b64url_decode(encoded))
    except (ValueError, UnicodeError, json.JSONDecodeError):
        return None
    if (not isinstance(claims, dict) or claims.get("v") != 1
            or claims.get("purpose") != ANALYTICS_REDIRECT_PURPOSE
            or not isinstance(claims.get("order_id"), str)
            or not isinstance(claims.get("seller_tenant_id"), str)
            or not isinstance(claims.get("idempotency_key"), str)):
        return None
    try:
        expires_at = int(claims.get("exp", 0))
    except (TypeError, ValueError):
        return None
    return claims if expires_at >= int(time.time()) else None


def _canonical_checkout_items(req: FunnelTrackIn) -> list[dict[str, str]]:
    """Normalize a begin_checkout product/variant set before it is signed."""
    raw_items = [{"product_id": item.product_id, "variant_id": item.variant_id,
                  "content_source_token": item.content_source_token}
                 for item in req.checkout_items]
    if not raw_items:
        raw_items = [{"product_id": product_id, "variant_id": "",
                      "content_source_token": ""}
                     for product_id in req.product_ids]
    items = {(str(item.get("product_id") or "").strip(),
              str(item.get("variant_id") or "").strip(),
              str(item.get("content_source_token") or "").strip())
             for item in raw_items}
    if (not items or len(items) > 50
            or any(not product_id or len(product_id) > 36 or len(variant_id) > 64
                   or len(content_source_token) > 2048
                   for product_id, variant_id, content_source_token in items)):
        return []
    supplied_products = {str(product_id or "").strip() for product_id in req.product_ids}
    item_products = {product_id for product_id, _, _ in items}
    if supplied_products and supplied_products != item_products:
        return []
    return [{"product_id": product_id, "variant_id": variant_id,
             **({"content_source_token": content_source_token}
                if content_source_token else {})}
            for product_id, variant_id, content_source_token in sorted(items)]


async def _active_seller_for_products(db, product_ids: list[str], *,
                                      checkout_items: list[dict[str, str]] | None = None) -> str:
    ids = list(dict.fromkeys((product_id or "").strip() for product_id in product_ids))
    if not ids or len(ids) > 50 or any(not product_id or len(product_id) > 36 for product_id in ids):
        return ""
    try:
        products = await catalog_client.products_brief(ids, db=db)
        if len(products) != len(ids):
            return ""
        if any(products.get(product_id) is None
               or not bool(getattr(products.get(product_id), "active", False))
               for product_id in ids):
            return ""
        seller_ids = {str(getattr(products[product_id], "tenant_id", "") or "")
                      for product_id in ids}
        if len(seller_ids) != 1 or not next(iter(seller_ids), ""):
            return ""
        if checkout_items and any(item["variant_id"] for item in checkout_items):
            variants = await catalog_client.variants_brief(ids, db=db)
            for item in checkout_items:
                variant_id = item["variant_id"]
                if not variant_id:
                    continue
                match = next((variant for variant in variants.get(item["product_id"], [])
                              if getattr(variant, "id", "") == variant_id
                              and bool(getattr(variant, "active", False))), None)
                if match is None:
                    return ""
        seller_tenant_id = next(iter(seller_ids))
        shop = await platform_client.seller_shop_by_tenant(seller_tenant_id, db=db)
    except HTTPException as exc:
        raise HTTPException(503, "merchant analytics attribution unavailable") from exc
    except Exception as exc:  # noqa: BLE001 - malformed authority reply is fail-closed
        raise HTTPException(503, "merchant analytics attribution unavailable") from exc
    if (not isinstance(shop, dict) or not shop.get("exists")
            or shop.get("tenant_id") != seller_tenant_id
            or shop.get("status") != "active"):
        return ""
    return seller_tenant_id


async def _seller_for_payment_redirect(db, req: FunnelTrackIn) -> str:
    claims = _verified_analytics_redirect_claims(req.analytics_redirect_token)
    if (claims is None or req.order_id != claims["order_id"]
            or req.idempotency_key != claims["idempotency_key"]):
        return ""
    postgres = bool(db.bind and db.bind.dialect.name == "postgresql")
    previous_service = ""
    if postgres:
        previous_service = str(await db.scalar(
            text("SELECT current_setting('app.is_service', true)")) or "")
    try:
        if postgres:
            await set_service_context(db)
        order = await db.scalar(select(Order).where(Order.id == req.order_id))
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(503, "merchant analytics order verification unavailable") from exc
    finally:
        if postgres:
            await db.execute(text("SELECT set_config('app.is_service', :value, false)"),
                             {"value": previous_service})
    if (order is None or not order.checkout_url
            or order.seller_tenant_id != claims["seller_tenant_id"]):
        return ""
    return order.seller_tenant_id


async def _merchant_attribution_for_event(db, req: FunnelTrackIn) -> str | None:
    """Resolve only browser event classes with a server authority."""
    if req.event == "payment_redirect":
        return await _seller_for_payment_redirect(db, req)
    if req.event not in {"product_view", "add_to_cart", "begin_checkout"}:
        return None
    if req.event == "begin_checkout":
        checkout_items = _canonical_checkout_items(req)
        return await _active_seller_for_products(
            db, [item["product_id"] for item in checkout_items],
            checkout_items=checkout_items)
    return await _active_seller_for_products(db, [req.product_id])


def _content_source_id(token: str, *, seller_tenant_id: str,
                       product_id: str, variant_id: str = "",
                       require_variant: bool = False) -> str:
    claims = verify_content_attribution_token(
        token, str(getattr(settings, "JWT_SECRET", "") or ""))
    if not claims or claims.get("merchant_tenant_id") != seller_tenant_id:
        return ""
    if claims.get("product_id") != product_id:
        return ""
    claimed_variant = str(claims.get("variant_id") or "")
    if require_variant and claimed_variant != variant_id:
        return ""
    if variant_id and claimed_variant and claimed_variant != variant_id:
        return ""
    return str(claims.get("source_id") or "")


async def _checkout_marketing_attribution(db, request: Request, req: CreateOrderIn,
                                          seller_tenant_id: str,
                                          lines: list[tuple[object, object, int]]) -> tuple[str, str]:
    """Capture only an already verified, consented source before order creation."""
    receipt = await _analytics_consent_receipt(db, request, lock=False)
    session_id = (req.session_id or "").strip()[:64]
    if receipt is None or receipt.status != "granted" or not session_id:
        return "", ""
    platform_id = await platform_tenant_id(db)
    postgres = bool(db.bind and db.bind.dialect.name == "postgresql")
    previous_tenant = ""
    if postgres:
        previous_tenant = str(await db.scalar(
            text("SELECT current_setting('app.tenant_id', true)")) or "")
        await set_tenant_context(db, platform_id)
    try:
        events = list((await db.scalars(select(AnalyticsEvent).where(
            AnalyticsEvent.tenant_id == platform_id,
            AnalyticsEvent.seller_tenant_id == seller_tenant_id,
            AnalyticsEvent.session_id == session_id,
            AnalyticsEvent.source == "shopfront",
            AnalyticsEvent.source_version == MERCHANT_ATTRIBUTED_EVENT_VERSION,
            AnalyticsEvent.consent == "granted",
            AnalyticsEvent.event.in_(("product_view", "add_to_cart", "begin_checkout")),
        ).order_by(AnalyticsEvent.created_at.desc()).limit(100))).all())
    finally:
        if postgres:
            await set_tenant_context(db, previous_tenant)
    wanted = {(product.id, getattr(variant, "id", "") if variant is not None else "")
              for product, variant, _ in lines}
    sources: set[str] = set()
    for event in events:
        meta = event.meta if isinstance(event.meta, dict) else {}
        direct = str(meta.get("product_id") or "")
        if direct and str(meta.get("content_source_id") or ""):
            if any(product_id == direct and (not variant_id or not claimed_variant
                                              or variant_id == claimed_variant)
                   for product_id, variant_id in wanted
                   for claimed_variant in [str(meta.get("variant_id") or "")]):
                sources.add(str(meta["content_source_id"]))
        for item in meta.get("checkout_items") or []:
            if not isinstance(item, dict) or not item.get("content_source_id"):
                continue
            pair = (str(item.get("product_id") or ""), str(item.get("variant_id") or ""))
            if pair in wanted or (pair[0], "") in wanted:
                sources.add(str(item["content_source_id"]))
    return session_id, (next(iter(sources)) if len(sources) == 1 else "")


def _set_analytics_consent_cookie(response: Response, token: str) -> None:
    response.set_cookie(
        key=ANALYTICS_CONSENT_COOKIE, value=token, httponly=True,
        secure=bool(settings.SECURE_COOKIES), samesite="strict", path="/")


@router.get("/analytics-consent")
async def get_analytics_consent(request: Request, db=Depends(get_db)):
    receipt = await _analytics_consent_receipt(db, request, lock=False)
    return _analytics_consent_response(receipt.status if receipt else "unknown")


@router.post("/analytics-consent")
async def set_analytics_consent(body: AnalyticsConsentIn, request: Request,
                                response: Response, db=Depends(get_db)):
    """Grant, refuse, or withdraw optional analytics under a fresh credential."""
    _require_trusted_analytics_origin(request)
    existing = await _analytics_consent_receipt(db, request, lock=True)
    changed_at = datetime.utcnow()
    if existing is not None:
        # Rotation and withdrawal both permanently invalidate the old token.
        existing.status = "denied"
        existing.revoked_at = changed_at
        existing.updated_at = changed_at
    token = secrets.token_urlsafe(32)
    db.add(ShopAnalyticsConsentReceipt(
        token_hash=_analytics_consent_hash(token), status=body.consent,
        policy_version=ANALYTICS_CONSENT_POLICY_VERSION,
        revoked_at=changed_at if body.consent == "denied" else None))
    await db.commit()
    _set_analytics_consent_cookie(response, token)
    return _analytics_consent_response(body.consent)


# 边缘代理注入的国家头，按可信度排序。这些由 CDN/平台在入口写入，前端改不了。
_COUNTRY_HEADERS = ("cf-ipcountry", "x-vercel-ip-country",
                    "x-appengine-country", "x-geo-country")


def _client_country(request: Request, claimed: str) -> str:
    """归因国家：边缘头优先，前端上报只在无头时兜底。

    前端上报的 country 来自 JS 时区/语言猜测，买家换个浏览器设置就变，
    而市场维度的转化结论要按它分组——所以只要边缘代理给了国家头就以头为准。
    CF 对未知来源返回 ``XX``、对 Tor 返回 ``T1``，都不是真国家，要当没有。
    """
    for h in _COUNTRY_HEADERS:
        v = (request.headers.get(h) or "").strip().upper()
        if len(v) == 2 and v.isalpha() and v not in ("XX", "T1"):
            return v
    v = (claimed or "").strip().upper()
    return v if len(v) == 2 and v.isalpha() else ""


def _client_device(request: Request, claimed: str) -> str:
    """归因设备：UA 优先，前端上报只在无 UA 时兜底。

    移动端与桌面端的转化率差一个量级，这个维度错了整个漏斗分析都会被带偏。
    平板归 ``tablet`` 而非 ``mobile``：屏幕尺寸决定了它的转化行为更接近桌面。
    """
    ua = (request.headers.get("user-agent") or "").lower()
    if ua:
        if "ipad" in ua or ("android" in ua and "mobile" not in ua):
            return "tablet"
        if any(k in ua for k in ("mobi", "iphone", "ipod", "android")):
            return "mobile"
        return "desktop"
    v = (claimed or "").strip().lower()
    return v if v in ("mobile", "tablet", "desktop") else ""


def _client_locale(request: Request) -> str:
    """Accept-Language 的首选语言标签，如 ``de-DE``。20 语种商城要按语言看漏斗。"""
    headers = getattr(request, "headers", {})
    raw = (headers.get("accept-language") or "").split(",")[0]
    tag = raw.split(";")[0].strip()
    return tag[:16] if all(c.isalnum() or c == "-" for c in tag) else ""


async def _touch_shop_session(db, tenant_id: str, session_id: str,
                              req: "FunnelTrackIn", country: str,
                              device: str, locale: str) -> None:
    """会话级归因聚合：首次触点写死，末次触点只被**新的有归因的事件**改写。

    ``last_*`` 不是「最后一个事件的 utm」——站内翻页带不上 utm，若无条件覆盖，
    末次触点会被一次普通浏览抹成空，正好丢掉它要记的那件事。所以只有本次事件
    真的带了 utm 才滚动末次触点（见 ShopSession 类注释的首末次分离）。

    失败不影响主埋点写入（会话聚合是分析用途，不能拖垮转化漏斗记录本身）。
    """
    if not session_id:
        return
    try:
        existing = await db.scalar(select(ShopSession).where(
            ShopSession.tenant_id == tenant_id,
            ShopSession.session_id == session_id))
        has_utm = bool(req.utm_source or req.utm_medium or req.utm_campaign)
        if existing:
            existing.last_seen_at = datetime.utcnow()
            if has_utm:
                existing.last_utm_source = req.utm_source[:64]
                existing.last_utm_medium = req.utm_medium[:64]
                existing.last_utm_campaign = req.utm_campaign[:128]
        else:
            db.add(ShopSession(
                tenant_id=tenant_id, session_id=session_id,
                first_utm_source=req.utm_source[:64],
                first_utm_medium=req.utm_medium[:64],
                first_utm_campaign=req.utm_campaign[:128],
                last_utm_source=req.utm_source[:64],
                last_utm_medium=req.utm_medium[:64],
                last_utm_campaign=req.utm_campaign[:128],
                landing_path=(req.path or "")[:255],
                referrer=req.referrer, device=device, country=country,
                locale=locale))
    except Exception:  # noqa: BLE001 —— 会话聚合失败不阻断埋点主流程
        log.warning("shop session upsert failed tenant=%s session=%s",
                   tenant_id, session_id, exc_info=True)


async def _commit_signal(db, signal) -> bool:
    """Commit once, resolving the keyed insert race at the authority.

    Returns ``False`` for an identical replay.  A reused key with another
    fingerprint is a client conflict; unkeyed legacy events retain their
    historical commit behavior.
    """
    try:
        await db.commit()
        return True
    except IntegrityError:
        if not signal.idempotency_key:
            raise
        await db.rollback()
        existing = await db.scalar(select(AnalyticsEvent).where(
            AnalyticsEvent.tenant_id == signal.tenant_id,
            AnalyticsEvent.idempotency_key == signal.idempotency_key))
        if existing is not None and existing.signal_fingerprint == signal.fingerprint:
            return False
        if existing is not None:
            raise HTTPException(409, "idempotency key reused with different signal")
        raise


@router.post("/track", status_code=204)
async def track_funnel(req: FunnelTrackIn, request: Request,
                       db=Depends(get_db)):
    """商城转化漏斗埋点（免登录）。

    与物流 tracking_events 无关——那是承运商轨迹；这里只记前端关键节点。
    """
    await rate_limit(request, "120/minute", "funnel")
    if req.event not in ANALYTICS_EVENTS:
        raise HTTPException(400, f"unknown event: {req.event}")
    # Hold this row until _commit_signal() commits. A concurrent withdrawal
    # serializes before or after the event; it cannot authorize a later write.
    receipt = await _analytics_consent_receipt(db, request, lock=True)
    if receipt is None or receipt.status != "granted":
        # Unknown/denied is a deliberate fail-closed no-op. A client claim of
        # `consent: granted` cannot create or override a server receipt.
        return Response(status_code=204)
    meta = req.meta if isinstance(req.meta, dict) else {}
    if len(meta) > 20:
        raise HTTPException(400, "meta too large")
    ptid = await platform_tenant_id(db)
    # Public storefront sessions enter the Order DB with an empty RLS tenant.
    # The platform tenant is resolved over RPC, so bind that returned authority
    # before inserting analytics/session rows or PostgreSQL will reject them.
    await set_tenant_context(db, ptid)
    session_id = (req.session_id or "")[:64]
    signal_meta = dict(meta)
    # Seller attribution is server-only and must not survive under aliases.
    for key in ("seller", "seller_tenant_id", "merchant_tenant_id"):
        signal_meta.pop(key, None)
    if req.event == "begin_checkout":
        # This client-provided meta is overwritten only after Catalog has
        # verified the canonical product/variant collection below.
        signal_meta.pop("product_ids", None)
        signal_meta.pop("checkout_items", None)
    if req.product_id:
        # The top-level Pydantic field is the authoritative validated value;
        # a same-named meta key must not be allowed to shadow it.
        signal_meta["product_id"] = req.product_id
    if req.variant_id:
        signal_meta["variant_id"] = req.variant_id
    if req.order_id:
        signal_meta["order_id"] = req.order_id
    seller_tenant_id = await _merchant_attribution_for_event(db, req)
    if req.event in {"product_view", "add_to_cart", "begin_checkout", "payment_redirect"} and not seller_tenant_id:
        return Response(status_code=204)
    if req.event in {"product_view", "add_to_cart"} and req.content_source_token:
        content_source_id = _content_source_id(
            req.content_source_token, seller_tenant_id=seller_tenant_id,
            product_id=req.product_id, variant_id=req.variant_id,
            require_variant=req.event == "add_to_cart")
        if content_source_id:
            signal_meta["content_source_id"] = content_source_id
    if req.event == "begin_checkout":
        checkout_items = _canonical_checkout_items(req)
        signal_meta["product_ids"] = [item["product_id"] for item in checkout_items]
        attributed_items = []
        for item in checkout_items:
            item = dict(item)
            token = str(item.pop("content_source_token", "") or "")
            source_id = _content_source_id(
                token, seller_tenant_id=seller_tenant_id,
                product_id=item["product_id"], variant_id=item.get("variant_id", ""),
                require_variant=bool(item.get("variant_id"))) if token else ""
            if source_id:
                item["content_source_id"] = source_id
            attributed_items.append(item)
        signal_meta["checkout_items"] = attributed_items
    source_version = (MERCHANT_ATTRIBUTED_EVENT_VERSION if seller_tenant_id
                      else "shopfront:consent-v1")
    event_version = 2 if seller_tenant_id else 1
    try:
        signal = build_commerce_signal(
            tenant_id=ptid, env=getattr(settings, "ENV", "prod"),
            # Public buyers cannot self-assert an authenticated scope.
            event=req.event, actor_scope="anonymous",
            session_id=session_id, meta=signal_meta, consent="granted",
            locale=_client_locale(request),
            context=req.context,
            # Client timestamps/versions are claims, never trusted facts.  The
            # ORDER service stamps receive time and owns the v1 version.
            occurred_at=None,
            source_version=source_version,
            schema_version=1, event_version=event_version,
            idempotency_key=req.idempotency_key,
        )
    except CommerceSignalError as exc:
        raise HTTPException(400, str(exc)) from exc
    if signal.idempotency_key:
        existing = await db.scalar(select(AnalyticsEvent).where(
            AnalyticsEvent.tenant_id == ptid,
            AnalyticsEvent.idempotency_key == signal.idempotency_key))
        if existing is not None:
            if existing.signal_fingerprint != signal.fingerprint:
                raise HTTPException(409, "idempotency key reused with different signal")
            return Response(status_code=204)
    analytics_meta = dict(signal.payload)
    db.add(AnalyticsEvent(
        tenant_id=ptid,
        seller_tenant_id=seller_tenant_id,
        source="shopfront",
        event=req.event,
        actor="",
        actor_scope=signal.actor_scope,
        session_id=session_id,
        path=(req.path or "")[:255],
        meta=analytics_meta,
        env=signal.env, locale=signal.locale, context=signal.context,
        occurred_at=signal.occurred_at, consent=signal.consent,
        source_version=signal.source_version,
        schema_version=signal.schema_version, event_version=signal.event_version,
        idempotency_key=signal.idempotency_key or None,
        signal_fingerprint=signal.fingerprint,
    ))
    # C0：搜索词独立落表。analytics_events 继续双写（看板不破），
    # 新表才是需求信号。空 query 的 search 不落表，见 search_queries.py。
    if req.event == "search":
        from MAPstore.services.shop_order.search_queries import record_search
        await record_search(db, tenant_id=ptid, session_id=session_id,
                            meta=signal.payload)
    elif req.event == "search_click":
        from MAPstore.services.shop_order.search_queries import record_search_click
        await record_search_click(
            db, tenant_id=ptid, session_id=session_id,
            product_id=req.product_id, meta=signal.payload)
    # 保留旧漏斗表，overview 的 shop.funnel 仍从 shop_funnel_events 聚合
    if req.event not in FUNNEL_EVENTS:
        if not await _commit_signal(db, signal):
            return Response(status_code=204)
        return Response(status_code=204)
    # 归因兜底放在提前返回之后：非漏斗事件不写 shop_funnel_events，也就用不上
    # 这两个推断值，白算一次 UA 解析没有意义。
    country = _client_country(request, req.country)
    device = _client_device(request, req.device)
    db.add(ShopFunnelEvent(
        tenant_id=ptid,
        event=req.event,
        session_id=session_id,
        product_id=(req.product_id or "")[:36],
        order_id=(req.order_id or "")[:36],
        path=(req.path or "")[:255],
        meta=signal.payload,
        utm_source=req.utm_source, utm_medium=req.utm_medium,
        utm_campaign=req.utm_campaign, referrer=req.referrer,
        device=device, country=country,
        placement=req.placement, variant_id=req.variant_id,
    ))
    await _touch_shop_session(db, ptid, session_id, req, country, device,
                              _client_locale(request))
    if not await _commit_signal(db, signal):
        return Response(status_code=204)
    return Response(status_code=204)


async def platform_tenant_id(db) -> str:
    """平台自营租户 id——platform 域数据，经 service_client 取。"""
    return await platform_client.platform_tenant_id(db)


def _quote_fee(zone: ShippingZone, qty: int, weight_g: int = 0,
               subtotal_cents: int | None = None) -> int:
    """运费公式：首件 base + (件数-1) × 加件费 + 超出免重部分的计重费。

    计重段仅在分区配置了 per_kg_fee_cents 时启用；不足 1kg 按比例进位到分，
    使一个杯子与一台显示器不再收同样的跨境运费。
    """
    threshold = int(getattr(zone, "free_shipping_threshold_cents", 0) or 0)
    max_free_weight = int(getattr(zone, "free_shipping_max_weight_g", 0) or 0)
    if (threshold > 0 and subtotal_cents is not None and
            subtotal_cents >= threshold and
            (max_free_weight <= 0 or (weight_g or 0) <= max_free_weight)):
        return 0
    fee = int(zone.base_fee_cents or 0) + max(qty - 1, 0) * int(
        zone.addl_item_fee_cents or 0)
    rate = getattr(zone, "per_kg_fee_cents", 0) or 0
    if rate > 0:
        billable = max(0, (weight_g or 0) - (getattr(zone, "free_weight_g", 0) or 0))
        if billable > 0:
            fee += -(-billable * rate // 1000)  # 向上取整到分
    return fee


def _zone_public(zone: ShippingZone) -> dict:
    handling = int(getattr(zone, "handling_business_days", 0) or 0)
    transit_min = int(getattr(zone, "transit_min_business_days", 0) or 0)
    transit_max = int(getattr(zone, "transit_max_business_days", 0) or 0)
    return {
        "id": getattr(zone, "id", "") or "",
        "name": zone.name, "countries": zone.countries or [],
        "base_fee_cents": int(zone.base_fee_cents or 0),
        "addl_item_fee_cents": int(zone.addl_item_fee_cents or 0),
        "brokerage_fee_cents": (int(zone.brokerage_fee_cents)
                                if getattr(zone, "brokerage_fee_cents", None) is not None
                                else None),
        "per_kg_fee_cents": int(getattr(zone, "per_kg_fee_cents", 0) or 0),
        "free_weight_g": int(getattr(zone, "free_weight_g", 0) or 0),
        "free_shipping_threshold_cents": int(getattr(zone, "free_shipping_threshold_cents", 0) or 0),
        "free_shipping_max_weight_g": int(getattr(zone, "free_shipping_max_weight_g", 0) or 0),
        "handling_business_days": handling,
        "processing_business_days": handling,
        "transit_min_business_days": transit_min,
        "transit_max_business_days": transit_max,
        "eta_min_business_days": handling + transit_min,
        "eta_max_business_days": handling + transit_max,
        "service_level": "tracked_standard",
        "currency": zone.currency,
    }


def _total_weight(lines) -> int:
    """订单行总重量（克）。

    兼容两种行结构：[(Product, qty)] 与带规格的 [(Product, Variant|None, qty)]；
    有规格且规格自带重量时按规格算（同款不同尺码重量可能差很多）。
    """
    total = 0
    for line in lines:
        if len(line) == 3:
            product, variant, n = line
            total += _variant_weight(product, variant) * n
        else:
            product, n = line
            total += (getattr(product, "weight_g", 0) or 0) * n
    return total


def _bundle_weight(bundle_snapshots: dict[str, dict], parent_id: str,
                   fallback: int) -> int:
    """Use the expanded child weights for a bundle quote."""
    snapshot = bundle_snapshots.get(parent_id) or {}
    expanded = snapshot.get("lines") or []
    if not expanded:
        return fallback
    return sum(int(line.get("weight_g") or 0) * int(line.get("qty") or 0)
               for line in expanded)


def _quote_zone_identity(zone) -> dict:
    view = _zone_public(zone) if zone else {
        "id": "", "name": "digital", "warehouse": "",
        "service_level": "digital",
    }
    return {key: view.get(key, "") for key in (
        "id", "name", "warehouse", "service_level")}


def _quote_bundle_entry(parent_id: str, requested_qty: int,
                        snapshot: dict) -> dict:
    return {
        "parent_id": parent_id,
        "requested_qty": int(requested_qty),
        "bundle_version": snapshot.get("bundle_version"),
        "composition_version": snapshot.get("composition_version"),
        "components": [dict(row) for row in snapshot.get("components", [])],
        "lines": [dict(row) for row in snapshot.get("lines", [])],
    }


def _quote_snapshot_id(snapshot: dict) -> str:
    lines = list(snapshot.get("lines") or [])
    bundles = list(snapshot.get("bundles") or [])
    return _landed_cost_quote_id(
        country=str(snapshot.get("country") or ""),
        currency=str(snapshot.get("currency") or ""),
        shop_id=str(snapshot.get("shop_id") or ""),
        lines=[(str(line.get("product_id") or ""),
                str(line.get("variant_id") or ""),
                int(line.get("qty") or 0)) for line in lines],
        subtotal_cents=int(snapshot.get("subtotal_cents") or 0),
        shipping_fee_cents=int(snapshot.get("shipping_fee_cents") or 0),
        tax=dict(snapshot.get("tax") or {}),
        brokerage=dict(snapshot.get("brokerage") or {}),
        line_snapshots=lines,
        zone_identity=dict(snapshot.get("shipping_identity") or {}),
        bundle_snapshots=bundles)


def _snapshot_money_is_well_formed(snapshot: dict) -> bool:
    """Validate client-provided quote money without leaking conversion errors."""
    try:
        return _snapshot_money_is_well_formed_impl(snapshot)
    except (KeyError, TypeError, ValueError, AttributeError):
        # A malformed JSON snapshot is a stale/unverifiable quote, never a
        # server error and never permission to continue to checkout.
        return False


def _snapshot_money_is_well_formed_impl(snapshot: dict) -> bool:
    lines = list(snapshot.get("lines") or [])
    if not isinstance(snapshot.get("charges"), dict) or not lines:
        return False
    if any(int(line.get("qty") or 0) < 1
           or int(line.get("unit_price_cents") or 0) < 0
           for line in lines):
        return False
    subtotal = sum(int(line.get("unit_price_cents") or 0)
                   * int(line.get("qty") or 0) for line in lines)
    if subtotal != int(snapshot.get("subtotal_cents") or 0):
        return False
    tax = snapshot.get("tax") or {}
    brokerage = snapshot.get("brokerage") or {}
    charges = snapshot.get("charges") or {}
    currency = str(snapshot.get("currency") or "").upper()
    if any(not isinstance(charges.get(name), dict) for name in (
            "item", "shipping", "tax", "duty", "brokerage")):
        return False
    if (charges["item"].get("amount_cents") != int(snapshot.get("subtotal_cents") or 0)
            or charges["shipping"].get("amount_cents") != int(snapshot.get("shipping_fee_cents") or 0)
            or charges["tax"].get("amount_cents") != tax.get("tax_cents")
            or charges["duty"].get("amount_cents") != tax.get("duty_cents")
            or charges["brokerage"].get("amount_cents") != brokerage.get("amount_cents")
            or any(str(charges[name].get("currency") or "").upper() != currency
                   for name in ("item", "shipping", "tax", "duty", "brokerage"))):
        return False
    if (int(snapshot.get("shipping_fee_cents") or 0) < 0
            or int(brokerage.get("amount_cents") or 0) < 0):
        return False
    payable_tax = int(tax.get("payable_cents") or 0)
    if any(int(tax.get(key) or 0) < 0 for key in (
            "tax_cents", "duty_cents", "payable_cents")):
        return False
    if (brokerage.get("status") == "confirmed"
            and brokerage.get("amount_cents") is None):
        return False
    brokerage_cents = (int(brokerage.get("amount_cents"))
                       if brokerage.get("status") == "confirmed" else None)
    if snapshot.get("brokerage_fee_cents") != brokerage_cents:
        return False
    total = (subtotal + int(snapshot.get("shipping_fee_cents") or 0)
             + payable_tax + (brokerage_cents or 0))
    return total == int(snapshot.get("total_cents") or 0)


def _storefront_route_url(route: str) -> str:
    """Return a public Shopfront route, refusing localhost in production.

    ``SHOP_PUBLIC_URL`` is the public origin (or an origin already mounted at
    ``/store``).  The old fallback used ``BILLING_PUBLIC_URL`` and the
    platform desktop hash route, which sent production buyers to
    ``http://localhost:8000/desktop/#/orders``.
    """
    base = settings.SHOP_PUBLIC_URL.strip().rstrip("/")
    if not base:
        if settings.ENV == "production":
            raise RuntimeError(
                "SHOP_PUBLIC_URL is required for production checkout redirects")
        return f"{settings.BILLING_PUBLIC_URL.rstrip('/')}/desktop/#/orders"

    parsed = urlsplit(base)
    host = (parsed.hostname or "").lower()
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise RuntimeError("SHOP_PUBLIC_URL must be an absolute http(s) URL")
    if settings.ENV == "production":
        if parsed.scheme != "https":
            raise RuntimeError("SHOP_PUBLIC_URL must use HTTPS in production")
        if host in {"localhost", "127.0.0.1", "::1"}:
            raise RuntimeError(
                "SHOP_PUBLIC_URL must not point to localhost in production")

    mount = parsed.path.rstrip("/")
    if mount.endswith("/store"):
        return f"{base}/{route}"
    return f"{base}/store/{route}"


def _orders_page_url() -> str:
    """Payment success URL for the Shopfront BrowserRouter orders route."""
    return _storefront_route_url("orders")


def _checkout_return_urls() -> tuple[str, str]:
    """Return success/cancel URLs before any checkout side effects occur."""
    return _orders_page_url(), _storefront_route_url("cart")


def _match_zone(zones: list, product: Product, cc: str) -> ShippingZone | None:
    """按商品所属分区匹配国家；商品未绑定分区时在全部分区里找。"""
    for z in zones:
        if product.zone_id and z.id != product.zone_id:
            continue
        if z.tenant_id != product.tenant_id:
            continue
        if cc in [c.upper() for c in (z.countries or [])]:
            return z
    return None


async def _resolve_zone_for_products(db, products: list, country: str
                                     ) -> ShippingZone | None:
    """多商品合并下单的分区判定：

    每个商品都必须能配送到目标国家；绑定分区的商品必须同属一个分区，
    未绑定分区的商品跟随绑定分区；全部未绑定时取首个商品的匹配分区。"""
    if not products:
        return None
    cc = (country or "").strip().upper()
    zones = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id.in_({p.tenant_id for p in products})))).all()
    zone: ShippingZone | None = None
    bound_id: str | None = None
    for p in products:
        z = _match_zone(zones, p, cc)
        if not z:
            return None
        if p.zone_id:
            if bound_id and bound_id != p.zone_id:
                return None  # 绑定分区冲突
            bound_id = p.zone_id
            zone = z
        elif zone is None:
            zone = z
    return zone


# 下单运行在 Order 权威服务内，必须使用共享模块中的 owner-local 解析器；
# Catalog 展示侧继续调用公开的 resolve_tax_rule RPC 包装。两侧共享选择规则，
# 但不能让 Order 在生产环境反向调用自己的 OrderClient。
from MAPstore.services.shop_common import _resolve_tax_rule  # noqa: E402


def _warn_inclusive_price_tax_gap(country: str, tax, subtotal: int) -> None:
    """含税报价配置下的 VAT 缺口告警（二期批次 B · B0-1 止血）。

    ``price_includes_tax=True`` 的本意是「标价已含税」，于是下单侧不再往应付
    金额上追加税额，而是从价里倒推出税额记进 ``order.tax_cents``。但前台
    （MAPstore/services/shop_catalog/）**全文不查 TaxRule**，展示的是净价——买家看到
    什么就付什么，平台实收 = 净价。

    问题出在结算：``settlement_base_cents`` 取 ``subtotal - discount``，即
    **含 VAT 的全额**，商家照全额入账；而这笔 VAT 平台仍要向税务申报缴纳。
    结果是平台在替这笔价内税垫钱，每笔含税订单漏一次。

    B0 阶段只观测不改金额：改展示是 B4、改结算口径要先有存量损失面。
    先让每笔都留痕，配合 scripts/inclusive_tax_exposure_report.py 量出总额。
    """
    if not (getattr(tax, "tax_included_in_price", False) and tax.tax_cents > 0):
        return
    log.warning(
        "inclusive-price VAT not deducted from seller settlement "
        "(B0-1): country=%s rate_bps=%d tax_cents=%d subtotal_cents=%d",
        (country or "").upper(), tax.rate_bps, tax.tax_cents, subtotal)


def _order_collected_tax(order) -> int:
    """订单实际代收的税费（超出"商品+运费−折扣"的部分）。

    直接用 tax_cents + duty_cents 会出错：含税报价下税额已在商品价里、
    DDU 下税费根本不代收，两种情况都不该再向买家收一次。
    从订单总额反推可同时覆盖这三种模式。
    """
    snapshot = getattr(order, "quote_snapshot", None) or {}
    tax = snapshot.get("tax") if isinstance(snapshot, dict) else None
    if isinstance(tax, dict) and tax.get("status") == "confirmed":
        return max(0, int(tax.get("payable_cents") or 0))
    base = (order.subtotal_cents + order.shipping_fee_cents
            - order.discount_cents)
    return max(0, order.total_cents - base)


def _order_charge_breakdown(order) -> dict:
    """Return the durable money facts without treating unknown import costs as zero."""
    snapshot = getattr(order, "quote_snapshot", None) or {}
    snapshot_charges = snapshot.get("charges") if isinstance(snapshot, dict) else None
    if isinstance(snapshot_charges, dict):
        return json.loads(json.dumps(snapshot_charges))
    currency = str(getattr(order, "currency", "") or "").upper()
    tax_cents = int(getattr(order, "tax_cents", 0) or 0)
    duty_cents = int(getattr(order, "duty_cents", 0) or 0)
    incoterm = str(getattr(order, "incoterm", "DDP") or "DDP").upper()
    tax_status = "confirmed" if incoterm == "DDP" or tax_cents > 0 or duty_cents > 0 else "not_quoted"
    source = "order_snapshot" if tax_status == "confirmed" else "none"
    return {
        "item": {"status": "confirmed", "source": "order_snapshot",
                 "amount_cents": int(getattr(order, "subtotal_cents", 0) or 0),
                 "currency": currency},
        "shipping": {"status": "confirmed", "source": "order_snapshot",
                      "amount_cents": int(getattr(order, "shipping_fee_cents", 0) or 0),
                      "currency": currency},
        "tax": {"status": tax_status, "source": source,
                "amount_cents": tax_cents if tax_status == "confirmed" else None,
                "currency": currency, "collected": incoterm == "DDP"},
        "duty": {"status": tax_status, "source": source,
                 "amount_cents": duty_cents if tax_status == "confirmed" else None,
                 "currency": currency, "collected": incoterm == "DDP"},
        "brokerage": {"status": "not_quoted", "source": "none",
                      "amount_cents": None, "currency": currency},
    }


def _brokerage_public(zone, currency: str, *, physical: bool) -> dict:
    """Expose nullable zone brokerage without turning unknown into zero."""
    if not physical:
        return {"status": "confirmed", "source": "not_applicable",
                "amount_cents": 0, "currency": currency}
    amount = getattr(zone, "brokerage_fee_cents", None) if zone else None
    if amount is None:
        return {"status": "not_quoted", "source": "none",
                "amount_cents": None, "currency": currency}
    return {"status": "confirmed", "source": "shipping_zone",
            "amount_cents": int(amount), "currency": currency}


def _quote_snapshot(*, country: str, currency: str, shop_id: str,
                    quoted: list[tuple[Product, object, int]], zone,
                    subtotal_cents: int, shipping_fee_cents: int,
                    total_weight_g: int, tax: dict, brokerage: dict,
                    bundle_snapshots: dict[str, dict] | None = None) -> dict:
    """Build the immutable money facts shared by quote and create."""
    lines = [{
        "product_id": product.id,
        "variant_id": getattr(variant, "id", "") if variant is not None else "",
        "qty": int(qty),
        "product_name": product.name,
        "unit_price_cents": int(_variant_price(product, variant)),
        "variant_sku": getattr(variant, "sku", "") if variant is not None else "",
        "variant_label": (_variant_label(variant) if variant is not None else ""),
    } for product, variant, qty in quoted]
    zone_view = (_zone_public(zone) if zone else {
        "id": "",
        "service_level": "digital", "eta_min_business_days": 0,
        "eta_max_business_days": 0,
    })
    quote_currency = (currency or "").strip().upper()
    bundle_snapshots = bundle_snapshots or {}
    bundles = []
    for parent_id in sorted(bundle_snapshots):
        raw = bundle_snapshots[parent_id] or {}
        bundles.append({
            "parent_id": parent_id,
            "requested_qty": next(
                (int(qty) for product, variant, qty in quoted
                 if product.id == parent_id and variant is None), 0),
            "bundle_version": raw.get("bundle_version"),
            "composition_version": raw.get("composition_version"),
            "components": [dict(component) for component in raw.get("components", [])],
            "lines": [dict(line) for line in raw.get("lines", [])],
        })
    charges = {
        "item": {"status": "confirmed", "source": "catalog",
                  "amount_cents": int(subtotal_cents), "currency": quote_currency},
        "shipping": {"status": "confirmed", "source": "shipping_zone",
                      "amount_cents": int(shipping_fee_cents), "currency": quote_currency},
        "tax": {"status": tax["status"], "source": tax["source"],
                "amount_cents": tax["tax_cents"], "currency": quote_currency},
        "duty": {"status": tax["status"], "source": tax["source"],
                 "amount_cents": tax["duty_cents"], "currency": quote_currency},
        "brokerage": dict(brokerage),
    }
    brokerage_cents = (int(brokerage["amount_cents"])
                       if brokerage["status"] == "confirmed"
                       and brokerage["amount_cents"] is not None else None)
    payable_tax = int(tax.get("payable_cents") or 0)
    snapshot = {
        "schema_version": 1,
        "country": (country or "").strip().upper(),
        "currency": quote_currency,
        "shop_id": shop_id,
        "lines": lines,
        "subtotal_cents": int(subtotal_cents),
        "shipping_fee_cents": int(shipping_fee_cents),
        "brokerage_fee_cents": brokerage_cents,
        "total_weight_g": int(total_weight_g),
        "zone": zone.name if zone else "digital",
        "zone_details": zone_view,
        "tax": dict(tax),
        "brokerage": dict(brokerage),
        "bundles": bundles,
        # Identity fields are kept inside the snapshot as well as in quote_id
        # so Order can validate freshness without using mutable values to
        # recalculate the payable amount.
        "shipping_identity": {
            "zone_id": zone_view.get("id", ""),
            "zone": zone.name if zone else "digital",
            "warehouse": zone_view.get("warehouse", ""),
            "service_level": zone_view.get("service_level", "digital"),
        },
        "charges": charges,
        "total_cents": int(subtotal_cents) + int(shipping_fee_cents)
                       + payable_tax + (brokerage_cents or 0),
        "fee_quote_complete": all(
            charges[name]["status"] == "confirmed"
            and charges[name]["amount_cents"] is not None
            for name in ("tax", "duty", "brokerage")),
    }
    snapshot["fee_quote_block_reason"] = (
        None if snapshot["fee_quote_complete"] else "fee_quote_incomplete")
    snapshot["quote_id"] = _landed_cost_quote_id(
        country=country, currency=quote_currency, shop_id=shop_id,
        lines=[(line["product_id"], line["variant_id"], line["qty"])
               for line in lines],
        subtotal_cents=subtotal_cents, shipping_fee_cents=shipping_fee_cents,
        tax=tax, brokerage=brokerage, line_snapshots=lines,
        zone_identity=snapshot["shipping_identity"], bundle_snapshots=bundles)
    return snapshot


def _tax_breakdown_from_snapshot(view: dict):
    """Rehydrate validated quote tax facts without TaxRule I/O."""
    from MAPstore.backend.platform_services.shop_tax import TaxBreakdown
    return TaxBreakdown(
        tax_cents=int(view.get("tax_cents") or 0),
        duty_cents=int(view.get("duty_cents") or 0),
        taxable_base_cents=int(view.get("taxable_base_cents") or 0),
        rate_bps=int(view.get("rate_bps") or 0),
        duty_rate_bps=int(view.get("duty_rate_bps") or 0),
        incoterm=str(view.get("incoterm") or "DDP"),
        kind=str(view.get("kind") or ""),
        tax_included_in_price=bool(view.get("tax_included_in_price")),
        duty_free_under_de_minimis=bool(view.get("duty_free_under_de_minimis")),
        tax_id=str(view.get("tax_id") or ""),
    )


def _hash_token(token: str) -> str:
    """访客查询令牌只存哈希：库被读走也无法反推出可用令牌。"""
    return hashlib.sha256(token.encode()).hexdigest() if token else ""


async def _load_products(db, ids: list[str]) -> dict[str, Product]:
    """按 ID 批量加载商品，返回 {id: Product}。"""
    if not ids:
        return {}
    return await catalog_client.products_brief(ids, db=db)


# ---------- 商品规格（SKU） ----------
def _variant_label(variant) -> str:
    """把规格组合渲染成可读文案，如 "Size: M / Color: Black"。"""
    opts = getattr(variant, "options", None) or {}
    if not isinstance(opts, dict):
        return ""
    return " / ".join(f"{k}: {v}" for k, v in opts.items() if v not in (None, ""))


def _variant_price(product, variant) -> int:
    """规格价，0 表示继承主档。"""
    if variant is not None and (getattr(variant, "price_cents", 0) or 0) > 0:
        return variant.price_cents
    return product.price_cents


def _variant_weight(product, variant) -> int:
    if variant is not None and (getattr(variant, "weight_g", 0) or 0) > 0:
        return variant.weight_g
    return getattr(product, "weight_g", 0) or 0


def _resolve_image_url(raw: str | None) -> str:
    """图片地址归一化：minio 对象键 → 同源代理 URL；外部 URL 原样透传。

    商品图统一以 products/ 前缀键存储在 minio（方案 A），对浏览器输出同源
    /v1/shop/media/... 代理地址，天然满足 CSP img-src 'self'，无需放行外域。
    """
    raw = (raw or "").strip()
    if not raw or raw.startswith(("http://", "https://", "data:", "//")):
        return raw
    return f"/v1/shop/media/{raw}"


def _resolve_lang(request: Request, lang: str | None = None) -> str:
    """确定请求语言：优先 ?lang=，其次 Accept-Language 首个标签。"""
    if lang and lang.strip():
        return lang.strip()
    header = request.headers.get("accept-language", "")
    return header.split(",")[0].split(";")[0].strip()


def _localized(d: dict | None, lang: str, fallback: str) -> str:
    """JSONB 多语言查找：精确 locale → 主语言 → en → 原值。"""
    if not lang or not isinstance(d, dict) or not d:
        return fallback
    for cand in (lang, lang.split("-")[0], "en"):
        v = d.get(cand)
        if v:
            return v
    return fallback


def _variant_public(product, v) -> dict:
    return {"id": v.id, "sku": v.sku, "options": v.options or {},
            "label": _variant_label(v),
            "price_cents": _variant_price(product, v),
            "stock": v.stock, "in_stock": v.stock > 0,
            "weight_g": _variant_weight(product, v),
            "image_url": _resolve_image_url(v.image_url or product.image_url)}


async def _load_variants(db, product_ids: list[str]) -> dict[str, list]:
    """批量加载在售规格，按 {product_id: [variant...]} 归组并排序。"""
    if not product_ids:
        return {}
    return await catalog_client.variants_brief(product_ids, db=db)


async def _resolve_variant(db, product, variant_id: str | None):
    """校验并返回订单行使用的规格。

    有规格的商品必须指定 variant_id（否则无法确定扣哪个 SKU 的库存），
    无规格商品不允许传 variant_id（避免脏数据混入订单）。
    """
    has_variants = bool(getattr(product, "has_variants", False) or (await _load_variants(db, [product.id])).get(product.id))
    vid = (variant_id or "").strip()
    if not has_variants:
        if vid:
            raise HTTPException(400, f"product has no variants: {product.name}")
        return None
    if not vid:
        raise HTTPException(400, f"variant required for: {product.name}")
    variants = (await catalog_client.variants_brief([product.id], db=db)).get(product.id, [])
    v = next((candidate for candidate in variants if candidate.id == vid), None)
    if not v or v.product_id != product.id or not v.active:
        raise HTTPException(404, f"variant not found: {vid}")
    return v


# ---------- 优惠券 ----------
def allocate_discount(rows: list, discount_cents: int) -> list[int]:
    """把订单级折扣摊到各行，返回与 ``rows`` 等长的每行折扣额（分）。

    二期批次 B · B3-1。这是**唯一**的折扣分摊来源：向买家收款（Stripe 行项目）
    与落库的 ``OrderItem.discount_cents`` 都取自这里。

    为什么不能事后按比例重算：**余数全部甩给最后一行**（下面那个
    ``i == len(rows) - 1`` 分支）。所以退第一行和退最后一行，能退的折扣份额
    并不相同。事后重算得到的数字与当初真正向买家收的钱对不上，差额会永久留在
    账里——这正是 B3 要解决的「分摊依据」缺失。

    rows: ``[(name, unit_price_cents, qty)]``
    """
    if discount_cents <= 0 or not rows:
        return [0] * len(rows)
    subtotal = sum(up * q for _, up, q in rows)
    if subtotal <= 0:
        return [0] * len(rows)
    cuts, remaining = [], discount_cents
    for i, (_nm, up, q) in enumerate(rows):
        line_total = up * q
        cut = remaining if i == len(rows) - 1 \
            else line_total * discount_cents // subtotal
        cut = max(0, min(cut, line_total, remaining))
        remaining -= cut
        cuts.append(cut)
    return cuts


def allocate_tax(rows: list, discounts: list[int], tax_cents: int) -> list[int]:
    """把订单级税额摊到各行，返回每行税额（分）。

    这是**分摊已经收上来的税**，不是逐行重算税。逐行重算会在 de minimis
    边界上错（起征点按整单商品申报价值判定，拆到行上判就不是同一回事），
    而且各行重算之和不等于订单实收税额，退款时必然对不上。

    分摊基数是行净额（单价×件数 − 该行折扣），与税基「折扣后成交价」一致。
    余数同样甩给最后一行，保证 ``sum(结果) == tax_cents`` 恒成立。
    """
    if tax_cents <= 0 or not rows:
        return [0] * len(rows)
    nets = [max(0, up * q - (discounts[i] if i < len(discounts) else 0))
            for i, (_nm, up, q) in enumerate(rows)]
    total_net = sum(nets)
    if total_net <= 0:
        return [0] * len(rows)
    out, remaining = [], tax_cents
    for i, net in enumerate(nets):
        share = remaining if i == len(nets) - 1 \
            else net * tax_cents // total_net
        share = max(0, min(share, remaining))
        remaining -= share
        out.append(share)
    return out


def _goods_share_of_tax(tax, subtotal: int, discount: int, fee: int) -> int:
    """订单税额里**归属商品**的那一份；运费那一份留在订单级，不摊到行。

    税基是「折扣后商品 + 应税运费」（``shop_tax.compute_tax``）。全额摊到商品
    行上，退货时就会把运费对应的税一并退掉——而运费本身按 B3 §5.3 定为**不退**。
    税跟着运费走，运费不退、它的税也不退，否则每退一单都少收一点税，长期是净
    流出。

    DDU 下税费不计入应付（``collected`` 为假），行级税额一律 0：那笔钱平台
    根本没收，无从退起。

    含税报价（``tax_included_in_price``）同样是 0，但理由不同——那笔税**收到了**，
    只是它已经在 ``unit_price_cents`` 里。退货时行净额本身含税，再摊一份到行上，
    「行净额 + 行税额」就把同一笔 VAT 退了两遍（B-TAX1 §4 差距 1，实测每退一行
    多退约 15.97%）。这一列的语义是「买家在货款之外另付的、可单独退还的税」，
    含税报价下它确实是零；订单级 ``order.tax_cents`` 不受影响，申报口径不变。

    ⚠️ 将来若需要「发票行税额」（含税报价下也要显示价内税），**必须另开一列**，
    不要把这一列改回去——退款额只能依赖「货款之外另付了多少」这个语义。
    """
    if not getattr(tax, "collected", False):
        return 0
    if getattr(tax, "tax_included_in_price", False):
        return 0
    total_tax = int(getattr(tax, "tax_cents", 0) or 0)
    if total_tax <= 0:
        return 0
    net_goods = max(0, int(subtotal) - max(0, int(discount)))
    base = int(getattr(tax, "taxable_base_cents", 0) or 0)
    # 基数不含运费（shipping_taxable=False，或运费为 0）→ 税全归商品
    if base <= net_goods or base <= 0:
        return total_tax
    return net_goods * total_tax // base


def _stripe_items_with_discount(rows: list, discount_cents: int) -> list:
    """构造 Stripe 行项目；折扣按 :func:`allocate_discount` 分摊到单价。

    Stripe 不允许负数行，所以折扣是从单价里减掉的；多件展开为独立行避免
    除不尽。分摊本身不在这里算——与落库值同源，见 :func:`allocate_discount`。
    """
    if discount_cents <= 0:
        return [{"name": nm, "unit_amount": up, "quantity": q}
                for nm, up, q in rows]
    cuts = allocate_discount(rows, discount_cents)
    items = []
    for (nm, up, q), cut in zip(rows, cuts):
        base, extra = divmod(cut, q)
        for j in range(q):
            items.append({"name": nm,
                          "unit_amount": up - base - (1 if j < extra else 0),
                          "quantity": 1})
    return items


class CouponValidateIn(BaseModel):
    code: str = Field(..., max_length=64)
    subtotal_cents: int = Field(..., ge=0)


@router.post("/coupons/validate")
async def validate_coupon(req: CouponValidateIn,
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db)):
    """结算前校验优惠券，返回可用性与折扣金额。"""
    promo = await apply_promos(
        db, tenant_id=await platform_tenant_id(db),
        lines=[PromoLine(product_id="", qty=1,
                         unit_price_cents=req.subtotal_cents)],
        coupon_code=req.code)
    if promo.reason:
        return {"ok": False, "discount_cents": 0, "message": promo.reason}
    if promo.coupon_discount_cents > req.subtotal_cents:
        return {"ok": False, "discount_cents": 0,
                "message": "优惠券面额超过订单金额"}
    return {"ok": True, "discount_cents": promo.coupon_discount_cents,
            "message": ""}


# ---------- 浏览（免登录） ----------
async def _category_subtree_ids(db, tenant_id: str, ident: str) -> list[str]:
    """按 id 或 slug 定位分类，返回它与其子分类的 id 集合。"""
    key = (ident or "").strip()
    if not key:
        return []
    rows = await catalog_client.categories(tenant_id, db=db)
    root = next((c for c in rows if c["id"] == key or c["slug"] == key), None)
    if not root:
        return []
    return [root["id"]] + [c["id"] for c in rows if c["parent_id"] == root["id"]]


async def _rating_summary(db, product_ids: list[str]) -> dict:
    """已发布评价的评分聚合：{product_id: {"average", "count"}}。"""
    if not product_ids:
        return {}
    return await catalog_client.rating_summary(product_ids, db=db)


def _product_public(p: Product, variants: list, rating: dict | None = None,
                   lang: str = "") -> dict:
    """商品公开视图；有规格时价格取最低价、库存取各 SKU 之和。"""
    prices = [_variant_price(p, v) for v in variants] or [p.price_cents]
    stock = sum(v.stock for v in variants) if variants else p.stock
    return {
        "id": p.id,
        "name": _localized(getattr(p, "names", None), lang, p.name),
        "description": _localized(getattr(p, "descriptions", None), lang,
                                  p.description or ""),
        "image_url": _resolve_image_url(p.image_url),
        "price_cents": min(prices),
        "price_from": bool(variants) and len(set(prices)) > 1,
        "currency": p.currency, "stock": stock, "in_stock": stock > 0,
        "weight_g": p.weight_g,
        "category_id": getattr(p, "category_id", "") or "",
        "option_names": getattr(p, "option_names", None) or [],
        "variants": [_variant_public(p, v) for v in variants],
        "rating": rating or {"average": 0, "count": 0},
    }


@router.get("/quote")
async def shipping_quote(country: str = Query(...),
                         product_id: str | None = Query(None),
                         variant_id: str | None = Query(None),
                         qty: int = Query(1, ge=1, le=99),
                         items: str | None = Query(None),
                         shop: str | None = Query(None),
                         currency: str | None = Query(None),
                         db=Depends(get_db)):
    """运费试算。

    单商品：product_id[+variant_id]+qty
    购物车：items="pidA:2,pidB:1"，带规格时写成 "pid~variantId:2"
    （同款不同尺码重量可能不同，必须按规格分别计重）。
    shop 指定店铺（缺省平台默认店铺），商品须属于该店铺。
    """
    lines: list[tuple[str, str, int]] = []
    if items:
        lines = _parse_cart_item_specs(items)
    elif product_id:
        lines = [(product_id, (variant_id or "").strip(), qty)]
    if not lines:
        await _emit_quote_signal(db, "shipping_quote_failure")
        raise HTTPException(422, "product_id or items required")
    # 同「商品+规格」合并
    merged: dict[tuple[str, str], int] = {}
    for pid, vid, n in lines:
        merged[(pid, vid)] = min(merged.get((pid, vid), 0) + n, 99)
    loaded = await _load_products(db, [pid for pid, _ in merged])
    shop_id = await resolve_shop_id(db, shop)
    quoted: list[tuple[Product, object, int]] = []
    for (pid, vid), n in merged.items():
        product = loaded.get(pid)
        if not product or not product.active or product.tenant_id != shop_id:
            await _emit_quote_signal(db, "shipping_quote_failure",
                                     tenant_id=shop_id, merchant_id=shop_id)
            raise HTTPException(404, f"product not found: {pid}")
        quoted.append((product, await _resolve_variant(db, product, vid), n))
    from MAPstore.services.sale_policy import validate_sale_policy
    policies = {p.id: validate_sale_policy(vars(p), country=country) for p, _, _ in quoted}
    physical = [(p, v, n) for p, v, n in quoted if policies[p.id].kind not in {"digital", "subscription"}]
    products = [p for p, _, _ in quoted]
    currencies = {str(p.currency or "").strip().upper() for p in products}
    if len(currencies) != 1:
        await _emit_quote_signal(db, "shipping_quote_failure",
                                 tenant_id=shop_id, merchant_id=shop_id)
        raise HTTPException(422, "cannot quote products with different currencies")
    quote_currency = next(iter(currencies))
    if currency and currency.strip().upper() != quote_currency:
        await _emit_quote_signal(db, "shipping_quote_failure",
                                 tenant_id=shop_id, merchant_id=shop_id)
        raise HTTPException(409, "shipping quote currency is stale")
    zone = await _resolve_zone_for_products(db, [p for p, _, _ in physical], country) if physical else None
    if physical and not zone:
        await _emit_quote_signal(db, "shipping_quote_failure",
                                 tenant_id=shop_id, merchant_id=shop_id)
        raise HTTPException(422, "shipping not available for this region")
    total_qty = sum(n for _, _, n in physical)
    bundle_snapshots: dict[str, dict] = {}
    for product, variant, n in physical:
        if (variant is None
                and getattr(product, "product_kind", "simple") == "bundle"):
            try:
                bundle_snapshots[product.id] = await catalog_client.bundle_snapshot(
                    product.id, n, tenant_id=shop_id, db=db)
            except HTTPException:
                raise
            except Exception as exc:  # malformed Catalog snapshot is unsafe
                raise HTTPException(503, "bundle quote unavailable") from exc
            bundle = bundle_snapshots[product.id]
            if (bundle.get("parent_id") != product.id
                    or not bundle.get("bundle_version")
                    or not bundle.get("composition_version")
                    or not bundle.get("lines")):
                raise HTTPException(409, "bundle quote snapshot unavailable")
    weight_g = sum(
        _bundle_weight(bundle_snapshots, product.id,
                       _variant_weight(product, variant) * n)
        if product.id in bundle_snapshots
        else _variant_weight(product, variant) * n
        for product, variant, n in physical)
    subtotal = sum(_variant_price(p, v) * n for p, v, n in quoted)
    fee = _quote_fee(zone, total_qty, weight_g, subtotal) if physical else 0
    from MAPstore.backend.platform_services.shop_tax import compute_tax
    try:
        rule = await _resolve_tax_rule(db, products[0].tenant_id, country)
        tax = compute_tax(rule, subtotal, fee)
    except Exception:  # noqa: BLE001 - quote failure is safe and retryable
        await _emit_quote_signal(db, "tax_quote_failure",
                                 tenant_id=shop_id, merchant_id=shop_id)
        raise HTTPException(502, "tax quote unavailable; please retry") from None
    tax_view = _quote_tax_public(tax, rule)
    brokerage = _brokerage_public(zone, quote_currency,
                                  physical=bool(physical))
    snapshot = _quote_snapshot(
        country=country, currency=quote_currency, shop_id=shop_id,
        quoted=quoted, zone=zone, subtotal_cents=subtotal,
        shipping_fee_cents=fee, total_weight_g=weight_g, tax=tax_view,
        brokerage=brokerage, bundle_snapshots=bundle_snapshots)
    zone_view = snapshot["zone_details"]
    return {"currency": quote_currency, "quote_id": snapshot["quote_id"],
            "shipping_fee_cents": snapshot["shipping_fee_cents"],
            "subtotal_cents": snapshot["subtotal_cents"],
            "total_cents": snapshot["total_cents"],
            "zone": snapshot["zone"], "zone_details": zone_view,
            "service_level": zone_view["service_level"],
            "eta_min_business_days": zone_view["eta_min_business_days"],
            "eta_max_business_days": zone_view["eta_max_business_days"],
            "total_weight_g": snapshot["total_weight_g"],
            "tax": snapshot["tax"], "brokerage": snapshot["brokerage"],
            "charges": snapshot["charges"],
            "quote_snapshot": snapshot,
            "fee_quote_complete": snapshot["fee_quote_complete"],
            "fee_quote_block_reason": snapshot["fee_quote_block_reason"]}


@router.get("/zones")
async def list_shipping_zones(db=Depends(get_db)):
    """免登录：返回可配送国家清单（前端结算国家下拉用）。"""
    ptid = await platform_tenant_id(db)
    rows = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id == ptid))).all()
    return {"zones": [_zone_public(z) for z in rows]}


def _parse_cart_item_specs(items: str) -> list[tuple[str, str, int]]:
    """Parse the public cart representation used by quote and payment lookup.

    Keeping the parser shared means the payment-method verdict sees the same
    product/variant line shape as the shipping quote.  It is deliberately
    read-only: malformed public input receives a 422, never a guessed method.
    """
    lines: list[tuple[str, str, int]] = []
    for part in items.split(","):
        part = part.strip()
        if not part:
            continue
        ident, _, q = part.partition(":")
        pid, _, vid = ident.partition("~")
        try:
            qty = int(q) if q else 1
        except ValueError:
            raise HTTPException(422, "invalid items format") from None
        if not pid or not 1 <= qty <= 99:
            raise HTTPException(422, "invalid items format")
        lines.append((pid, vid, qty))
    return lines


def _quote_tax_public(tax, rule) -> dict:
    """Expose tax facts without converting an unconfigured destination to zero."""
    view = tax.as_dict()
    if rule is None:
        for key in ("tax_cents", "duty_cents", "payable_cents",
                    "due_on_delivery_cents", "taxable_base_cents"):
            view[key] = None
        view.update(status="not_quoted", source="none")
    else:
        view.update(status="confirmed", source="server")
    return view


def _landed_cost_quote_id(*, country: str, currency: str, shop_id: str,
                          lines: list[tuple[str, str, int]], subtotal_cents: int,
                          shipping_fee_cents: int, tax: dict,
                          brokerage: dict | None = None,
                          line_snapshots: list[dict] | None = None,
                          zone_identity: dict | None = None,
                          bundle_snapshots: list[dict] | None = None) -> str:
    """Hash every commercial identity that can make a quote stale.

    ``lines`` remains a compatibility input for callers that only have the
    old three-tuples.  Quote responses pass ``line_snapshots`` so a price
    change cannot collide with an offsetting quantity/subtotal change.
    """
    if line_snapshots is None:
        line_snapshots = []
        for line in lines:
            pid, vid, qty = line[:3]
            snapshot = {"product_id": pid, "variant_id": vid,
                        "qty": int(qty)}
            if len(line) > 3:
                snapshot["unit_price_cents"] = int(line[3])
            line_snapshots.append(snapshot)
    canonical_lines = []
    for line in line_snapshots:
        canonical_lines.append({key: line.get(key) for key in (
            "product_id", "variant_id", "qty", "unit_price_cents",
            "product_name", "variant_sku", "variant_label", "currency")})
    canonical_bundles = []
    for bundle in bundle_snapshots or []:
        canonical_bundles.append({
            "parent_id": bundle.get("parent_id"),
            "requested_qty": int(bundle.get("requested_qty") or 0),
            "bundle_version": bundle.get("bundle_version"),
            "composition_version": bundle.get("composition_version"),
            "components": [{key: component.get(key) for key in (
                "product_id", "variant_id", "sku", "component_qty", "qty",
                "unit_price_cents", "currency", "weight_g",
                "zone_id")} for component in bundle.get("components", [])],
            "lines": [{key: line.get(key) for key in (
                "product_id", "variant_id", "sku", "component_qty", "qty",
                "unit_price_cents", "currency", "weight_g", "zone_id")}
                      for line in bundle.get("lines", [])],
        })
    body = {
        "country": (country or "").strip().upper(),
        "currency": (currency or "").strip().upper(),
        "shop_id": shop_id,
        "lines": sorted(canonical_lines,
                         key=lambda line: (line.get("product_id") or "",
                                           line.get("variant_id") or "")),
        "subtotal_cents": int(subtotal_cents),
        "shipping_fee_cents": int(shipping_fee_cents),
        "shipping_identity": dict(zone_identity or {}),
        "tax": {key: tax.get(key) for key in (
            "status", "source", "tax_cents", "duty_cents", "payable_cents",
            "due_on_delivery_cents", "taxable_base_cents", "rate_bps",
            "duty_rate_bps", "incoterm", "kind", "tax_included_in_price",
            "duty_free_under_de_minimis", "tax_id")},
        "brokerage": {key: (brokerage or {}).get(key) for key in (
            "status", "source", "amount_cents", "currency")},
        "bundles": sorted(canonical_bundles,
                           key=lambda bundle: bundle.get("parent_id") or ""),
    }
    return hashlib.sha256(json.dumps(body, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


async def _waffo_checkout_client_if_ready(product: Product):
    """Read-only Waffo readiness probe for a concrete digital SKU.

    Waffo has no PaymentChannel adapter, so its configuration and remote
    product must be checked explicitly.  This function performs no mutation;
    returning ``None`` is intentionally indistinguishable to public callers
    from any other unavailable payment route.
    """
    product_ref = (getattr(product, "waffo_product_id", "") or "").strip()
    if not product_ref:
        return None
    try:
        from thor.platform.infra.waffo import PancakeClient

        client = PancakeClient()
        remote = await client.get_onetime_product(product_ref)
    except Exception:  # configuration, signature or remote read failed
        log.warning("waffo checkout preflight unavailable", exc_info=True)
        return None
    return client if isinstance(remote, dict) and remote else None


@router.get("/payment-methods")
async def list_payment_methods(country: str = "", currency: str = "",
                               cod: bool | None = Query(None),
                               shop: str | None = Query(None),
                               items: str = Query("", max_length=8192),
                               db=Depends(get_db)):
    """买家结算前读取真实可收款的支付方式。

    ``PaymentMethod`` is an ERP registry declaration, not a gateway.  Only
    methods that the Order-owned acquirer explicitly supports are returned;
    this prevents an operator-entered PayNow/COD row from being presented as
    a checkout option before a real provider and settlement path exist.
    """
    tenant_id = await resolve_shop_id(db, shop)
    # Legacy callers can query provider capabilities without cart context.
    # Checkout always sends its cart lines, which lets this endpoint keep a
    # product-bound Waffo flow from being represented as a Stripe card flow.
    if items:
        cart_lines = _parse_cart_item_specs(items)
        if not cart_lines:
            raise HTTPException(422, "product_id or items required")
        product_ids = list(dict.fromkeys(pid for pid, _, _ in cart_lines))
        products = await _load_products(db, product_ids)
        if len(products) != len(product_ids):
            raise HTTPException(404, "product not found")
        cart_products = [products[pid] for pid in product_ids]
        if any(not product.active or product.tenant_id != tenant_id
               for product in cart_products):
            raise HTTPException(404, "product not found")
        providers = {
            (getattr(product, "payment_provider", "waffo") or "waffo")
            .strip().lower()
            for product in cart_products
        }
        cart_currencies = {str(product.currency or "").strip().upper()
                           for product in cart_products}
        if (len(providers) != 1 or len(cart_currencies) != 1
                or currency.strip().upper() not in cart_currencies):
            return {"methods": []}
        provider = next(iter(providers))
        if provider == "waffo":
            # Waffo checkout is one digital line only; create_order rejects
            # multi-line Waffo orders for the same reason.  Do not show a
            # generic Stripe method when the actual route cannot accept it.
            if len(cart_lines) != 1:
                return {"methods": []}
            client = await _waffo_checkout_client_if_ready(cart_products[0])
            if client is None:
                return {"methods": []}
            return {"methods": [{
                "code": "waffo", "display_name": "Secure checkout",
                "kind": "online", "countries": [country.upper()] if country else [],
                "currencies": [currency.upper()] if currency else [],
                "cod": False, "provider": "waffo",
            }]}
        if provider != "stripe":
            return {"methods": []}
    # Online checkout routing is owned by PaymentChannel.  The E4 registry is
    # projected only when this same authority is configured and supports the
    # exact method code, so a registry row can never fabricate availability.
    from MAPstore.backend.platform_services.payment import get_payment_provider
    acquirer = await get_payment_provider(
        db, country=country, currency=currency)
    acquirer_available = bool(acquirer.available()) and acquirer.provider != "stub"
    supported_methods = (set(acquirer.supported_methods(country))
                         if acquirer_available else set())
    rows = (await db.scalars(select(PaymentMethod).where(
        PaymentMethod.tenant_id == tenant_id,
        PaymentMethod.enabled.is_(True)))).all()
    out = []
    for row in rows:
        if country and row.countries and country.upper() not in row.countries:
            continue
        if currency and row.currencies and currency.upper() not in row.currencies:
            continue
        if cod is not None and row.cod is not cod:
            continue
        row_config = row.config if isinstance(row.config, dict) else {}
        configured_provider = str(row_config.get("provider") or "").strip().lower()
        if (not acquirer_available or configured_provider != acquirer.provider
                or row.code not in supported_methods or row.cod):
            continue
        out.append({"code": row.code, "display_name": row.display_name,
                    "kind": row.kind, "countries": row.countries,
                    "currencies": row.currencies, "cod": row.cod,
                    "provider": configured_provider})
    if acquirer_available:
        labels = {"card": "Credit or debit card"}
        for method in acquirer.supported_methods(country):
            if any(item["code"] == method and not item["cod"] for item in out):
                continue
            out.append({
                "code": method,
                "display_name": labels.get(method, method.replace("_", " ").title()),
                "kind": "online",
                "countries": [country.upper()] if country else [],
                "currencies": [currency.upper()] if currency else [],
                "cod": False,
                "provider": acquirer.provider,
            })
    return {"methods": out}


# ---------- 下单（支持已登录与访客） ----------
class AddressIn(BaseModel):
    name: str = Field(..., max_length=128)
    phone: str = Field("", max_length=32)
    country: str = Field(..., min_length=2, max_length=2)
    state: str = Field("", max_length=64)
    city: str = Field(..., max_length=64)
    line1: str = Field(..., max_length=255)
    line2: str = Field("", max_length=255)
    zip: str = Field("", max_length=16)


class OrderLineIn(BaseModel):
    customization: dict[str, str] = Field(default_factory=dict)
    product_id: str
    variant_id: str | None = None
    qty: int = Field(1, ge=1, le=99)


class CreateOrderIn(BaseModel):
    customization: dict[str, str] = Field(default_factory=dict)
    # 单商品直购（product_id+qty）与购物车（items）二选一
    product_id: str | None = None
    variant_id: str | None = None
    qty: int = Field(1, ge=1, le=99)
    items: list[OrderLineIn] | None = Field(default=None, max_length=50)
    address: AddressIn
    coupon_code: str | None = None
    # 店铺（slug 或卖家租户 id）：缺省平台默认店铺；单店结算，商品须同店
    shop: str | None = None
    # 访客下单必填：订单凭此邮箱送达与查询（已登录时忽略）
    guest_email: str | None = Field(None, max_length=255)
    # Server-issued shipping/landed-cost quote identity. Public checkout must
    # supply it; validation below keeps missing/null/empty values on the same
    # structured fail-closed contract instead of silently using a fresh quote.
    quote_id: str | None = Field(default=None)
    # The quote response is the only source of tax/shipping/brokerage/bundle
    # money facts for this checkout. The field is optional only for the
    # pre-snapshot legacy rejection path; a payable checkout must provide it.
    quote_snapshot: dict | None = Field(default=None)
    currency: str | None = Field(None, min_length=3, max_length=8)
    # Anonymous acquisition session. Stored on the order so the authoritative
    # payment callback can close the attribution loop.
    session_id: str = Field(default="", max_length=64)


def _checkout_request_hash(req: CreateOrderIn) -> str:
    """Stable body fingerprint used to reject a key reused for another cart."""
    body = json.dumps(req.model_dump(mode="json"), sort_keys=True,
                      separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _checkout_response(order: Order, guest_token: str | None = None) -> dict:
    """The durable order-create response, safe to return for a same-key retry.

    Guest lookup tokens are intentionally not persisted in plaintext.  A retry
    after a lost response can resume the hosted checkout, while the storefront
    persists the one-time token immediately after the original success.
    """
    redirect_token, redirect_key = _analytics_redirect_proof(order)
    return {
        "order_id": order.id,
        "order_no": order.order_no,
        "total_cents": order.total_cents,
        "checkout_url": order.checkout_url,
        "expires_at": order.checkout_expires_at or None,
        "guest_token": guest_token,
        "analytics_redirect_token": redirect_token or None,
        "analytics_redirect_idempotency_key": redirect_key or None,
    }


async def _idempotent_checkout_replay(db, key: str, request_hash: str) -> dict | None:
    existing = await db.scalar(select(Order).where(
        Order.checkout_idempotency_key == key))
    if not existing:
        return None
    if not secrets.compare_digest(existing.checkout_request_hash or "", request_hash):
        raise HTTPException(409, "idempotency key was already used for another checkout")
    return _checkout_response(existing)


async def _release_checkout_stock(db, lines: list[dict], operation_key: str,
                                  tenant_id: str) -> None:
    """Best-effort compensation for a checkout that fails after reservation."""
    if not lines:
        return
    try:
        await catalog_client.adjust_stock(
            lines, tenant_id=tenant_id, release=True,
            idempotency_key=f"{operation_key}:release", db=db)
    except Exception:  # a retryable outbox/operations alert must surface this
        log.exception("failed to compensate checkout stock operation=%s", operation_key)


async def _start_checkout_saga(*, checkout_key: str, request_hash: str,
                               tenant_id: str, order_no: str) -> str:
    """Commit a checkout intent before any remote side effect occurs."""
    async with session_for(ORDER) as saga_db:
        existing = await saga_db.scalar(select(CheckoutSaga).where(
            CheckoutSaga.checkout_key == checkout_key))
        if existing:
            if not secrets.compare_digest(existing.request_hash or "", request_hash):
                raise HTTPException(409, "checkout key was already used for another checkout")
            if existing.status == "committed":
                # The normal Order replay path should have returned first. A
                # committed saga without its Order is an integrity incident,
                # not permission to create another payment.
                raise HTTPException(503, "checkout saga committed without order")
            if existing.status in {"compensated", "manual_review"}:
                raise HTTPException(409, "checkout attempt requires a new idempotency key")
            raise HTTPException(409, "checkout attempt is already in progress")
        saga = CheckoutSaga(checkout_key=checkout_key,
                            request_hash=request_hash,
                            tenant_id=tenant_id, order_no=order_no,
                            status="started")
        saga_db.add(saga)
        try:
            await saga_db.commit()
        except IntegrityError:
            await saga_db.rollback()
            raise HTTPException(409, "checkout attempt is already in progress")
        return saga.id


async def _update_checkout_saga(saga_id: str, **values) -> None:
    """Persist one monotonic checkout-saga checkpoint in its own transaction."""
    async with session_for(ORDER) as saga_db:
        saga = await saga_db.scalar(select(CheckoutSaga).where(
            CheckoutSaga.id == saga_id).with_for_update())
        if not saga:
            raise RuntimeError("checkout saga disappeared")
        for key, value in values.items():
            setattr(saga, key, value)
        await saga_db.commit()


def _stock_line_idempotency_key(checkout_key: str, product_id: str,
                                variant_id: str = "") -> str:
    """Keep the cross-service stock key deterministic and within its contract.

    Product and variant UUIDs can make the readable composite exceed Catalog's
    128-character boundary.  Hashing the complete identity preserves stable
    replay semantics without truncating two different checkout lines to the
    same key.
    """
    identity = f"{checkout_key}:{product_id}:{variant_id}"
    return f"checkout-stock:{hashlib.sha256(identity.encode()).hexdigest()}"


def _is_test_order(guest_email: str) -> bool:
    email = guest_email.strip().lower()
    return email.startswith("verify+") or email.endswith(".test")


@router.post("/orders")
async def create_order(req: CreateOrderIn, request: Request,
                       idempotency_key: str | None = Header(
                           None, alias="Idempotency-Key"),
                       auth: AuthContext | None = Depends(get_auth_optional),
                       db=Depends(get_db)):
    """下单：已登录归属其租户；未登录走访客流程，凭邮箱 + 查询令牌访问订单。
    shop 指定目标店铺（缺省平台默认店铺），商品须属于该店铺（单店结算）。"""
    quote_id = req.quote_id
    # Replay an already materialized checkout before consulting mutable
    # catalog/tax state.  An exact retry must return the original immutable
    # order even if a rule changed after the first payment-session creation.
    supplied_key = (idempotency_key or "").strip()
    if supplied_key and len(supplied_key) > 64:
        raise HTTPException(422, "Idempotency-Key must be at most 64 characters")
    checkout_key = supplied_key or f"legacy:{secrets.token_hex(24)}"
    request_hash = _checkout_request_hash(req)
    replay = await _idempotent_checkout_replay(db, checkout_key, request_hash)
    if replay is not None:
        return replay
    if quote_id is None or not quote_id.strip():
        raise HTTPException(
            status_code=422,
            detail={"code": "quote_required",
                    "message": "A current server quote is required",
                    "field": "quote_id"},
        )
    if (len(quote_id) != 64
            or any(char not in "0123456789abcdef" for char in quote_id)):
        raise HTTPException(
            status_code=422,
            detail={"code": "quote_invalid",
                    "message": "quote_id must be a valid server quote",
                    "field": "quote_id"},
        )
    # Resolve and validate public return URLs before reserving stock or writing
    # an order. Production must never discover a bad redirect after side
    # effects have started.
    success_url, cancel_url = _checkout_return_urls()
    shop_id = await resolve_shop_id(db, req.shop)
    guest_email, guest_token = "", ""
    if auth is None:
        guest_email = (req.guest_email or "").strip().lower()
        if "@" not in guest_email or len(guest_email) < 5:
            raise HTTPException(400, "guest_email required for guest checkout")
        guest_token = secrets.token_urlsafe(32)
    owner_tenant = auth.tenant_id if auth else shop_id
    owner_user = auth.user_id if auth else ""
    # 归一化订单行：同「商品+规格」合并，数量封顶 99
    raw = ([OrderLineIn(product_id=req.product_id, variant_id=req.variant_id,
                        qty=req.qty, customization=req.customization)]
           if req.product_id else (req.items or []))
    merged: dict[tuple[str, str, str], int] = {}
    custom_by_key = {}
    for ln in raw:
        key = (ln.product_id, (ln.variant_id or "").strip(), json.dumps(ln.customization, sort_keys=True))
        custom_by_key[key] = ln.customization
        merged[key] = min(merged.get(key, 0) + ln.qty, 99)
    if not merged:
        raise HTTPException(422, "empty order items")

    loaded = await _load_products(db, [pid for pid, _, _ in merged])
    # lines: [(商品, 规格或 None, 数量)]
    lines: list[tuple[Product, object, int]] = []
    from MAPstore.services.sale_policy import validate_sale_policy, customization_snapshot
    policies = {}
    custom_snapshots = []
    for (pid, vid, custom_key), n in merged.items():
        product = loaded.get(pid)
        if not product or not product.active or product.tenant_id != shop_id:
            raise HTTPException(404, f"product not found: {pid}")
        provider = getattr(product, "payment_provider", "waffo") or "waffo"
        if provider == "waffo" and not product.waffo_product_id:
            raise HTTPException(400, "product payment not configured")
        cfg = validate_sale_policy(vars(product), country=req.address.country)
        policies[pid] = cfg
        custom_snapshots.append(customization_snapshot(custom_by_key[(pid, vid, custom_key)], cfg))
        variant = await _resolve_variant(db, product, vid)
        lines.append((product, variant, n))
    if len(lines) > 1 and any(
            (getattr(p, "payment_provider", "waffo") or "waffo") == "waffo"
            for p, _, _ in lines):
        raise HTTPException(
            400, "multi-item orders currently support physical products only")
    if len({p.currency for p, _, _ in lines}) > 1:
        raise HTTPException(400, "cannot mix products with different currencies")

    physical_lines = [(p, v, n) for p, v, n in lines if policies[p.id].kind not in {"digital", "subscription"}]
    subscription = any(c.kind == "subscription" for c in policies.values())
    if subscription and (len(lines) != 1 or req.coupon_code):
        raise HTTPException(422, "subscriptions require a separate checkout without one-time coupons")
    if physical_lines:
        from thor.platform.infra.erp_storefront_client import erp_storefront_client
        await erp_storefront_client.sale_readiness(tenant_id=shop_id, country=req.address.country,
            lines=[{"product_id": p.id, "variant_id": getattr(v, "id", ""), "qty": n}
                   for p, v, n in physical_lines])
    zone = await _resolve_zone_for_products(
        db, [p for p, _, _ in physical_lines], req.address.country) if physical_lines else None
    if physical_lines and not zone:
        raise HTTPException(422, "shipping not available for this region")

    currency = lines[0][0].currency
    if req.currency and req.currency.strip().upper() != str(currency or "").upper():
        raise HTTPException(409, "checkout currency is stale")

    # Read mutable authorities once to verify that the submitted snapshot is
    # still current. The values produced here are never used as checkout
    # money; after this comparison the submitted snapshot is authoritative.
    current_bundle_snapshots: dict[str, dict] = {}
    for product, variant, n in physical_lines:
        if (variant is None
                and getattr(product, "product_kind", "simple") == "bundle"):
            try:
                current_bundle_snapshots[product.id] = await catalog_client.bundle_snapshot(
                    product.id, n, tenant_id=shop_id, db=db)
            except HTTPException:
                raise
            except Exception as exc:
                raise HTTPException(503, "bundle quote unavailable") from exc
            current_bundle = current_bundle_snapshots[product.id]
            if (current_bundle.get("parent_id") != product.id
                    or not current_bundle.get("bundle_version")
                    or not current_bundle.get("composition_version")
                    or not current_bundle.get("lines")):
                raise HTTPException(409, "bundle quote snapshot unavailable")

    quote_subtotal = sum(_variant_price(p, v) * n for p, v, n in lines)
    quote_weight_g = sum(
        _bundle_weight(current_bundle_snapshots, p.id,
                       _variant_weight(p, v) * n)
        if p.id in current_bundle_snapshots
        else _variant_weight(p, v) * n
        for p, v, n in physical_lines)
    quote_fee = (_quote_fee(zone, sum(n for _, _, n in physical_lines),
                            quote_weight_g, quote_subtotal)
                 if physical_lines else 0)
    from MAPstore.backend.platform_services.shop_tax import compute_tax
    quote_rule = await _resolve_tax_rule(db, shop_id, req.address.country)
    quote_tax = compute_tax(quote_rule, quote_subtotal, quote_fee)
    quote_tax_view = _quote_tax_public(quote_tax, quote_rule)
    quote_brokerage = _brokerage_public(zone, currency,
                                       physical=bool(physical_lines))
    current_quote_snapshot = _quote_snapshot(
        country=req.address.country, currency=currency, shop_id=shop_id,
        quoted=lines, zone=zone, subtotal_cents=quote_subtotal,
        shipping_fee_cents=quote_fee, total_weight_g=quote_weight_g,
        tax=quote_tax_view, brokerage=quote_brokerage,
        bundle_snapshots=current_bundle_snapshots)
    submitted_snapshot = req.quote_snapshot
    quote_snapshot = (current_quote_snapshot
                      if submitted_snapshot is None else submitted_snapshot)
    if not isinstance(quote_snapshot, dict):
        raise HTTPException(422, "quote_snapshot must be an object")
    if not secrets.compare_digest(quote_id, str(quote_snapshot.get("quote_id") or "")):
        raise HTTPException(
            status_code=409,
            detail={"code": "quote_stale",
                    "message": "shipping and landed-cost quote is stale",
                    "field": "quote_id"},
        )
    if submitted_snapshot is not None:
        # The client cannot alter a quote by copying its id: the id must be a
        # hash of the complete submitted snapshot, including delivery and
        # bundle identity.
        if (quote_snapshot.get("schema_version") != 1
                or quote_snapshot.get("country") != req.address.country.upper()
                or quote_snapshot.get("currency") != str(currency or "").upper()
                or quote_snapshot.get("shop_id") != shop_id
                or not _snapshot_money_is_well_formed(quote_snapshot)
                or not secrets.compare_digest(
                    quote_id, _quote_snapshot_id(quote_snapshot))):
            raise HTTPException(
                status_code=409,
                detail={"code": "quote_stale",
                        "message": "quote snapshot is not verifiable",
                        "field": "quote_snapshot"},
            )
        if not secrets.compare_digest(quote_id, current_quote_snapshot["quote_id"]):
            # Product/variant price, delivery identity, tax facts, brokerage,
            # or bundle version/composition changed. This is before Saga,
            # inventory, and payment.
            raise HTTPException(
                status_code=409,
                detail={"code": "quote_stale",
                        "message": "shipping and landed-cost quote is stale",
                        "field": "quote_id"},
            )
    incomplete = [name for name, fact in quote_snapshot["charges"].items()
                  if name in {"tax", "duty", "brokerage"}
                  and (fact.get("status") != "confirmed"
                       or fact.get("amount_cents") is None)]
    if incomplete:
        raise HTTPException(
            status_code=422,
            detail={"code": "fee_quote_incomplete",
                    "message": "Tax, duty, and brokerage must be quoted before checkout",
                    "missing": incomplete,
                    "action": "refresh_quote"},
        )
    if submitted_snapshot is None:
        raise HTTPException(
            status_code=422,
            detail={"code": "quote_snapshot_required",
                    "message": "The complete server quote snapshot is required",
                    "field": "quote_snapshot"},
        )

    # From this point onward all money facts come from this already-validated
    # snapshot.  In particular, do not re-read TaxRule after this boundary.
    quote_tax = _tax_breakdown_from_snapshot(quote_snapshot["tax"])
    quote_brokerage_cents = int(quote_snapshot["brokerage_fee_cents"] or 0)

    # Resolve the real acquirer before creating a saga or reserving inventory.
    # A delivery zone alone is not permission to create an unpaid order: when
    # the exact country/currency has no usable online acquirer, returning a
    # hosted-payment error after stock was reserved leaves avoidable recovery
    # work and can temporarily make sellable stock disappear.  Keep the
    # provider object for the later checkout call so the preflight and actual
    # payment creation use the same selected route.
    provider = getattr(lines[0][0], "payment_provider", "waffo") or "waffo"
    acquirer = None
    waffo_client = None
    if provider == "waffo":
        # The digital-product gateway is not a PaymentChannel adapter.  Check
        # its local credentials and the concrete remote product before the
        # durable saga/stock boundary, then reuse that exact client below.
        waffo_client = await _waffo_checkout_client_if_ready(lines[0][0])
        if waffo_client is None:
            raise HTTPException(
                502, "no payment channel available for this region")
    else:
        from MAPstore.backend.platform_services.payment import get_payment_provider

        try:
            acquirer = await get_payment_provider(
                db, country=req.address.country, currency=currency)
            supported_methods = {
                method.strip() for method in acquirer.supported_methods(
                    req.address.country.upper())
                if isinstance(method, str) and method.strip()
            }
        except Exception:  # provider configuration/readback is unavailable
            log.warning("payment preflight failed country=%s currency=%s",
                        req.address.country, currency, exc_info=True)
            raise HTTPException(
                502, "no payment channel available for this region") from None
        if (not acquirer.available() or acquirer.provider == "stub"
                or not supported_methods):
            raise HTTPException(
                502, "no payment channel available for this region")

    if subscription and (acquirer is None or acquirer.provider != "stripe"):
        raise HTTPException(422, "subscription requires an available Stripe Billing route")

    # 逐行原子扣库存（防超卖）：有规格扣 SKU 库存，无规格扣商品库存；
    # 任一行不足则回补已扣部分
    low_stock_hits: list[tuple[str, int, int]] = []
    stock_operation_key = f"checkout:{checkout_key}"
    adjusted_lines: list[dict] = []
    stock_plan: list[tuple[object, object, int]] = []
    bundle_components_by_parent: dict[str, list[dict]] = {}
    quoted_bundles = {
        str(bundle.get("parent_id") or ""): bundle
        for bundle in (quote_snapshot.get("bundles") or [])
        if isinstance(bundle, dict)
    }
    for product, variant, n in physical_lines:
        if variant is None and getattr(product, "product_kind", "simple") == "bundle":
            bundle = quoted_bundles.get(product.id)
            if (bundle is None or int(bundle.get("requested_qty") or 0) != n
                    or not bundle.get("bundle_version")
                    or not bundle.get("composition_version")):
                # This is a malformed/stale client snapshot, and must remain
                # before the saga and all remote side effects.
                raise HTTPException(
                    status_code=409,
                    detail={"code": "quote_stale",
                            "message": "bundle quote snapshot is stale",
                            "field": "quote_snapshot"},
                )
            child_lines = list(bundle.get("lines") or [])
            child_ids = list(dict.fromkeys(
                str(line.get("product_id") or "") for line in child_lines))
            child_products = await _load_products(
                db, child_ids)
            if len(child_products) != len(child_ids):
                raise HTTPException(409, "bundle child product unavailable")
            for child in child_products.values():
                child_cfg = validate_sale_policy(vars(child), country=req.address.country)
                if child_cfg.kind != "physical" or child_cfg.regulated_category != "none" or child_cfg.shipping_flags or child_cfg.lot_tracking:
                    raise HTTPException(422, "products with special delivery requirements must be purchased as individual lines")
            child_variants = await _load_variants(db, child_ids)
            bundle_components_by_parent[product.id] = [
                {"product_id": line["product_id"],
                 "variant_id": line.get("variant_id", "") or "",
                 "qty": int(line.get("component_qty") or 0),
                 "sku": line.get("sku", "") or ""}
                for line in child_lines]
            for line in child_lines:
                child = child_products.get(line.get("product_id"))
                variant_id = str(line.get("variant_id") or "")
                variant = next((candidate for candidate in child_variants.get(child.id, [])
                                if candidate.id == variant_id), None) if variant_id else None
                if child is None or (variant_id and variant is None):
                    raise HTTPException(409, "bundle child SKU unavailable")
                stock_plan.append((child, variant, int(line.get("qty") or 0)))
        else:
            stock_plan.append((product, variant, n))

    aggregated_stock = {}
    for product, variant, n in stock_plan:
        key = (product.id, getattr(variant, "id", ""))
        prior = aggregated_stock.get(key)
        aggregated_stock[key] = (product, variant, n + (prior[2] if prior else 0))
    stock_plan = list(aggregated_stock.values())

    # All customer-input and catalog/fulfillment preflight checks must finish
    # before a durable checkout intent is created.  Invalid requests must not
    # consume an idempotency key or leave an empty saga that blocks a corrected
    # retry.  Bundle expansion above is read-only; stock reservation starts
    # only after the saga below has committed its full recovery payload.
    # Reserve the key before any stock mutation or payment call.  The unique
    # index serializes concurrent double-clicks: the loser rolls back, reads
    # the committed winner, and returns its original response.  Deriving the
    # business order reference from the key makes a crash retry refer to the
    # same hosted-payment object.
    order_no = f"SHOP-{hashlib.sha256(checkout_key.encode()).hexdigest()[:20].upper()}"
    saga_id = await _start_checkout_saga(
        checkout_key=checkout_key, request_hash=request_hash,
        tenant_id=owner_tenant, order_no=order_no)
    marketing_session_id, marketing_content_source_id = await _checkout_marketing_attribution(
        db, request, req, shop_id, lines)
    order = Order(
        tenant_id=owner_tenant, user_id=owner_user, seller_tenant_id=shop_id,
        is_test=_is_test_order(guest_email), guest_email=guest_email,
        guest_token_hash=_hash_token(guest_token), order_no=order_no,
        checkout_idempotency_key=checkout_key,
        checkout_request_hash=request_hash,
        marketing_session_id=marketing_session_id,
        marketing_content_source_id=marketing_content_source_id,
    )
    # Keep the Order transaction pristine until the durable saga has recorded
    # the complete reservation intent and the hosted checkout outcome.  This
    # matters in SQLite deployments (and avoids holding a write lock in any
    # split deployment): saga checkpoints are committed independently before
    # remote side effects, while a failed checkout leaves no draft Order.
    saga_stock_lines = [{
        "product_id": product.id,
        "variant_id": variant.id if variant is not None else "",
        "qty": n,
        "idempotency_key": _stock_line_idempotency_key(
            checkout_key, product.id, getattr(variant, "id", "")),
    } for product, variant, n in stock_plan]
    # Persist the complete intended reservation before the first Catalog call.
    # Recovery replays each idempotent reservation before releasing it, so a
    # crash between a remote commit and a saga checkpoint cannot over-release.
    await _update_checkout_saga(
        saga_id, status="reserving", stock_operation_key=stock_operation_key,
        stock_lines=saga_stock_lines, payment_provider=provider)

    for product, variant, n in stock_plan:
        before = variant.stock if variant is not None else product.stock
        threshold = getattr(variant if variant is not None else product,
                            "safety_stock", 0)
        ok = await catalog_client.adjust_stock(
            [{"product_id": product.id,
              "variant_id": variant.id if variant is not None else "", "qty": n}],
            tenant_id=shop_id,
            idempotency_key=_stock_line_idempotency_key(
                checkout_key, product.id, getattr(variant, "id", "")),
            db=db)
        if not ok.get("ok"):
            await _release_checkout_stock(
                db, adjusted_lines, stock_operation_key, shop_id)
            label = product.name + (f" ({_variant_label(variant)})"
                                    if variant is not None else "")
            raise HTTPException(409, f"out of stock: {label}")
        adjusted_lines.append({"product_id": product.id,
                               "variant_id": variant.id if variant is not None else "",
                               "qty": n})
        if before >= threshold > before - n:
            name = product.name + (f" ({_variant_label(variant)})"
                                   if variant is not None else "")
            low_stock_hits.append((name, before - n, threshold))

    total_qty = sum(n for _, _, n in lines)
    # Catalog values were checked before the quote boundary. Use the captured
    # quote facts from here on, so concurrent mutations cannot change money.
    quote_line_snapshots = list(quote_snapshot["lines"])
    subtotal = int(quote_snapshot["subtotal_cents"])
    total_weight_g = int(quote_snapshot["total_weight_g"])
    fee = int(quote_snapshot["shipping_fee_cents"])
    await _update_checkout_saga(saga_id, status="inventory_reserved")
    # 促销：自动规则先算，优惠券后算；折扣快照进订单。优惠券仍仅限实体商品。
    discount = 0
    coupon_code_used = ""
    promo = None
    member_tier = ""
    if auth:
        # Member pricing is an ERP-owned fact. Never accept it from the
        # browser; an unavailable ERP simply withholds the discount and is
        # surfaced in logs without taking the entire checkout down.
        try:
            from thor.platform.infra.erp_customer_client import erp_customer_client
            member_tier = await erp_customer_client.member_tier(
                tenant_id=shop_id, user_id=auth.user_id)
        except Exception:  # noqa: BLE001 - safe pricing fallback, no grant
            log.warning("member tier lookup unavailable tenant=%s user=%s",
                        shop_id, auth.user_id, exc_info=True)
    if provider == "waffo" and req.coupon_code:
        raise HTTPException(
            400, "coupons currently support physical products only")
    promo = await apply_promos(
        db, tenant_id=shop_id,
        lines=[PromoLine(product_id=line["product_id"], qty=int(line["qty"]),
                         unit_price_cents=int(line["unit_price_cents"]))
               for line in quote_line_snapshots],
        coupon_code=(req.coupon_code or "") if provider != "waffo" else "",
        member_tier=member_tier, country=req.address.country,
        authenticated=auth is not None)
    if promo.reason:
        await _release_checkout_stock(
            db, adjusted_lines, stock_operation_key, shop_id)
        raise HTTPException(400, promo.reason)
    if promo.coupon_discount_cents > subtotal:
        await _release_checkout_stock(
            db, adjusted_lines, stock_operation_key, shop_id)
        raise HTTPException(400, "coupon discount exceeds order subtotal")
    discount = 0 if subscription else max(0, min(promo.total_discount_cents, subtotal))
    if req.coupon_code and promo.coupon_discount_cents > 0:
        coupon_code_used = req.coupon_code.strip().upper()
    # TaxRule was read and verified before the quote boundary; never re-read
    # it here, otherwise quote validation would have a TOCTOU gap.
    tax = quote_tax
    _warn_inclusive_price_tax_gap(req.address.country, tax, subtotal)
    total = subtotal + fee - discount + tax.payable_cents + quote_brokerage_cents
    if total < 50:
        await _release_checkout_stock(
            db, adjusted_lines, stock_operation_key, shop_id)
        raise HTTPException(
            400, "order total too small after discount, adjust items/coupon")
    # 汇率快照（B5-1）：此后 FxRate 怎么改都不影响这笔订单的折算结论。
    # 不锁的话，运营改一次汇率就会改写历史订单的账。
    from MAPstore.services.shop_common import lock_order_fx
    fx_rate, base_usd = await lock_order_fx(db, currency, total)
    order.currency = currency
    order.subtotal_cents = subtotal
    order.shipping_fee_cents = fee
    order.brokerage_fee_cents = quote_brokerage_cents
    order.total_cents = total
    order.quote_id = quote_snapshot["quote_id"]
    order.quote_snapshot = quote_snapshot
    order.discount_cents = discount
    order.coupon_code = coupon_code_used
    order.tax_cents = tax.tax_cents
    order.duty_cents = tax.duty_cents
    order.tax_rate_bps = tax.rate_bps
    order.incoterm = tax.incoterm
    order.fx_rate_to_usd = fx_rate
    order.base_amount_usd_cents = base_usd
    order.address = req.address.model_dump()
    # 行级分摊（B3-1）。折扣取的是**向买家收款时用的同一份**分摊结果，
    # 不是事后按比例重算——余数全甩最后一行，重算对不上实收金额。
    alloc_rows = [(line["product_name"], int(line["unit_price_cents"]),
                   int(line["qty"])) for line in quote_line_snapshots]
    line_discounts = (promo.line_discount_cents if promo is not None and not subscription
                      else allocate_discount(alloc_rows, discount))
    line_taxes = allocate_tax(alloc_rows, line_discounts,
                              _goods_share_of_tax(tax, subtotal, discount, fee))
    # 收银台：waffo 是数字商品专用分支（显式白名单）；其余一律走
    # PaymentProvider 选路，不再把 "stripe" 写死在下单路径里。
    user = await platform_client.user_brief(
        auth.user_id, db=db) if auth else None
    buyer_email = (user["email"] if user else None) or (guest_email or None)
    if provider != "waffo":
        from MAPstore.backend.platform_services.payment import PaymentError
        assert acquirer is not None  # preflight above selects physical checkout
        stripe_items = _stripe_items_with_discount(
            [(line["product_name"] + (f" — {line['variant_label']}"
                                      if line["variant_label"] else ""),
              int(line["unit_price_cents"]), int(line["qty"])
              ) for line in quote_line_snapshots], discount)
        if quote_brokerage_cents:
            stripe_items.append({"name": "Import brokerage",
                                 "unit_amount": quote_brokerage_cents,
                                 "quantity": 1})
        payment_metadata = {
            "tenant_id": owner_tenant, "kind": "shop",
            "quote_id": quote_snapshot["quote_id"],
            "quote_total_cents": str(quote_snapshot["total_cents"]),
            "brokerage_fee_cents": str(quote_brokerage_cents),
        }
        if subscription:
            cfg = policies[lines[0][0].id]
            payment_metadata.update(sale_kind="subscription", interval=cfg.interval,
                                    interval_count=str(cfg.interval_count))
        stripe_payload = {
            "quote_id": quote_snapshot["quote_id"],
            "quote_snapshot": quote_snapshot,
            "items": stripe_items, "currency": currency,
            "shipping_fee_cents": int(fee), "tax_cents": int(tax.payable_cents),
            "total_cents": int(total),
            "allowed_countries": [req.address.country.upper()] if physical_lines else [],
            "customer_email": buyer_email or "", "success_url": success_url,
            "cancel_url": cancel_url,
            "country": req.address.country,
            "metadata": payment_metadata,
            "idempotency_key": f"shop:{checkout_key}",
        }
        await _update_checkout_saga(
            saga_id, status="checkout_pending", checkout_payload=stripe_payload)
        try:
            checkout = await acquirer.create_checkout(
                order_no=order_no, currency=currency,
                items=stripe_items,
                shipping_fee_cents=fee,
                tax_cents=tax.payable_cents,
                allowed_countries=[req.address.country.upper()] if physical_lines else [],
                customer_email=buyer_email,
                success_url=success_url,
                cancel_url=cancel_url,
                country=req.address.country,
                metadata=payment_metadata,
                idempotency_key=f"shop:{checkout_key}")
        except PaymentError as e:
            await _release_checkout_stock(
                db, adjusted_lines, stock_operation_key, shop_id)
            await db.rollback()
            raise HTTPException(502, f"checkout unavailable: {e}")
        if not checkout.ok:
            await _release_checkout_stock(
                db, adjusted_lines, stock_operation_key, shop_id)
            await db.rollback()
            raise HTTPException(502,
                                f"checkout unavailable: {checkout.error}")
        order.stripe_session_id = checkout.provider_ref
        order.payment_provider = acquirer.provider
        checkout_url, expires_at = checkout.checkout_url, None
        await _update_checkout_saga(
            saga_id, status="checkout_created", provider_ref=checkout.provider_ref,
            checkout_url=checkout.checkout_url or "")
    else:
        # Waffo 收银台：priceSnapshot 按订单实付总额动态定价（含运费）
        product = lines[0][0]
        from thor.platform.infra.waffo import WaffoError
        assert waffo_client is not None  # verified before Saga/stock boundary
        try:
            waffo_payload = {
                "product_id": product.waffo_product_id, "currency": currency,
                "quote_id": quote_snapshot["quote_id"],
                "quote_snapshot": quote_snapshot,
                "total_cents": int(total),
                "customer_email": buyer_email or "", "success_url": success_url,
                "external_order_id": f"shop:{checkout_key}",
                "expires_in_seconds": 1800,
                "price_snapshot": {"amount": f"{total / 100:.2f}",
                                   "taxCategory": "digital_goods"},
            }
            await _update_checkout_saga(
                saga_id, status="checkout_pending", checkout_payload=waffo_payload)
            session = await waffo_client.create_checkout_session(
                product.waffo_product_id, currency,
                buyer_email=buyer_email,
                success_url=success_url,
                metadata={"tenant_id": owner_tenant, "order_no": order_no,
                          "kind": "shop"},
                # Waffo's merchant external id is its idempotency primitive.
                # It must be based on the browser checkout key rather than an
                # uncommitted local row id or a timestamp-derived order number.
                external_order_id=f"shop:{checkout_key}",
                expires_in_seconds=1800,
                price_snapshot={"amount": f"{total / 100:.2f}",
                                "taxCategory": "digital_goods"})
        except WaffoError as e:
            await _release_checkout_stock(
                db, adjusted_lines, stock_operation_key, shop_id)
            await db.rollback()
            raise HTTPException(502, f"checkout unavailable: {e}")
        order.waffo_session_id = session.get("sessionId", "")
        order.payment_provider = "waffo"     # B6-2
        checkout_url = session.get("checkoutUrl")
        expires_at = session.get("expiresAt")
        await _update_checkout_saga(
            saga_id, status="checkout_created",
            provider_ref=session.get("sessionId", ""),
            checkout_url=checkout_url or "")

    # Only now materialize the Order and its ERP outbox in one final local
    # transaction.  If the process dies before this commit, the independent
    # saga still has enough data to replay/compensate Catalog and Stripe.
    db.add(order)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        replay = await _idempotent_checkout_replay(db, checkout_key, request_hash)
        if replay is not None:
            return replay
        raise HTTPException(409, "checkout attempt is in progress, please retry")
    for idx, (product, variant, n) in enumerate(lines):
        quote_line = quote_line_snapshots[idx]
        db.add(OrderItem(
            tenant_id=owner_tenant, order_id=order.id,
            product_id=quote_line["product_id"],
            product_name=quote_line["product_name"],
            unit_price_cents=int(quote_line["unit_price_cents"]),
            qty=int(quote_line["qty"]),
            discount_cents=line_discounts[idx], tax_cents=line_taxes[idx],
            variant_id=quote_line["variant_id"],
            variant_sku=quote_line["variant_sku"],
            variant_label=quote_line["variant_label"],
            sale_snapshot=policies[product.id].model_dump(mode="json"),
            customization=custom_snapshots[idx],
            bundle_components=bundle_components_by_parent.get(product.id, [])))

    # Record the cross-service ERP handoff in the same ORDER transaction.  The
    # order service never invokes ERP while this transaction is open; the
    # dedicated outbox worker delivers the committed DTO later.
    from MAPstore.services.shop_order.erp_stock_outbox import enqueue_stock_adjustments
    try:
        await enqueue_stock_adjustments(
            db, tenant_id=shop_id, order_id=order.id,
            lines=[{"product_id": p.id,
                     "variant_id": v.id if v is not None else "", "qty": q}
                   for p, v, q in stock_plan],
            rollback=False, reason="商城订单", operation_key="checkout")
    except Exception:
        await _release_checkout_stock(
            db, adjusted_lines, stock_operation_key, shop_id)
        await db.rollback()
        raise
    order.checkout_url = checkout_url or ""
    order.checkout_expires_at = str(expires_at or "")
    _queue_order_event(
        db, tenant_id=owner_tenant, event_type="order.created",
        idempotency_key=f"order:{order.id}:created",
        aggregate_type="order", aggregate_id=order.id,
        payload={"order_id": order.id, "order_no": order.order_no,
                 "status": order.status,
                 "total_cents": order.total_cents,
                 "item_count": len(lines)})
    await db.commit()
    try:
        await _update_checkout_saga(
            saga_id, status="committed", order_id=order.id,
            provider_ref=(order.stripe_session_id or order.waffo_session_id or ""),
            checkout_url=order.checkout_url or "")
    except Exception:  # durable saga remains visible for reconciliation
        log.exception("checkout saga checkpoint failed after order commit=%s",
                      order.order_no)

    # 通知类（失败仅日志，不影响下单结果）
    await shop_mail.notify_placed(
        db, order,
        [OrderItem(product_name=p.name, qty=n,
                   unit_price_cents=_variant_price(p, v),
                   variant_label=(_variant_label(v)
                                  if v is not None else ""))
         for p, v, n in lines])
    for name, stock, threshold in low_stock_hits:
        await shop_mail.notify_low_stock(name, stock, threshold)

    # 访客令牌只在此首个成功响应里返回一次；库里只存哈希。
    return _checkout_response(order, guest_token or None)


# ---------- 我的订单 ----------
def _stock_target(item) -> tuple[object, str]:
    """订单行对应的库存归属：有规格算 SKU，无规格算商品主档。"""
    vid = getattr(item, "variant_id", "") or ""
    return ("variant" if vid else "product", vid or item.product_id)


def _item_stock_rows(item, quantity: int) -> list[tuple[str, str, int]]:
    """展开订单行的库存快照；普通行保持原 product/variant 目标。"""
    if (getattr(item, "sale_snapshot", None) or {}).get("kind") in {"digital", "subscription"}:
        return []
    components = getattr(item, "bundle_components", None) or []
    if components:
        return [(str(row["product_id"]), str(row.get("variant_id") or ""),
                 int(row["qty"]) * quantity)
                for row in components]
    return [(item.product_id, getattr(item, "variant_id", "") or "", quantity)]


def _stock_target_row(product_id: str, variant_id: str):
    return ("variant" if variant_id else "product", variant_id or product_id)


async def _unshipped_units(db, order) -> int:
    """该订单还有多少件没发出去。0 表示整单已发完，退款时无货可补。"""
    total = await db.scalar(
        select(func.coalesce(
            func.sum(OrderItem.qty - OrderItem.shipped_qty), 0))
        .where(OrderItem.order_id == order.id))
    return max(0, int(total or 0))


async def _restock_order(db, order) -> int:
    """按订单行回补**未发货**的量；返回回补总件数。

    回补量是 ``qty - shipped_qty``，不是 ``qty``。B2-3 起部分发货真实存在，
    按整单回补会把**已经发出去的货**也算回库存——账面有货、货架没货，接着就
    是超卖。反过来，因为「状态不是 paid」就一件都不补，那些没发出去的货会从
    库存里凭空消失。两头都是实打实的损失，所以只能按行算。

    取消路径（买家取消 / 超时取消）上 ``shipped_qty`` 恒为 0，行为与此前一致。
    """
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    rows = [(it, max(0, int(it.qty or 0) - int(it.shipped_qty or 0)))
            for it in items]
    rows = [(it, back) for it, back in rows if back > 0]
    stock_rows = [row for it, back in rows
                  for row in _item_stock_rows(it, back)]
    if not stock_rows:
        return 0
    result = await catalog_client.adjust_stock(
        [{"product_id": pid, "variant_id": vid, "qty": back}
         for pid, vid, back in stock_rows], release=True,
        tenant_id=order.seller_tenant_id or order.tenant_id,
        idempotency_key=f"order:{order.id}:restock", db=db)
    if not result.get("ok"):
        # Catalog is the stock authority. Never persist the order-side ERP
        # compensation intent when the authoritative release was rejected;
        # otherwise ERP would report stock that the storefront cannot sell.
        # Raising leaves the cancellation/refund transaction retryable.
        raise HTTPException(503, "catalog stock compensation rejected")
    from MAPstore.services.shop_order.erp_stock_outbox import enqueue_stock_adjustments
    await enqueue_stock_adjustments(
        db, tenant_id=order.seller_tenant_id or order.tenant_id,
        order_id=order.id,
        lines=[{"product_id": pid, "variant_id": vid, "qty": back}
               for pid, vid, back in stock_rows],
        rollback=True, reason="订单取消/退款回补", operation_key="restock")
    return sum(back for _, back in rows)


async def _rededuct_stock(db, order) -> bool:
    """原子重新扣库存（已取消订单复活用）；任一行不足则回滚已扣部分并返回 False。"""
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    stock_rows = [row for it in items for row in _item_stock_rows(it, it.qty)]
    if not stock_rows:
        return True
    ok = await catalog_client.adjust_stock(
        [{"product_id": pid, "variant_id": vid, "qty": qty}
         for pid, vid, qty in stock_rows],
        tenant_id=order.seller_tenant_id or order.tenant_id,
        idempotency_key=f"order:{order.id}:rededuct", db=db)
    if not ok.get("ok"):
        return False
    from MAPstore.services.shop_order.erp_stock_outbox import enqueue_stock_adjustments
    await enqueue_stock_adjustments(
        db, tenant_id=order.seller_tenant_id or order.tenant_id,
        order_id=order.id,
        lines=[{"product_id": pid, "variant_id": vid, "qty": qty}
               for pid, vid, qty in stock_rows],
        rollback=False, reason="商城订单", operation_key="rededuct")
    return True


async def _notify_paid(db, order) -> None:
    from MAPstore.backend.platform_services.shop_mail import notify_paid
    try:
        items = (await db.scalars(select(OrderItem).where(
            OrderItem.order_id == order.id))).all()
        await notify_paid(db, order, items)
    except Exception:  # noqa: BLE001 - payment confirmation is authoritative
        log.warning("paid notification failed order=%s", order.order_no,
                    exc_info=True)


@router.post("/orders/{order_id}/pay")
async def pay_order(order_id: str, auth: AuthContext = Depends(get_auth),
                    db=Depends(get_db)):
    """继续支付：复用仍有效的 Stripe 会话，失效则重建。"""
    success_url, cancel_url = _checkout_return_urls()
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status != "pending_payment":
        raise HTTPException(409, f"order not payable in status '{order.status}'")
    if not order.stripe_session_id:
        raise HTTPException(400, "order payment channel unavailable")
    from MAPstore.backend.platform_services.payment import PaymentError, get_payment_provider
    acquirer = await get_payment_provider(db, order.payment_provider or "stripe")
    session: dict = {}
    try:
        session = await acquirer.retrieve(
            order.stripe_session_id)
    except PaymentError:
        await _emit_quote_signal(db, "payment_status_unknown",
                                 tenant_id=order.tenant_id,
                                 merchant_id=(order.seller_tenant_id or order.tenant_id))
        raise HTTPException(502, "payment status unavailable; please retry") from None
    if session.get("payment_status") == "paid":
        # Stripe 已收款但 webhook 未落地 → 直接对账确认
        if session.get('mode') == 'subscription':
            from MAPstore.services.shop_order.subscriptions import reconcile_subscription_checkout
            confirmed = await reconcile_subscription_checkout(db, session)
        else:
            confirmed = await confirm_shop_order(
                db, order.order_no, session.get("payment_intent") or "",
                amount_cents=session.get("amount_total"), currency=session.get("currency"))
        if not confirmed:
            raise HTTPException(
                502, "paid session could not be reconciled; support has been notified")
        await db.commit()
        return {"order_no": order.order_no, "checkout_url": "", "paid": True}
    if session.get("status") == "open" and session.get("url"):
        return {"order_no": order.order_no,
                "checkout_url": session["url"], "paid": False}
    # 会话已失效 → 重建（沿用下单时的商品行/运费/分区国家，支持多行）
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    if not items:
        raise HTTPException(409, "order items mismatch")
    loaded = await _load_products(db, [it.product_id for it in items])
    physical_items = [it for it in items if (it.sale_snapshot or {}).get("kind") not in {"digital", "subscription"}]
    zone = await _resolve_zone_for_products(
        db, [loaded[it.product_id] for it in physical_items if it.product_id in loaded],
        (order.address or {}).get("country", "")) if physical_items else None
    if physical_items and not zone:
        raise HTTPException(422, "shipping zone no longer available")
    user = await platform_client.user_brief(auth.user_id, db=db)
    stripe_items = _stripe_items_with_discount(
        [(it.product_name + (f" — {it.variant_label}"
                             if getattr(it, 'variant_label', '') else ''),
          it.unit_price_cents, it.qty) for it in items],
        order.discount_cents)
    payment_metadata = {"tenant_id": order.tenant_id, "kind": "shop"}
    cfg = items[0].sale_snapshot or {}
    if cfg.get('kind') == 'subscription':
        payment_metadata.update(sale_kind='subscription', interval=cfg['interval'], interval_count=str(cfg['interval_count']))
    try:
        new_checkout = await acquirer.create_checkout(
            order_no=order.order_no, currency=order.currency,
            items=stripe_items,
            shipping_fee_cents=order.shipping_fee_cents,
            # 沿用下单时的税费快照，重建会话不能少收
            tax_cents=_order_collected_tax(order),
            allowed_countries=[str((order.address or {}).get("country") or "").upper()] if physical_items else [],
            customer_email=user["email"] or None,
            success_url=success_url,
            cancel_url=cancel_url,
            metadata=payment_metadata,
            # A deliberate resume is a new checkout session, but retrying the
            # same resume request must not create two sessions.
            idempotency_key=(f"shop:resume:{order.id}:{order.stripe_session_id}")[:128])
    except PaymentError as e:
        raise HTTPException(502, f"checkout unavailable: {e}")
    if not new_checkout.ok:
        raise HTTPException(502,
                            f"checkout unavailable: {new_checkout.error}")
    order.stripe_session_id = new_checkout.provider_ref
    order.payment_provider = acquirer.provider
    await db.commit()
    return {"order_no": order.order_no,
            "checkout_url": new_checkout.checkout_url, "paid": False}


@router.post("/orders/{order_id}/cancel")
async def cancel_order(order_id: str, auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db)):
    """买家主动取消未支付订单并回补库存（取消后仍付款由 webhook 复活/退款兜底）。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status != "pending_payment":
        raise HTTPException(
            409, f"order not cancellable in status '{order.status}'")
    try:
        await osm.transition(db, order, osm.CANCELLED, reason="buyer cancel")
    except osm.StaleOrderTransition:
        # 上面那个 if 只是读时快照，真正的判定在 CAS：买家点取消的同一刻支付
        # webhook 到达，就会走到这里。钱已经收了，不能再当作未支付订单取消，
        # 否则库存被回补而订单实际已成立。
        raise HTTPException(409, "order changed concurrently, please retry")
    await _restock_order(db, order)
    await db.commit()
    return {"ok": True, "status": "cancelled"}


def _order_item_public(i) -> dict:
    """订单行公开视图；规格取下单时的快照，不回查当前 SKU。"""
    from MAPstore.services.sale_policy import public_sale_policy
    return {"id": i.id, "sale_policy": public_sale_policy(getattr(i, "sale_snapshot", None)),
            "customization": getattr(i, "customization", None) or {},
            "product_name": i.product_name,
            "product_id": i.product_id,
            "variant_id": getattr(i, "variant_id", "") or "",
            "unit_price_cents": i.unit_price_cents, "qty": i.qty,
            "variant_sku": getattr(i, "variant_sku", "") or "",
            "variant_label": getattr(i, "variant_label", "") or ""}


def _order_public(o: Order) -> dict:
    return {"id": o.id, "order_no": o.order_no, "status": o.status,
            "currency": o.currency, "subtotal_cents": o.subtotal_cents,
            "shipping_fee_cents": o.shipping_fee_cents,
            "brokerage_fee_cents": getattr(o, "brokerage_fee_cents", 0) or 0,
            "discount_cents": o.discount_cents,
            "coupon_code": o.coupon_code,
            "total_cents": o.total_cents, "address": o.address,
            "refunded_cents": getattr(o, "refunded_cents", 0) or 0,
            "tax_cents": getattr(o, "tax_cents", 0) or 0,
            "duty_cents": getattr(o, "duty_cents", 0) or 0,
            "incoterm": getattr(o, "incoterm", "DDP") or "DDP",
            "quote_id": getattr(o, "quote_id", "") or "",
            "quote_snapshot": getattr(o, "quote_snapshot", None) or {},
            "charges": _order_charge_breakdown(o),
            "tax_collected_cents": _order_collected_tax(o),
            "paid_at": o.paid_at.isoformat() if o.paid_at else None,
            "created_at": o.created_at.isoformat()}


@router.get("/orders")
async def my_orders(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = (await db.scalars(select(Order).where(Order.user_id == auth.user_id)
                             .order_by(Order.created_at.desc()))).all()
    order_ids = [o.id for o in rows]
    items_by_order: dict[str, list] = {}
    refund_by_order: dict[str, RefundRequest] = {}
    receipts_by_order: dict[str, list] = {}
    shipments_by_order: dict[str, list[Shipment]] = {}
    if order_ids:
        for it in (await db.scalars(select(OrderItem).where(
                OrderItem.order_id.in_(order_ids)))).all():
            items_by_order.setdefault(it.order_id, []).append(it)
        # 升序遍历，后写覆盖 → 留下每单最新一条退款申请的状态
        for rr in (await db.scalars(select(RefundRequest).where(
                RefundRequest.order_id.in_(order_ids))
                .order_by(RefundRequest.created_at.asc()))).all():
            refund_by_order[rr.order_id] = rr
        from MAPstore.backend.domain.commerce_order_models import PaymentRefundReceipt
        for receipt in (await db.scalars(select(PaymentRefundReceipt).where(
                PaymentRefundReceipt.order_id.in_(order_ids)))).all():
            receipts_by_order.setdefault(receipt.order_id, []).append(receipt)
        for shipment in (await db.scalars(
                select(Shipment).where(Shipment.order_id.in_(order_ids)))).all():
            shipments_by_order.setdefault(shipment.order_id, []).append(shipment)
    out = []
    for o in rows:
        d = _order_public(o)
        d["items"] = [_order_item_public(i)
                      for i in items_by_order.get(o.id, [])]
        refund_request = refund_by_order.get(o.id)
        d["refund_request"] = refund_request.status if refund_request else None
        from MAPstore.services.shop_order.refund_summary import summarize_refunds
        d["refund_summary"] = summarize_refunds(
            o, refund_request, receipts_by_order.get(o.id, []))
        from MAPstore.services.shop_order.transaction_status import summarize_fulfillment
        fulfillment = summarize_fulfillment(shipments_by_order.get(o.id, []))
        d["fulfillment_summary"] = fulfillment
        # Compatibility field for clients that predate the package aggregate.
        d["shipment_status"] = fulfillment["status"]
        out.append(d)
    return {"orders": out}


@router.get("/orders/{order_id}")
async def order_detail(order_id: str,
                       auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    order = await db.get(Order, order_id)
    if not order or not order.user_id or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    return await _order_detail_payload(db, order)


async def _order_detail_payload(db, order) -> dict:
    """订单详情载荷（登录用户与访客查询共用，避免两处渲染逻辑漂移）。"""
    d = _order_public(order)
    items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    d["items"] = [_order_item_public(i) for i in items]
    rr = await db.scalar(select(RefundRequest).where(
        RefundRequest.order_id == order.id)
        .order_by(RefundRequest.created_at.desc()))
    d["refund_request"] = rr.status if rr else None
    from MAPstore.backend.domain.commerce_order_models import PaymentRefundReceipt
    receipts = (await db.scalars(select(PaymentRefundReceipt).where(
        PaymentRefundReceipt.order_id == order.id))).all()
    from MAPstore.services.shop_order.refund_summary import summarize_refunds
    d["refund_summary"] = summarize_refunds(order, rr, receipts)
    d["shipments"] = await _shipments_public(db, order, items)
    from MAPstore.services.shop_order.transaction_status import summarize_fulfillment
    d["fulfillment_summary"] = summarize_fulfillment(d["shipments"])
    # 兼容字段：外部对接方可能仍在读单数 shipment。取**最近**一条而不是任意
    # 一条——B2-1 去掉 order_id 唯一约束后，原来的 scalar() 会在多运单下静默
    # 返回任取的一行，页面上就会出现「运单号时有时无、刷新一次换一个」。
    d["shipment"] = d["shipments"][-1] if d["shipments"] else None
    return d


async def _shipments_public(db, order, items) -> list[dict]:
    """该订单的全部运单，按发出时间升序；含每个包裹装了哪几行、各几件。

    部分发货的意义就在这份明细上：买家要能看出「三件里先发了一件、在路上，
    另外两件还没出库」。只给一个订单级状态是答不了这个问题的。
    """
    shipments = (await db.scalars(
        select(Shipment).where(Shipment.order_id == order.id)
        .order_by(Shipment.shipped_at))).all()
    if not shipments:
        return []

    # 一次取全，别在循环里查——运单数虽小，但订单详情是热路径。
    ship_ids = [s.id for s in shipments]
    events = (await db.scalars(
        select(TrackingEvent).where(TrackingEvent.shipment_id.in_(ship_ids))
        .order_by(TrackingEvent.occurred_at.desc()))).all()
    lines = (await db.scalars(
        select(ShipmentItem)
        .where(ShipmentItem.shipment_id.in_(ship_ids)))).all()

    events_by_ship: dict[str, list] = {}
    for e in events:
        events_by_ship.setdefault(e.shipment_id, []).append(e)
    lines_by_ship: dict[str, list] = {}
    for line in lines:
        lines_by_ship.setdefault(line.shipment_id, []).append(line)
    name_by_item = {i.id: i.product_name for i in items}

    return [{
        "id": s.id,
        "carrier": s.carrier, "tracking_no": s.tracking_no,
        "status": s.status,
        "shipped_at": s.shipped_at.isoformat() if s.shipped_at else None,
        "delivered_at": (s.delivered_at.isoformat()
                         if s.delivered_at else None),
        "items": [{"order_item_id": line.order_item_id,
                   "product_name": name_by_item.get(line.order_item_id, ""),
                   "qty": int(line.qty or 0)}
                  for line in lines_by_ship.get(s.id, [])],
        "events": [{"occurred_at": (e.occurred_at.isoformat()
                                    if e.occurred_at else None),
                    "location": e.location or "",
                    "description": e.description or ""}
                   for e in events_by_ship.get(s.id, [])],
    } for s in shipments]


# ---------- 售后与收货 ----------
class RefundRequestIn(BaseModel):
    reason: str = Field("", max_length=500)
    # 部分退款金额（分）；省略或 null 表示全额退款
    amount_cents: int | None = Field(None, ge=1)


# 已付款、已发货、已妥投均可申请售后（跨境商品多在收货后才发现问题）。
# 已部分退款的订单也在内——剩余金额仍可再退，挡住会让第二次售后无路可走。
REFUNDABLE_STATUSES = osm.REFUNDABLE_STATUSES


@router.post("/orders/{order_id}/refund-request")
async def request_refund(order_id: str, req: RefundRequestIn,
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db)):
    """买家发起退款申请（含已发货/已妥投），管理端审批后原路退款。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status not in REFUNDABLE_STATUSES:
        raise HTTPException(
            409, f"order not refundable in status '{order.status}'")
    amount = req.amount_cents or 0
    remaining = max(0, int(order.total_cents or 0)
                    - int(getattr(order, "refunded_cents", 0) or 0))
    if amount and amount > remaining:
        raise HTTPException(400, "refund amount exceeds remaining refundable balance")
    existing = await db.scalar(select(RefundRequest).where(
        RefundRequest.order_id == order.id,
        RefundRequest.status == "pending"))
    if existing:
        raise HTTPException(409, "refund request already pending")
    rr = RefundRequest(tenant_id=auth.tenant_id, user_id=auth.user_id,
                       order_id=order.id, reason=req.reason,
                       amount_cents=amount)
    db.add(rr)
    await db.commit()
    from MAPstore.backend.platform_services.shop_mail import notify_refund_request
    await notify_refund_request(db, order, req.reason)
    return {"ok": True, "refund_request_id": rr.id, "status": "pending",
            "amount_cents": amount or remaining,
            "partial": bool(amount and amount < remaining)}


@router.post("/orders/{order_id}/refund-request/cancel")
async def cancel_refund_request(order_id: str,
                                auth: AuthContext = Depends(get_auth),
                                db=Depends(get_db)):
    """买家撤销待审批的退款申请；撤销后可重新发起。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    rr = await db.scalar(select(RefundRequest).where(
        RefundRequest.order_id == order.id,
        RefundRequest.status == "pending"))
    if not rr:
        raise HTTPException(409, "no pending refund request")
    rr.status = "withdrawn"
    await db.commit()
    return {"ok": True, "status": "withdrawn"}


@router.post("/orders/{order_id}/confirm-receipt")
async def confirm_receipt(order_id: str,
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db)):
    """买家确认收货：shipped → delivered（不依赖物流轨迹自动妥投）。"""
    order = await db.get(Order, order_id)
    if not order or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    if order.status not in {"shipped", osm.PARTIALLY_REFUNDED}:
        raise HTTPException(
            409, f"order not confirmable in status '{order.status}'")
    shipments = (await db.scalars(select(Shipment).where(
        Shipment.order_id == order.id))).all()
    if not shipments:
        raise HTTPException(409, "order has no shipment to confirm")
    try:
        await osm.transition(db, order, osm.DELIVERED,
                             reason="buyer confirmed receipt")
    except osm.StaleOrderTransition:
        raise HTTPException(409, "order changed concurrently, please retry")
    # 买家确认收货是对**整单**的确认，所以每个包裹都要标妥投。此前这里是
    # scalar()，多运单下只会标到任取的一条，其余永远停在 in_transit——轨迹
    # 轮询还会继续查它们，页面上也显示成「还在路上」。
    now = datetime.utcnow()
    for shipment in shipments:
        if shipment.status != "delivered":
            shipment.status = "delivered"
            shipment.delivered_at = now
    await db.commit()
    return {"ok": True, "status": "delivered"}


# ---------- 访客订单查询与认领 ----------
class GuestLookupIn(BaseModel):
    order_no: str = Field(..., max_length=32)
    token: str = Field(..., max_length=128)


async def _guest_order(db, order_no: str, token: str) -> Order:
    """按订单号 + 令牌取访客订单；两者都对才放行。

    只有订单号不足以访问——订单号含时间戳可被枚举，令牌才是凭据。
    """
    order = await db.scalar(select(Order).where(
        Order.order_no == (order_no or "").strip()))
    digest = _hash_token((token or "").strip())
    stored = getattr(order, "guest_token_hash", "") if order else ""
    if not order or not stored or not digest:
        raise HTTPException(404, "order not found")
    if not secrets.compare_digest(stored, digest):
        raise HTTPException(404, "order not found")
    return order


@router.post("/guest/orders/lookup")
async def guest_order_lookup(req: GuestLookupIn, db=Depends(get_db)):
    """访客凭订单号 + 令牌查订单详情与物流（免登录）。"""
    order = await _guest_order(db, req.order_no, req.token)
    return await _order_detail_payload(db, order)


@router.post("/guest/orders/cancel")
async def guest_cancel_order(req: GuestLookupIn, db=Depends(get_db)):
    order = await _guest_order(db, req.order_no, req.token)
    if order.status != "pending_payment":
        raise HTTPException(
            409, f"order not cancellable in status '{order.status}'")
    try:
        await osm.transition(db, order, osm.CANCELLED, reason="buyer cancel")
    except osm.StaleOrderTransition:
        # 上面那个 if 只是读时快照，真正的判定在 CAS：买家点取消的同一刻支付
        # webhook 到达，就会走到这里。钱已经收了，不能再当作未支付订单取消，
        # 否则库存被回补而订单实际已成立。
        raise HTTPException(409, "order changed concurrently, please retry")
    await _restock_order(db, order)
    await db.commit()
    return {"ok": True, "status": "cancelled"}


@router.post("/orders/claim")
async def claim_guest_order(req: GuestLookupIn,
                            auth: AuthContext = Depends(get_auth),
                            db=Depends(get_db)):
    """已登录用户认领自己此前的访客订单，之后可在「我的订单」里管理。"""
    order = await _guest_order(db, req.order_no, req.token)
    if order.user_id:
        raise HTTPException(409, "order already belongs to an account")
    order.user_id = auth.user_id
    order.tenant_id = auth.tenant_id
    order.guest_token_hash = ""      # 认领后令牌作废，避免旧链接继续可用
    await db.execute(update(OrderItem).where(
        OrderItem.order_id == order.id).values(tenant_id=auth.tenant_id))
    await db.commit()
    return {"ok": True, "order_id": order.id, "order_no": order.order_no}


# ---------- 商品评价 ----------
class ReviewIn(BaseModel):
    order_item_id: str
    rating: int = Field(..., ge=1, le=5)
    title: str = Field("", max_length=128)
    body: str = Field("", max_length=2000)
    display_name: str = Field("", max_length=64)


def _review_public(r: ProductReview) -> dict:
    return {"id": r.id, "rating": r.rating, "title": r.title, "body": r.body,
            "display_name": r.display_name or "Anonymous",
            "variant_sku": r.variant_sku, "reply": r.reply,
            "created_at": r.created_at.isoformat()}


class ReturnItemIn(BaseModel):
    order_item_id: str
    qty: int = Field(..., ge=1, le=99)


class ReturnRequestIn(BaseModel):
    reason: str = Field("", max_length=500)
    # 留空表示整单退货
    items: list[ReturnItemIn] | None = None


class ReturnShipIn(BaseModel):
    carrier: str = Field(..., max_length=64)
    tracking_no: str = Field(..., max_length=128)


# 已发货 / 已妥投的订单才谈得上退货（未发货直接走退款即可）
RETURNABLE_STATUSES = ("shipped", "delivered", osm.PARTIALLY_REFUNDED)


def _return_public(r: ReturnRequest) -> dict:
    return {"id": r.id, "rma_no": r.rma_no, "order_id": r.order_id,
            "status": r.status, "reason": r.reason, "items": r.items or [],
            "refund_amount_cents": r.refund_amount_cents,
            "return_address": r.return_address or {},
            "carrier": r.carrier, "tracking_no": r.tracking_no,
            "note": r.note,
            "created_at": r.created_at.isoformat(),
            "approved_at": r.approved_at.isoformat() if r.approved_at else None,
            "shipped_at": r.shipped_at.isoformat() if r.shipped_at else None,
            "received_at": r.received_at.isoformat() if r.received_at else None,
            "refunded_at": (r.refunded_at.isoformat()
                            if r.refunded_at else None)}


async def _owned_order(db, order_id: str, auth: AuthContext) -> Order:
    order = await db.get(Order, order_id)
    if not order or not order.user_id or order.user_id != auth.user_id:
        raise HTTPException(404, "order not found")
    return order


@router.post("/orders/{order_id}/returns")
async def create_return(order_id: str, req: ReturnRequestIn,
                        auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    """买家发起退货申请；可整单退，也可指定行与数量部分退。"""
    from MAPstore.backend.platform_services.shop_rma import (REFUNDED as RMA_REFUNDED,
                                                build_return_items, is_terminal,
                                                refundable_tax_cents,
                                                suggested_refund_cents)
    order = await _owned_order(db, order_id, auth)
    if order.status not in RETURNABLE_STATUSES:
        raise HTTPException(
            409, f"order not returnable in status '{order.status}'")
    if order.status == osm.PARTIALLY_REFUNDED:
        shipped = await db.scalar(select(Shipment.id).where(
            Shipment.order_id == order.id).limit(1))
        if not shipped:
            raise HTTPException(409, "order has no shipped goods eligible for return")
    existing = (await db.scalars(select(ReturnRequest).where(
        ReturnRequest.order_id == order.id))).all()
    if any(not is_terminal(r.status) for r in existing):
        raise HTTPException(409, "an open return already exists for this order")

    order_items = (await db.scalars(select(OrderItem).where(
        OrderItem.order_id == order.id))).all()
    try:
        items = build_return_items(
            order_items, [i.model_dump() for i in (req.items or [])])
    except ValueError as e:
        raise HTTPException(400, str(e))

    # A completed RMA consumes the returned quantity on each original order
    # line.  Order status alone cannot carry this information: a partial
    # refund intentionally remains eligible for the *other* shipped units.
    # Without this ledger check a buyer could complete one RMA and open a
    # second one for the same physical units after the first became terminal.
    returned_qty_by_item: dict[str, int] = {}
    for previous in existing:
        if previous.status != RMA_REFUNDED:
            continue
        for line in previous.items or []:
            item_id = str(line.get("order_item_id") or "")
            returned_qty_by_item[item_id] = returned_qty_by_item.get(item_id, 0) + int(
                line.get("qty") or 0)
    ordered_qty_by_item = {item.id: int(item.qty or 0) for item in order_items}
    for line in items:
        item_id = line["order_item_id"]
        if int(line["qty"] or 0) + returned_qty_by_item.get(item_id, 0) > ordered_qty_by_item.get(item_id, 0):
            raise HTTPException(409, "return qty exceeds remaining eligible quantity")

    rma = ReturnRequest(
        tenant_id=auth.tenant_id, user_id=auth.user_id, order_id=order.id,
        rma_no=f"RMA-{int(time.time() * 1000)}-{random.randint(100, 999)}",
        reason=req.reason.strip(), items=items,
        # 传折扣与商品毛额，让建议退款额扣掉折扣分摊；不传就是按毛价超退。
        # line_alloc_total 是该订单**所有行**的分摊之和：只有它与订单级折扣
        # 对得上，才说明这单是 B3-1 之后下的、行级值可信，可以按行推导。
        # 退款额 = 行净额 + 行税额（B3-3）。买家付过的税，货退了就该退给他；
        # 但税**不进商家分账冲回**，审批退款时会把两部分分开传。
        refund_amount_cents=min(
            suggested_refund_cents(
                items, discount_cents=int(order.discount_cents or 0),
                subtotal_cents=int(order.subtotal_cents or 0),
                line_alloc_total=sum(int(i.discount_cents or 0)
                                     for i in order_items))
            + refundable_tax_cents(items),
            max(0, int(order.total_cents or 0)
                - int(getattr(order, "refunded_cents", 0) or 0))))
    db.add(rma)
    await db.commit()
    return _return_public(rma)


@router.get("/returns")
async def my_returns(auth: AuthContext = Depends(get_auth), db=Depends(get_db)):
    rows = (await db.scalars(select(ReturnRequest).where(
        ReturnRequest.user_id == auth.user_id)
        .order_by(ReturnRequest.created_at.desc()))).all()
    return {"returns": [_return_public(r) for r in rows]}


async def _owned_return(db, return_id: str, auth: AuthContext
                        ) -> ReturnRequest:
    r = await db.get(ReturnRequest, return_id)
    if not r or r.user_id != auth.user_id:
        raise HTTPException(404, "return not found")
    return r


@router.post("/returns/{return_id}/ship")
async def ship_return(return_id: str, req: ReturnShipIn,
                      auth: AuthContext = Depends(get_auth),
                      db=Depends(get_db)):
    """买家回寄后填运单号，仓库据此核对收货。"""
    from MAPstore.backend.platform_services.shop_rma import (SHIPPED,
                                                InvalidReturnTransition,
                                                ensure_transition)
    r = await _owned_return(db, return_id, auth)
    try:
        ensure_transition(r.status, SHIPPED)
    except InvalidReturnTransition as e:
        raise HTTPException(409, str(e))
    r.carrier = req.carrier.strip()
    r.tracking_no = req.tracking_no.strip()
    r.status = SHIPPED
    r.shipped_at = datetime.utcnow()
    await db.commit()
    return _return_public(r)


@router.post("/returns/{return_id}/cancel")
async def cancel_return(return_id: str, auth: AuthContext = Depends(get_auth),
                        db=Depends(get_db)):
    """买家在寄出前撤销退货申请。"""
    from MAPstore.backend.platform_services.shop_rma import (CANCELLED,
                                                InvalidReturnTransition,
                                                ensure_transition)
    r = await _owned_return(db, return_id, auth)
    try:
        ensure_transition(r.status, CANCELLED)
    except InvalidReturnTransition as e:
        raise HTTPException(409, str(e))
    r.status = CANCELLED
    await db.commit()
    return _return_public(r)


# ---------- 地址簿 ----------
class AddressBookIn(BaseModel):
    name: str = Field(..., max_length=128)
    phone: str = Field("", max_length=32)
    country: str = Field(..., min_length=2, max_length=2)
    state: str = Field("", max_length=64)
    city: str = Field(..., max_length=64)
    line1: str = Field(..., max_length=255)
    line2: str = Field("", max_length=255)
    zip: str = Field("", max_length=16)
    is_default: bool = False


def _addr_public(a: BuyerAddress) -> dict:
    return {"id": a.id, "name": a.name, "phone": a.phone,
            "country": a.country, "state": a.state, "city": a.city,
            "line1": a.line1, "line2": a.line2, "zip": a.zip,
            "is_default": a.is_default}


@router.get("/addresses")
async def list_addresses(auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db)):
    rows = (await db.scalars(select(BuyerAddress).where(
        BuyerAddress.user_id == auth.user_id)
        .order_by(BuyerAddress.is_default.desc(),
                  BuyerAddress.updated_at.desc()))).all()
    return {"addresses": [_addr_public(a) for a in rows]}


async def _clear_default(db, user_id: str) -> None:
    await db.execute(update(BuyerAddress).where(
        BuyerAddress.user_id == user_id, BuyerAddress.is_default.is_(True))
        .values(is_default=False))


@router.post("/addresses")
async def create_address(req: AddressBookIn,
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db)):
    if req.is_default:
        await _clear_default(db, auth.user_id)
    addr = BuyerAddress(user_id=auth.user_id, tenant_id=auth.tenant_id,
                        **req.model_dump())
    db.add(addr)
    await db.commit()
    return _addr_public(addr)


@router.put("/addresses/{address_id}")
async def update_address(address_id: str, req: AddressBookIn,
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db)):
    addr = await db.get(BuyerAddress, address_id)
    if not addr or addr.user_id != auth.user_id:
        raise HTTPException(404, "address not found")
    if req.is_default and not addr.is_default:
        await _clear_default(db, auth.user_id)
    for k, v in req.model_dump().items():
        setattr(addr, k, v)
    await db.commit()
    return _addr_public(addr)


@router.delete("/addresses/{address_id}")
async def delete_address(address_id: str,
                         auth: AuthContext = Depends(get_auth),
                         db=Depends(get_db)):
    addr = await db.get(BuyerAddress, address_id)
    if not addr or addr.user_id != auth.user_id:
        raise HTTPException(404, "address not found")
    await db.delete(addr)
    await db.commit()
    return {"ok": True}


# ---------- webhook 分流入口（routes_billing 调用） ----------
async def reconcile_stripe_refund(db, payment_intent: str,
                                   amount_refunded: int = 0,
                                   amount_total: int = 0, *,
                                   provider_refund_id: str = "",
                                   refund_amount_cents: int | None = None,
                                   currency: str = "",
                                   verified_webhook_event_id: str = "",
                                   webhook_verified_at: datetime | None = None) -> str:
    """Stripe 侧退款对账：按 payment_intent 反查订单，按实退金额记账。

    与管理端退款（``_execute_order_refund``）走同一套记账口径：累计
    ``refunded_cents`` → 冲回商家分账 → **退满才改状态**。此前对部分退款只打
    一条 warning 就置全额 refunded，既不写 refunded_cents 也不冲回分账——
    商家账上留着那笔已被退掉的销售额，是实打实的资损。

    退满且未发货（paid）才回补库存——部分退款不动库存，货还在买家手上。
    本函数自行提交事务；回补意图在 ORDER 事务内写入可靠 ERP stock outbox。
    返回命中订单号，未命中返回空串。"""
    if not payment_intent:
        return ""
    # Different Stripe refund events can be delivered concurrently (for
    # example, two partial refunds).  Serialize the cumulative amount,
    # settlement reversal and stock compensation on the ORDER row.  Without
    # this lock both handlers can observe the same ``refunded_cents`` and
    # enqueue duplicate ledger/outbox side effects.
    order = await db.scalar(select(Order).where(or_(
        Order.payment_ref == payment_intent,
        Order.waffo_order_id == payment_intent,
    )).with_for_update())
    if not order:
        return ""

    # amount_refunded 是 Stripe 对该 charge 的**累计**已退额而非本次增量，
    # 所以增量 = 累计 - 已记账；重复投递时增量为 0，天然幂等。管理端先退、
    # webhook 后到的情况也因此不会重复冲账。
    order_total = int(order.total_cents or 0)
    reported_total = int(amount_total or 0)
    reported_refunded = int(amount_refunded or 0)
    # A signed webhook is still not permission to mutate money state with an
    # internally inconsistent charge.  Stripe's ``amount`` is the original
    # charge total and ``amount_refunded`` is cumulative, so both must fit the
    # persisted order before we accept the event.  Keep zero total compatible
    # with legacy internal reconciliation callers that did not have the
    # provider fact available.
    if reported_refunded < 0 or (reported_total and
                                 reported_total != order_total):
        raise RuntimeError("Stripe refund amount does not match order total")
    if reported_refunded > order_total:
        raise RuntimeError("Stripe cumulative refund exceeds order total")
    total = reported_total or order_total
    already = int(order.refunded_cents or 0)
    cumulative = max(already, reported_refunded)
    delta = cumulative - already

    # A signed Stripe delivery is evidence of one provider refund, not merely
    # a cumulative charge counter.  Persist/link the individual receipt before
    # local money state advances; legacy internal reconciliation has no signed
    # event ID or provider refund ID and therefore cannot claim this proof.
    signed_receipt = any((provider_refund_id, verified_webhook_event_id,
                          currency, refund_amount_cents is not None))
    if signed_receipt:
        if (not provider_refund_id or not verified_webhook_event_id
                or not isinstance(webhook_verified_at, datetime)
                or isinstance(refund_amount_cents, bool)
                or not isinstance(refund_amount_cents, int)
                or refund_amount_cents <= 0
                or not isinstance(currency, str)
                or currency.upper() != (order.currency or "").upper()):
            raise RuntimeError("signed Stripe refund evidence is incomplete")
        # A charge-refunded delivery carries a concrete refund amount.  If the
        # cumulative charge counter skips over another operation, do not turn
        # one provider refund id into a fabricated larger local receipt.
        if delta > 0 and refund_amount_cents != delta:
            raise RuntimeError("Stripe refund amount cannot reconcile cumulative total")
        from MAPstore.services.shop_order.refund_service import (
            RefundEvidenceError, RefundReceiptCollisionError,
            persist_verified_webhook_refund_receipt,
            verified_refund_evidence, webhook_refund_idempotency_key,
        )
        try:
            evidence = verified_refund_evidence(
                {
                    "id": provider_refund_id,
                    "status": "succeeded",
                    "amount": refund_amount_cents,
                    "currency": currency,
                    "payment_intent": payment_intent,
                },
                provider="stripe", order=order, payment_ref=payment_intent,
                amount_cents=refund_amount_cents,
                cumulative_refunded_cents=reported_refunded,
                idempotency_key=webhook_refund_idempotency_key(
                    "stripe", verified_webhook_event_id),
                source="provider_webhook",
                verified_webhook_event_id=verified_webhook_event_id,
                webhook_verified_at=webhook_verified_at,
            )
            await persist_verified_webhook_refund_receipt(db, evidence)
        except (RefundEvidenceError, RefundReceiptCollisionError) as exc:
            raise RuntimeError("Stripe refund receipt conflicts with order") from exc

    if order.status not in osm.REFUNDABLE_STATUSES:
        # A locally initiated receipt can still gain its signed-delivery link
        # after the order became refunded.  Never mutate counters from a
        # non-refundable state; a missing/contradictory receipt above fails.
        return order.order_no
    if delta <= 0:
        return order.order_no

    order.refunded_cents = cumulative
    from MAPstore.backend.platform_services.shop_tax import creditable_tax_cents
    tax_room = max(0, int(order.tax_cents or 0)
                   - int(order.refunded_tax_cents or 0))
    order.refunded_tax_cents = int(order.refunded_tax_cents or 0) + min(
        tax_room, creditable_tax_cents(order, delta))
    await refund_settlement(db, order, delta,
                            event_key=str(order.refunded_cents))

    if total and cumulative < total:
        log.warning("partial refund on shop order %s (%s/%s), current status "
                    "%s", order.order_no, cumulative, total, order.status)
        # 显式标出「已部分退款」；自环不在 ALLOWED 里，重复部分退款跳过迁移，
        # 金额由 refunded_cents 累计。竞争失败也不算错——钱已按累计额记对了，
        # 状态标记落后一步不影响资金结论。
        if order.status != osm.PARTIALLY_REFUNDED:
            try:
                await osm.transition(db, order, osm.PARTIALLY_REFUNDED,
                                     reason="partial refund via stripe")
            except (osm.InvalidOrderTransition, osm.StaleOrderTransition):
                log.warning("partial-refund status mark skipped on %s",
                            order.order_no)
        return order.order_no

    # 「有没有未发货的部分要回补」不能再用状态判断：B2-3 起 partially_shipped
    # 真实存在，按状态判会把「发了一半」当成「全发了」，未发的那部分就再也补
    # 不回库存。改由行级量说话，回补多少也由行级量决定。
    unshipped_units = await _unshipped_units(db, order)
    was_unshipped = unshipped_units > 0
    try:
        await osm.transition(db, order, osm.REFUNDED,
                             reason="stripe-side full refund")
    except osm.StaleOrderTransition:
        # 状态被并发改走（例如管理端同时在退款）。分账冲回已按累计额幂等，
        # 重复投递不会重复记账；这里如实返回，让 Stripe 的重试机制再走一遍。
        log.warning("refund raced on order %s, another actor won",
                    order.order_no)
        return order.order_no
    if was_unshipped:
        await _restock_order(db, order)
    log.warning("shop order refunded via stripe side: %s (unshipped=%s)",
                order.order_no, was_unshipped)
    await db.commit()
    return order.order_no


async def notify_stripe_dispute(db, payment_intent: str, dispute_id: str,
                                reason: str) -> bool:
    """Stripe 争议告警：反查订单并通知平台管理员（不改订单状态）。"""
    if not payment_intent:
        return False
    order = await db.scalar(select(Order).where(
        Order.waffo_order_id == payment_intent))
    if not order:
        return False
    log.error("payment dispute on shop order %s dispute=%s reason=%s",
              order.order_no, dispute_id, reason)
    from MAPstore.backend.platform_services.shop_mail import notify_dispute
    await notify_dispute(order, dispute_id, reason)
    return True


async def _bump_coupon_usage(db, order) -> None:
    """支付确认时优惠券使用次数 +1（仅首次 pending/cancelled→paid 调用）。"""
    if not order.coupon_code:
        return
    await db.execute(update(ShopCoupon).where(
        ShopCoupon.tenant_id == order.seller_tenant_id,
        ShopCoupon.code == order.coupon_code)
        .values(used_count=ShopCoupon.used_count + 1))


async def _record_authoritative_conversion(db, order) -> dict:
    """Close the acquisition loop from the server-side paid transition.

    Browser ``payment_success`` events are forgeable and frequently lost on a
    redirect. The order's captured session is therefore joined to its original
    attribution only after the payment provider has moved the order to paid.
    This helper is idempotent and best-effort: analytics can never roll back a
    valid payment transition.
    """
    session_id = (getattr(order, "marketing_session_id", "") or "")[:64]
    if not session_id or order.status != "paid":
        return {}
    try:
        async with db.begin_nested():
            attribution_tenant = await platform_tenant_id(db)
            session = await db.scalar(select(ShopSession).where(
                ShopSession.tenant_id == attribution_tenant,
                ShopSession.session_id == session_id))
            attribution = {
                "utm_source": session.last_utm_source if session else "",
                "utm_medium": session.last_utm_medium if session else "",
                "utm_campaign": session.last_utm_campaign if session else "",
            }
            recent = (await db.scalars(
                select(AnalyticsEvent).where(
                    AnalyticsEvent.tenant_id == attribution_tenant,
                    AnalyticsEvent.source == "shopfront",
                    AnalyticsEvent.event == "payment_success",
                    AnalyticsEvent.session_id == session_id,
                    AnalyticsEvent.idempotency_key == f"shopfront:payment_success:{order.id}")
                .order_by(AnalyticsEvent.created_at.desc()).limit(50)
            )).all()
            if any(str((event.meta or {}).get("order_id") or "") == order.id
                   for event in recent):
                return attribution
            if session:
                if order.user_id:
                    session.user_id = order.user_id
                session.converted_order_id = order.id
                session.last_seen_at = datetime.utcnow()
            meta = {
                "order_id": order.id,
                "order_no": order.order_no,
                "currency": order.currency,
                "source": "server_payment",
            }
            if order.marketing_content_source_id:
                meta["content_source_id"] = order.marketing_content_source_id
            db.add(AnalyticsEvent(
                tenant_id=attribution_tenant, source="shopfront",
                event="payment_success", actor=order.user_id or "",
                seller_tenant_id=order.seller_tenant_id or "",
                session_id=session_id, path="/checkout/success", meta=meta,
                env=getattr(settings, "ENV", "prod"),
                consent="granted", source_version=MERCHANT_ATTRIBUTED_EVENT_VERSION,
                event_version=2,
                idempotency_key=f"shopfront:payment_success:{order.id}"))
            db.add(ShopFunnelEvent(
                tenant_id=attribution_tenant, event="payment_success",
                session_id=session_id, order_id=order.id,
                path="/checkout/success", meta=meta,
                utm_source=(session.last_utm_source if session else ""),
                utm_medium=(session.last_utm_medium if session else ""),
                utm_campaign=(session.last_utm_campaign if session else ""),
                referrer=(session.referrer if session else ""),
                device=(session.device if session else ""),
                country=(session.country if session else "")))
            return attribution
    except Exception:  # noqa: BLE001 - conversion telemetry is non-financial
        log.exception("failed to record paid conversion order=%s",
                      order.order_no)
        return {}


async def _publish_paid_marketing_event(db, order, attribution: dict) -> None:
    """Best-effort ERP event; the ORDER outbox remains the durable paid fact."""
    try:
        from thor.platform.infra.erp_marketing_client import erp_marketing_client
        address = order.address or {}
        email = order.guest_email or ""
        if not email and order.checkout_idempotency_key:
            # Registered checkouts must not be reclassified as guest orders.
            # The saga already holds the immutable email sent to the payment
            # provider, so reuse that snapshot for the eventual ERP event.
            payload = await db.scalar(select(CheckoutSaga.checkout_payload).where(
                CheckoutSaga.checkout_key == order.checkout_idempotency_key))
            email = str((payload or {}).get("customer_email") or "").strip().lower()
        await erp_marketing_client.ingest_event({
            "tenant_id": order.seller_tenant_id,
            "event_type": "payment_success",
            "event_key": f"order:{order.id}:payment_success",
            "customer_id": order.user_id or "",
            "session_id": order.marketing_session_id or "",
            "order_id": order.id,
            "email": email,
            "name": str(address.get("name") or ""),
            "properties": {
                "order_no": order.order_no,
                "revenue_cents": int(order.total_cents or 0),
                "currency": order.currency,
                "country": str(address.get("country") or ""),
                "content_source_id": order.marketing_content_source_id or "",
                "utm_source": str(attribution.get("utm_source") or ""),
                "utm_medium": str(attribution.get("utm_medium") or ""),
                "utm_campaign": str(attribution.get("utm_campaign") or ""),
            },
        })
    except Exception:  # noqa: BLE001 - ERP outage cannot undo captured money
        log.exception("paid marketing event unavailable order=%s",
                      order.order_no)


async def _accrue_settlement(db, order) -> None:
    """支付确认同事务内计提商家分账；分账异常绝不影响支付落库。

    Settlement is best-effort for payment confirmation, so it must be isolated
    behind a SAVEPOINT. A missing/invalid settlement table can put a PostgreSQL
    transaction into aborted state; catching that exception without rolling
    back the nested transaction would make the following paid notification and
    the outer order commit fail as well.
    """
    try:
        from MAPstore.backend.platform_services.shop_settlement import accrue_order_paid
        async with db.begin_nested():
            await accrue_order_paid(db, order)
    except Exception:
        log.exception("settlement accrual failed order=%s", order.order_no)


async def refund_settlement(db, order, refunded_cents: int,
                            event_key: str = "", *,
                            goods_cents: int | None = None) -> None:
    """退款冲回商家分账（按累计已退金额幂等，支持多次部分退）。

    ``goods_cents``：这笔退款里属于商品净额的部分，调用方知道就传。
    RMA 退货退的是纯商品价，不传会被当成整单按比例切一刀，导致少冲回
    （见 accrue_order_refund 的说明）。
    """
    # Money may already have left Stripe when this runs.  Swallowing a ledger
    # failure would commit ``refunded_cents`` while leaving the seller balance
    # untouched; a repeated cumulative webhook then has delta=0 and can never
    # repair the ledger.  Propagate the error so the local transaction rolls
    # back and Stripe/admin idempotent retry can finish the reversal.
    from MAPstore.backend.platform_services.shop_settlement import accrue_order_refund
    await accrue_order_refund(db, order, refunded_cents, event_key,
                              goods_cents=goods_cents)


async def confirm_shop_order(db, order_no: str, pay_order_id: str, *,
                             amount_cents: int | None = None,
                             currency: str | None = None) -> bool:
    """SHOP- 前缀订单支付确认（Waffo / Stripe 共用）。返回 True 表示命中。

    Stripe webhook callers must provide the provider-reported amount and
    currency.  They are compared to the order's persisted total/currency
    before any paid or revival transition; a mismatch fails closed.  The
    values remain optional for non-webhook callers (legacy Waffo callbacks,
    scheduler reconciliation, and existing internal callers).

    资损兜底：订单已被超时取消但买家仍完成支付时，尝试复活（重新扣库存），
    库存不足则自动全额退款。本函数自行提交事务；复活意图在 ORDER 事务内写入
    可靠 ERP stock outbox。
    """
    # A paid order without an acquirer reference cannot be refunded or
    # reconciled.  Webhook normalisation already requires a PaymentIntent, but
    # maintenance/manual reconciliation callers must fail closed as well.
    if not (pay_order_id or "").strip():
        log.warning("rejecting payment confirmation without reference order=%s",
                    order_no)
        return False
    order = await db.scalar(select(Order).where(Order.order_no == order_no))
    if not order:
        return False
    # Presence of either provider fact opts into strict webhook validation.
    # Do not coerce the amount: a malformed provider payload must never become
    # a valid payment through Python's int/string equality quirks.
    if amount_cents is not None or currency is not None:
        expected_amount = int(order.total_cents or 0)
        expected_currency = (order.currency or "").upper()
        received_currency = (currency or "").upper()
        if (isinstance(amount_cents, bool)
                or not isinstance(amount_cents, int)
                or amount_cents != expected_amount
                or not received_currency
                or received_currency != expected_currency):
            log.warning(
                "rejecting payment confirmation with mismatched facts "
                "order=%s expected=%s %s received=%s %s",
                order_no, expected_amount, expected_currency,
                amount_cents, currency)
            return False
    revived = False
    if order.status == "pending_payment":
        try:
            await osm.transition(
                db, order, osm.PAID, reason="payment confirmed",
                extra={"paid_at": datetime.utcnow(),
                       # 通用支付单号字段，与状态同一条 UPDATE 落盘
                       "waffo_order_id": pay_order_id,
                       # B6-2：通道无关引用。provider 若下单时没盖章
                       # （存量在途单），按前缀兜底推断一次
                       "payment_ref": pay_order_id,
                       "payment_provider": order.payment_provider or (
                           "stripe" if pay_order_id.startswith("pi_")
                           else "waffo")})
        except osm.StaleOrderTransition:
            # The winner is not necessarily another payment callback: buyer or
            # timeout cancellation can win this exact CAS.  A blind ``True``
            # would ACK Stripe while leaving a paid order cancelled and its
            # stock released.  Roll back the stale identity-map snapshot and
            # reconcile once more from the committed state; a cancelled order
            # then enters the re-deduct-or-refund branch below.
            await db.rollback()
            log.warning("confirm raced on order %s, reloading for reconciliation",
                        order_no)
            return await confirm_shop_order(
                db, order_no, pay_order_id,
                amount_cents=amount_cents, currency=currency)
        await _bump_coupon_usage(db, order)
        _queue_order_event(
            db, tenant_id=order.tenant_id, event_type="order.paid",
            idempotency_key=f"order:{order.id}:paid",
            aggregate_type="order", aggregate_id=order.id,
            payload={"order_id": order.id, "order_no": order.order_no,
                     "status": order.status})
        await _accrue_settlement(db, order)
        log.info("shop order paid: %s", order_no)
        await _notify_paid(db, order)
    elif order.status == "cancelled":
        # 支付单号先落：即使复活失败、走自动退款，也要留下它供人工对账
        order.waffo_order_id = pay_order_id
        order.payment_ref = pay_order_id     # B6-2
        if not order.payment_provider:
            order.payment_provider = ("stripe"
                                      if pay_order_id.startswith("pi_")
                                      else "waffo")
        if await _rededuct_stock(db, order):
            try:
                await osm.transition(db, order, osm.PAID,
                                     reason="revived after cancel",
                                     extra={"paid_at": datetime.utcnow()})
            except osm.StaleOrderTransition:
                # 关键：这条路径**必须回滚**。到这里 _rededuct_stock 已经扣过
                # 一次库存，而赢的那一方也会扣一次；不丢弃我们这次，同一笔订单
                # 就被扣了两遍库存。前一个分支没有这个问题（迁移之前没动过
                # 任何东西），但这里有。
                await db.rollback()
                log.warning("revive raced on order %s, another actor won",
                            order_no)
                return True
            await _bump_coupon_usage(db, order)
            _queue_order_event(
                db, tenant_id=order.tenant_id, event_type="order.paid",
                idempotency_key=f"order:{order.id}:paid",
                aggregate_type="order", aggregate_id=order.id,
                payload={"order_id": order.id, "order_no": order.order_no,
                         "status": order.status, "revived": True})
            await _accrue_settlement(db, order)
            log.info("shop order revived after cancel: %s", order_no)
            await _notify_paid(db, order)
            revived = True
        else:
            # 库存不足无法复活 → 全额退款。**先退钱再改状态**：此前顺序是反的，
            # 退款失败时订单仍显示 refunded，买家钱没回去却查不出问题。
            # 同时必须写 refunded_cents，否则管理端看到「已退款但已退金额为 0」，
            # 再退一次就是重复退款（_execute_order_refund 按它算可退余额）。
            log.warning("shop order paid but out of stock, auto-refund: %s",
                        order_no)
            try:
                # Reuse the only ORDER refund authority.  Besides validating
                # the provider's money facts, it writes the durable refund
                # receipt in the same transaction as counters, settlement,
                # and the cancelled -> refunded state transition.
                from MAPstore.services.shop_order.refund_service import (
                    execute_order_refund,
                )
                await execute_order_refund(db, order, restock=False)
            except Exception as e:  # noqa: BLE001
                log.exception("auto refund failed order=%s pi=%s",
                              order_no, pay_order_id)
                # 状态维持 cancelled——它如实描述了「未履约且未退款」。
                # 钱还在平台手上，只能靠人工兜底，所以必须告警。
                from MAPstore.backend.platform_services.shop_mail import notify_refund_stuck
                try:
                    await notify_refund_stuck(order, str(e)[:500])
                except Exception:  # noqa: BLE001 —— 告警失败不改变资金结论
                    log.exception("refund stuck alert failed order=%s",
                                  order_no)
                # A matched order is not the same as a reconciled payment.  Let
                # the webhook endpoint return 500 and release its event claim,
                # so Stripe retries instead of ACKing paid+cancelled divergence.
                await db.commit()
                return False
    attribution = await _record_authoritative_conversion(db, order)
    await db.commit()
    if order.status == "paid":
        await _publish_paid_marketing_event(db, order, attribution)
    return True


# ---------- 商品图片（公开访问） ----------
_IMAGE_EXT_MIME = {
    ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
    ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
}


@router.get("/media/{key:path}")
async def shop_media(key: str, request: Request):
    """minio 商品图片同源代理（免登录，供 <img> 直接引用）。

    仅放行 products/ 前缀对象，避免暴露 runs/checkpoints 等内部对象；
    键不可变，24h 缓存 + ETag 支持 304。"""
    key = key.strip("/")
    if not key.startswith("products/"):
        raise HTTPException(404, "image not found")
    etag = f'"{key}"'
    cache = {"Cache-Control": "public, max-age=86400", "ETag": etag}
    if request.headers.get("if-none-match") == etag:
        return Response(status_code=304, headers=cache)
    try:
        data = await object_storage.get(key)
    except Exception:
        raise HTTPException(404, "image not found")
    mime = next((m for ext, m in _IMAGE_EXT_MIME.items()
                 if key.lower().endswith(ext)), "application/octet-stream")
    return Response(content=data, media_type=mime, headers=cache)


# ---------- AI 采购助手（对话，经 new-api 网关调用 LLM + 工具） ----------
class AiChatIn(BaseModel):
    messages: list[dict] = Field(default_factory=list)
    lang: str | None = None


_AI_MAX_TURNS = 5            # agent 工具循环最大轮数
_AI_MODEL = "deepseek-chat"


def _ai_system(lang: str) -> str:
    base = "zh-CN" if lang.startswith("zh") else \
           ("en" if lang == "en" else lang)
    return f"""你是「MAP Shop」跨境商城的 AI 采购管家。用户语言为 {base}，请始终用该语言回答。

能力与规则：
1. 优先调用工具获取真实数据（商品搜索、运费试算、商品对比），不要编造商品名/价格/库存。
2. 推荐商品时给出名称、价格与一句话理由，数量精炼（3-5 个为宜）。
3. 用户问物流/订单时，引导到「我的订单」页查看实时轨迹。
4. 涉及支付，说明支持 Stripe 与 Waffo。
5. 回答简洁友好，可用短列表；不要长篇大论。
6. 如果工具结果为空，如实说明并给出替代建议（如换个关键词）。"""


_AI_TOOLS = [
    {"type": "function", "function": {
        "name": "search_products",
        "description": "在商品库按关键词/分类/价格上限搜索在售商品",
        "parameters": {"type": "object", "properties": {
            "query": {"type": "string",
                      "description": "商品名称或描述关键词（可留空）"},
            "category": {"type": "string",
                         "description": "分类 slug，如 consumer-electronics"},
            "max_price_cents": {"type": "integer",
                                "description": "价格上限（分），如 2000=20 元"},
            "limit": {"type": "integer",
                      "description": "返回条数，默认 5，最多 8"},
        }, "required": []}}},
    {"type": "function", "function": {
        "name": "shipping_quote",
        "description": "按国家计算单件商品运费",
        "parameters": {"type": "object", "properties": {
            "product_id": {"type": "string"},
            "country": {"type": "string", "description": "ISO 二字码，如 US"},
            "qty": {"type": "integer", "default": 1},
        }, "required": ["product_id", "country"]}}},
    {"type": "function", "function": {
        "name": "product_compare",
        "description": "对比多款商品的规格与价格",
        "parameters": {"type": "object", "properties": {
            "product_ids": {"type": "array", "items": {"type": "string"},
                            "description": "2-3 个商品 id"},
        }, "required": ["product_ids"]}}},
]


def _ai_product_public(p: Product, lang: str) -> dict:
    return {
        "id": p.id,
        "name": _localized(getattr(p, "names", None), lang, p.name),
        "price_cents": p.price_cents,
        "currency": p.currency,
        "stock": p.stock,
        "weight_g": p.weight_g or 0,
        "description": (_localized(getattr(p, "descriptions", None), lang,
                                   p.description or ""))[:160],
        "image_url": _resolve_image_url(p.image_url),
        "in_stock": p.stock > 0,
    }


async def _ai_tool_search(db, args: dict, lang: str) -> dict:
    ptid = await platform_tenant_id(db)
    query = (args.get("query") or "").strip()
    # Search is catalog-owned; fetch the tenant snapshot through its boundary.
    rows = list((await catalog_client.products_search(
        ptid, query=query, db=db)).values())
    if args.get("category"):
        ids = await _category_subtree_ids(db, ptid, args["category"])
        if ids:
            rows = [p for p in rows if getattr(p, "category_id", "") in ids]
    if args.get("max_price_cents"):
        rows = [p for p in rows if p.price_cents <= int(args["max_price_cents"])]
    limit = max(1, min(int(args.get("limit") or 5), 8))
    rows.sort(key=lambda p: p.price_cents)
    return {"products": [_ai_product_public(p, lang) for p in rows[:limit]]}


async def _ai_tool_quote(db, args: dict, lang: str) -> dict:
    p = (await catalog_client.products_brief([args.get("product_id", "")], db=db)).get(args.get("product_id", ""))
    if not p or not p.active:
        return {"error": "product not found"}
    qty = max(1, int(args.get("qty") or 1))
    country = (args.get("country") or "US").upper()
    zones = (await db.scalars(select(ShippingZone).where(
        ShippingZone.tenant_id == p.tenant_id))).all()
    hit = next((z for z in zones if country in (z.countries or [])), None)
    fee = 0
    if hit:
        fee = _quote_fee(hit, qty, (p.weight_g or 0),
                         int(p.price_cents or 0) * qty)
    return {
        "product_name": _localized(getattr(p, "names", None), lang, p.name),
        "country": country,
        "qty": qty,
        "shipping_fee_cents": fee,
        "service_level": "tracked_standard",
        "eta_min_business_days": int(getattr(hit, "handling_business_days", 0) or 0) + int(getattr(hit, "transit_min_business_days", 0) or 0) if hit else 0,
        "eta_max_business_days": int(getattr(hit, "handling_business_days", 0) or 0) + int(getattr(hit, "transit_max_business_days", 0) or 0) if hit else 0,
        "currency": p.currency,
    }


async def _ai_tool_compare(db, args: dict, lang: str) -> dict:
    ids = (args.get("product_ids") or [])[:3]
    rows = []
    for pid in ids:
        p = (await catalog_client.products_brief([pid], db=db)).get(pid)
        if p and p.active:
            rows.append(_ai_product_public(p, lang))
    return {"products": rows}


async def _ai_tool_dispatch(db, name: str, args: dict, lang: str) -> dict:
    if name == "search_products":
        return await _ai_tool_search(db, args, lang)
    if name == "shipping_quote":
        return await _ai_tool_quote(db, args, lang)
    if name == "product_compare":
        return await _ai_tool_compare(db, args, lang)
    return {"error": f"unknown tool {name}"}


async def _ai_agent(messages: list[dict], lang: str, db) -> dict:
    """工具调用的 agent 循环；经 model_router 调用 LLM。

    按**店铺所属平台租户**计费/熔断/选路（不再是一期那个全平台共享的
    单一网关令牌）——访客对话本身不挂租户身份，但账算在店铺主体名下，
    与「谁承担这份成本」的事实一致。

    返回 {"reply": 文本, "products": [推荐商品卡片]}。
    """
    import json as _json
    from uuid import uuid4

    from thor.platform_services.billing import BillingService
    from thor.platform_services.cost_timeseries import CostTimeseries
    from thor.platform_services.policy import PolicyService
    from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
    from thor.llm_runtime.model_router import ModelRouter

    tenant_id = await platform_tenant_id(db)
    router = ModelRouter.get()
    tenant_token = await BillingService.get_tenant_newapi_token(db, tenant_id)
    policy = await PolicyService.get(db, tenant_id)
    history = [{"role": "system", "content": _ai_system(lang)}] + list(messages)
    seen: dict[str, dict] = {}

    for _turn in range(_AI_MAX_TURNS):
        est_p, est_c = router.estimate_tokens(history)
        est_cost = router.estimate_cost_usd("", _AI_MODEL, est_p, est_c)
        call_scope = f"shop-ai-chat:{tenant_id}:{uuid4().hex[:12]}"
        try:
            await BudgetGuard.reserve(tenant_id, call_scope, est_cost, policy)
        except BudgetExceeded:
            return {"reply": "AI 助手当前繁忙，请稍后再试。",
                    "products": list(seen.values())}
        try:
            result = await router.chat(_AI_MODEL, history, _AI_TOOLS,
                                       tenant_id=tenant_id,
                                       tenant_token=tenant_token)
        except Exception:
            await BudgetGuard.settle(tenant_id, call_scope, est_cost, 0.0)
            raise
        await BudgetGuard.settle(tenant_id, call_scope, est_cost,
                                 result.cost_usd)
        await CostTimeseries.record(tenant_id, result.cost_usd)
        if not result.tool_calls:
            return {"reply": result.content or "",
                    "products": list(seen.values())}

        history.append(result.as_message())
        for tc in result.tool_calls:
            tool_result = await _ai_tool_dispatch(db, tc.name, tc.args, lang)
            if tc.name in ("search_products", "product_compare"):
                for prod in tool_result.get("products") or []:
                    seen.setdefault(prod["id"], prod)
            history.append({
                "role": "tool", "tool_call_id": tc.id,
                "content": _json.dumps(tool_result, ensure_ascii=False),
            })

    return {"reply": "处理超时，请换个问法再试。",
            "products": list(seen.values())}


@router.post("/ai-chat")
async def ai_chat(req: AiChatIn, request: Request,
                  auth: AuthContext | None = Depends(get_auth_optional),
                  db=Depends(get_db)):
    """AI 采购助手对话端点：经 new-api 网关调用 DeepSeek + 工具检索。

    入参：messages（对话历史，末尾为当前问题）+ 可选 lang。
    限流：20 次/分钟（按 IP）。
    返回：{"reply": 文本, "products": [商品卡片], "lang", "ts"}。
    """
    await rate_limit(request, "20/minute", "ai-chat")
    msgs = req.messages or []
    if not msgs:
        raise HTTPException(400, "messages required")
    last = msgs[-1]
    content = (last.get("content") or "").strip()
    if not content or len(content) > 500:
        raise HTTPException(400, "message content empty or too long (>500 chars)")
    lng = req.lang or _resolve_lang(request, None)
    try:
        out = await _ai_agent(msgs[-8:], lng, db)
    except Exception as e:
        log.warning("ai-chat failed: %s", e)
        raise HTTPException(502, "AI service temporarily unavailable")
    return {"reply": out["reply"],
            "products": out["products"],
            "lang": lng,
            "ts": datetime.utcnow().isoformat()}


class DeliveryAccessIn(BaseModel):
    guest_token: str = Field(default='', max_length=128)


async def _delivery_owner(db, order_id, auth, guest_token):
    order = await db.get(Order, order_id)
    if not order:
        raise HTTPException(404, 'order not found')
    if auth and order.user_id and order.user_id == auth.user_id:
        return order
    if not order.user_id and guest_token:
        return await _guest_order(db, order.order_no, guest_token)
    raise HTTPException(404, 'order not found')


@router.post('/orders/{order_id}/items/{item_id}/download')
async def download_order_file(order_id: str, item_id: str, req: DeliveryAccessIn,
                             auth: AuthContext | None = Depends(get_auth_optional), db=Depends(get_db)):
    import base64
    from urllib.parse import quote
    from thor.platform.infra.erp_storefront_client import erp_storefront_client
    order = await _delivery_owner(db, order_id, auth, req.guest_token)
    item = await db.scalar(select(OrderItem).where(OrderItem.id == item_id, OrderItem.order_id == order.id))
    cfg = (item.sale_snapshot or {}) if item else {}
    if not item or cfg.get('kind') not in {'digital', 'subscription'}:
        raise HTTPException(404, 'delivery not found')
    if order.status not in osm.PAID_STATUSES or order.refunded_cents or item.refunded_qty:
        raise HTTPException(403, 'paid, non-refunded access required')
    if cfg.get('kind') == 'subscription':
        from MAPstore.services.shop_order.subscriptions import require_subscription_access
        from MAPstore.backend.domain.commerce_order_models import ShopSubscription
        from MAPstore.services.shop_order.subscriptions import sync_subscription
        subscription = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
        if subscription:
            await sync_subscription(db, order, subscription.provider_ref)
            await db.commit()
        await require_subscription_access(db, order.id)
    key = cfg.get('digital_key') or ''
    if not key:
        raise HTTPException(404, 'no downloadable content attached')
    result = await erp_storefront_client.delivery_file(tenant_id=order.seller_tenant_id or order.tenant_id, key=key)
    data = base64.b64decode(result['content'], validate=True)
    if hashlib.sha256(data).hexdigest() != cfg.get('digital_sha256'):
        raise HTTPException(503, 'delivery integrity check failed')
    return Response(data, media_type='application/octet-stream', headers={
        'Content-Disposition': "attachment; filename*=UTF-8''" + quote(cfg.get('digital_name') or 'download'),
        'Cache-Control': 'private, no-store', 'X-Content-Type-Options': 'nosniff'})


@router.post('/orders/{order_id}/subscription')
async def subscription_details(order_id: str, req: DeliveryAccessIn,
                               auth: AuthContext | None = Depends(get_auth_optional), db=Depends(get_db)):
    from MAPstore.backend.domain.commerce_order_models import ShopSubscription, ShopSubscriptionInvoice
    from MAPstore.services.shop_order.subscriptions import sync_subscription, subscription_public
    order = await _delivery_owner(db, order_id, auth, req.guest_token)
    row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
    if not row:
        raise HTTPException(404, 'subscription pending payment confirmation')
    row = await sync_subscription(db, order, row.provider_ref)
    invoices = (await db.scalars(select(ShopSubscriptionInvoice).where(ShopSubscriptionInvoice.order_id == order.id)
        .order_by(ShopSubscriptionInvoice.created_at.desc()).limit(50))).all()
    result = {**subscription_public(row), 'invoices': [{'id': i.id, 'status': i.status,
        'amount_paid': i.amount_paid, 'currency': i.currency, 'url': i.hosted_invoice_url} for i in invoices]}
    await db.commit()
    return result


@router.post('/orders/{order_id}/subscription/cancel')
async def cancel_subscription(order_id: str, req: DeliveryAccessIn,
                              auth: AuthContext | None = Depends(get_auth_optional), db=Depends(get_db)):
    from MAPstore.backend.domain.commerce_order_models import ShopSubscription
    from MAPstore.services.shop_order.subscriptions import sync_subscription, subscription_public
    from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
    order = await _delivery_owner(db, order_id, auth, req.guest_token)
    row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
    if not row:
        raise HTTPException(404, 'subscription not found')
    if row.status != 'canceled':
        await StripeShopClient().billing_request('POST', 'subscriptions', row.provider_ref,
            data={'cancel_at_period_end': 'true'}, idempotency_key=f'cancel-subscription:{order.id}')
    row = await sync_subscription(db, order, row.provider_ref)
    await db.commit()
    return subscription_public(row)


@router.post('/orders/{order_id}/subscription/portal')
async def subscription_portal(order_id: str, req: DeliveryAccessIn,
                              auth: AuthContext | None = Depends(get_auth_optional), db=Depends(get_db)):
    from MAPstore.backend.domain.commerce_order_models import ShopSubscription
    from MAPstore.backend.platform_services.stripe_shop import StripeShopClient
    order = await _delivery_owner(db, order_id, auth, req.guest_token)
    row = await db.scalar(select(ShopSubscription).where(ShopSubscription.order_id == order.id))
    if not row:
        raise HTTPException(404, 'subscription not found')
    success, _ = _checkout_return_urls()
    import os
    configuration = os.getenv('STRIPE_SHOP_PORTAL_CONFIGURATION', '')
    if not configuration.startswith('bpc_'):
        raise HTTPException(503, 'subscription billing portal is not configured')
    portal = await StripeShopClient().billing_request('POST', 'billing_portal/sessions',
        data={'customer': row.customer_ref, 'configuration': configuration, 'return_url': success.split('?')[0]})
    return {'url': portal['url']}
