"""ERP-owned internal storefront DTO/RPC surface.

Catalog consumes these endpoints instead of importing the website ORM.  The
token check and tenant predicates are deliberately kept in this owning
service, alongside the tables and their transaction.
"""
from __future__ import annotations

from datetime import datetime, timezone
import logging

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from thor_platform.config import settings
from thor_platform.db import get_db_for, set_service_context
from thor_platform.db_bindings import ERP
from thor.platform.infra.trace import get_trace_id
from MAPstore.runtime.auth import AuthContext
from thor_platform.observability.shop_t15_signals import (
    default_t15_emitter,
    emit_persisted_t15_exception,
    emit_storefront_publish_conflict,
    emit_storefront_publish_failure,
    make_erp_audit_writer,
    t15_emitter_scope,
)
from MAPstore.services.shop_erp.audit import record_audit
from MAPstore.backend.domain.c5_storefront_models import ErpWebsitePageVariant
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
from MAPstore.services.shop_erp import storefront_publishing
router = APIRouter(prefix="/internal/erp/storefront", tags=["internal-erp-storefront"])
log = logging.getLogger("shop_erp.storefront_internal")
_raw_get_db = get_db_for(ERP)


async def get_db(request: Request):
    """Internal storefront calls are service-authorized ERP operations under RLS."""
    async for db in _raw_get_db(request):
        await set_service_context(db)
        yield db


def verify_internal(x_internal_token: str = Header(...)) -> None:
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


def _iso(value):
    return value.isoformat() if value else None


def _site_dto(site: ErpWebsiteSite) -> dict:
    return {"id": site.id, "tenant_id": site.tenant_id, "code": site.code,
            "name": site.name, "status": site.status,
            "is_default": bool(site.is_default), "theme": site.theme or {},
            "seo_title": site.seo_title or "",
            "seo_description": site.seo_description or ""}


def _page_dto(page: ErpWebsitePage) -> dict:
    return {"id": page.id, "tenant_id": page.tenant_id, "site_id": page.site_id,
            "slug": page.slug, "title": page.title, "content": page.content,
            "status": page.status, "seo_title": page.seo_title or "",
            "seo_description": page.seo_description or ""}


def _variant_dto(row: ErpWebsitePageVariant) -> dict:
    return {"id": row.id, "tenant_id": row.tenant_id, "page_id": row.page_id,
            "variant_id": row.variant_id, "label": row.label or "",
            "modules": row.modules or [], "traffic_pct": row.traffic_pct,
            "published": bool(row.published), "starts_at": _iso(row.starts_at),
            "ends_at": _iso(row.ends_at), "created_at": _iso(row.created_at)}


def _parse_time(value: str | None, field: str) -> datetime | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if parsed.tzinfo is not None:
            return parsed.astimezone(timezone.utc).replace(tzinfo=None)
        return parsed
    except ValueError as exc:
        raise HTTPException(422, f"{field} must be ISO datetime") from exc


_MODULE_TYPES = frozenset({"hero", "grid", "collection", "html"})


def _normalize_modules(content: list) -> list[dict]:
    out = []
    for module in content or []:
        if not isinstance(module, dict):
            continue
        kind = str(module.get("type") or "").strip().lower()
        if kind not in _MODULE_TYPES:
            kind = "html"
        out.append({"type": kind, **module})
    return out


class VariantUpsertIn(BaseModel):
    tenant_id: str = Field(min_length=1)
    variant_id: str = Field(min_length=1, max_length=64)
    label: str = Field("", max_length=128)
    modules: list = Field(default_factory=list)
    traffic_pct: int = Field(100, ge=0, le=100)
    published: bool = False
    starts_at: str | None = None
    ends_at: str | None = None


class StorefrontDraftIn(BaseModel):
    base_revision: int = Field(ge=0)
    schema_version: int = Field(1, ge=1)
    template: str = Field("product_grid", min_length=1, max_length=64)
    modules: list = Field(default_factory=list)


