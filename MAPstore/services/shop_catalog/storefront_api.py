"""C5 店铺装修 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from app.infra.erp_storefront_client import erp_storefront_client
from MAPstore.services.shop_catalog.storefront import (
    default_site, landing_page, theme_tokens, upsert_page_variant)
from MAPstore.services.shop_common import resolve_shop_id


get_db_catalog = get_db_for(CATALOG)
_admin = require_role("owner", "admin", "operator", "manager")

public_router = APIRouter(prefix="/v1/shop/storefront",
                          tags=["shop-storefront"])
erp_router = APIRouter(prefix="/v1/erp/storefront",
                       tags=["shop-erp-storefront"])


class PageVariantIn(BaseModel):
    variant_id: str = Field(min_length=1, max_length=64)
    label: str = ""
    modules: list = Field(default_factory=list)
    traffic_pct: int = Field(default=100, ge=0, le=100)
    published: bool = False
    starts_at: str | None = None
    ends_at: str | None = None


@public_router.get("/pages/{slug}")
async def storefront_page(slug: str,
                          shop: str | None = Query(None),
                          site: str | None = Query(None),
                          session_id: str = Query("", max_length=64),
                          db=Depends(get_db_catalog)):
    tenant_id = await resolve_shop_id(db, shop)
    page = await landing_page(erp_storefront_client, tenant_id=tenant_id, slug=slug,
                              session_id=session_id, site_code=site or "")
    if page is None:
        raise HTTPException(404, "page not found")
    return page


@public_router.get("/theme")
async def storefront_theme(shop: str | None = Query(None),
                           site: str | None = Query(None),
                           db=Depends(get_db_catalog)):
    from MAPstore.services.shop_catalog.storefront import resolve_site
    tenant_id = await resolve_shop_id(db, shop)
    resolved = await resolve_site(erp_storefront_client, tenant_id=tenant_id,
                                  site_code=site or "")
    if resolved is None:
        raise HTTPException(404, "site not found")
    return {"theme": theme_tokens(resolved)}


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
