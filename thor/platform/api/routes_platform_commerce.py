"""Commerce URLs exposed by the platform as a transport-only facade.

Authentication remains platform-owned.  Every commerce read/write is
forwarded to the physical database owner and no commerce ORM is imported here.
"""
from __future__ import annotations

import json
import logging

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select

from thor.api.deps import AuthContext, require_platform_admin
from thor.domain.models import PLATFORM_TENANT_SLUG, SellerShop, Tenant
from thor.platform.infra.commerce_admin_client import (
    catalog_admin_client, order_admin_client,
)
from thor_platform.db import get_db
from thor.platform.infra.erp_events_client import erp_events_client
from thor_platform.redis_client import get_redis


router = APIRouter()
padm = Depends(require_platform_admin)
log = logging.getLogger("api.platform.commerce")


async def _platform_tenant(db) -> str:
    # Preserve the platform contract that its self-operated shop tenant is
    # provisioned lazily. The mutation remains inside the Platform authority.
    from thor.platform.infra.service_client import PlatformClient
    return await PlatformClient(force_local=True).platform_tenant_id(db)


async def _catalog(request: Request, db) -> object:
    return await catalog_admin_client.forward(
        request, platform_tenant_id=await _platform_tenant(db))


async def _order(request: Request, db) -> object:
    return await order_admin_client.forward(
        request, platform_tenant_id=await _platform_tenant(db))


async def _record_payment_channel_audit(request: Request, auth: AuthContext,
                                        response) -> None:
    """Best-effort audit delivery after the Order-owned operation committed.

    The channel mutation is authoritative once the Order response is received.
    An ERP audit transport failure must be observable, but cannot turn that
    completed mutation into an HTTP error that prompts an operator retry.
    """
    suffix = request.url.path.removeprefix(
        "/v1/platform/payment-channels").strip("/")
    provider = suffix.split("/", 1)[0] if suffix else ""
    action = {"GET": "payment_channel.viewed",
              "POST": "payment_channel.created",
              "PUT": "payment_channel.updated",
              "DELETE": "payment_channel.deleted"}[request.method]
    if suffix.endswith("/probe"):
        action = "payment_channel.probed"
    try:
        safe_body = json.loads(bytes(response.body)) if response.body else {}
    except (TypeError, ValueError):
        safe_body = {}
    try:
        await erp_events_client.record_audit(
            tenant_id=auth.tenant_id, actor_id=auth.user_id,
            actor_kind=auth.actor_kind, action=action,
            entity_type="payment_channel", entity_id=provider,
            after=safe_body,
            metadata={"source": "platform_commerce_facade"})
    except Exception:  # audit is post-commit observability, never user outcome
        log.exception("payment-channel audit delivery failed after owner success")


def _is_platform_after_sales_write(path: str, method: str) -> bool:
    """Allow only real Order-owned after-sales decisions through this facade."""
    if method != "POST":
        return False
    return (
        path.startswith("/v1/platform/returns/")
        and path.rsplit("/", 1)[-1] in {"approve", "reject", "receive", "refund"}
    ) or (
        path.startswith("/v1/platform/refund-requests/")
        and path.rsplit("/", 1)[-1] in {"approve", "reject"}
    )


def _is_platform_review_write(path: str, method: str) -> bool:
    return (method == "POST" and path.startswith("/v1/platform/reviews/")
            and path.endswith("/moderate"))


async def _record_platform_review_audit(request: Request, auth: AuthContext,
                                        response) -> None:
    review_id = request.url.path.removeprefix(
        "/v1/platform/reviews/").removesuffix("/moderate")
    try:
        safe_body = json.loads(bytes(response.body)) if response.body else {}
    except (TypeError, ValueError):
        safe_body = {}
    reason = ""
    try:
        raw = json.loads((await request.body()).decode("utf-8"))
        if isinstance(raw, dict):
            reason = str(raw.get("reason") or "").strip()
    except (TypeError, ValueError, UnicodeDecodeError):
        pass
    try:
        await erp_events_client.record_audit(
            tenant_id=auth.tenant_id, actor_id=auth.user_id,
            actor_kind=auth.actor_kind, action="platform_review.moderated",
            entity_type="product_review", entity_id=review_id,
            after=safe_body,
            metadata={"source": "platform_commerce_facade",
                      "scope": "platform_global", "decision_reason": reason,
                      "seller_tenant_id": safe_body.get("tenant_id", ""),
                      "decision": safe_body.get("status", "")},
        )
    except Exception:
        log.exception("platform review audit delivery failed after owner success")


