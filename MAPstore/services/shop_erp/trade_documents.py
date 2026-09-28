"""Versioned foreign-trade documents assembled from owner-service DTOs."""
from __future__ import annotations

import hashlib
import html
import json
from datetime import datetime

from fastapi import HTTPException
from sqlalchemy import func, select

from MAPstore.runtime.commerce_authority_client import commerce_authority_client as platform_client
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.backend.domain.erp_models import (
    ErpPurchaseItem, ErpPurchaseOrder, ErpSupplier, ErpTradeDocument,
)
from MAPstore.services.shop_erp.order_client import erp_order_client

DOCUMENT_TYPES = {
    "commercial_invoice": "Commercial Invoice",
    "proforma_invoice": "Proforma Invoice",
    "packing_list": "Packing List",
    "sales_contract": "Sales Contract",
    "purchase_contract": "Purchase Contract",
    "customs_declaration": "Customs Declaration",
    "certificate_of_origin": "Certificate of Origin Dossier",
    "shipping_instruction": "Shipping Instruction",
    "shipping_document": "Bill of Lading / Waybill",
}
SOURCE_TYPES_BY_DOCUMENT = {
    "commercial_invoice": {"order"},
    "proforma_invoice": {"order"},
    "packing_list": {"order"},
    "sales_contract": {"order"},
    "purchase_contract": {"purchase_order"},
    "customs_declaration": {"order"},
    "certificate_of_origin": {"order", "purchase_order"},
    "shipping_instruction": {"order"},
    "shipping_document": {"order"},
}
ORDER_DOCUMENTS = {
    kind for kind, sources in SOURCE_TYPES_BY_DOCUMENT.items()
    if "order" in sources
}
PURCHASE_DOCUMENTS = {
    kind for kind, sources in SOURCE_TYPES_BY_DOCUMENT.items()
    if "purchase_order" in sources
}
SHIPMENT_REQUIRED = {"shipping_instruction", "shipping_document"}
SHIPMENT_CONTEXT = SHIPMENT_REQUIRED | {"packing_list"}
EXTERNAL_ISSUE_TYPES = {"customs_declaration", "certificate_of_origin",
                        "shipping_document"}


def normalize_source_type(value: str) -> str:
    return "order" if value == "shop_order" else value


def public_source_type(value: str) -> str:
    return "shop_order" if value == "order" else value


def _digest(value: dict) -> str:
    raw = json.dumps(value, sort_keys=True, ensure_ascii=False,
                     separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode()).hexdigest()


def _money(cents: int, currency: str) -> str:
    return f"{currency} {int(cents or 0) / 100:.2f}"


def _text(value) -> str:
    return str(value or "").strip()


def _int(value) -> int:
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0


