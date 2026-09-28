"""C5 店铺装修 HTTP 薄封装。"""
import json
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

from MAPstore.runtime.auth import AuthContext, get_auth, get_auth_optional, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.runtime.commerce_authority_client import commerce_authority_client
from MAPstore.runtime.order_promo_client import commerce_order_promo_client
from sqlalchemy import String, func, select
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.runtime.erp_storefront_client import (
    commerce_erp_storefront_client as erp_storefront_client)
from MAPstore.services.shop_catalog.storefront import (
    DEFAULT_THEME, _module_visible, default_site, landing_page, preview_page,
    theme_tokens, upsert_page_variant)
from MAPstore.services.shop_common import resolve_shop_id


get_db_catalog = get_db_for(CATALOG)
_admin = require_role("owner", "admin", "operator", "manager")

public_router = APIRouter(prefix="/v1/shop/storefront",
                          tags=["shop-storefront"])
erp_router = APIRouter(prefix="/v1/erp/storefront",
                       tags=["shop-erp-storefront"])
platform_router = APIRouter(prefix="/v1/platform/storefront",
                            tags=["shop-platform-storefront"])


class PageVariantIn(BaseModel):
    variant_id: str = Field(min_length=1, max_length=64)
    label: str = ""
    modules: list = Field(default_factory=list)
    traffic_pct: int = Field(default=100, ge=0, le=100)
    published: bool = False
    starts_at: str | None = None
    ends_at: str | None = None


class DraftIn(BaseModel):
    base_revision: int = Field(ge=0)
    schema_version: int = Field(1, ge=1)
    template: str = Field("product_grid", min_length=1, max_length=64)
    modules: list = Field(default_factory=list)


class PublishIn(BaseModel):
    draft_revision: int = Field(ge=1)
    expected_published_revision: int = Field(ge=0)


class RestoreIn(BaseModel):
    release_revision: int = Field(ge=1)
    expected_published_revision: int = Field(ge=0)


class ScheduleIn(BaseModel):
    release_revision: int | None = Field(None, ge=1)
    draft_revision: int | None = Field(None, ge=1)
    expected_published_revision: int = Field(ge=0)
    publish_at: str = Field(min_length=1, max_length=64)
    restore_at: str | None = Field(None, max_length=64)
    restore_release_revision: int | None = Field(None, ge=1)


class PreviewIn(BaseModel):
    draft_revision: int = Field(ge=1)
    ttl_seconds: int = Field(3600, ge=60, le=86_400)


class StorefrontSiteIn(BaseModel):
    code: str = Field(min_length=1, max_length=32)
    name: str = Field(min_length=1, max_length=128)


class StorefrontPageIn(BaseModel):
    site_id: str = Field(min_length=1, max_length=36)
    slug: str = Field(min_length=1, max_length=32)
    title: str = Field(min_length=1, max_length=255)
    template: str = Field("product_grid", min_length=1, max_length=64)


def _activity_collection_ids(db, tenant_id: str, handle: str):
    key = (handle or "").strip().lower()
    stmt = select(Product.id).where(Product.tenant_id == tenant_id,
                                    Product.active.is_(True))
    if key == "sale":
        stmt = stmt.where(Product.compare_at_price_cents > Product.price_cents)
    elif key not in {"all", "new", "trending"}:
        stmt = stmt.where(func.cast(Product.tags, String).like(f'%"{key}"%'))
    return stmt


def _payload(value: BaseModel) -> dict:
    return value.model_dump() if hasattr(value, "model_dump") else value.dict()


async def _platform_editor(auth: AuthContext = Depends(get_auth)) -> AuthContext:
    """Only a dedicated self-store operator may edit its storefront."""
    if (auth.actor_kind != "user" or auth.is_platform_admin or not auth.store_access
            or auth.account_type != "self_operated" or auth.role not in {"owner", "admin", "operator", "manager"}):
        raise HTTPException(403, "dedicated self-store operator required")
    platform_tenant = await commerce_authority_client.platform_tenant_id()
    if auth.tenant_id != platform_tenant:
        raise HTTPException(403, "platform managers cannot operate merchant storefronts")
    return auth


async def _workspace(page_id: str, auth: AuthContext, context: str) -> dict:
    return await erp_storefront_client.storefront_workspace(
        tenant_id=auth.tenant_id, page_id=page_id, context=context)


