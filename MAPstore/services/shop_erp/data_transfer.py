"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import csv
import hashlib
import io
import json
import re
from uuid import uuid4
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataExportJob, DataImportBatch, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import CrmContact, ErpWebsiteSite
from app.infra.service_client import CatalogClient
from app.infra.object_storage import object_storage
from MAPstore.services.shop_erp.order_client import ErpOrderClient


SUPPORTED_SOURCES = frozenset({"shopify", "amazon", "csv"})
SUPPORTED_ENTITIES = frozenset({"products", "orders", "customers"})
SUPPORTED_EXPORT_FORMATS = frozenset({"json", "csv"})
_MAX_OWNER_OFFSET = 1_000_000


class ExportPaginationError(RuntimeError):
    """An owner RPC could not provide one complete, stable export walk."""


async def _all_catalog_products(catalog, tenant_id: str, *, db=None) -> list[dict]:
    page_size = 500
    offset = 0
    rows: list[dict] = []
    expected_total: int | None = None
    while True:
        if hasattr(catalog, "tenant_products_page"):
            page = await catalog.tenant_products_page(
                tenant_id, limit=page_size, offset=offset,
                include_inactive=True, db=db)
            batch = page.get("products", []) if isinstance(page, dict) else []
            total = page.get("total") if isinstance(page, dict) else None
            has_more = page.get("has_more") if isinstance(page, dict) else None
        else:
            batch = await catalog.tenant_products(
                tenant_id, limit=page_size, offset=offset,
                include_inactive=True, db=db)
            total, has_more = None, len(batch) == page_size
        if not isinstance(batch, list):
            raise ExportPaginationError("Catalog returned an invalid product page")
        if isinstance(total, int):
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise ExportPaginationError("Catalog product total changed during export")
        rows.extend(batch)
        if has_more is False or (has_more is None and len(batch) < page_size):
            break
        if not batch:
            raise ExportPaginationError("Catalog product page did not advance")
        offset += len(batch)
        if offset > _MAX_OWNER_OFFSET:
            raise ExportPaginationError("Catalog export exceeds owner pagination limit")
    if expected_total is not None and len(rows) != expected_total:
        raise ExportPaginationError("Catalog product export count mismatch")
    return rows


async def _all_orders(orders, tenant_id: str, *, db=None) -> list[dict]:
    page_size = 100
    offset = 0
    rows: list[dict] = []
    expected_total: int | None = None
    while True:
        if hasattr(orders, "tenant_orders_page"):
            page = await orders.tenant_orders_page(
                tenant_id, limit=page_size, offset=offset, db=db)
            batch = page.get("orders", []) if isinstance(page, dict) else []
            total = page.get("total") if isinstance(page, dict) else None
            has_more = page.get("has_more") if isinstance(page, dict) else None
        else:
            batch = await orders.tenant_orders(
                tenant_id, limit=page_size, offset=offset, db=db)
            total, has_more = None, len(batch) == page_size
        if not isinstance(batch, list):
            raise ExportPaginationError("Order returned an invalid order page")
        if isinstance(total, int):
            if expected_total is None:
                expected_total = total
            elif total != expected_total:
                raise ExportPaginationError("Order total changed during export")
        rows.extend(batch)
        if has_more is False or (has_more is None and len(batch) < page_size):
            break
        if not batch:
            raise ExportPaginationError("Order page did not advance")
        offset += len(batch)
        if offset > _MAX_OWNER_OFFSET:
            raise ExportPaginationError("Order export exceeds owner pagination limit")
    if expected_total is not None and len(rows) != expected_total:
        raise ExportPaginationError("Order export count mismatch")
    return rows


async def import_products(db, *, tenant_id: str, shop_id: str,
                          source: str, rows: list[dict],
                          catalog: CatalogClient | None = None) -> DataImportBatch:
    """幂等导入商品行；同 source+external_id 命中则跳过。"""
    if source not in SUPPORTED_SOURCES:
        raise ValueError(f"unsupported source: {source}")
    batch = DataImportBatch(
        tenant_id=tenant_id, shop_id=shop_id or tenant_id, source=source,
        status="processing", total_rows=len(rows))
    db.add(batch)
    await db.flush()
    catalog = catalog or CatalogClient()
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
        try:
            imported = await catalog.import_products(
                tenant_id=tenant_id, source=source,
                rows=[{**row, "external_id": external_id}], db=db)
        except Exception as exc:
            # Persist an honest failed/partial batch instead of leaving a
            # forever-"processing" record when Catalog is unavailable.
            errors.append({"row": idx, "external_id": external_id,
                           "error": f"catalog import failed: {type(exc).__name__}"})
            continue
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
    batch.status = ("succeeded" if not errors else
                    "partial" if succeeded else "failed")
    batch.error_report = errors
    batch.result_json = {"source": source, "shop_id": shop_id or tenant_id,
                         "succeeded": succeeded, "failed": len(errors)}
    await db.flush()
    return batch