class StorefrontPublishIn(BaseModel):
    draft_revision: int = Field(ge=1)
    expected_published_revision: int = Field(ge=0)


class StorefrontRestoreIn(BaseModel):
    release_revision: int = Field(ge=1)
    expected_published_revision: int = Field(ge=0)


class StorefrontScheduleIn(BaseModel):
    release_revision: int | None = Field(None, ge=1)
    draft_revision: int | None = Field(None, ge=1)
    expected_published_revision: int = Field(ge=0)
    publish_at: str = Field(min_length=1, max_length=64)
    restore_at: str | None = Field(None, max_length=64)
    restore_release_revision: int | None = Field(None, ge=1)


class StorefrontPreviewIn(BaseModel):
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


def _storefront_context(value: str) -> str:
    if value not in {"merchant", "self_operated", "platform"}:
        raise HTTPException(422, "invalid storefront context")
    return value


@router.get("/site", dependencies=[Depends(verify_internal)])
async def storefront_site(tenant_id: str = Query(..., min_length=1),
                          site_code: str = "", db=Depends(get_db)):
    stmt = select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id,
        ErpWebsiteSite.status == "published")
    if site_code:
        stmt = stmt.where(ErpWebsiteSite.code == site_code)
    site = await db.scalar(stmt.order_by(ErpWebsiteSite.is_default.desc(),
                                         ErpWebsiteSite.created_at))
    return {"site": _site_dto(site) if site else None}


@router.get("/page", dependencies=[Depends(verify_internal)])
async def storefront_page(tenant_id: str = Query(..., min_length=1),
                          site_id: str = Query(..., min_length=1),
                          slug: str = Query(..., min_length=1),
                          db=Depends(get_db)):
    snapshot = await storefront_publishing.published_page_snapshot(
        db, tenant_id=tenant_id, site_id=site_id, slug=slug)
    if snapshot is None:
        return {"page": None}
    page, release = snapshot
    payload = _page_dto(page)
    if release is not None:
        payload["published_release"] = storefront_publishing.release_dto(release)
    return {"page": payload}


@router.get("/pages", dependencies=[Depends(verify_internal)])
async def storefront_pages(tenant_id: str = Query(..., min_length=1),
                           site_id: str = Query("", max_length=36),
                           db=Depends(get_db)):
    stmt = select(ErpWebsitePage).where(ErpWebsitePage.tenant_id == tenant_id)
    if site_id:
        stmt = stmt.where(ErpWebsitePage.site_id == site_id)
    rows = (await db.scalars(stmt.order_by(ErpWebsitePage.sort_order,
                                            ErpWebsitePage.slug))).all()
    return {"pages": [{"id": row.id, "site_id": row.site_id, "slug": row.slug,
                        "title": row.title, "status": row.status,
                        "draft_revision": row.storefront_draft_revision,
                        "published_revision": row.storefront_published_revision}
                       for row in rows]}


@router.post("/sites", dependencies=[Depends(verify_internal)])
async def storefront_create_site(req: StorefrontSiteIn,
                                 tenant_id: str = Query(..., min_length=1),
                                 db=Depends(get_db)):
    result = await storefront_publishing.create_site(
        db, tenant_id=tenant_id, code=req.code, name=req.name)
    await db.commit()
    return {"site": result}


@router.post("/pages", dependencies=[Depends(verify_internal)])
async def storefront_create_page(req: StorefrontPageIn,
                                 tenant_id: str = Query(..., min_length=1),
                                 db=Depends(get_db)):
    result = await storefront_publishing.create_page(
        db, tenant_id=tenant_id, site_id=req.site_id, slug=req.slug, title=req.title,
        template=req.template)
    await db.commit()
    return {"page": result}