async def _commerce_context(tenant_id: str, lines: list[dict]) -> tuple[dict, list[dict], list[str]]:
    """Read only authoritative merchant/catalog facts needed by documents.

    The snapshot deliberately keeps an unavailable owner distinct from an
    empty field.  Both conditions fail closed later, while the warning tells
    the operator whether to correct source data or retry an unavailable
    service.  No tenant id, product id, or supplier country is promoted into a
    legal/trade fact as a fallback.
    """
    warnings: list[str] = []
    try:
        shop = await platform_client.seller_shop_by_tenant(tenant_id)
    except HTTPException:
        shop = {}
        warnings.append("Merchant profile authority is unavailable; retry before creating the document")
    merchant = {
        "tenant_id": tenant_id,
        "trade_name": _text(shop.get("store_name")),
        "store_slug": _text(shop.get("store_slug")),
        "profile_status": _text(shop.get("status")),
    }

    product_ids = list(dict.fromkeys(
        _text(line.get("product_id")) for line in lines
        if _text(line.get("product_id"))))
    if not product_ids:
        return merchant, [dict(line) for line in lines], warnings

    products = {}
    variants: list[dict] = []
    try:
        products = await catalog_client.products_brief(product_ids)
        variants = await catalog_client.variants(
            tenant_id=tenant_id, product_ids=product_ids,
            include_inactive=True)
    except HTTPException:
        warnings.append("Catalog product authority is unavailable; product trade facts could not be verified")
    product_by_id = {
        product_id: product for product_id, product in products.items()
        if _text(getattr(product, "tenant_id", "")) == tenant_id
    }
    variant_by_id = {
        _text(row.get("id")): row for row in variants
        if _text(row.get("tenant_id")) == tenant_id
    }
    enriched: list[dict] = []
    for raw in lines:
        line = dict(raw)
        product = product_by_id.get(_text(line.get("product_id")))
        variant_id = _text(line.get("variant_id"))
        variant = variant_by_id.get(variant_id) if variant_id else None
        if product and not _text(line.get("product_name")):
            line["product_name"] = _text(getattr(product, "name", ""))
        if variant and not _text(line.get("variant_sku")):
            line["variant_sku"] = _text(variant.get("sku"))
        # A variant can explicitly inherit the product weight with zero.  A
        # referenced variant that cannot be resolved does not fall back,
        # because doing so could silently understate the shipment weight.
        product_weight = _int(getattr(product, "weight_g", 0)) if product else 0
        if variant_id:
            unit_weight = (_int(variant.get("weight_g")) or product_weight
                           if variant else 0)
        else:
            unit_weight = product_weight
        line["unit_weight_g"] = unit_weight
        line["hs_code"] = _text(getattr(product, "hs_code", "")) if product else ""
        line["country_of_origin"] = (
            _text(getattr(product, "country_of_origin", "")) if product else "")
        enriched.append(line)
    return merchant, enriched, warnings


async def source_snapshot(db, tenant_id: str, document_type: str,
                          source_type: str, source_id: str) -> dict:
    source_type = normalize_source_type(source_type)
    if document_type not in DOCUMENT_TYPES:
        raise HTTPException(422, "unsupported document_type")
    if source_type not in SOURCE_TYPES_BY_DOCUMENT[document_type]:
        allowed = ", ".join(sorted(SOURCE_TYPES_BY_DOCUMENT[document_type]))
        raise HTTPException(422, f"{document_type} requires one of: {allowed}")
    if source_type == "purchase_order":
        order = await db.scalar(select(ErpPurchaseOrder).where(
            ErpPurchaseOrder.id == source_id,
            ErpPurchaseOrder.tenant_id == tenant_id))
        if not order:
            raise HTTPException(404, "purchase order not found")
        items = (await db.scalars(select(ErpPurchaseItem).where(
            ErpPurchaseItem.purchase_order_id == order.id,
            ErpPurchaseItem.tenant_id == tenant_id))).all()
        supplier = None
        if order.supplier_id:
            supplier = await db.scalar(select(ErpSupplier).where(
                ErpSupplier.id == order.supplier_id,
                ErpSupplier.tenant_id == tenant_id))
        raw_items = [{"id": item.id,
                      "product_id": item.product_id,
                      "variant_id": item.variant_id,
                      "qty": int(item.qty or 0),
                      "unit_price_cents": int(item.unit_price_cents or 0)}
                     for item in items]
        merchant, enriched, context_warnings = await _commerce_context(
            tenant_id, raw_items)
        return {
            "source_type": source_type, "source_id": order.id,
            "source_updated_at": order.updated_at.isoformat() if order.updated_at else "",
            "merchant": merchant, "context_warnings": context_warnings,
            "purchase_order": {
                "id": order.id, "po_no": order.po_no, "status": order.status,
                "currency": order.currency,
                "total_cents": int(order.total_cents or 0),
                "supplier": ({"id": supplier.id, "name": supplier.name,
                              "country": supplier.country,
                              "payment_terms": supplier.payment_terms}
                             if supplier else None),
                "items": enriched,
            },
        }
    order = await erp_order_client.order_detail(source_id, tenant_id)
    merchant, enriched, context_warnings = await _commerce_context(
        tenant_id, list(order.get("items") or []))
    order = {**order, "items": enriched}
    result = {"source_type": source_type, "source_id": source_id,
              "source_updated_at": str(order.get("updated_at") or ""),
              "merchant": merchant, "context_warnings": context_warnings,
              "order": order}
    if document_type in SHIPMENT_CONTEXT:
        page = await erp_order_client.list_shipments(
            tenant_id, order_id=source_id, limit=100)
        result["shipments"] = list(page.get("shipments") or [])
    return result


