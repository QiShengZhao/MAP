"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import csv
import io
import json
from uuid import uuid4
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataExportJob, DataImportBatch, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import CrmContact, ErpWebsiteSite
from app.infra.service_client import CatalogClient, OrderClient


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
            external_id = f"{source}-{idx}-{uuid4().hex[:8]}"
        # ProductImportRef is Catalog-owned idempotency state.  Do not query it
        # from the ERP session: the Catalog RPC performs the lookup and returns
        # the existing product snapshot on retries.
        imported = await CatalogClient().import_products(
            tenant_id=tenant_id, source=source,
            rows=[{**row, "external_id": external_id}], db=db)
        product_id = str(imported.get("product_id") or
                         (imported.get("product") or {}).get("id") or
                         ((imported.get("products") or [{}])[0]).get("id") or
                         "")
        if not product_id:
            errors.append({"row": idx, "error": "catalog did not return product_id"})
            continue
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
        rows = await CatalogClient().tenant_products(tenant_id, db=db)
        data = [_product_row(p) for p in rows]
    elif entity_type == "customers":
        rows = list(await db.scalars(select(CrmContact).where(
            CrmContact.tenant_id == tenant_id)))
        data = [{
            "id": r.id, "name": r.name, "company": r.company,
            "email": r.email, "phone": r.phone, "country": r.country,
        } for r in rows]
    else:
        rows = await OrderClient().tenant_orders(tenant_id, db=db)
        data = [{
            "id": r.get("id", ""), "order_no": r.get("order_no", ""),
            "status": r.get("status", ""), "currency": r.get("currency", ""),
            "subtotal_cents": r.get("subtotal_cents", 0),
            "total_cents": r.get("total_cents", 0),
            "created_at": r.get("created_at", ""),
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


def _product_row(p: dict) -> dict:
    return {
        "id": p.get("id", ""), "name": p.get("name", ""),
        "slug": p.get("slug", ""), "description": p.get("description", ""),
        "price_cents": p.get("price_cents", 0),
        "currency": p.get("currency", "USD"), "stock": p.get("stock", 0),
        "category_id": p.get("category_id", ""),
        "active": p.get("active", False),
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
