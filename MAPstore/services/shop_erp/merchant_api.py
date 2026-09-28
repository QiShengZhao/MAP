"""Versioned Merchant Open API.

Only this module owns the public ``/v1/merchant`` contract.  Business facts
remain in Catalog and Order; the handlers below call their authenticated RPC
boundaries and serialize narrow public DTOs before returning a response.
"""
from collections.abc import Mapping

from fastapi import APIRouter, Depends, HTTPException, Query
from MAPstore.core.database import get_db_for
from MAPstore.runtime.catalog_client import CommerceCatalogClient as CatalogClient, catalog_client
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp.openapi import (
    MerchantContext, _SCOPES, require_merchant_scope,
)
from MAPstore.services.shop_erp.order_client import ErpOrderClient
from MAPstore.services.shop_erp.webhooks import (
    SecretBoxError, SubscriptionIn, WebhookURLValidationError, _public,
    create_subscription)


router = APIRouter(prefix="/v1/merchant", tags=["merchant-api"])
get_db_catalog = get_db_for(ERP)

PUBLIC_API_VERSION = "v1"
_MAX_PAGE_SIZE = 100
_MAX_PAGE = 10_000


def _field(value, name: str, default=None):
    """Read a field from an RPC dict, SimpleNamespace, or DTO.

    CatalogClient intentionally returns value snapshots.  Keeping this small
    adapter here means the public route remains compatible with both the
    current ``SimpleNamespace`` snapshots and test/connector DTO mappings,
    without ever calling ``vars`` on an arbitrary object.
    """
    if isinstance(value, Mapping):
        return value.get(name, default)
    for dumper_name in ("model_dump", "dict", "to_dict"):
        dumper = getattr(value, dumper_name, None)
        if not callable(dumper):
            continue
        try:
            dumped = dumper()
        except (TypeError, ValueError):
            continue
        if isinstance(dumped, Mapping):
            return dumped.get(name, default)
    return getattr(value, name, default)


def _public_product(row) -> dict:
    """Serialize the stable product contract; never expose an RPC snapshot."""
    fields = (
        "id", "name", "description", "image_url", "price_cents", "currency",
        "stock", "weight_g", "option_names", "category_id", "zone_id",
        "active", "product_kind", "names", "descriptions",
    )
    output = {}
    for name in fields:
        value = _field(row, name)
        if value is not None:
            output[name] = value
    # These defaults make the response stable for older Catalog snapshots.
    output.setdefault("description", "")
    output.setdefault("image_url", "")
    output.setdefault("currency", "USD")
    output.setdefault("stock", 0)
    output.setdefault("active", True)
    output.setdefault("product_kind", "simple")
    return output


def _public_order(row) -> dict:
    """Serialize order facts while omitting payment/provider internals."""
    fields = (
        "id", "order_no", "parent_order_id", "order_kind", "status",
        "currency", "subtotal_cents",
        "shipping_fee_cents", "discount_cents", "tax_cents", "duty_cents",
        "total_cents", "refunded_cents", "coupon_code", "address",
        "guest_email", "paid_at", "created_at", "updated_at",
    )
    output = {name: _field(row, name) for name in fields
              if _field(row, name) is not None}
    item_rows = _field(row, "items")
    if item_rows is not None:
        item_fields = (
            "id", "order_id", "product_id", "product_name",
            "unit_price_cents", "qty", "original_qty", "allocated_qty",
            "variant_id", "variant_sku", "variant_label", "shipped_qty",
            "refunded_qty", "returned_qty", "cancelled_qty", "discount_cents",
            "tax_cents", "bundle_components",
        )
        output["items"] = [
            {name: _field(item, name) for name in item_fields
             if _field(item, name) is not None}
            for item in item_rows
        ]
    return output


def _pagination(data, *, key: str, page: int, page_size: int) -> tuple[list, dict]:
    """Normalize an RPC page/list into one public pagination envelope."""
    if isinstance(data, Mapping):
        rows = data.get(key)
        if rows is None and key == "inventory":
            rows = data.get("items")
        rows = rows if isinstance(rows, list) else []
        total = data.get("total")
        has_more = data.get("has_more")
    else:
        rows = data if isinstance(data, list) else []
        total = None
        has_more = None
    total = int(total) if isinstance(total, (int, float)) else None
    if has_more is None:
        has_more = len(rows) == page_size
    return rows, {
        "page": page,
        "page_size": page_size,
        "total": total,
        "has_more": bool(has_more),
    }


def _page_params(page: int, page_size: int) -> tuple[int, int]:
    if page < 1 or page > _MAX_PAGE:
        raise HTTPException(422, "page must be between 1 and 10000")
    if page_size < 1 or page_size > _MAX_PAGE_SIZE:
        raise HTTPException(422, "page_size must be between 1 and 100")
    return page, (page - 1) * page_size


@router.get("")
async def merchant_api_metadata():
    """Stable, unauthenticated version metadata for integration discovery."""
    return {
        "api": "merchant",
        "api_version": PUBLIC_API_VERSION,
        "version": PUBLIC_API_VERSION,
        "stable": True,
        "scopes": sorted(_SCOPES),
    }