@router.get("/variants", dependencies=[Depends(verify_internal)])
async def storefront_variants(tenant_id: str = Query(..., min_length=1),
                              page_id: str = Query(..., min_length=1),
                              db=Depends(get_db)):
    now = datetime.utcnow()
    rows = (await db.scalars(select(ErpWebsitePageVariant).where(
        ErpWebsitePageVariant.tenant_id == tenant_id,
        ErpWebsitePageVariant.page_id == page_id,
        ErpWebsitePageVariant.published.is_(True),
        or_(ErpWebsitePageVariant.starts_at.is_(None),
            ErpWebsitePageVariant.starts_at <= now),
        or_(ErpWebsitePageVariant.ends_at.is_(None),
            ErpWebsitePageVariant.ends_at >= now))
        .order_by(ErpWebsitePageVariant.created_at))).all()
    return {"variants": [_variant_dto(row) for row in rows]}


@router.put("/pages/{page_id}/variants/{variant_id}",
            dependencies=[Depends(verify_internal)])
async def upsert_storefront_variant(page_id: str, variant_id: str,
                                    req: VariantUpsertIn,
                                    db=Depends(get_db)):
    # Validate both page ownership and published-site ownership inside ERP.
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.id == page_id,
        ErpWebsitePage.tenant_id == req.tenant_id))
    if page is None:
        raise HTTPException(404, "page not found")
    if req.variant_id != variant_id:
        raise HTTPException(422, "variant id mismatch")
    variant = await db.scalar(select(ErpWebsitePageVariant).where(
        ErpWebsitePageVariant.tenant_id == req.tenant_id,
        ErpWebsitePageVariant.page_id == page_id,
        ErpWebsitePageVariant.variant_id == variant_id))
    if variant is None:
        variant = ErpWebsitePageVariant(
            tenant_id=req.tenant_id, page_id=page_id, variant_id=variant_id,
            label=req.label, modules=[], traffic_pct=0, published=False)
        db.add(variant)
    variant.label = req.label or variant.label
    variant.modules = _normalize_modules(req.modules)
    variant.traffic_pct = int(req.traffic_pct)
    variant.published = bool(req.published)
    variant.starts_at = _parse_time(req.starts_at, "starts_at")
    variant.ends_at = _parse_time(req.ends_at, "ends_at")
    await db.commit()
    return {"ok": True, **_variant_dto(variant)}


@router.get("/pages/{page_id}/workspace", dependencies=[Depends(verify_internal)])
async def storefront_workspace(page_id: str, tenant_id: str = Query(..., min_length=1),
                               context: str = Query(...), db=Depends(get_db)):
    return await storefront_publishing.workspace(
        db, tenant_id=tenant_id, page_id=page_id,
        context=_storefront_context(context))


@router.put("/pages/{page_id}/draft", dependencies=[Depends(verify_internal)])
async def storefront_draft(page_id: str, req: StorefrontDraftIn,
                           tenant_id: str = Query(..., min_length=1),
                           context: str = Query(...), actor_id: str = Query(..., min_length=1),
                           db=Depends(get_db)):
    result = await storefront_publishing.save_draft(
        db, tenant_id=tenant_id, page_id=page_id, base_revision=req.base_revision,
        schema_version=req.schema_version, template=req.template, modules=req.modules,
        context=_storefront_context(context), actor_id=actor_id)
    await db.commit()
    return {"draft": result}


