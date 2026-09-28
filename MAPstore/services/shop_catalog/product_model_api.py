"""C4 商品模型 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.services.shop_common import resolve_shop_id
from MAPstore.services.shop_catalog.product_model import (
    BundleStockError, create_attribute_def, get_product_model,
    list_attribute_defs, set_bundle_items, set_product_attributes,
    set_product_relations)


get_db_catalog = get_db_for(CATALOG)
_admin = require_role("owner", "admin", "operator", "manager")

erp_router = APIRouter(prefix="/v1/erp/catalog/model",
                       tags=["shop-erp-product-model"])
public_router = APIRouter(prefix="/v1/shop/catalog/model",
                          tags=["shop-catalog-product-model"])


class AttributeDefIn(BaseModel):
    category_id: str
    key: str = Field(min_length=1, max_length=64)
    label: str = ""
    kind: str = "text"
    required: bool = False
    options: list = Field(default_factory=list)
    sort_order: int = 0
    active: bool = True


class ProductAttributesIn(BaseModel):
    values: dict


class BundleItemsIn(BaseModel):
    items: list[dict]


class RelationsIn(BaseModel):
    relations: list[dict]


def _err(exc: Exception) -> HTTPException:
    if isinstance(exc, BundleStockError):
        return HTTPException(409, str(exc))
    return HTTPException(422, str(exc))


@erp_router.get("/attribute-defs")
async def erp_attribute_defs(auth: AuthContext = Depends(get_auth),
                             db=Depends(get_db_catalog)):
    rows = await list_attribute_defs(db, tenant_id=auth.tenant_id)
    return {"defs": [{
        "id": d.id, "category_id": d.category_id, "key": d.key,
        "label": d.label, "kind": d.kind, "required": d.required,
        "options": d.options, "sort_order": d.sort_order, "active": d.active,
    } for d in rows]}


@erp_router.post("/attribute-defs")
async def erp_create_attribute_def(req: AttributeDefIn,
                                   auth: AuthContext = Depends(_admin),
                                   db=Depends(get_db_catalog)):
    try:
        d = await create_attribute_def(
            db, tenant_id=auth.tenant_id, category_id=req.category_id,
            key=req.key, label=req.label, kind=req.kind,
            required=req.required, options=req.options,
            sort_order=req.sort_order, active=req.active)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"id": d.id, "key": d.key}


@erp_router.put("/products/{product_id}/attributes")
async def erp_set_product_attributes(product_id: str, req: ProductAttributesIn,
                                     auth: AuthContext = Depends(_admin),
                                     db=Depends(get_db_catalog)):
    try:
        rows = await set_product_attributes(
            db, tenant_id=auth.tenant_id, product_id=product_id,
            values=req.values)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"ok": True, "count": len(rows)}


@erp_router.put("/products/{product_id}/bundles")
async def erp_set_bundle_items(product_id: str, req: BundleItemsIn,
                               auth: AuthContext = Depends(_admin),
                               db=Depends(get_db_catalog)):
    try:
        await set_bundle_items(db, tenant_id=auth.tenant_id,
                               product_id=product_id, items=req.items)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"ok": True}


@erp_router.put("/products/{product_id}/relations")
async def erp_set_relations(product_id: str, req: RelationsIn,
                            auth: AuthContext = Depends(_admin),
                            db=Depends(get_db_catalog)):
    try:
        await set_product_relations(db, tenant_id=auth.tenant_id,
                                    product_id=product_id,
                                    relations=req.relations)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"ok": True}


@public_router.get("/products/{product_id}")
async def public_product_model(product_id: str,
                               shop: str | None = Query(None),
                               db=Depends(get_db_catalog)):
    tenant_id = await resolve_shop_id(db, shop)
    product = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.id == product_id,
        Product.active.is_(True)))
    if product is None:
        raise HTTPException(404, "product not found")
    return {"model": await get_product_model(
        db, tenant_id=tenant_id, product_id=product_id)}