def document_payload(document_type: str, snapshot: dict) -> dict:
    payload = {"document_type": document_type,
               "title": DOCUMENT_TYPES[document_type], **snapshot}
    order = snapshot.get("order") or {}
    purchase = snapshot.get("purchase_order") or {}
    if order:
        payload["document_number_basis"] = order.get("order_no")
        payload["currency"] = _text(order.get("currency")).upper()
        payload["total"] = _money(order.get("total_cents", 0), payload["currency"])
        payload["lines"] = order.get("items") or []
        payload["consignee"] = order.get("address") or {}
    elif purchase:
        payload["document_number_basis"] = purchase.get("po_no")
        payload["currency"] = _text(purchase.get("currency")).upper()
        payload["total"] = _money(purchase.get("total_cents", 0), payload["currency"])
        payload["lines"] = purchase.get("items") or []
        payload["supplier"] = purchase.get("supplier")
    shipments = list(snapshot.get("shipments") or [])
    if shipments:
        payload["packaging"] = {
            "package_count": len(shipments),
            "net_weight_g": sum(
                _int(line.get("unit_weight_g")) * _int(line.get("qty"))
                for line in payload.get("lines", [])),
        }
    return payload


def missing_fields(document_type: str, payload: dict) -> list[str]:
    """Return deterministic source paths that block safe document creation.

    These are minimum data-integrity requirements for the platform draft, not
    a claim that one matrix replaces destination-specific legal review.
    """
    missing: list[str] = []

    def require(path: str, condition: bool) -> None:
        if not condition and path not in missing:
            missing.append(path)

    merchant = payload.get("merchant") or {}
    require("merchant.trade_name", bool(_text(merchant.get("trade_name"))))
    require("source_updated_at", bool(_text(payload.get("source_updated_at"))))
    order = payload.get("order") or {}
    purchase = payload.get("purchase_order") or {}
    lines = list(payload.get("lines") or [])
    if order:
        address = order.get("address") or {}
        require("order.order_no", bool(_text(order.get("order_no"))))
        require("order.address.name", bool(_text(address.get("name"))))
        require("order.address.country", len(_text(address.get("country"))) == 2)
        require("order.address.city", bool(_text(address.get("city"))))
        require("order.address.line1", bool(_text(address.get("line1"))))
        require("order.items", bool(lines))
    elif purchase:
        supplier = purchase.get("supplier") or {}
        require("purchase_order.po_no", bool(_text(purchase.get("po_no"))))
        require("purchase_order.currency", len(_text(payload.get("currency"))) == 3)
        require("purchase_order.supplier.name", bool(_text(supplier.get("name"))))
        require("purchase_order.supplier.country", bool(_text(supplier.get("country"))))
        require("purchase_order.supplier.payment_terms", bool(_text(supplier.get("payment_terms"))))
        require("purchase_order.items", bool(lines))
    else:
        require("source", False)

    requires_value = document_type in {
        "commercial_invoice", "proforma_invoice", "sales_contract",
        "purchase_contract", "customs_declaration",
    }
    requires_weight = document_type in {
        "packing_list", "customs_declaration", "shipping_instruction",
        "shipping_document",
    }
    requires_origin = document_type in {
        "customs_declaration", "certificate_of_origin",
    }
    requires_hs = document_type == "customs_declaration"
    if order and requires_value:
        require("order.currency", len(_text(payload.get("currency"))) == 3)
        require("order.total_cents", _int(order.get("total_cents")) > 0)
    if purchase and requires_value:
        require("purchase_order.total_cents", _int(purchase.get("total_cents")) > 0)

    for index, line in enumerate(lines):
        base = ("purchase_order.items" if purchase else "order.items") + f"[{index}]"
        require(f"{base}.product_name", bool(_text(line.get("product_name"))))
        require(f"{base}.qty", _int(line.get("qty")) > 0)
        if requires_value:
            require(f"{base}.unit_price_cents",
                    _int(line.get("unit_price_cents")) > 0)
        if requires_weight:
            require(f"{base}.unit_weight_g",
                    _int(line.get("unit_weight_g")) > 0)
        if requires_origin:
            require(f"{base}.country_of_origin",
                    bool(_text(line.get("country_of_origin"))))
        if requires_hs:
            require(f"{base}.hs_code", bool(_text(line.get("hs_code"))))

    if document_type in SHIPMENT_REQUIRED:
        shipments = list(payload.get("shipments") or [])
        require("shipments", bool(shipments))
        for index, shipment in enumerate(shipments):
            require(f"shipments[{index}].carrier", bool(_text(shipment.get("carrier"))))
            require(f"shipments[{index}].tracking_no",
                    bool(_text(shipment.get("tracking_no"))))
    if document_type in SHIPMENT_CONTEXT:
        packaging = payload.get("packaging") or {}
        require("packaging.package_count", _int(packaging.get("package_count")) > 0)
        require("packaging.net_weight_g", _int(packaging.get("net_weight_g")) > 0)
    return missing