@router.post("/pages/{page_id}/publish", dependencies=[Depends(verify_internal)])
async def storefront_publish(page_id: str, req: StorefrontPublishIn,
                              tenant_id: str = Query(..., min_length=1),
                              context: str = Query(...), actor_id: str = Query(..., min_length=1),
                              db=Depends(get_db)):
    request_id = get_trace_id()
    dedupe_key = (f"storefront-publish:{tenant_id}:{page_id}:"
                  f"{req.draft_revision}:{req.expected_published_revision}")
    audit_auth = AuthContext(user_id=actor_id, tenant_id=tenant_id,
                             role="admin", actor_kind="user")
    request_emitter = default_t15_emitter

    async def persist_failure(emitter, *, rollback: bool) -> None:
        """Persist the anomaly without committing a partially failed release."""
        if rollback:
            try:
                await db.rollback()
            except Exception:  # noqa: BLE001 - preserve the original failure
                log.error("t15 audit rollback unavailable tenant=%s page=%s",
                          tenant_id, page_id)
                return
        kind = ("storefront_publish_conflict"
                if emitter is emit_storefront_publish_conflict
                else "storefront_publish_failure")
        await emit_persisted_t15_exception(
            db, kind, request_id=request_id, correlation_id=request_id,
            tenant_id=tenant_id, merchant_id=tenant_id,
            dedupe_key=dedupe_key, source_db=ERP,
            trusted_tenant_id=audit_auth.tenant_id,
            audit_writer_factory=lambda owner_db: make_erp_audit_writer(
                record_audit, owner_db, audit_auth))

    with t15_emitter_scope(request_emitter):
        try:
            result = await storefront_publishing.publish_draft(
                db, tenant_id=tenant_id, page_id=page_id,
                draft_revision=req.draft_revision,
                expected_published_revision=req.expected_published_revision,
                context=_storefront_context(context), actor_id=actor_id)
            await db.commit()
            return result
        except HTTPException as exc:
            emitter = (emit_storefront_publish_conflict
                       if exc.status_code == 409 else emit_storefront_publish_failure)
            # publish_draft raises HTTPException only during pre-release
            # validation/conflict, before it mutates the release pointer.
            await persist_failure(emitter, rollback=False)
            raise
        except Exception:  # noqa: BLE001 - retain the existing failure contract
            await persist_failure(emit_storefront_publish_failure, rollback=True)
            raise


@router.get("/pages/{page_id}/releases", dependencies=[Depends(verify_internal)])
async def storefront_releases(page_id: str, tenant_id: str = Query(..., min_length=1),
                               offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                               db=Depends(get_db)):
    return await storefront_publishing.list_releases(
        db, tenant_id=tenant_id, page_id=page_id, offset=offset, limit=limit)


@router.get("/pages/{page_id}/releases/{release_revision}/diff", dependencies=[Depends(verify_internal)])
async def storefront_release_diff(page_id: str, release_revision: int,
                                  tenant_id: str = Query(..., min_length=1),
                                  base_release_revision: int | None = Query(None, ge=1),
                                  db=Depends(get_db)):
    return await storefront_publishing.release_diff(
        db, tenant_id=tenant_id, page_id=page_id, release_revision=release_revision,
        base_release_revision=base_release_revision)


@router.get("/pages/{page_id}/publication-log", dependencies=[Depends(verify_internal)])
async def storefront_publication_log(page_id: str, tenant_id: str = Query(..., min_length=1),
                                     offset: int = Query(0, ge=0), limit: int = Query(100, ge=1, le=100),
                                     db=Depends(get_db)):
    return await storefront_publishing.list_publication_log(
        db, tenant_id=tenant_id, page_id=page_id, offset=offset, limit=limit)


@router.get("/pages/{page_id}/schedules", dependencies=[Depends(verify_internal)])
async def storefront_schedules(page_id: str, tenant_id: str = Query(..., min_length=1),
                                offset: int = Query(0, ge=0), limit: int = Query(50, ge=1, le=100),
                                status: str = Query("", max_length=24), db=Depends(get_db)):
    return await storefront_publishing.list_schedules(
        db, tenant_id=tenant_id, page_id=page_id, offset=offset, limit=limit, status=status)


@router.post("/pages/{page_id}/schedules/{schedule_id}/cancel", dependencies=[Depends(verify_internal)])
async def storefront_cancel_schedule(page_id: str, schedule_id: str,
                                       tenant_id: str = Query(..., min_length=1),
                                       actor_id: str = Query(..., min_length=1, max_length=36),
                                       db=Depends(get_db)):
    result = await storefront_publishing.cancel_schedule(
        db, tenant_id=tenant_id, page_id=page_id, schedule_id=schedule_id, actor_id=actor_id)
    await db.commit()
    return result


