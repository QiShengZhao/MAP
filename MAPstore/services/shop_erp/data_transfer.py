"""批次 D · D6 数据迁入迁出与店铺站点绑定。"""
import csv
import hashlib
import hmac
import io
import inspect
import json
import re
import secrets
from uuid import uuid4
from datetime import datetime, timedelta

from sqlalchemy import select

from MAPstore.backend.domain.d6_data_transfer import (
    DataExportJob, DataImportBatch, ShopSiteBinding)
from MAPstore.backend.domain.erp_models import CrmContact, ErpWebsiteSite
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.core.object_storage import object_storage
from MAPstore.services.shop_erp.order_client import ErpOrderClient


SUPPORTED_SOURCES = EXTERNAL_IMPORT_SOURCES = frozenset({
    "shopify", "amazon", "temu", "tiktok", "1688", "alibaba", "csv",
})
IMPORT_MAX_ROWS = 500
IMPORT_PREVIEW_TTL_SECONDS = 30 * 60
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


def _money_cents(value) -> int:
    try:
        number = float(str(value).replace(",", "").strip())
    except (TypeError, ValueError):
        return 0
    return int(round(number * 100)) if abs(number) < 100000 else int(number)


def _normalize_import_row(raw: dict, source: str) -> tuple[dict | None, str]:
    """Build the one canonical SPU/SKU DTO accepted by the Catalog owner."""
    if not isinstance(raw, dict):
        return None, "row must be an object"
    external_id = str(raw.get("external_id") or raw.get("product_id") or
                      raw.get("item_id") or raw.get("id") or
                      raw.get("offerId") or "").strip()
    if not external_id:
        return None, "external_id is required"
    if len(external_id) > 128:
        return None, "external_id is too long"
    name = str(raw.get("name") or raw.get("title") or raw.get("subject") or
               raw.get("productName") or "").strip()
    if not name:
        return None, "name is required"
    if len(name) > 255:
        return None, "name is too long"
    description = str(raw.get("description") or raw.get("detail") or "")[:10000]
    currency = str(raw.get("currency") or "USD").strip().upper()[:8] or "USD"
    cents_value = raw.get("price_cents")
    price = cents_value
    if price in (None, ""):
        price = raw.get("price") or raw.get("retailPrice") or 0
    try:
        # A field explicitly named ``*_cents`` is already minor units, even
        # when it came from CSV and is therefore represented as a string.
        if isinstance(price, bool):
            raise ValueError("boolean price")
        price_cents = int(price) if cents_value not in (None, "") else _money_cents(price)
    except (TypeError, ValueError):
        return None, "price is invalid"
    if price_cents < 0:
        return None, "price must be non-negative"
    image_values = raw.get("images") or raw.get("image_urls") or []
    if not isinstance(image_values, list):
        image_values = [image_values]
    image_urls = []
    for image in image_values:
        if isinstance(image, dict):
            image = image.get("url") or image.get("src") or image.get("image_url")
        if isinstance(image, str) and image.strip():
            image_urls.append(image.strip()[:512])
    image_url = str(raw.get("image_url") or raw.get("image") or
                    (image_urls[0] if image_urls else ""))[:512]
    variants_raw = raw.get("variants") or raw.get("skus") or raw.get("skuArray") or []
    if not isinstance(variants_raw, list):
        variants_raw = []
    variants = []
    option_names = []
    seen_skus = set()
    variant_warnings = []
    for index, item in enumerate(variants_raw[:200]):
        if not isinstance(item, dict):
            continue
        sku = str(item.get("sku") or item.get("seller_sku") or item.get("id") or
                  f"{external_id}-{index + 1}").strip()[:64]
        if not sku or sku in seen_skus:
            if sku:
                variant_warnings.append(f"duplicate SKU ignored: {sku}")
            continue
        seen_skus.add(sku)
        options = item.get("options") or item.get("attributes") or {}
        if not isinstance(options, dict):
            options = {}
        for key in options:
            if str(key) not in option_names:
                option_names.append(str(key))
        variant_cents = item.get("price_cents")
        variant_price = variant_cents if variant_cents not in (None, "") else item.get("price", 0)
        try:
            variant_price_cents = int(variant_price) if variant_cents not in (None, "") else _money_cents(variant_price)
        except (TypeError, ValueError):
            variant_price_cents = 0
        variants.append({
            "sku": sku, "options": options,
            "price_cents": max(0, variant_price_cents),
            "image_url": str(item.get("image_url") or "")[:512],
            # Explicitly omit stock/active from the canonical payload.
        })
    category_id = str(raw.get("category_id") or "").strip()[:36]
    payload = {
        "external_id": external_id,
        "name": name,
        "description": description,
        "image_url": image_url,
        "images": image_urls[:20],
        "price_cents": price_cents,
        "currency": currency,
        "category_id": category_id,
        "option_names": option_names[:20],
        "variants": variants,
        "warnings": variant_warnings,
        "source_mapping": {
            "source": source,
            "external_id": external_id,
            "source_url": str(raw.get("source_url") or raw.get("url") or "")[:512],
            "seller_id": str(raw.get("seller_id") or raw.get("sellerId") or "")[:128],
        },
        # Draft intent is invariant even if an input attempts to override it.
        "active": False,
    }
    return payload, ""