async def _record_content_governance_audit(request: Request, auth: AuthContext,
                                           response) -> None:
    parts = request.url.path.removeprefix(
        "/v1/platform/content-governance/").strip("/").split("/")
    if len(parts) != 2:
        return
    post_id, action = parts
    try:
        safe_body = json.loads(bytes(response.body)) if response.body else {}
    except (TypeError, ValueError):
        safe_body = {}
    reason = ""
    try:
        raw = json.loads((await request.body()).decode("utf-8"))
        if isinstance(raw, dict):
            reason = str(raw.get("reason") or "").strip()
    except (TypeError, ValueError, UnicodeDecodeError):
        pass
    try:
        await erp_events_client.record_audit(
            tenant_id=str(safe_body.get("tenant_id") or ""),
            actor_id=auth.user_id, actor_kind=auth.actor_kind,
            action=f"content.{action}", entity_type="shop_blog_post",
            entity_id=post_id, after=safe_body,
            metadata={"source": "platform_content_governance",
                      "scope": "platform_global", "reason": reason},
        )
    except Exception:
        log.exception("content governance audit delivery failed after owner success")


async def _record_after_sales_audit(request: Request, auth: AuthContext,
                                    response) -> None:
    """Record the platform decision after the Order owner has committed it."""
    parts = request.url.path.removeprefix("/v1/platform/").strip("/").split("/")
    if len(parts) < 3:
        return
    resource, entity_id, verb = parts[0], parts[1], parts[2]
    entity_type = "return_request" if resource == "returns" else "refund_request"
    try:
        safe_body = json.loads(bytes(response.body)) if response.body else {}
    except (TypeError, ValueError):
        safe_body = {}
    decision_reason = ""
    try:
        request_body = json.loads((await request.body()).decode("utf-8"))
        if isinstance(request_body, dict):
            decision_reason = str(
                request_body.get("reason") or request_body.get("note") or ""
            ).strip()
    except (TypeError, ValueError, UnicodeDecodeError):
        pass
    try:
        await erp_events_client.record_audit(
            tenant_id=auth.tenant_id, actor_id=auth.user_id,
            actor_kind=auth.actor_kind,
            action=f"platform_after_sales.{resource}.{verb}",
            entity_type=entity_type, entity_id=entity_id,
            after=safe_body,
            metadata={"source": "platform_commerce_facade",
                      "scope": "platform_global",
                      "decision_reason": decision_reason,
                      "seller_tenant_id": safe_body.get("tenant_id", "")},
        )
    except Exception:
        log.exception("after-sales audit delivery failed after owner success")



# Register this fixed path before /reviews/{review_id}, otherwise "audit"
# is treated as a review id by FastAPI's first-match router.
@router.get("/reviews/audit")
async def platform_review_audit(review_id: str = "", limit: int = Query(200, ge=1, le=500),
                                auth: AuthContext = padm):
    events = await erp_events_client.audit_events(limit=limit)
    return {"events": [event for event in events
                       if str(event.get("action", "")).startswith("platform_review.")
                       and event.get("entity_type") == "product_review"
                       and (not review_id or event.get("entity_id") == review_id)]}


@router.get("/content-governance/audit")
async def platform_content_audit(post_id: str = "", limit: int = Query(200, ge=1, le=500),
                                auth: AuthContext = padm):
    events = await erp_events_client.audit_events(limit=limit)
    return {"events": [event for event in events
                       if str(event.get("action", "")).startswith("content.")
                       and event.get("entity_type") == "shop_blog_post"
                       and (not post_id or event.get("entity_id") == post_id)]}