@router.get("/products")
async def merchant_products(
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        page: int = Query(1, ge=1, le=_MAX_PAGE),
        page_size: int = Query(100, ge=1, le=200),
        # ``limit`` preserves the original v1 query while new clients should
        # use page/page_size.  It applies only to the first page.
        limit: int | None = Query(None, ge=1, le=200)):
    if limit is not None:
        if page != 1:
            raise HTTPException(422, "limit cannot be combined with page > 1")
        page_size = limit
    offset = (page - 1) * page_size
    if offset > 1_000_000:
        raise HTTPException(422, "product page offset is too large")
    data = await CatalogClient().tenant_products_page(
        ctx.tenant_id, limit=page_size, offset=offset,
        include_inactive=False)
    rows, paging = _pagination(data, key="products", page=page,
                               page_size=page_size)
    return {"products": [_public_product(p) for p in rows],
            "pagination": paging, **paging,
            "limit": page_size, "offset": offset}


@router.get("/products/{product_id}")
async def merchant_product(
        product_id: str,
        ctx: MerchantContext = Depends(require_merchant_scope("product.read")),
        db=Depends(get_db_catalog)):
    rows = await CatalogClient().products_brief([product_id], db=db)
    if isinstance(rows, Mapping):
        row = rows.get(product_id)
    elif _field(rows, "id") == product_id:
        # A few in-process adapters return the single DTO directly rather
        # than the normal ``{product_id: SimpleNamespace}`` mapping.
        row = rows
    else:
        row = next((candidate for candidate in (rows or [])
                    if _field(candidate, "id") == product_id), None)
    if (row is None or _field(row, "tenant_id") != ctx.tenant_id
            or not _field(row, "active", True)):
        raise HTTPException(404, "product not found")
    return {"product": _public_product(row)}


@router.get("/orders")
async def merchant_orders(
        ctx: MerchantContext = Depends(require_merchant_scope("order.read")),
        page: int = Query(1, ge=1, le=_MAX_PAGE),
        page_size: int = Query(100, ge=1, le=_MAX_PAGE_SIZE),
        status: str = Query("", max_length=32)):
    """List only orders owned by the API key's seller tenant."""
    _, offset = _page_params(page, page_size)
    data = await ErpOrderClient().tenant_orders_page(
        ctx.tenant_id, status=status, limit=page_size, offset=offset)
    rows, paging = _pagination(data, key="orders", page=page,
                               page_size=page_size)
    return {"orders": [_public_order(row) for row in rows],
            "pagination": paging, **paging,
            "limit": page_size, "offset": offset}


@router.get("/orders/{order_id}")
async def merchant_order(
        order_id: str,
        ctx: MerchantContext = Depends(require_merchant_scope("order.read"))):
    """Return one order or the same not-found result for another tenant."""
    row = await ErpOrderClient().order_detail(order_id, ctx.tenant_id)
    # Order performs the ownership predicate inside its own database.  Keep a
    # second check at this serialization boundary for defense in depth when a
    # stale/misconfigured upstream returns a DTO for a different seller.
    if _field(row, "seller_tenant_id", _field(row, "tenant_id")) \
            != ctx.tenant_id:
        raise HTTPException(404, "order not found")
    return {"order": _public_order(row)}


@router.get("/inventory")
async def merchant_inventory(
        ctx: MerchantContext = Depends(
            require_merchant_scope("inventory.read")),
        page: int = Query(1, ge=1, le=_MAX_PAGE),
        page_size: int = Query(100, ge=1, le=_MAX_PAGE_SIZE),
        include_inactive: bool = Query(False)):
    """List Catalog-owned stock through the authenticated Catalog RPC."""
    _page_params(page, page_size)
    data = await CatalogClient().inventory_page(
        ctx.tenant_id, page=page, page_size=page_size,
        include_inactive=include_inactive)
    rows, paging = _pagination(data, key="inventory", page=page,
                               page_size=page_size)
    # Inventory RPC already emits a narrow DTO; still select fields here so a
    # future Catalog change cannot turn this public endpoint into a raw dump.
    allowed = ("product_id", "variant_id", "sku", "name", "stock",
               "reserved_stock", "available_stock", "safety_stock", "active")
    variant_allowed = ("variant_id", "sku", "stock", "reserved_stock",
                       "available_stock", "safety_stock", "active")
    public_rows = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        public = {name: row.get(name) for name in allowed if name in row}
        variants = row.get("variants")
        if isinstance(variants, list):
            public["variants"] = [
                {name: variant.get(name) for name in variant_allowed
                 if name in variant}
                for variant in variants if isinstance(variant, Mapping)
            ]
        public_rows.append(public)
    return {"inventory": public_rows, "items": public_rows,
            "pagination": paging, **paging,
            "limit": page_size, "offset": (page - 1) * page_size}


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
    except WebhookURLValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    except SecretBoxError as exc:
        raise HTTPException(503, str(exc)) from exc
    await db.commit()
    return _public(row)