@router.post("/pages/{page_id}/restore", dependencies=[Depends(verify_internal)])
async def storefront_restore(page_id: str, req: StorefrontRestoreIn,
                              tenant_id: str = Query(..., min_length=1),
                              actor_id: str = Query(..., min_length=1), db=Depends(get_db)):
    result = await storefront_publishing.restore_release(
        db, tenant_id=tenant_id, page_id=page_id, release_revision=req.release_revision,
        expected_published_revision=req.expected_published_revision, actor_id=actor_id)
    await db.commit()
    return result


@router.post("/pages/{page_id}/schedule", dependencies=[Depends(verify_internal)])
async def storefront_schedule(page_id: str, req: StorefrontScheduleIn,
                               tenant_id: str = Query(..., min_length=1),
                               context: str = Query("merchant"),
                               actor_id: str = Query(..., min_length=1), db=Depends(get_db)):
    if (req.release_revision is None) == (req.draft_revision is None):
        raise HTTPException(422, "provide exactly one of release_revision or draft_revision")
    publish_at = _parse_time(req.publish_at, "publish_at")
    result = await storefront_publishing.schedule_release(
        db, tenant_id=tenant_id, page_id=page_id, release_revision=req.release_revision,
        draft_revision=req.draft_revision,
        expected_published_revision=req.expected_published_revision,
        publish_at=publish_at, actor_id=actor_id, context=_storefront_context(context),
        restore_at=_parse_time(req.restore_at, "restore_at"),
        restore_release_revision=req.restore_release_revision)
    await db.commit()
    return result


@router.post("/pages/{page_id}/preview", dependencies=[Depends(verify_internal)])
async def storefront_preview(page_id: str, req: StorefrontPreviewIn,
                              tenant_id: str = Query(..., min_length=1),
                              context: str = Query(...), actor_id: str = Query(..., min_length=1),
                              db=Depends(get_db)):
    result = await storefront_publishing.create_preview(
        db, tenant_id=tenant_id, page_id=page_id, draft_revision=req.draft_revision,
        context=_storefront_context(context), actor_id=actor_id,
        ttl_seconds=req.ttl_seconds)
    await db.commit()
    return result


@router.delete("/pages/{page_id}/previews/{preview_id}", dependencies=[Depends(verify_internal)])
async def storefront_revoke_preview(page_id: str, preview_id: str,
                                    tenant_id: str = Query(..., min_length=1),
                                    db=Depends(get_db)):
    await storefront_publishing.revoke_preview(
        db, tenant_id=tenant_id, page_id=page_id, preview_id=preview_id)
    await db.commit()
    return {"ok": True}


@router.get("/preview", dependencies=[Depends(verify_internal)])
async def storefront_preview_snapshot(token: str = Query(..., min_length=20),
                                      db=Depends(get_db)):
    return await storefront_publishing.resolve_preview(db, token=token)


@router.get("/product-images", dependencies=[Depends(verify_internal)])
async def storefront_product_images(tenant_id: str = Query(..., min_length=1, max_length=36),
                                    product_id: str = Query(..., min_length=1, max_length=36),
                                    db=Depends(get_db)):
    """Catalog already checks public product access; return only this owner's images."""
    from MAPstore.backend.domain.erp_models import ErpProductImage
    rows = (await db.scalars(select(ErpProductImage).where(
        ErpProductImage.tenant_id == tenant_id, ErpProductImage.product_id == product_id)
        .order_by(ErpProductImage.is_primary.desc(), ErpProductImage.sort_order,
                  ErpProductImage.id))).all()
    return {"images": [{"url": row.url, "alt": ""} for row in rows]}


class DeliveryFileIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    key: str = Field(min_length=1, max_length=512)


@router.post('/delivery-file', dependencies=[Depends(verify_internal)])
async def private_delivery_file(req: DeliveryFileIn):
    import base64
    from thor_platform.object_storage import object_storage
    if not req.key.startswith(f'deliverables/{req.tenant_id}/') or '..' in req.key:
        raise HTTPException(404, 'file not found')
    try:
        content = await object_storage.get(req.key)
    except Exception:
        raise HTTPException(503, 'delivery storage unavailable') from None
    return {'content': base64.b64encode(content).decode('ascii')}