async def _save_draft(page_id: str, req: DraftIn, auth: AuthContext, context: str) -> dict:
    return await erp_storefront_client.save_storefront_draft(
        tenant_id=auth.tenant_id, page_id=page_id, context=context,
        actor_id=auth.user_id, payload=_payload(req))


async def _publish(page_id: str, req: PublishIn, auth: AuthContext,
                   context: str, db) -> dict:
    workspace = await _workspace(page_id, auth, context)
    await _validate_collection_bindings(
        auth, workspace["draft"].get("modules", []), db)
    return await erp_storefront_client.publish_storefront_draft(
        tenant_id=auth.tenant_id, page_id=page_id, context=context,
        actor_id=auth.user_id, payload=_payload(req))


async def _releases(page_id: str, auth: AuthContext, offset: int = 0, limit: int = 50) -> dict:
    return await erp_storefront_client.storefront_releases(
        tenant_id=auth.tenant_id, page_id=page_id, offset=offset, limit=limit)


async def _release_diff(page_id: str, release_revision: int, auth: AuthContext,
                        base_release_revision: int | None = None) -> dict:
    return await erp_storefront_client.storefront_release_diff(
        tenant_id=auth.tenant_id, page_id=page_id, release_revision=release_revision,
        base_release_revision=base_release_revision)


async def _publication_log(page_id: str, auth: AuthContext, offset: int = 0,
                           limit: int = 100) -> dict:
    return await erp_storefront_client.storefront_publication_log(
        tenant_id=auth.tenant_id, page_id=page_id, offset=offset, limit=limit)


async def _restore(page_id: str, req: RestoreIn, auth: AuthContext) -> dict:
    return await erp_storefront_client.restore_storefront_release(
        tenant_id=auth.tenant_id, page_id=page_id, actor_id=auth.user_id,
        payload=_payload(req))


async def _schedule(page_id: str, req: ScheduleIn, auth: AuthContext,
                    context: str, db) -> dict:
    if (req.release_revision is None) == (req.draft_revision is None):
        raise HTTPException(422, "provide exactly one of release_revision or draft_revision")
    if req.draft_revision is not None:
        workspace = await _workspace(page_id, auth, context)
        await _validate_collection_bindings(
            auth, workspace["draft"].get("modules", []), db)
    return await erp_storefront_client.schedule_storefront_release(
        tenant_id=auth.tenant_id, page_id=page_id, context=context, actor_id=auth.user_id,
        payload=_payload(req))


async def _preview(page_id: str, req: PreviewIn, auth: AuthContext, context: str) -> dict:
    result = await erp_storefront_client.create_storefront_preview(
        tenant_id=auth.tenant_id, page_id=page_id, context=context,
        actor_id=auth.user_id, payload=_payload(req))
    token = result["token"]
    return {**result, "data_url": f"/v1/shop/storefront/previews/{token}",
            "frame_url": f"/v1/shop/storefront/previews/{token}/frame"}


async def _validate_collection_bindings(auth: AuthContext, modules: list,
                                        db) -> None:
    category_ids = {str(module.get("config", {}).get("category_id") or "")
                    for module in modules if module.get("type") == "collection"}
    category_ids.discard("")
    if not category_ids:
        return
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import ShopCategory
    category_ids_in_tenant = await db.scalars(select(ShopCategory.id).where(
        ShopCategory.tenant_id == auth.tenant_id,
        ShopCategory.active.is_(True)))
    known = {str(category_id) for category_id in category_ids_in_tenant.all()}
    unknown = sorted(category_ids - known)
    if unknown:
        raise HTTPException(422, detail={
            "code": "cross_tenant_binding",
            "reason": "collection category is missing or outside this storefront tenant",
            "message": "collection category is missing or outside this storefront tenant",
            "path": "modules[].config.category_id",
            "ids": unknown,
        })


async def _create_site(req: StorefrontSiteIn, auth: AuthContext) -> dict:
    return await erp_storefront_client.create_storefront_site(
        tenant_id=auth.tenant_id, payload=_payload(req))


async def _create_page(req: StorefrontPageIn, auth: AuthContext) -> dict:
    return await erp_storefront_client.create_storefront_page(
        tenant_id=auth.tenant_id, payload=_payload(req))


