"""catalog 域内部端点：供 order 服务经 service_client 跨库取数/扣库存。

仅服务间可调（X-Internal-Token，与 backend routes_internal 同一约定），
永远不暴露给公网——K8s 里由 Ingress 只路由 /v1/*，/internal/* 不配路由。
"""
import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field

from app.config import settings
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from app.infra.service_client import (adjust_stock_local, product_snapshot,
                                      variant_snapshot)

log = logging.getLogger("api.shop.catalog.internal")
router = APIRouter(prefix="/internal/catalog", tags=["internal"])
get_db = get_db_for(CATALOG)


def verify_internal(x_internal_token: str = Header(...)):
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


class IdsIn(BaseModel):
    product_ids: list[str] = Field(min_length=1, max_length=200)


class StockLine(BaseModel):
    product_id: str
    variant_id: str = ""
    qty: int = Field(gt=0)


class StockAdjustIn(BaseModel):
    lines: list[StockLine] = Field(min_length=1, max_length=100)
    release: bool = False
    idempotency_key: str = Field("", max_length=128)


class BundleLinesIn(BaseModel):
    product_id: str
    quantity: int = Field(gt=0, le=99)
    tenant_id: str


@router.post("/products-brief", dependencies=[Depends(verify_internal)])
async def products_brief(req: IdsIn, db=Depends(get_db)):
    from sqlalchemy import select
    from app.domain.models import Product
    rows = (await db.scalars(select(Product).where(
        Product.id.in_(req.product_ids)))).all()
    return {"products": [product_snapshot(p) for p in rows]}


@router.post("/bundle-lines", dependencies=[Depends(verify_internal)])
async def bundle_lines(req: BundleLinesIn, db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.c4_product_model import ProductBundleItem
    from app.domain.models import Product
    parent = await db.scalar(select(Product).where(
        Product.id == req.product_id, Product.tenant_id == req.tenant_id))
    if parent is None or getattr(parent, "product_kind", "simple") != "bundle":
        return {"lines": []}
    items = (await db.scalars(select(ProductBundleItem).where(
        ProductBundleItem.parent_id == req.product_id,
        ProductBundleItem.tenant_id == req.tenant_id))).all()
    if not items:
        raise HTTPException(409, "bundle has no child items")
    children = (await db.scalars(select(Product).where(
        Product.id.in_([item.child_id for item in items]),
        Product.tenant_id == req.tenant_id, Product.active.is_(True)))).all()
    by_id = {child.id: child for child in children}
    lines = []
    for item in items:
        child = by_id.get(item.child_id)
        if child is None:
            raise HTTPException(409, f"bundle child unavailable: {item.child_id}")
        qty = item.qty * req.quantity
        if (child.stock or 0) - (child.reserved_stock or 0) < qty:
            raise HTTPException(409, f"bundle child out of stock: {child.name}")
        lines.append({"product_id": child.id, "qty": qty})
    return {"lines": lines}


@router.post("/variants-brief", dependencies=[Depends(verify_internal)])
async def variants_brief(req: IdsIn, db=Depends(get_db)):
    from sqlalchemy import select
    from app.domain.models import ProductVariant
    rows = (await db.scalars(select(ProductVariant).where(
        ProductVariant.product_id.in_(req.product_ids),
        ProductVariant.active.is_(True))
        .order_by(ProductVariant.sort_order, ProductVariant.sku))).all()
    return {"variants": [variant_snapshot(v) for v in rows]}


@router.post("/stock/adjust", dependencies=[Depends(verify_internal)])
async def stock_adjust(req: StockAdjustIn, db=Depends(get_db)):
    """整批原子扣减/回补；ok=False 表示库存不足（已回滚，无副作用）。

    幂等：同一 idempotency_key 只生效一次（Redis SETNX，48h）。order 侧的
    业务状态机（订单只支付一次/只取消一次）是第一道防线，这里兜网络重试。
    """
    if req.idempotency_key:
        from app.infra.redis_client import get_redis
        r = await get_redis()
        fresh = await r.set(f"stock:adjust:{req.idempotency_key}", "1",
                            nx=True, ex=48 * 3600)
        if not fresh:
            return {"ok": True, "deduplicated": True}
    ok = await adjust_stock_local(
        db, [line.model_dump() for line in req.lines], release=req.release)
    if ok:
        await db.commit()
    else:
        await db.rollback()
        if req.idempotency_key:
            # 失败不占用幂等键，调用方修正后可用同一键重试
            from app.infra.redis_client import get_redis
            r = await get_redis()
            await r.delete(f"stock:adjust:{req.idempotency_key}")
    return {"ok": ok}