def document_warnings(document_type: str, payload: dict) -> list[str]:
    warnings = list(payload.get("context_warnings") or [])
    warnings.append("Destination-specific legal, tax and registration requirements still require operator review")
    if document_type in EXTERNAL_ISSUE_TYPES:
        warnings.append("External authority receipt is required before issued status")
    return list(dict.fromkeys(warnings))


def incomplete_error(fields: list[str]) -> HTTPException:
    return HTTPException(status_code=409, detail={
        "code": "trade_document_incomplete",
        "message": "required source facts are missing",
        "missing_fields": fields,
    })


def render_html(payload: dict) -> str:
    title = html.escape(str(payload["title"]))
    basis = html.escape(str(payload.get("document_number_basis") or ""))
    digest = html.escape(_digest(payload))
    rows = []
    for line in payload.get("lines", []):
        name = html.escape(str(line.get("product_name") or line.get("product_id") or ""))
        sku = html.escape(str(line.get("variant_sku") or line.get("variant_id") or ""))
        qty = int(line.get("qty") or 0)
        price = int(line.get("unit_price_cents") or 0)
        rows.append(f"<tr><td>{name}</td><td>{sku}</td><td>{qty}</td><td>{price}</td></tr>")
    return ("<!doctype html><html><head><meta charset='utf-8'><title>" + title +
            "</title><style>body{font:14px sans-serif;margin:32px}table{border-collapse:collapse;width:100%}"
            "td,th{border:1px solid #999;padding:8px}</style></head><body>"
            f"<h1>{title}</h1><p>Reference: {basis}</p><p>Total: {html.escape(str(payload.get('total') or ''))}</p>"
            "<table><thead><tr><th>Item</th><th>SKU</th><th>Qty</th><th>Unit cents</th></tr></thead>"
            f"<tbody>{''.join(rows)}</tbody></table><footer>Snapshot SHA-256: {digest}</footer></body></html>")


