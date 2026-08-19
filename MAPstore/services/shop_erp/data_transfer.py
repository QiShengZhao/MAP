"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import csv
import io
import json
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataExportJob, DataImportBatch, ProductImportRef, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import CrmContact, ErpWebsiteSite
from app.domain.models import Order, Product, ProductVariant, uid


SUPPORTED_SOURCES = frozenset({"shopify", "amazon", "csv"})
SUPPORTED_ENTITIES = frozenset({"products", "orders", "customers"})


async def import_products(db, *, tenant_id: str, shop_id: str,
                          source: str, rows: list[dict]) -> DataImportBatch:
    """幂等导入商品行；同 source+external_id 命中则跳过。"""
    if source not in SUPPORTED_SOURCES:
        raise ValueError(f"unsupported source: {source}")
    batch = DataImportBatch(
        tenant_id=tenant_id, shop_id=shop_id or tenant_id, source=source,
        status="processing", total_rows=len(rows))
    db.add(batch)
    await db.flush()
    errors: list[dict] = []
    succeeded = 0
    for idx, row in enumerate(rows):
        external_id = str(row.get("external_id") or row.get("id") or "")
        name = str(row.get("name") or "").strip()
        if not name:
            errors.append({"row": idx, "error": "name is required"})
            continue
        if not external_id:
            external_id = f"{source}-{idx}-{uid()[:8]}"
        existing_ref = await db.scalar(select(ProductImportRef).where(
            ProductImportRef.tenant_id == tenant_id,
            ProductImportRef.source == source,
            ProductImportRef.external_id == external_id))
        if existing_ref:
            succeeded += 1
            continue
        product = Product(
            tenant_id=tenant_id, name=name[:255],
            description=str(row.get("description") or "")[:2000],
            price_cents=int(row.get("price_cents") or 0),
            currency=str(row.get("currency") or "USD")[:8],
            stock=int(row.get("stock") or 0),
            active=bool(row.get("active", True)))
        db.add(product)
        await db.flush()
        db.add(ProductImportRef(
            tenant_id=tenant_id, source=source, external_id=external_id,
            product_id=product.id))
        succeeded += 1
    batch.succeeded_rows = succeeded
    batch.failed_rows = len(errors)
    batch.status = "succeeded" if not errors else "partial"
    batch.error_report = errors
    batch.result_json = {"source": source, "shop_id": shop_id or tenant_id,
                         "succeeded": succeeded, "failed": len(errors)}
    await db.flush()
    return batch


async def export_entities(db, *, tenant_id: str, shop_id: str,
                          entity_type: str, fmt: str = "json",
                          version: str = "v1") -> DataExportJob:
    if entity_type not in SUPPORTED_ENTITIES:
        raise ValueError(f"unsupported entity_type: {entity_type}")
    job = DataExportJob(
        tenant_id=tenant_id, shop_id=shop_id or tenant_id,
        entity_type=entity_type, format=fmt, version=version,
        status="processing")
    db.add(job)
    await db.flush()
    if entity_type == "products":
        rows = list(await db.scalars(select(Product).where(
            Product.tenant_id == tenant_id)))
        data = [_product_row(p) for p in rows]
    elif entity_type == "customers":
        rows = list(await db.scalars(select(CrmContact).where(
            CrmContact.tenant_id == tenant_id)))
        data = [{
            "id": r.id, "name": r.name, "company": r.company,
            "email": r.email, "phone": r.phone, "country": r.country,
        } for r in rows]
    else:
        rows = list(await db.scalars(select(Order).where(
            Order.tenant_id == tenant_id)))
        data = [{
            "id": r.id, "order_no": r.order_no, "status": r.status,
            "currency": r.currency, "subtotal_cents": r.subtotal_cents,
            "total_cents": r.total_cents, "created_at": r.created_at.isoformat(),
        } for r in rows]
    payload = {"version": version, "entity_type": entity_type,
               "shop_id": shop_id or tenant_id, "count": len(data),
               "data": data}
    if fmt == "csv" and entity_type == "products":
        job.file_key = f"exports/{tenant_id}/{entity_type}-{job.id}.csv"
        job.result_json = payload
    else:
        job.file_key = f"exports/{tenant_id}/{entity_type}-{job.id}.json"
        job.result_json = payload
    job.row_count = len(data)
    job.status = "succeeded"
    await db.flush()
    return job


def _product_row(p: Product) -> dict:
    return {
        "id": p.id, "name": p.name, "slug": p.slug,
        "description": p.description, "price_cents": p.price_cents,
        "currency": p.currency, "stock": p.stock,
        "category_id": p.category_id, "active": p.active,
    }


async def bind_site(db, *, tenant_id: str, shop_id: str, site_id: str,
                    is_default: bool = False) -> ShopSiteBinding:
    site = await db.scalar(select(ErpWebsiteSite).where(
        ErpWebsiteSite.tenant_id == tenant_id,
        ErpWebsiteSite.id == site_id))
    if site is None:
        raise ValueError("site not found")
    row = await db.scalar(select(ShopSiteBinding).where(
        ShopSiteBinding.tenant_id == tenant_id,
        ShopSiteBinding.shop_id == shop_id,
        ShopSiteBinding.site_id == site_id))
    if row is None:
        row = ShopSiteBinding(tenant_id=tenant_id, shop_id=shop_id,
                              site_id=site_id, is_default=is_default)
        db.add(row)
    else:
        row.is_default = is_default
    await db.flush()
    return row


async def default_site_for_shop(db, *, tenant_id: str,
                                shop_id: str) -> str:
    row = await db.scalar(select(ShopSiteBinding).where(
        ShopSiteBinding.tenant_id == tenant_id,
        ShopSiteBinding.shop_id == shop_id,
        ShopSiteBinding.is_default.is_(True)))
    return row.site_id if row else ""