@public_router.get("/pages/{slug}")
async def storefront_page(slug: str,
                          shop: str | None = Query(None),
                          site: str | None = Query(None),
                          country: str = Query("", min_length=0, max_length=2),
                          session_id: str = Query("", max_length=64),
                          db=Depends(get_db_catalog)):
    tenant_id = await resolve_shop_id(db, shop)
    page = await landing_page(erp_storefront_client, tenant_id=tenant_id, slug=slug,
                              session_id=session_id, site_code=site or "",
                              country=country)
    if page is None:
        raise HTTPException(404, "page not found")
    return JSONResponse(page, headers={
        "Cache-Control": "no-store, private",
        "Vary": "Accept-Language",
        "X-Storefront-Revision": str(page.get("variant_id") or ""),
    })


@public_router.get("/theme")
async def storefront_theme(shop: str | None = Query(None),
                           site: str | None = Query(None),
                           db=Depends(get_db_catalog)):
    from MAPstore.services.shop_catalog.storefront import resolve_site
    tenant_id = await resolve_shop_id(db, shop)
    resolved = await resolve_site(erp_storefront_client, tenant_id=tenant_id,
                                  site_code=site or "")
    if resolved is None:
        if site:
            raise HTTPException(404, "site not found")
        return {"theme": DEFAULT_THEME, "site": None}
    return {"theme": theme_tokens(resolved)}


@public_router.get("/activities")
async def storefront_activities(shop: str | None = Query(None),
                                collection: str = Query("", min_length=1,
                                                        max_length=64),
                                country: str = Query("", max_length=2),
                                auth: AuthContext | None = Depends(get_auth_optional),
                                db=Depends(get_db_catalog)):
    """Return only currently eligible activities for a real collection."""
    tenant_id = await resolve_shop_id(db, shop)
    key = collection.strip().lower()
    current_ids = set((await db.scalars(
        _activity_collection_ids(db, tenant_id, key).limit(5000))).all())
    if not current_ids:
        return {"activities": []}
    rules = await commerce_order_promo_client.promo_rules(tenant_id)
    now = datetime.utcnow()
    out = []
    for rule in rules:
        payload = rule.get("payload") or {}
        activity = payload.get("activity")
        if not isinstance(activity, dict):
            continue
        if str(activity.get("collection_handle") or "").strip().lower() != key:
            continue
        if not rule.get("active"):
            continue
        starts, ends = rule.get("starts_at"), rule.get("ends_at")
        try:
            start = datetime.fromisoformat(starts.replace("Z", "+00:00")).replace(tzinfo=None)
            end = datetime.fromisoformat(ends.replace("Z", "+00:00")).replace(tzinfo=None)
        except (AttributeError, TypeError, ValueError):
            continue
        if start > now or end < now:
            continue
        snapshot_ids = {str(value) for value in activity.get("product_ids", [])}
        if not snapshot_ids or not current_ids.intersection(snapshot_ids):
            continue
        markets = {str(value).strip().upper() for value in activity.get("market_countries", []) if str(value).strip()}
        if markets and (not country or country.strip().upper() not in markets):
            continue
        eligibility = activity.get("eligibility") or {}
        if not isinstance(eligibility, dict):
            continue
        if bool(eligibility.get("requires_login")) and auth is None:
            continue
        if eligibility.get("member_tiers"):
            tier = str(getattr(auth, "member_tier", "") or "").casefold()
            allowed = {str(value).casefold() for value in eligibility["member_tiers"]}
            if not tier or tier not in allowed:
                continue
        out.append({"id": rule.get("id"), "name": rule.get("name"),
                    "kind": rule.get("kind"), "version": rule.get("version", 1),
                    "starts_at": starts, "ends_at": ends,
                    "collection_handle": key, "market_countries": sorted(markets),
                    "eligibility": eligibility,
                    "discount_payload": {k: v for k, v in payload.items() if k != "activity"}})
    return {"activities": out}