def _import_digest(*, tenant_id: str, shop_id: str, source: str,
                   rows: list[dict], update_existing: bool) -> str:
    body = json.dumps({"tenant_id": tenant_id, "shop_id": shop_id,
                       "source": source, "rows": rows,
                       "update_existing": update_existing},
                      ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"))
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def _preview_token() -> str:
    """Issue an unpredictable bearer token; only its hash is persisted."""
    return secrets.token_urlsafe(32)


def _safe_import_error(exc: Exception) -> str:
    # Provider responses are never returned to callers; class name is enough
    # for an audit trail and avoids leaking credentials/PII.
    return f"catalog import failed: {type(exc).__name__}"


async def _pull_import_rows(*, source: str, db, auth, limit: int) -> list[dict]:
    from MAPstore.services.shop_erp.connectors import get_connector
    connector = get_connector(source)
    pull = getattr(connector, "pull_products", None)
    if pull is None:
        # Backwards-compatible bridge for the supply connector while all
        # connectors converge on pull_products.
        pull = getattr(connector, "fetch_offers", None)
    if pull is None:
        raise RuntimeError("connector product pull is unavailable")
    try:
        supports_cursor = "cursor" in inspect.signature(pull).parameters
    except (TypeError, ValueError):
        supports_cursor = False
    rows: list[dict] = []
    cursor = None
    while len(rows) < limit:
        # Provider page caps differ (1688 is capped at 100 while several
        # marketplace APIs allow 1000).  Use a conservative page size and
        # continue only when the provider returns an advancing cursor, so a
        # 500-row ERP preview never turns into an invalid 1688 request.
        page_limit = min(100, limit - len(rows))
        kwargs = {"db": db, "auth": auth, "limit": page_limit}
        if supports_cursor:
            kwargs["cursor"] = cursor
        result = await pull(**kwargs)
        next_cursor = None
        if hasattr(result, "success"):
            if not result.success:
                raise RuntimeError("source connector unavailable")
            data = result.data
            if isinstance(data, dict):
                next_cursor = data.get("next_cursor")
                result = data.get("products") or data.get("offers") or data.get("rows") or []
        elif isinstance(result, dict):
            next_cursor = result.get("next_cursor")
            result = result.get("products") or result.get("offers") or result.get("rows") or []
        if not isinstance(result, list):
            raise RuntimeError("source connector returned invalid products")
        rows.extend(result)
        if not supports_cursor or not next_cursor or not result:
            break
        if next_cursor == cursor:
            raise RuntimeError("source connector pagination did not advance")
        cursor = str(next_cursor)
    return rows[:limit]


async def preview_import_products(db, *, tenant_id: str, shop_id: str,
                                  source: str, rows: list[dict] | None = None,
                                  auth=None, update_existing: bool = False,
                                  operation_key: str = "",
                                  catalog: CatalogClient | None = None) -> dict:
    """Validate and freeze an external import without writing Catalog data."""
    source = (source or "").strip().lower()
    shop_id = shop_id or tenant_id
    if source not in EXTERNAL_IMPORT_SOURCES:
        raise ValueError(f"unsupported source: {source}")
    if len(operation_key) > 128:
        raise ValueError("operation_key is too long")
    if rows is None or len(rows) == 0:
        rows = await _pull_import_rows(source=source, db=db, auth=auth,
                                       limit=IMPORT_MAX_ROWS)
    if not isinstance(rows, list) or len(rows) > IMPORT_MAX_ROWS:
        raise ValueError(f"rows must contain at most {IMPORT_MAX_ROWS} items")
    normalized, row_results, seen = [], [], set()
    for index, raw in enumerate(rows):
        item, error = _normalize_import_row(raw, source)
        if error:
            row_results.append({"row": index, "status": "invalid", "error": error})
            continue
        if item["external_id"] in seen:
            row_results.append({"row": index, "external_id": item["external_id"],
                                "status": "conflict", "error": "duplicate external_id"})
            continue
        seen.add(item["external_id"])
        normalized.append(item)
        warnings = []
        if not item.get("category_id"):
            warnings.append("category is not mapped")
        if not item.get("image_url"):
            warnings.append("image is missing")
        warnings.extend(item.get("warnings") or [])
        row_results.append({"row": index, "external_id": item["external_id"],
                            "status": "pending", "name": item["name"],
                            "price_cents": item["price_cents"],
                            "currency": item["currency"],
                            "images": item["images"],
                            "variants": item["variants"],
                            "source_mapping": item["source_mapping"],
                            "warnings": warnings})
    catalog = catalog or CatalogClient()
    owner_rows = []
    if normalized:
        try:
            state = await catalog.preview_product_import(
                tenant_id=tenant_id, source=source,
                external_ids=[row["external_id"] for row in normalized], db=db)
            owner_rows = state.get("rows", []) if isinstance(state, dict) else []
        except Exception as exc:
            raise RuntimeError(_safe_import_error(exc)) from exc
    state_by_id = {str(row.get("external_id")): row for row in owner_rows
                   if isinstance(row, dict) and row.get("external_id")}
    for item in row_results:
        state = state_by_id.get(item.get("external_id"))
        if state:
            owner_status = state.get("status", "conflict")
            if (owner_status == "updated" and state.get("active") and
                    not update_existing):
                owner_status = "conflict"
                state = {**state, "reason":
                         "existing active product requires update_existing"}
            item.update({"status": owner_status,
                         **({"product_id": state["product_id"]}
                            if state.get("product_id") else {}),
                         **({"error": state["reason"]} if state.get("reason") else {})})
    digest = _import_digest(tenant_id=tenant_id, shop_id=shop_id, source=source,
                            rows=normalized, update_existing=update_existing)
    if operation_key:
        previous = await db.scalar(select(DataImportBatch).where(
            DataImportBatch.tenant_id == tenant_id,
            DataImportBatch.operation_key == operation_key))
        if previous:
            if previous.input_digest != digest:
                raise ValueError("operation_key was already used for different input")
            token = _preview_token()
            previous.preview_token_hash = hashlib.sha256(
                token.encode("utf-8")).hexdigest()
            previous.preview_expires_at = datetime.utcnow().replace(
                microsecond=0) + timedelta(seconds=IMPORT_PREVIEW_TTL_SECONDS)
            await db.flush()
            return {"batch_id": previous.id, "preview_id": previous.id,
                    "status": previous.status,
                    "source": source, "input_digest": previous.input_digest,
                    "operation_key": previous.operation_key,
                    "preview_token": token,
                    "rows": (previous.result_json or {}).get("rows", []),
                    "created": (previous.result_json or {}).get("created", 0),
                    "updated": (previous.result_json or {}).get("updated", 0),
                    "conflicts": (previous.result_json or {}).get("conflicts", 0),
                    "invalid": (previous.result_json or {}).get("invalid", 0),
                    "idempotent": True}
    token = _preview_token()
    batch = DataImportBatch(
        tenant_id=tenant_id, shop_id=shop_id, source=source, status="preview",
        total_rows=len(rows), error_report=[row for row in row_results
                                             if row.get("status") in {"invalid", "conflict"}],
        result_json={"source": source, "rows": row_results,
                     "created": sum(x.get("status") == "created" for x in row_results),
                     "updated": sum(x.get("status") == "updated" for x in row_results),
                     "conflicts": sum(x.get("status") == "conflict" for x in row_results),
                     "invalid": sum(x.get("status") == "invalid" for x in row_results)},
        preview_token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        preview_expires_at=None,
        input_digest=digest, normalized_rows=normalized,
        operation_key=operation_key, update_existing=update_existing)
    # Store an expiry computed without relying on timezone-aware DB support.
    batch.preview_expires_at = datetime.utcnow().replace(microsecond=0) + timedelta(
        seconds=IMPORT_PREVIEW_TTL_SECONDS)
    db.add(batch)
    await db.flush()
    return {"batch_id": batch.id, "preview_id": batch.id,
            "status": batch.status, "source": source,
            "input_digest": digest, "preview_token": token, "rows": row_results,
            "operation_key": operation_key,
            "created": batch.result_json["created"],
            "updated": batch.result_json["updated"],
            "conflicts": batch.result_json["conflicts"],
            "invalid": batch.result_json["invalid"], "idempotent": False}


async def apply_import_products(db, *, tenant_id: str, batch_id: str,
                                preview_token: str = "", input_digest: str = "",
                                operation_key: str = "",
                                catalog: CatalogClient | None = None) -> dict:
    """Apply one immutable preview, with durable idempotency and partial results."""
    if not preview_token:
        raise ValueError("preview_token is required")
    if not operation_key or len(operation_key) > 128:
        raise ValueError("operation_key is required")
    batch = await db.scalar(select(DataImportBatch).where(
        DataImportBatch.id == batch_id, DataImportBatch.tenant_id == tenant_id))
    if batch is None:
        raise LookupError("import preview not found")
    reused = await db.scalar(select(DataImportBatch).where(
        DataImportBatch.tenant_id == tenant_id,
        DataImportBatch.apply_operation_key == operation_key,
        DataImportBatch.id != batch.id))
    if reused is not None:
        raise ValueError("operation_key was already used for another import")
    if batch.apply_operation_key:
        if batch.apply_operation_key != operation_key:
            raise ValueError("import preview already applied with another operation_key")
        return {"batch_id": batch.id, "preview_id": batch.id,
                "status": batch.status,
                "apply_operation_key": batch.apply_operation_key,
                **(batch.result_json or {}), "idempotent": True}
    if batch.status not in {"preview", "failed", "partial"}:
        raise ValueError("import preview is not applyable")
    if batch.preview_expires_at and datetime.utcnow() > batch.preview_expires_at:
        raise ValueError("import preview has expired")
    supplied_digest = (input_digest or "").strip()
    token_ok = hmac.compare_digest(
        hashlib.sha256(preview_token.encode("utf-8")).hexdigest(),
        batch.preview_token_hash or "")
    if supplied_digest and supplied_digest != (batch.input_digest or ""):
        raise ValueError("preview input digest does not match")
    if not token_ok:
        raise ValueError("preview token or input digest is invalid")
    catalog = catalog or CatalogClient()
    succeeded = created_count = updated_count = 0
    errors = list(batch.error_report or [])
    failed = len(errors)
    preview_rows = (batch.result_json or {}).get("rows", [])
    valid = {item.get("external_id") for item in batch.normalized_rows or []}
    for index, row in enumerate(batch.normalized_rows or []):
        if row.get("external_id") not in valid:
            continue
        try:
            # Owner endpoint strips stock/reservations and enforces inactive
            # draft semantics; source mapping remains a value snapshot.
            result = await catalog.import_product_drafts(
                tenant_id=tenant_id, source=batch.source,
                rows=[row], update_existing=batch.update_existing, db=db)
            result_rows = result.get("rows", []) if isinstance(result, dict) else []
            status = result_rows[0].get("status") if result_rows else "created"
            if status not in {"created", "updated"}:
                failed += 1
                errors.append({"row": index, "external_id": row["external_id"],
                               "error": "existing product requires explicit update_existing"})
            else:
                succeeded += 1
                if status == "created":
                    created_count += 1
                else:
                    updated_count += 1
        except Exception as exc:
            failed += 1
            errors.append({"row": index, "external_id": row.get("external_id"),
                           "error": _safe_import_error(exc)})
    batch.succeeded_rows = succeeded
    batch.failed_rows = failed
    batch.status = "succeeded" if not failed else "partial" if succeeded else "failed"
    batch.error_report = errors
    batch.apply_operation_key = operation_key
    batch.result_json = {"source": batch.source, "rows": preview_rows,
                         "succeeded": succeeded,
                         "failed": failed, "errors": errors,
                         "created": created_count, "updated": updated_count,
                         "input_digest": batch.input_digest}
    await db.flush()
    return {"batch_id": batch.id, "preview_id": batch.id,
            "status": batch.status,
            "apply_operation_key": operation_key,
            "succeeded": succeeded, "failed": failed, "errors": errors,
            "created": created_count, "updated": updated_count, "idempotent": False}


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
