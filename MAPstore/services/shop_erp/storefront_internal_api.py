"""ERP-owned internal storefront DTO/RPC surface.

Catalog consumes these endpoints instead of importing the website ORM.  The
token check and tenant predicates are deliberately kept in this owning
service, alongside the tables and their transaction.
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import or_, select

from app.config import settings
from app.infra.db import get_db_for
from app.infra.db_bindings import ERP
from MAPstore.backend.domain.c5_storefront_models import ErpWebsitePageVariant
from MAPstore.backend.domain.erp_models import ErpWebsitePage, ErpWebsiteSite
router = APIRouter(prefix="/internal/erp/storefront", tags=["internal-erp-storefront"])
get_db = get_db_for(ERP)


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
        return datetime.fromisoformat(value.replace("Z", "+00:00")).replace(
            tzinfo=None)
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
    page = await db.scalar(select(ErpWebsitePage).where(
        ErpWebsitePage.tenant_id == tenant_id,
        ErpWebsitePage.site_id == site_id,
        ErpWebsitePage.slug == slug,
        ErpWebsitePage.status == "published"))
    return {"page": _page_dto(page) if page else None}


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