async def export_entities(db, *, tenant_id: str, shop_id: str,
                          entity_type: str, fmt: str = "json",
                          version: str = "v1", catalog: CatalogClient | None = None,
                          orders: ErpOrderClient | None = None,
                          storage=object_storage) -> DataExportJob:
    if entity_type not in SUPPORTED_ENTITIES:
        raise ValueError(f"unsupported entity_type: {entity_type}")
    fmt = fmt.strip().lower()
    if fmt not in SUPPORTED_EXPORT_FORMATS:
        raise ValueError(f"unsupported export format: {fmt}")
    if not version or len(version) > 16:
        raise ValueError("invalid export version")
    catalog = catalog or CatalogClient()
    orders = orders or ErpOrderClient()
    job = DataExportJob(
        tenant_id=tenant_id, shop_id=shop_id or tenant_id,
        entity_type=entity_type, format=fmt, version=version,
        status="processing")
    db.add(job)
    await db.flush()
    try:
        if entity_type == "products":
            rows = await _all_catalog_products(catalog, tenant_id, db=db)
            data = [_product_row(p) for p in rows]
        elif entity_type == "customers":
            rows = list(await db.scalars(select(CrmContact).where(
                CrmContact.tenant_id == tenant_id).order_by(
                    CrmContact.created_at, CrmContact.id)))
            data = [{
                "id": r.id, "name": r.name, "company": r.company,
                "email": r.email, "phone": r.phone, "country": r.country,
            } for r in rows]
        else:
            rows = await _all_orders(orders, tenant_id, db=db)
            data = [{
                "id": r.get("id", ""), "order_no": r.get("order_no", ""),
                "status": r.get("status", ""), "currency": r.get("currency", ""),
                "subtotal_cents": r.get("subtotal_cents", 0),
                "total_cents": r.get("total_cents", 0),
                "created_at": r.get("created_at", ""),
            } for r in rows]
    except Exception as exc:
        job.status = "failed"
        job.error = f"authoritative service unavailable: {type(exc).__name__}"
        await db.flush()
        return job
    payload = {"version": version, "entity_type": entity_type,
               "shop_id": shop_id or tenant_id, "count": len(data),
               "data": data}
    tenant_key = _safe_key_component(tenant_id)
    job.file_key = f"exports/{tenant_key}/{entity_type}-{job.id}.{fmt}"
    body, mime = _serialize_export(payload, fmt)
    try:
        await storage.put(job.file_key, body, mime=mime)
    except Exception as exc:
        job.status = "failed"
        job.error = f"object storage write failed: {type(exc).__name__}"
        job.result_json = {"version": version, "entity_type": entity_type,
                           "count": len(data), "storage_written": False}
        await db.flush()
        return job
    # The database stores transfer metadata only.  Keeping the full export here
    # would create a second, weakly-governed copy of customer/order PII.
    job.result_json = {
        "version": version,
        "entity_type": entity_type,
        "shop_id": shop_id or tenant_id,
        "count": len(data),
        "storage_written": True,
        "byte_size": len(body),
        "sha256": hashlib.sha256(body).hexdigest(),
        "content_type": mime,
    }
    job.row_count = len(data)
    job.status = "succeeded"
    await db.flush()
    return job


def _safe_key_component(value: str) -> str:
    safe = re.sub(r"[^A-Za-z0-9._-]", "_", value or "")
    return safe[:128] or "unknown"


def _csv_cell(value):
    if isinstance(value, (dict, list)):
        value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
    text = "" if value is None else str(value)
    # Prevent spreadsheet formula execution when an export is opened locally.
    if text.startswith(("=", "+", "-", "@", "\t", "\r")):
        return "'" + text
    return text


def _serialize_export(payload: dict, fmt: str) -> tuple[bytes, str]:
    if fmt == "json":
        return (json.dumps(payload, ensure_ascii=False, separators=(",", ":"),
                           default=str).encode("utf-8"),
                "application/json; charset=utf-8")
    data = payload.get("data") or []
    fields = list(dict.fromkeys(key for row in data for key in row))
    output = io.StringIO(newline="")
    writer = csv.DictWriter(output, fieldnames=fields, extrasaction="ignore")
    if fields:
        writer.writeheader()
        writer.writerows({key: _csv_cell(value) for key, value in row.items()}
                         for row in data)
    return (output.getvalue().encode("utf-8-sig"),
            "text/csv; charset=utf-8")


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