class SaleReadinessIn(BaseModel):
    tenant_id: str = Field(min_length=1, max_length=36)
    country: str = Field(min_length=2, max_length=2)
    lines: list[dict] = Field(max_length=100)


@router.post('/sale-readiness', dependencies=[Depends(verify_internal)])
async def sale_readiness(req: SaleReadinessIn, db=Depends(get_db)):
    from datetime import timedelta
    from sqlalchemy import func
    from thor.platform.infra.service_client import catalog_client
    from MAPstore.services.sale_policy import validate_sale_policy
    from MAPstore.backend.domain.erp_models import ErpCarrier
    from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
    from MAPstore.services.shop_erp.carrier_routing import carrier_readiness
    from MAPstore.services.shop_erp.inventory_integrity import is_sellable_now
    flags, available = set(), {}
    for line in req.lines:
        pid, vid = str(line.get('product_id') or ''), str(line.get('variant_id') or '')
        product = await catalog_client.product(tenant_id=req.tenant_id, product_id=pid, db=db)
        if not product:
            raise HTTPException(404, 'product not found')
        cfg = validate_sale_policy(product, country=req.country)
        flags.update(cfg.shipping_flags)
        if not await is_sellable_now(db, tenant_id=req.tenant_id, product_id=pid, variant_id=vid):
            raise HTTPException(409, 'merchant sale window is closed')
        if cfg.lot_tracking and cfg.kind != "preorder":
            cutoff = datetime.utcnow() + timedelta(days=cfg.minimum_shelf_life_days)
            qty = await db.scalar(select(func.coalesce(func.sum(ErpInventoryLot.qty - ErpInventoryLot.locked_qty), 0)).where(
                ErpInventoryLot.tenant_id == req.tenant_id, ErpInventoryLot.product_id == pid,
                ErpInventoryLot.variant_id == vid, ErpInventoryLot.warehouse_id != "", ErpInventoryLot.expires_at > cutoff))
            if int(qty) < int(line.get('qty') or 0):
                raise HTTPException(409, 'insufficient unexpired batch inventory')
            available[f'{pid}:{vid}'] = int(qty)
    if flags:
        carriers = (await db.scalars(select(ErpCarrier).where(ErpCarrier.tenant_id == req.tenant_id))).all()
        if not any(carrier_readiness(c, req.country, shipping_flags=flags).eligible for c in carriers):
            raise HTTPException(422, 'no approved carrier for these goods and destination')
    return {'ok': True, 'lot_available': available}


@router.get('/lot-availability', dependencies=[Depends(verify_internal)])
async def lot_availability(tenant_id: str, product_id: str, variant_id: str = '',
                           shelf_days: int = Query(0, ge=0, le=3650), db=Depends(get_db)):
    from datetime import timedelta
    from sqlalchemy import func
    from MAPstore.backend.domain.d3_inventory_integrity import ErpInventoryLot
    cutoff = datetime.utcnow() + timedelta(days=shelf_days)
    count = await db.scalar(select(func.coalesce(func.sum(ErpInventoryLot.qty - ErpInventoryLot.locked_qty), 0)).where(
        ErpInventoryLot.tenant_id == tenant_id, ErpInventoryLot.product_id == product_id,
        ErpInventoryLot.variant_id == variant_id, ErpInventoryLot.warehouse_id != "", ErpInventoryLot.expires_at > cutoff))
    return {'available': max(0, int(count or 0))}


@router.post('/verify-document', dependencies=[Depends(verify_internal)])
async def verify_document(req: DeliveryFileIn):
    import hashlib
    from thor_platform.object_storage import object_storage
    if not req.key.startswith(f'certificates/{req.tenant_id}/') or '..' in req.key:
        raise HTTPException(404, 'document not found')
    try:
        content = await object_storage.get(req.key)
    except Exception:
        raise HTTPException(503, 'document storage unavailable') from None
    return {'sha256': hashlib.sha256(content).hexdigest(), 'bytes': len(content)}