async def preview(db, tenant_id: str, document_type: str,
                  source_type: str, source_id: str) -> dict:
    snapshot = await source_snapshot(db, tenant_id, document_type,
                                     source_type, source_id)
    payload = document_payload(document_type, snapshot)
    fields = missing_fields(document_type, payload)
    warnings = document_warnings(document_type, payload)
    status = ("incomplete" if fields else
              "pending_external" if document_type in EXTERNAL_ISSUE_TYPES
              else "draft")
    return {"document_type": document_type,
            "title": DOCUMENT_TYPES[document_type],
            "source_type": public_source_type(
                normalize_source_type(source_type)), "source_id": source_id,
            "source_no": payload.get("document_number_basis") or "",
            "status": status, "snapshot_digest": _digest(payload),
            "ready": not fields, "missing_fields": fields,
            "warnings": warnings,
            # ``data``/``html`` are the public ERP workbench contract.  Keep
            # the explicit line-items field too so non-UI clients need not
            # reverse-engineer the frozen payload.
            "data": payload, "html": render_html(payload),
            "line_items": payload.get("lines", [])}


async def create(db, tenant_id: str, user_id: str, *, document_type: str,
                 source_type: str, source_id: str, idempotency_key: str) -> ErpTradeDocument:
    existing = await db.scalar(select(ErpTradeDocument).where(
        ErpTradeDocument.tenant_id == tenant_id,
        ErpTradeDocument.idempotency_key == idempotency_key))
    if existing:
        if (existing.document_type, existing.source_type, existing.source_id) != (
                document_type, normalize_source_type(source_type), source_id):
            raise HTTPException(409, "idempotency key reused with different input")
        existing_missing = missing_fields(
            existing.document_type, existing.snapshot_json or {})
        if existing_missing:
            raise incomplete_error(existing_missing)
        return existing
    source_type = normalize_source_type(source_type)
    snapshot = await source_snapshot(db, tenant_id, document_type,
                                     source_type, source_id)
    payload = document_payload(document_type, snapshot)
    fields = missing_fields(document_type, payload)
    if fields:
        raise incomplete_error(fields)
    version = int(await db.scalar(select(func.max(ErpTradeDocument.version)).where(
        ErpTradeDocument.tenant_id == tenant_id,
        ErpTradeDocument.document_type == document_type,
        ErpTradeDocument.source_type == source_type,
        ErpTradeDocument.source_id == source_id)) or 0) + 1
    prefix = document_type.upper().replace("_", "-")[:20]
    basis = str(payload.get("document_number_basis") or source_id)[:24]
    row = ErpTradeDocument(
        tenant_id=tenant_id, document_type=document_type,
        source_type=source_type, source_id=source_id,
        document_no=f"{prefix}-{basis}-V{version}", version=version,
        status=("pending_external" if document_type in EXTERNAL_ISSUE_TYPES else "draft"),
        idempotency_key=idempotency_key,
        source_updated_at=snapshot.get("source_updated_at", ""),
        snapshot_digest=_digest(payload), snapshot_json=payload,
        rendered_html=render_html(payload), created_by=user_id)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def serialize(row: ErpTradeDocument, *, detail: bool = False) -> dict:
    snapshot = row.snapshot_json or {}
    fields = missing_fields(row.document_type, snapshot)
    effective_status = ("incomplete" if fields and row.status not in {"issued", "voided"}
                        else row.status)
    value = {"id": row.id, "document_type": row.document_type,
             "title": DOCUMENT_TYPES[row.document_type],
             "document_no": row.document_no,
             "source_type": public_source_type(row.source_type),
             "source_id": row.source_id,
             "source_no": snapshot.get("document_number_basis", ""),
             "version": row.version,
             "status": effective_status, "snapshot_digest": row.snapshot_digest,
             "currency": snapshot.get("currency", ""),
             "total_cents": _int(((snapshot.get("order") or
                                   snapshot.get("purchase_order") or {})
                                  .get("total_cents"))),
             "source_updated_at": row.source_updated_at,
             "created_at": row.created_at.isoformat() if row.created_at else "",
             "updated_at": row.updated_at.isoformat() if row.updated_at else ""}
    if detail:
        value.update(data=snapshot,
                     line_items=snapshot.get("lines", []),
                     missing_fields=fields,
                     warnings=document_warnings(row.document_type, snapshot),
                     html=row.rendered_html)
    return value