async def _resolve_public_preview(token: str, *, shop: str | None,
                                  version: int | None) -> dict:
    """Resolve the opaque preview token and enforce optional link bindings."""
    snapshot = await preview_page(erp_storefront_client, token=token)
    if version is not None and version != snapshot.get("source_revision"):
        raise HTTPException(404, "storefront preview not found")
    if shop is not None:
        bound_shop = await commerce_authority_client.seller_shop_by_tenant(
            snapshot["tenant_id"])
        if bound_shop.get("exists") and bound_shop.get("tenant_id") != snapshot["tenant_id"]:
            raise HTTPException(502, "storefront shop binding tenant mismatch")
        bound_slug = (bound_shop.get("store_slug", "")
                      if bound_shop.get("exists") and bound_shop.get("status") == "active" else "")
        if shop != bound_slug:
            raise HTTPException(404, "storefront preview not found")
    return snapshot


@public_router.get("/previews/{token}")
async def storefront_preview(token: str, country: str = Query("", min_length=0, max_length=2),
                             shop: str | None = Query(None, min_length=1, max_length=128),
                             version: int | None = Query(None, ge=0),
                             db=Depends(get_db_catalog)):
    snapshot = await _resolve_public_preview(token, shop=shop, version=version)
    site = await default_site(erp_storefront_client, tenant_id=snapshot["tenant_id"])
    shop_record = await commerce_authority_client.seller_shop_by_tenant(
        snapshot["tenant_id"])
    if shop_record.get("exists") and shop_record.get("tenant_id") != snapshot["tenant_id"]:
        raise HTTPException(502, "storefront shop binding tenant mismatch")
    shop_slug = (shop_record.get("store_slug", "")
                 if shop_record.get("exists") and shop_record.get("status") == "active" else "")
    modules = [module for module in snapshot.get("modules", [])
               if _module_visible(module, country.upper())]
    return JSONResponse({**snapshot, "modules": modules, "theme": theme_tokens(site),
                         "shop_slug": shop_slug}, headers={
        "Cache-Control": "no-store, private",
        "Vary": "Accept-Language",
    })


@public_router.get("/previews/{token}/frame", include_in_schema=False)
async def storefront_preview_frame(token: str,
                                   shop: str | None = Query(None, min_length=1, max_length=128),
                                   version: int | None = Query(None, ge=0),
                                   db=Depends(get_db_catalog)):
    """Serve the real shop SPA as a no-store iframe shell for one preview token."""
    # Resolve before reading assets so expired/revoked tokens never obtain a frame.
    await _resolve_public_preview(token, shop=shop, version=version)
    from MAPstore.services.shop_catalog.seo import _store_static_target
    target = _store_static_target("index.html")
    if not target.is_file():
        raise HTTPException(503, "storefront preview assets unavailable")
    bootstrap = "<script>window.__MAP_STOREFRONT_PREVIEW__=" + json.dumps({
        "token": token,
        "dataUrl": f"/v1/shop/storefront/previews/{token}",
    }) + ";</script>"
    html = target.read_text(encoding="utf-8")
    if "</head>" not in html:
        raise HTTPException(503, "storefront preview shell is invalid")
    return HTMLResponse(html.replace("</head>", bootstrap + "</head>", 1),
                        headers={"Cache-Control": "no-store, private"})


@erp_router.put("/pages/{page_id}/variants/{variant_id}")
async def upsert_storefront_variant(page_id: str, variant_id: str,
                                    req: PageVariantIn,
                                    auth: AuthContext = Depends(_admin),
                                    db=Depends(get_db_catalog)):
    from datetime import datetime

    def _dt(value):
        if not value:
            return None
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)

    try:
        variant = await upsert_page_variant(
            erp_storefront_client, tenant_id=auth.tenant_id, page_id=page_id,
            variant_id=variant_id, modules=req.modules,
            traffic_pct=req.traffic_pct, published=req.published,
            starts_at=_dt(req.starts_at), ends_at=_dt(req.ends_at),
            label=req.label)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "variant_id": variant.get("variant_id", variant_id),
            "published": bool(variant.get("published", req.published))}


@erp_router.get("/site")
async def erp_default_site(auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_catalog)):
    site = await default_site(erp_storefront_client, tenant_id=auth.tenant_id)
    return {"site": {"id": site["id"], "name": site["name"], "code": site["code"]}
            if site else None}


# Merchant and self-operated sessions arrive through the current ERP identity
# gate in get_auth. A platform_manager is rejected before these routes execute.
@erp_router.get("/pages/{page_id}/workspace")
async def erp_storefront_workspace(page_id: str, auth: AuthContext = Depends(_admin)):
    return await _workspace(page_id, auth, "merchant")