# Fixed routes are intentionally declared before parameter routes.  These are
# the stable /v1/platform contracts; the owning services expose the matching
# /internal/platform-admin contracts.
@router.api_route("/products/batch", methods=["POST"])
@router.api_route("/products/batch-create", methods=["POST"])
@router.api_route("/products/upload-image", methods=["POST"])
@router.api_route("/products", methods=["GET", "POST"])
@router.api_route("/products/{product_id}", methods=["GET", "PUT", "DELETE"])
@router.api_route("/products/{product_id}/variants", methods=["GET", "POST"])
@router.api_route("/variants/{variant_id}", methods=["PUT", "DELETE"])
@router.api_route("/categories", methods=["GET", "POST"])
@router.api_route("/categories/{category_id}", methods=["PUT", "DELETE"])
@router.api_route("/reviews", methods=["GET"])
@router.api_route("/reviews/{review_id}/moderate", methods=["POST"])
@router.api_route("/reviews/{review_id}", methods=["GET", "DELETE"])
@router.api_route("/shop/blog", methods=["GET", "POST"])
@router.api_route("/shop/blog/{post_id}/products", methods=["GET", "PUT"])
@router.api_route("/shop/blog/{post_id}", methods=["PUT", "DELETE"])
@router.api_route("/content-governance", methods=["GET"])
@router.api_route("/content-governance/{post_id}", methods=["GET"])
@router.api_route("/content-governance/{post_id}/{action}", methods=["POST"])
@router.api_route("/shop/newsletter", methods=["GET"])
@router.api_route("/shop/referrals", methods=["GET"])
@router.api_route("/content", methods=["GET", "POST"])
@router.api_route("/content/{content_id}", methods=["PUT", "DELETE"])
async def catalog_admin_facade(request: Request, auth: AuthContext = padm,
                               db=Depends(get_db)):
    if request.url.path.startswith("/v1/platform/products") and request.method != "GET":
        raise HTTPException(403, "self-operated products require a dedicated store account")
    response = await _catalog(request, db)
    if (_is_platform_review_write(request.url.path, request.method)
            and getattr(response, "status_code", 200) < 400):
        await _record_platform_review_audit(request, auth, response)
    if (request.url.path.startswith("/v1/platform/content-governance/")
            and request.method == "POST"
            and getattr(response, "status_code", 200) < 400):
        await _record_content_governance_audit(request, auth, response)
    return response


@router.get("/after-sales/audit")
async def platform_after_sales_audit(
        limit: int = Query(200, ge=1, le=500), auth: AuthContext = padm):
    """Read only the ERP audit facts emitted by platform after-sales actions."""
    events = await erp_events_client.audit_events(limit=limit)
    return {"events": [event for event in events
                       if str(event.get("action", "")).startswith(
                           "platform_after_sales.")]}


@router.api_route("/returns", methods=["GET"])
@router.api_route("/returns/{return_id}/approve", methods=["POST"])
@router.api_route("/returns/{return_id}/reject", methods=["POST"])
@router.api_route("/returns/{return_id}/receive", methods=["POST"])
@router.api_route("/returns/{return_id}/refund", methods=["POST"])
@router.api_route("/shipping-zones", methods=["GET", "POST"])
@router.api_route("/shipping-zones/{zone_id}", methods=["PUT", "DELETE"])
@router.api_route("/tax-rules", methods=["GET", "POST"])
@router.api_route("/tax-rules/{rule_id}", methods=["PUT", "DELETE"])
@router.api_route("/payment-channels", methods=["GET", "POST"])
@router.api_route("/payment-channels/{provider}", methods=["PUT", "DELETE"])
@router.api_route("/payment-channels/{provider}/probe", methods=["POST"])
@router.api_route("/orders/export.csv", methods=["GET"])
@router.api_route("/orders", methods=["GET"])
@router.api_route("/orders/erp-stock-outbox", methods=["GET"])
@router.api_route("/orders/erp-stock-outbox/{outbox_id}/replay", methods=["POST"])
@router.api_route("/orders/{order_id}/ship", methods=["POST"])
@router.api_route("/orders/{order_id}/refund", methods=["POST"])
@router.api_route("/refund-requests", methods=["GET"])
@router.api_route("/refund-requests/{request_id}/approve", methods=["POST"])
@router.api_route("/refund-requests/{request_id}/reject", methods=["POST"])
@router.api_route("/coupons", methods=["GET", "POST"])
@router.api_route("/coupons/{coupon_id}", methods=["PUT", "DELETE"])
@router.api_route("/coupons/{coupon_id}/usages", methods=["GET"])
@router.api_route("/shipments/{shipment_id}/tracking", methods=["GET"])
async def order_admin_facade(request: Request, auth: AuthContext = padm,
                             db=Depends(get_db)):
    path = request.url.path
    if (path.startswith("/v1/platform/coupons") or
            (request.method != "GET" and not _is_platform_after_sales_write(
                path, request.method) and any(part in path for part in (
                    "/orders/", "/returns/", "/refund-requests/", "/shipments/")))):
        raise HTTPException(403, "store operations require a dedicated store account")
    response = await _order(request, db)
    if (_is_platform_after_sales_write(path, request.method)
            and getattr(response, "status_code", 200) < 400):
        await _record_after_sales_audit(request, auth, response)
    if request.url.path.startswith("/v1/platform/payment-channels"):
        # Authentication and actor identity are Platform-owned, so the
        # administrative audit belongs here while channel state remains
        # exclusively Order-owned.  Only the already-redacted response is
        # recorded; request bodies may contain a plaintext secret.
        await _record_payment_channel_audit(request, auth, response)
    return response


