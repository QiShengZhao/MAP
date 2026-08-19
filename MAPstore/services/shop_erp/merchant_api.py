"""批次 D · D4 版本化商户业务 API。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from sqlalchemy import select

from app.domain.models import Product
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from MAPstore.services.shop_erp.openapi import (MerchantContext, require_merchant_scope)
from MAPstore.services.shop_erp.webhooks import (
    SecretBoxError, SubscriptionIn, _public, create_subscription)


router = APIRouter(prefix="/v1/merchant", tags=["merchant-api"])
get_db_catalog = get_db_for(CATALOG)


@router.get("/products")
async def merchant_products(
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        db=Depends(get_db_catalog), limit: int = Query(100, ge=1, le=200)):
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == ctx.tenant_id,
        Product.active.is_(True)).order_by(Product.created_at.desc())
        .limit(limit))).all()
    return {"products": [{
        "id": row.id,
        "name": row.name,
        "price_cents": row.price_cents,
        "currency": row.currency,
        "stock": row.stock,
        "active": row.active,
    } for row in rows]}


@router.get("/products/{product_id}")
async def merchant_product(
        product_id: str,
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        db=Depends(get_db_catalog)):
    row = await db.scalar(select(Product).where(
        Product.id == product_id, Product.tenant_id == ctx.tenant_id,
        Product.active.is_(True)))
    if row is None:
        raise HTTPException(404, "product not found")
    return {"product": {
        "id": row.id, "name": row.name, "price_cents": row.price_cents,
        "currency": row.currency, "stock": row.stock, "active": row.active,
    }}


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
