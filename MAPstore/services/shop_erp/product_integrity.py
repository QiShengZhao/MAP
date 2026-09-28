"""Manual inventory command receipts and optimistic product editing."""
import uuid

from fastapi import HTTPException
from sqlalchemy import select, text

from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.backend.domain.erp_models import ErpAuditEvent, ErpInventory


async def command_receipt(db, auth, action, body):
    operation_id = body.operation_id
    if not operation_id:
        return None, False
    key = uuid.uuid5(uuid.NAMESPACE_URL, f"{auth.tenant_id}:{action}:{operation_id}").hex
    if db.bind.dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 74195))"), {"key": key})
    payload = body.model_dump(mode="json")
    old = await db.get(ErpAuditEvent, key)
    if old:
        if old.metadata_json.get("request") != payload:
            raise HTTPException(409, "操作号已用于其他内容，请重新发起操作")
        return old, True
    receipt = ErpAuditEvent(id=key, tenant_id=auth.tenant_id, actor_id=auth.user_id,
        actor_kind=getattr(auth, "actor_kind", "user"), action=action,
        entity_type="product", entity_id=body.product_id,
        metadata_json={"request": payload}, after_json={})
    db.add(receipt)
    return receipt, False


async def inventory_snapshot(db, tid, wid, pid, vid, *, lock=False):
    if lock and db.bind.dialect.name == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 74194))"),
                         {"key": f"{tid}:{pid}:{vid}"})
    product = await catalog_client.product(tenant_id=tid, product_id=pid, db=db)
    if not product:
        raise HTTPException(404, "商品不存在")
    variants = await catalog_client.variants(tenant_id=tid, product_ids=[pid], include_inactive=True, db=db)
    if variants and not vid:
        raise HTTPException(422, "有规格商品必须选择准确 SKU")
    unit = next((v for v in variants if v["id"] == vid), None) if vid else product
    if unit is None:
        raise HTTPException(422, "SKU 不属于所选商品")
    rows = (await db.scalars(select(ErpInventory).where(ErpInventory.tenant_id == tid,
        ErpInventory.product_id == pid, ErpInventory.variant_id == vid))).all()
    row = next((r for r in rows if r.warehouse_id == wid), None)
    locked = int(row.locked_qty) if row else (0 if rows else int(unit.get("reserved_stock", 0)))
    qty = int(row.qty) if row else (0 if rows else int(unit.get("stock", 0)) + locked)
    return {"warehouse_id": wid, "qty": qty, "locked_qty": locked, "available": qty - locked}