@router.api_route("/shops/{tenant_id}/settlement", methods=["GET"])
@router.api_route("/payouts", methods=["GET"])
@router.api_route("/payouts/{payout_id}/settle", methods=["POST"])
async def order_admin_settlement_facade(request: Request,
                                        auth: AuthContext = padm,
                                        db=Depends(get_db)):
    return await _order(request, db)


@router.api_route("/payouts/webhook", methods=["POST"])
async def payout_provider_webhook_facade(request: Request):
    """Forward a provider webhook without platform-admin authentication.

    The Order owner verifies the provider signature against the untouched body;
    the platform only supplies the service-to-service token and preserves the
    upstream response.  A webhook must never be forced through ``padm``.
    """
    return await order_admin_client.forward_provider_webhook(request)


@router.api_route("/purchase-orders", methods=["GET", "POST"])
@router.api_route("/purchase-orders/{path:path}", methods=["GET", "POST", "PUT", "DELETE"])
@router.api_route("/automation/{path:path}", methods=["GET", "POST"])
@router.api_route("/fx-rates", methods=["GET"])
@router.api_route("/products/{product_id}/zone-prices", methods=["GET"])
@router.api_route("/products/{product_id}/zone-prices/{zone_id}", methods=["PUT"])
@router.api_route("/data-health", methods=["GET"])
@router.api_route("/data-health/seed-baseline", methods=["POST"])
@router.api_route("/products/sync-waffo", methods=["POST"])
@router.api_route("/products/{product_id}/waffo", methods=["GET"])
@router.api_route("/inventory", methods=["GET"])
async def catalog_ops_facade(request: Request, auth: AuthContext = padm,
                             db=Depends(get_db)):
    if (request.url.path.startswith("/v1/platform/purchase-orders") or
            (request.url.path.startswith("/v1/platform/products/") and request.method != "GET")):
        raise HTTPException(403, "store operations require a dedicated store account")
    return await _catalog(request, db)


@router.api_route("/ops/outbox/dead", methods=["GET"])
@router.api_route("/ops/outbox/{event_id}/replay", methods=["POST"])
async def erp_ops_facade(request: Request, auth: AuthContext = padm,
                         db=Depends(get_db)):
    from thor.platform.infra.commerce_admin_client import erp_admin_client
    return await erp_admin_client.forward(
        request, platform_tenant_id=await _platform_tenant(db))


