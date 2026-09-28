"""把 MAP 商品同步到 Waffo 一次性商品，回写 waffo_product_id。

契约：
- 仅 `payment_provider=waffo` 且 `waffo_product_id` 为空的在售商品会创建
- 远端 metadata.map_product_id = 本地商品 id，便于互查
- 创建后尝试 publish（测试→生产）；失败不阻断，本地 id 仍保留
"""
from __future__ import annotations

import logging

from sqlalchemy import select

from MAPstore.core.config import settings
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.backend.platform_services.waffo import PancakeClient, WaffoError

log = logging.getLogger("shop.waffo_sync")


def _amount_str(cents: int) -> str:
    return f"{max(0, int(cents)) / 100:.2f}"


async def _resolve_store_id(client: PancakeClient) -> str:
    store_id = (settings.WAFFO_STORE_ID or "").strip()
    if store_id:
        return store_id
    stores = await client.list_stores()
    if not stores:
        raise WaffoError(0, [{"message": "no waffo store; set WAFFO_STORE_ID"}])
    return stores[0]["id"]


async def ensure_waffo_product(db, product: Product,
                               client: PancakeClient | None = None) -> str:
    """确保商品有 waffo_product_id；已有则原样返回。"""
    if product.waffo_product_id:
        return product.waffo_product_id
    provider = getattr(product, "payment_provider", "waffo") or "waffo"
    if provider != "waffo":
        return ""
    cli = client or PancakeClient()
    store_id = await _resolve_store_id(cli)
    remote = await cli.create_onetime_product(
        store_id,
        name=product.name,
        amount=_amount_str(product.price_cents),
        currency=(product.currency or "USD").upper(),
        description=(product.description or "")[:500],
        metadata={"map_product_id": product.id,
                  "map_sku": product.name},
    )
    pid = remote.get("id") or ""
    if not pid:
        raise WaffoError(502, [{"message": "waffo create returned empty id"}],
                         remote)
    try:
        await cli.publish_onetime_product(pid)
    except WaffoError:
        log.warning("waffo publish skipped/failed for %s", pid)
    product.waffo_product_id = pid
    await db.commit()
    return pid


async def sync_waffo_products(db, tenant_id: str) -> dict:
    """批量同步：返回 {synced, skipped, errors}。"""
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == tenant_id,
        Product.active.is_(True),
        Product.payment_provider == "waffo"))).all()
    synced, skipped, errors = [], [], []
    try:
        client = PancakeClient()
    except WaffoError as exc:
        return {"synced": 0, "skipped": 0, "errors": [str(exc)],
                "items": []}
    for p in rows:
        if p.waffo_product_id:
            skipped.append(p.id)
            continue
        try:
            pid = await ensure_waffo_product(db, p, client=client)
            synced.append({"product_id": p.id, "waffo_product_id": pid})
        except Exception as exc:
            log.exception("waffo sync failed for %s", p.id)
            errors.append({"product_id": p.id, "error": str(exc)})
    return {"synced": len(synced), "skipped": len(skipped),
            "errors": errors, "items": synced}


async def lookup_waffo_product(db, product: Product) -> dict:
    """本地 ↔ 远端互查。"""
    out = {
        "product_id": product.id,
        "payment_provider": getattr(product, "payment_provider", "waffo"),
        "waffo_product_id": product.waffo_product_id or "",
        "remote": None,
    }
    if not product.waffo_product_id:
        return out
    try:
        client = PancakeClient()
        remote = await client.get_onetime_product(product.waffo_product_id)
        out["remote"] = remote or None
    except WaffoError as exc:
        out["remote_error"] = str(exc)
    return out
