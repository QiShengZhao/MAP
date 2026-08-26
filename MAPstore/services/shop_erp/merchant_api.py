"""批次 D · D4 版本化商户业务 API。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from app.infra.db import get_db_for
from app.infra.service_client import CatalogClient
from app.infra.db_bindings import ERP
from MAPstore.services.shop_erp.openapi import (MerchantContext, require_merchant_scope)
from MAPstore.services.shop_erp.webhooks import (
    SecretBoxError, SubscriptionIn, _public, create_subscription)


router = APIRouter(prefix="/v1/merchant", tags=["merchant-api"])
get_db_catalog = get_db_for(ERP)


@router.get("/products")
async def merchant_products(
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        db=Depends(get_db_catalog), limit: int = Query(100, ge=1, le=200)):
    rows = await CatalogClient().tenant_products(ctx.tenant_id, limit=limit, db=db)
    return {"products": [p for p in rows if p.get("active", True)]}


@router.get("/products/{product_id}")
async def merchant_product(
        product_id: str,
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        db=Depends(get_db_catalog)):
    row = (await CatalogClient().products_brief([product_id], db=db)).get(product_id)
    if (row is None
            or getattr(row, "tenant_id", None) != ctx.tenant_id
            or not getattr(row, "active", True)):
        raise HTTPException(404, "product not found")
    return {"product": vars(row)}


@router.post("/webhooks")
async def merchant_create_webhook(
        req: SubscriptionIn,
        ctx: MerchantContext = Depends(
            require_merchant_scope("webhook.manage")),
        db=Depends(get_db_catalog)):
    try:
        row = await create_subscription(
            db, tenant_id=ctx.tenant_id, url=req.url.strip(),
            events=req.events, secret=req.secret)
    except SecretBoxError as exc:
        raise HTTPException(503, str(exc)) from exc
    await db.commit()
    return _public(row)