@erp_router.post("/sites")
async def erp_storefront_create_site(req: StorefrontSiteIn, auth: AuthContext = Depends(_admin)):
    return await _create_site(req, auth)


@erp_router.post("/pages")
async def erp_storefront_create_page(req: StorefrontPageIn, auth: AuthContext = Depends(_admin)):
    return await _create_page(req, auth)


async def _pages(auth: AuthContext) -> dict:
    site = await default_site(erp_storefront_client, tenant_id=auth.tenant_id)
    return {"site": {"id": site["id"], "name": site["name"], "code": site["code"]}
            if site else None,
            "pages": await erp_storefront_client.storefront_pages(
                tenant_id=auth.tenant_id, site_id=site["id"] if site else "")}


@erp_router.get("/pages")
async def erp_storefront_pages(auth: AuthContext = Depends(_admin)):
    return await _pages(auth)


@erp_router.put("/pages/{page_id}/draft")
async def erp_storefront_draft(page_id: str, req: DraftIn,
                                auth: AuthContext = Depends(_admin)):
    return await _save_draft(page_id, req, auth, "merchant")


@erp_router.post("/pages/{page_id}/publish")
async def erp_storefront_publish(page_id: str, req: PublishIn,
                                  auth: AuthContext = Depends(_admin),
                                  db=Depends(get_db_catalog)):
    return await _publish(page_id, req, auth, "merchant", db)


@erp_router.get("/pages/{page_id}/releases")
async def erp_storefront_releases(page_id: str, offset: int = Query(0, ge=0),
                                  limit: int = Query(50, ge=1, le=100),
                                  auth: AuthContext = Depends(_admin)):
    return await _releases(page_id, auth, offset, limit)


@erp_router.get("/pages/{page_id}/releases/{release_revision}/diff")
async def erp_storefront_release_diff(page_id: str, release_revision: int,
                                      base_release_revision: int | None = Query(None, ge=1),
                                      auth: AuthContext = Depends(_admin)):
    return await _release_diff(page_id, release_revision, auth, base_release_revision)


@erp_router.get("/pages/{page_id}/publication-log")
async def erp_storefront_publication_log(page_id: str, offset: int = Query(0, ge=0),
                                         limit: int = Query(100, ge=1, le=100),
                                         auth: AuthContext = Depends(_admin)):
    return await _publication_log(page_id, auth, offset, limit)


@erp_router.get("/pages/{page_id}/schedules")
async def erp_storefront_schedules(page_id: str, offset: int = Query(0, ge=0),
                                   limit: int = Query(50, ge=1, le=100),
                                   status: str = Query("", max_length=24),
                                   auth: AuthContext = Depends(_admin)):
    return await erp_storefront_client.storefront_schedules(
        tenant_id=auth.tenant_id, page_id=page_id, offset=offset, limit=limit, status=status)


@erp_router.post("/pages/{page_id}/schedules/{schedule_id}/cancel")
async def erp_storefront_cancel_schedule(page_id: str, schedule_id: str,
                                         auth: AuthContext = Depends(_admin)):
    return await erp_storefront_client.cancel_storefront_schedule(
        tenant_id=auth.tenant_id, page_id=page_id, schedule_id=schedule_id, actor_id=auth.user_id)


@erp_router.post("/pages/{page_id}/restore")
async def erp_storefront_restore(page_id: str, req: RestoreIn,
                                  auth: AuthContext = Depends(_admin)):
    return await _restore(page_id, req, auth)


@erp_router.post("/pages/{page_id}/schedule")
async def erp_storefront_schedule(page_id: str, req: ScheduleIn,
                                   auth: AuthContext = Depends(_admin),
                                   db=Depends(get_db_catalog)):
    return await _schedule(page_id, req, auth, "merchant", db)


@erp_router.post("/pages/{page_id}/preview")
async def erp_storefront_preview(page_id: str, req: PreviewIn,
                                  auth: AuthContext = Depends(_admin)):
    return await _preview(page_id, req, auth, "merchant")


@erp_router.delete("/pages/{page_id}/previews/{preview_id}")
async def erp_storefront_preview_revoke(page_id: str, preview_id: str,
                                         auth: AuthContext = Depends(_admin)):
    return await erp_storefront_client.revoke_storefront_preview(
        tenant_id=auth.tenant_id, page_id=page_id, preview_id=preview_id)


