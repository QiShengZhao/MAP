"""Catalog-owned atomic stock operations used by private RPCs."""
from __future__ import annotations

import hashlib
import json

from fastapi import HTTPException
from sqlalchemy import case, select, update
from sqlalchemy.exc import IntegrityError

from MAPstore.backend.domain.catalog_models import Product, ProductVariant, StockAdjustmentIdempotency


async def atomic_stock_swap(db, tenant_id: str, release_lines: list[dict],
                            deduct_lines: list[dict], idempotency_key: str) -> dict:
    """Release old target and deduct replacement in one Catalog transaction."""
    if not (idempotency_key or "").strip():
        raise HTTPException(422, "stock swap idempotency key is required")

    def normalise(lines: list[dict]) -> list[dict]:
        out = []
        for line in lines or []:
            product_id = str(line.get("product_id") or "")
            variant_id = str(line.get("variant_id") or "")
            qty = int(line.get("qty") or 0)
            if product_id and qty > 0:
                out.append({"product_id": product_id, "variant_id": variant_id,
                            "qty": qty})
        return sorted(out, key=lambda x: (x["product_id"], x["variant_id"], x["qty"]))

    release, deduct = normalise(release_lines), normalise(deduct_lines)
    request_hash = hashlib.sha256(json.dumps(
        {"tenant_id": tenant_id, "release_lines": release,
         "deduct_lines": deduct}, sort_keys=True,
        separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()
    if not release or not deduct:
        return {"ok": False, "reason": "stock swap requires both sides"}
    await db.execute(select(Product.id).where(Product.tenant_id == tenant_id,
        Product.id.in_(sorted({line["product_id"] for line in release + deduct})))
        .order_by(Product.id).with_for_update())
    existing = await db.scalar(select(StockAdjustmentIdempotency).where(
        StockAdjustmentIdempotency.tenant_id == tenant_id,
        StockAdjustmentIdempotency.idempotency_key == idempotency_key))
    if existing:
        if existing.request_hash != request_hash:
            raise HTTPException(409, "idempotency key was already used for another stock swap")
        return {"ok": True, "deduplicated": True}

    class _Unavailable(Exception):
        pass

    try:
        async with db.begin_nested():
            db.add(StockAdjustmentIdempotency(
                tenant_id=tenant_id, idempotency_key=idempotency_key,
                request_hash=request_hash))
            await db.flush()

            async def apply(lines: list[dict], *, release_side: bool):
                for line in lines:
                    product_id, variant_id, qty = (line["product_id"],
                                                   line["variant_id"], line["qty"])
                    model = ProductVariant if variant_id else Product
                    stmt = update(model).where(
                        model.id == (variant_id or product_id),
                        model.tenant_id == tenant_id)
                    if variant_id:
                        stmt = stmt.where(model.product_id == product_id)
                    if release_side:
                        reserved = model.reserved_stock
                        stmt = stmt.values(
                            stock=model.stock + qty,
                            reserved_stock=case(
                                (reserved >= qty, reserved - qty), else_=0))
                    else:
                        stmt = stmt.where(model.stock >= qty).values(
                            stock=model.stock - qty, reserved_stock=model.reserved_stock + qty)
                    if (await db.execute(stmt)).rowcount != 1:
                        raise _Unavailable

            await apply(release, release_side=True)
            await apply(deduct, release_side=False)
    except IntegrityError:
        existing = await db.scalar(select(StockAdjustmentIdempotency).where(
            StockAdjustmentIdempotency.tenant_id == tenant_id,
            StockAdjustmentIdempotency.idempotency_key == idempotency_key))
        if existing and existing.request_hash == request_hash:
            return {"ok": True, "deduplicated": True}
        raise HTTPException(409, "idempotency key was already used for another stock swap")
    except _Unavailable:
        return {"ok": False, "reason": "stock unavailable"}
    return {"ok": True}