# SellerShop belongs to PLATFORM (tenant onboarding), so these five operations
# legitimately remain in the platform database.  Commerce balances/payouts are
# deliberately not here; they are routed to Order above.
def _shop_public(row: SellerShop, commerce_kind: str = "merchant") -> dict:
    return {
        "id": row.id, "tenant_id": row.tenant_id,
        "store_name": row.store_name, "store_slug": row.store_slug,
        "store_logo": row.store_logo, "description": row.description,
        "status": row.status,
        "commission_rate_bps": row.commission_rate_bps,
        "contact_email": row.contact_email,
        "commerce_kind": commerce_kind,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


class ShopAdminIn(BaseModel):
    store_name: str = ""
    store_slug: str = ""
    description: str = ""
    contact_email: str = ""
    commission_rate_bps: int = Field(default=0, ge=0, le=10000)


@router.get("/shops")
async def admin_list_shops(status: str = "", keyword: str = "",
                           page: int = Query(1, ge=1),
                           page_size: int = Query(50, ge=1, le=200),
                           auth: AuthContext = padm, db=Depends(get_db)):
    # Only this padm-protected cross-tenant read receives service context.
    from thor_platform.db import set_service_context
    await set_service_context(db)
    stmt = select(SellerShop)
    if status:
        stmt = stmt.where(SellerShop.status == status)
    if keyword:
        like = f"%{keyword.strip()}%"
        stmt = stmt.where(or_(SellerShop.store_name.ilike(like),
                              SellerShop.store_slug.ilike(like),
                              SellerShop.tenant_id.ilike(like)))
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(SellerShop.created_at.desc())
                             .offset((page - 1) * page_size)
                             .limit(page_size))).all()
    kinds = dict((await db.execute(select(
        Tenant.id, Tenant.commerce_kind).where(
        Tenant.id.in_([row.tenant_id for row in rows])))).all()) if rows else {}
    return {"total": int(total or 0), "page": page, "page_size": page_size,
            "shops": [_shop_public(row, kinds.get(row.tenant_id, "merchant"))
                      for row in rows]}


@router.put("/shops/{tenant_id}")
async def admin_update_shop(tenant_id: str, body: ShopAdminIn,
                            auth: AuthContext = padm, db=Depends(get_db)):
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if shop.store_slug == "platform":
        raise HTTPException(400, "platform shop is managed by system")
    if body.store_name.strip():
        shop.store_name = body.store_name.strip()
    if body.store_slug.strip():
        slug = body.store_slug.strip().lower()
        duplicate = await db.scalar(select(SellerShop).where(
            SellerShop.store_slug == slug, SellerShop.id != shop.id))
        if duplicate:
            raise HTTPException(409, "store_slug already taken")
        shop.store_slug = slug
    shop.description = body.description
    shop.contact_email = body.contact_email.strip()
    shop.commission_rate_bps = body.commission_rate_bps
    await db.commit()
    return {"ok": True, "tenant_id": tenant_id}


async def _set_shop_status(db, tenant_id: str, action: str) -> dict:
    shop = await db.scalar(select(SellerShop).where(
        SellerShop.tenant_id == tenant_id))
    if not shop:
        raise HTTPException(404, "shop not found")
    if action == "approve":
        if shop.status not in ("apply", "approved", "suspended", "rejected"):
            raise HTTPException(409, f"cannot approve shop in {shop.status}")
        shop.status = "active"
    elif action == "reject":
        if shop.status == "active":
            raise HTTPException(409, "cannot reject an active shop")
        shop.status = "rejected"
    elif action == "suspend":
        if shop.store_slug == "platform":
            raise HTTPException(400, "platform shop is managed by system")
        shop.status = "suspended"
    else:
        if shop.status != "suspended":
            raise HTTPException(409, "shop is not suspended")
        shop.status = "active"
    await db.commit()
    # Invalidate the platform-owned shop directory without importing a
    # commerce service implementation.
    redis = await get_redis()
    await redis.delete("shop:tenant-ids")
    from thor_platform.simple_cache import invalidate_prefix
    await invalidate_prefix("shopid:")
    return {"ok": True, "tenant_id": tenant_id, "status": shop.status}


@router.post("/shops/{tenant_id}/approve")
async def admin_approve_shop(tenant_id: str, auth: AuthContext = padm,
                             db=Depends(get_db)):
    return await _set_shop_status(db, tenant_id, "approve")


@router.post("/shops/{tenant_id}/reject")
async def admin_reject_shop(tenant_id: str, auth: AuthContext = padm,
                            db=Depends(get_db)):
    return await _set_shop_status(db, tenant_id, "reject")


@router.post("/shops/{tenant_id}/suspend")
async def admin_suspend_shop(tenant_id: str, auth: AuthContext = padm,
                             db=Depends(get_db)):
    return await _set_shop_status(db, tenant_id, "suspend")


@router.post("/shops/{tenant_id}/resume")
async def admin_resume_shop(tenant_id: str, auth: AuthContext = padm,
                            db=Depends(get_db)):
    return await _set_shop_status(db, tenant_id, "resume")