@platform_router.get("/pages/{page_id}/workspace")
async def platform_storefront_workspace(page_id: str, auth: AuthContext = Depends(_platform_editor)):
    return await _workspace(page_id, auth, "platform")


@platform_router.post("/sites")
async def platform_storefront_create_site(req: StorefrontSiteIn,
                                           auth: AuthContext = Depends(_platform_editor)):
    return await _create_site(req, auth)


@platform_router.post("/pages")
async def platform_storefront_create_page(req: StorefrontPageIn,
                                           auth: AuthContext = Depends(_platform_editor)):
    return await _create_page(req, auth)


@platform_router.get("/pages")
async def platform_storefront_pages(auth: AuthContext = Depends(_platform_editor)):
    return await _pages(auth)


@platform_router.put("/pages/{page_id}/draft")
async def platform_storefront_draft(page_id: str, req: DraftIn,
                                     auth: AuthContext = Depends(_platform_editor)):
    return await _save_draft(page_id, req, auth, "platform")


@platform_router.post("/pages/{page_id}/publish")
async def platform_storefront_publish(page_id: str, req: PublishIn,
                                       auth: AuthContext = Depends(_platform_editor),
                                       db=Depends(get_db_catalog)):
    return await _publish(page_id, req, auth, "platform", db)


@platform_router.get("/pages/{page_id}/releases")
async def platform_storefront_releases(page_id: str, offset: int = Query(0, ge=0),
                                       limit: int = Query(50, ge=1, le=100),
                                       auth: AuthContext = Depends(_platform_editor)):
    return await _releases(page_id, auth, offset, limit)


@platform_router.get("/pages/{page_id}/releases/{release_revision}/diff")
async def platform_storefront_release_diff(page_id: str, release_revision: int,
                                           base_release_revision: int | None = Query(None, ge=1),
                                           auth: AuthContext = Depends(_platform_editor)):
    return await _release_diff(page_id, release_revision, auth, base_release_revision)


@platform_router.get("/pages/{page_id}/publication-log")
async def platform_storefront_publication_log(page_id: str, offset: int = Query(0, ge=0),
                                              limit: int = Query(100, ge=1, le=100),
                                              auth: AuthContext = Depends(_platform_editor)):
    return await _publication_log(page_id, auth, offset, limit)


@platform_router.get("/pages/{page_id}/schedules")
async def platform_storefront_schedules(page_id: str, offset: int = Query(0, ge=0),
                                        limit: int = Query(50, ge=1, le=100),
                                        status: str = Query("", max_length=24),
                                        auth: AuthContext = Depends(_platform_editor)):
    return await erp_storefront_client.storefront_schedules(
        tenant_id=auth.tenant_id, page_id=page_id, offset=offset, limit=limit, status=status)


@platform_router.post("/pages/{page_id}/schedules/{schedule_id}/cancel")
async def platform_storefront_cancel_schedule(page_id: str, schedule_id: str,
                                              auth: AuthContext = Depends(_platform_editor)):
    return await erp_storefront_client.cancel_storefront_schedule(
        tenant_id=auth.tenant_id, page_id=page_id, schedule_id=schedule_id, actor_id=auth.user_id)


@platform_router.post("/pages/{page_id}/restore")
async def platform_storefront_restore(page_id: str, req: RestoreIn,
                                       auth: AuthContext = Depends(_platform_editor)):
    return await _restore(page_id, req, auth)


@platform_router.post("/pages/{page_id}/schedule")
async def platform_storefront_schedule(page_id: str, req: ScheduleIn,
                                        auth: AuthContext = Depends(_platform_editor),
                                        db=Depends(get_db_catalog)):
    return await _schedule(page_id, req, auth, "platform", db)


@platform_router.post("/pages/{page_id}/preview")
async def platform_storefront_preview(page_id: str, req: PreviewIn,
                                       auth: AuthContext = Depends(_platform_editor)):
    return await _preview(page_id, req, auth, "platform")


@platform_router.delete("/pages/{page_id}/previews/{preview_id}")
async def platform_storefront_preview_revoke(page_id: str, preview_id: str,
                                              auth: AuthContext = Depends(_platform_editor)):
    return await erp_storefront_client.revoke_storefront_preview(
        tenant_id=auth.tenant_id, page_id=page_id, preview_id=preview_id)
