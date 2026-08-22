"""catalog 域内部端点：供 order 服务经 service_client 跨库取数/扣库存。

仅服务间可调（X-Internal-Token，与 backend routes_internal 同一约定），
永远不暴露给公网——K8s 里由 Ingress 只路由 /v1/*，/internal/* 不配路由。
"""
import logging

from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import Integer, case, delete, func, select, update

from app.config import settings
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG
from app.infra.service_client import product_snapshot, variant_snapshot
from app.infra.simple_cache import invalidate_prefix
from MAPstore.services.shop_catalog.synonyms import (delete_synonym,
                                                     list_synonyms,
                                                     upsert_synonym)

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
    fulfill_reserved: bool = False
    idempotency_key: str = Field("", max_length=128)


class BundleLinesIn(BaseModel):
    product_id: str
    quantity: int = Field(gt=0, le=99)
    tenant_id: str


class ReviewInvitesIn(BaseModel):
    order: dict
    items: list[dict] = Field(max_length=500)


class ProductCreateIn(BaseModel):
    tenant_id: str
    product: dict
    operation_id: str = ""


class ProductUpdateIn(BaseModel):
    tenant_id: str
    product_id: str
    patch: dict = Field(default_factory=dict)
    operation_id: str = ""


class ProductListIn(BaseModel):
    tenant_id: str
    keyword: str = ""
    category_id: str = ""
    active: bool | None = None
    page: int = Field(1, ge=1)
    page_size: int = Field(20, ge=1, le=100)


class ProductBatchIn(BaseModel):
    tenant_id: str
    action: str
    ids: list[str] = Field(min_length=1, max_length=200)
    category_id: str = ""
    price_cents: int | None = None
    currency: str = ""
    operation_id: str = ""


async def _adjust_owned_stock(db, lines: list[dict], *, release: bool,
                              fulfill_reserved: bool = False) -> dict:
    """Atomically apply a stock batch in the Catalog authority.

    The caller owns commit/rollback. Conditional updates prevent overselling;
    ``ok=False`` makes the endpoint roll back every earlier line. ERP
    fulfillment consumes a reservation, not already-decremented sellable stock.
    """
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant

    for line in lines:
        qty = int(line["qty"])
        variant_id = str(line.get("variant_id") or "")
        model = ProductVariant if variant_id else Product
        key = variant_id or str(line["product_id"])
        column = (model.reserved_stock
                  if fulfill_reserved and not release else model.stock)
        delta = qty if release else -qty
        stmt = update(model).where(model.id == key)
        if fulfill_reserved and not release:
            # Fulfillment normally consumes a checkout reservation.  ERP also
            # imports already-paid legacy orders which have no reservation
            # record; consume their unreserved remainder from sellable stock
            # in the same owner-side CAS update.  This is still a Catalog
            # transaction reached through ERP's durable outbox, never a
            # cross-service ORM write.
            reserved = model.reserved_stock
            remainder = case((reserved >= qty, 0), else_=qty - reserved)
            stmt = stmt.where(model.stock >= remainder)
            values = {
                model.stock.key: model.stock - remainder,
                reserved.key: case((reserved >= qty, reserved - qty), else_=0),
            }
        else:
            values = {column.key: column + delta}
        if not release and not fulfill_reserved:
            stmt = stmt.where(column >= qty)
        if release:
            # Checkout reservations are Catalog-owned.  Cancelling/restocking
            # returns sellable stock and consumes at most the matching
            # reservation in the same atomic statement; rows created before
            # reservations existed safely clamp at zero.
            reserved = model.reserved_stock
            values[reserved.key] = case(
                (reserved >= qty, reserved - qty), else_=0)
        result = await db.execute(stmt.values(values))
        if result.rowcount != 1:
            return {"ok": False, "product_id": str(line["product_id"]),
                    "variant_id": variant_id}
    return {"ok": True}


class ProductDraftIn(BaseModel):
    tenant_id: str
    payload: dict = Field(default_factory=dict)
    previous_product_id: str = ""
    proposed_update: bool = False


class ProductImportIn(BaseModel):
    tenant_id: str
    source: str = Field("internal", min_length=1, max_length=24)
    rows: list[dict] = Field(min_length=1, max_length=500)


class VariantCreateIn(BaseModel):
    tenant_id: str
    sku: str = Field(min_length=1, max_length=64)
    options: dict = Field(default_factory=dict)
    price_cents: int = Field(0, ge=0)
    stock: int = Field(0, ge=0)
    safety_stock: int = Field(5, ge=0)
    weight_g: int = Field(0, ge=0)
    image_url: str = ""
    sort_order: int = 0
    active: bool = True


class VariantUpdateIn(BaseModel):
    tenant_id: str
    sku: str | None = Field(None, min_length=1, max_length=64)
    options: dict | None = None
    price_cents: int | None = Field(None, ge=0)
    stock: int | None = Field(None, ge=0)
    safety_stock: int | None = Field(None, ge=0)
    weight_g: int | None = Field(None, ge=0)
    image_url: str | None = None
    sort_order: int | None = None
    active: bool | None = None


class VariantsListIn(BaseModel):
    tenant_id: str
    product_ids: list[str] = Field(min_length=1, max_length=500)
    include_inactive: bool = False


class CategoriesListIn(BaseModel):
    tenant_id: str
    include_inactive: bool = False


class SynonymsListIn(BaseModel):
    tenant_id: str = Field(min_length=1)


class SynonymUpsertIn(BaseModel):
    tenant_id: str = Field(min_length=1)
    term: str
    aliases: list[str] = Field(default_factory=list)


class SynonymDeleteIn(BaseModel):
    tenant_id: str = Field(min_length=1)


@router.get("/fx-rates", dependencies=[Depends(verify_internal)])
async def fx_rates(db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import FxRate
    rows = (await db.scalars(select(FxRate))).all()
    return {"rates": {r.currency.upper(): float(r.rate_to_usd) for r in rows}}


def _synonym_dto(row) -> dict:
    """Value DTO for the Catalog-owned synonym row.

    ERP must never receive an ORM object or a Catalog session; this is the
    serialization boundary used by both the HTTP and single-process paths.
    """
    return {
        "id": row.id,
        "term": row.term,
        "aliases": list(row.aliases or []),
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


@router.get("/search-synonyms", dependencies=[Depends(verify_internal)])
async def search_synonyms(tenant_id: str, db=Depends(get_db)):
    rows = await list_synonyms(db, tenant_id=tenant_id)
    return {"synonyms": [_synonym_dto(row) for row in rows]}


@router.post("/search-synonyms", dependencies=[Depends(verify_internal)])
async def search_synonym_upsert(req: SynonymUpsertIn, db=Depends(get_db)):
    try:
        row = await upsert_synonym(db, tenant_id=req.tenant_id,
                                   term=req.term, aliases=req.aliases)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    await invalidate_prefix(f"cat:list:{req.tenant_id}|")
    return _synonym_dto(row)


@router.delete("/search-synonyms/{synonym_id}",
               dependencies=[Depends(verify_internal)])
async def search_synonym_delete(synonym_id: str, tenant_id: str,
                                db=Depends(get_db)):
    ok = await delete_synonym(db, tenant_id=tenant_id, synonym_id=synonym_id)
    if not ok:
        raise HTTPException(404, "synonym not found")
    await db.commit()
    await invalidate_prefix(f"cat:list:{tenant_id}|")
    return {"ok": True}


def _product_dto(p) -> dict:
    from app.infra.service_client import product_snapshot
    return product_snapshot(p) | {"slug": getattr(p, "slug", "") or "",
                                  "created_at": getattr(p, "created_at", None),
                                  "updated_at": getattr(p, "updated_at", None),
                                  "tags": getattr(p, "tags", None) or [],
                                  "compare_at_price_cents": getattr(
                                      p, "compare_at_price_cents", 0) or 0}


async def _tenant_category(db, tenant_id: str, category_id: str):
    """Validate a category belongs to the caller's tenant before assignment."""
    if not category_id:
        return None
    from MAPstore.backend.domain.catalog_models import ShopCategory
    row = await db.scalar(select(ShopCategory).where(
        ShopCategory.id == category_id))
    # 历史导入允许尚未物化的外部分类 id；一旦该 id 已存在，则必须属于本租户。
    if row is not None and row.tenant_id != tenant_id:
        raise HTTPException(422, "category does not belong to tenant")
    return row


async def _operation_product(db, tenant_id: str, operation_id: str,
                             source: str):
    """Return the product recorded for an idempotent write, if any."""
    if not operation_id:
        return None
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.d6_data_transfer import ProductImportRef
    ref = await db.scalar(select(ProductImportRef).where(
        ProductImportRef.tenant_id == tenant_id,
        ProductImportRef.source == source,
        ProductImportRef.external_id == operation_id))
    if not ref:
        return None
    return await db.scalar(select(Product).where(
        Product.id == ref.product_id, Product.tenant_id == tenant_id))


async def _record_operation(db, tenant_id: str, operation_id: str,
                            source: str, product_id: str):
    if not operation_id:
        return
    from MAPstore.backend.domain.d6_data_transfer import ProductImportRef
    db.add(ProductImportRef(tenant_id=tenant_id, source=source,
                            external_id=operation_id, product_id=product_id))


@router.post("/products/create", dependencies=[Depends(verify_internal)])
async def product_create(req: ProductCreateIn, db=Depends(get_db)):
    """Catalog-owned product creation; ERP receives only a value snapshot."""
    from MAPstore.backend.domain.catalog_models import Product
    previous = await _operation_product(db, req.tenant_id, req.operation_id,
                                        "erp-create")
    if previous:
        return {"product": _product_dto(previous), "deduplicated": True}
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    values = dict(req.product)
    values["tenant_id"] = req.tenant_id
    values["slug"] = await allocate_product_slug(
        db, req.tenant_id, values.get("name", ""), slug=values.get("slug"))
    allowed = {"tenant_id", "name", "description", "image_url", "names",
               "descriptions", "price_cents", "currency", "stock",
               "safety_stock", "weight_g", "category_id", "option_names",
               "zone_id", "active", "slug", "payment_provider",
               "waffo_product_id", "compare_at_price_cents", "tags",
               "product_kind", "compliance_required", "battery",
               "certifications"}
    row = Product(**{k: v for k, v in values.items() if k in allowed})
    db.add(row)
    await db.flush()
    await _record_operation(db, req.tenant_id, req.operation_id, "erp-create", row.id)
    await db.commit()
    return {"product": _product_dto(row)}


@router.post("/products/update", dependencies=[Depends(verify_internal)])
async def product_update(req: ProductUpdateIn, db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import Product
    previous = await _operation_product(db, req.tenant_id, req.operation_id,
                                        "erp-update")
    if previous and previous.id == req.product_id:
        return {"product": _product_dto(previous), "deduplicated": True}
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    row = await db.scalar(select(Product).where(
        Product.tenant_id == req.tenant_id, Product.id == req.product_id))
    if not row:
        raise HTTPException(404, "product not found")
    patch = dict(req.patch)
    if "category_id" in patch:
        await _tenant_category(db, req.tenant_id, patch.get("category_id") or "")
    names = patch.pop("names", None)
    descriptions = patch.pop("descriptions", None)
    if names:
        row.names = {**(row.names or {}), **names}
    if descriptions:
        row.descriptions = {**(row.descriptions or {}), **descriptions}
    explicit_slug = patch.pop("slug", None)
    if explicit_slug is not None:
        patch["slug"] = await allocate_product_slug(
            db, req.tenant_id, row.name, slug=explicit_slug, exclude_id=row.id)
    for key, value in patch.items():
        if key in {"name", "price_cents", "currency", "category_id",
                   "description", "image_url", "weight_g", "stock",
                   "safety_stock", "zone_id", "option_names", "active",
                   "payment_provider", "waffo_product_id",
                   "compare_at_price_cents", "tags", "product_kind",
                   "compliance_required", "battery", "certifications"}:
            setattr(row, key, value)
    if row.active and (row.price_cents <= 0 or not (row.category_id or "").strip()):
        raise HTTPException(422, "上架商品必须填写售价（大于 0）并选择分类")
    await db.flush()
    await _record_operation(db, req.tenant_id, req.operation_id, "erp-update", row.id)
    await db.commit()
    return {"product": _product_dto(row)}


@router.delete("/products/{product_id}", dependencies=[Depends(verify_internal)])
async def product_delete(product_id: str, tenant_id: str, db=Depends(get_db)):
    """Delete a Catalog product for an explicit cross-service saga undo."""
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    row = await db.scalar(select(Product).where(
        Product.id == product_id, Product.tenant_id == tenant_id))
    if row is None:
        return {"ok": True, "deduplicated": True}
    await db.execute(delete(ProductVariant).where(
        ProductVariant.product_id == product_id,
        ProductVariant.tenant_id == tenant_id))
    await db.delete(row)
    await db.commit()
    return {"ok": True}


@router.post("/products/list", dependencies=[Depends(verify_internal)])
async def product_list(req: ProductListIn, db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import Product
    stmt = select(Product).where(Product.tenant_id == req.tenant_id)
    if req.keyword:
        stmt = stmt.where(Product.name.ilike(f"%{req.keyword}%"))
    if req.category_id:
        stmt = stmt.where(Product.category_id == req.category_id)
    if req.active is not None:
        stmt = stmt.where(Product.active == req.active)
    total = await db.scalar(select(func.count()).select_from(stmt.subquery()))
    rows = (await db.scalars(stmt.order_by(Product.created_at.desc())
                             .offset((req.page - 1) * req.page_size)
                             .limit(req.page_size))).all()
    return {"total": total, "products": [_product_dto(row) for row in rows]}


@router.post("/products/batch", dependencies=[Depends(verify_internal)])
async def product_batch(req: ProductBatchIn, db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    previous = await _operation_product(db, req.tenant_id, req.operation_id,
                                        "erp-batch")
    if previous:
        return {"updated": 0, "failed": [], "products": [],
                "deduplicated": True}
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == req.tenant_id, Product.id.in_(req.ids)))).all()
    found = {row.id for row in rows}
    if found != set(req.ids):
        raise HTTPException(400, "product not found")
    failed = []
    for row in rows:
        if req.action == "activate":
            if row.price_cents <= 0 or not (row.category_id or "").strip():
                failed.append({"id": row.id, "name": row.name,
                               "error": "上架商品必须填写售价（大于 0）并选择分类"})
                continue
            row.active = True
        elif req.action == "deactivate":
            row.active = False
        elif req.action == "delete":
            await db.execute(delete(ProductVariant).where(
                ProductVariant.tenant_id == req.tenant_id,
                ProductVariant.product_id == row.id))
            await db.delete(row)
        elif req.action == "set_category":
            if not req.category_id:
                raise HTTPException(400, "set_category 需要 category_id")
            await _tenant_category(db, req.tenant_id, req.category_id)
            row.category_id = req.category_id
        elif req.action == "set_price":
            if req.price_cents is None:
                raise HTTPException(400, "set_price 需要 price_cents")
            row.price_cents = req.price_cents
            if req.currency:
                row.currency = req.currency
        else:
            raise HTTPException(400, "unknown batch action")
    await db.flush()
    if rows:
        await _record_operation(db, req.tenant_id, req.operation_id, "erp-batch",
                                rows[0].id)
    await db.commit()
    return {"updated": len(rows) - len(failed), "failed": failed,
            "products": [_product_dto(row) for row in rows
                         if req.action != "delete" and row.id not in {x["id"] for x in failed}]}


@router.post("/products/draft", dependencies=[Depends(verify_internal)])
async def product_draft(req: ProductDraftIn, db=Depends(get_db)):
    """ERP draft/upsert contract; Catalog remains the only product writer.

    ``previous_product_id`` is an explicit idempotent update key.  A missing
    id creates a draft, while an existing id is updated only in the same
    tenant.  No ERP-owned fields are persisted here.
    """
    if req.previous_product_id:
        if req.proposed_update:
            row = await _tenant_product(db, req.tenant_id, req.previous_product_id)
            return {"product": _product_dto(row), "operation": "proposed_update"}
        return await product_update(ProductUpdateIn(
            tenant_id=req.tenant_id, product_id=req.previous_product_id,
            patch=req.payload), db)
    payload = dict(req.payload)
    payload["active"] = False
    return await product_create(ProductCreateIn(
        tenant_id=req.tenant_id, product=payload), db)


@router.post("/products/import", dependencies=[Depends(verify_internal)])
async def product_import(req: ProductImportIn, db=Depends(get_db)):
    """Import value DTOs with ``source + external_id`` idempotency.

    The reference table is Catalog-owned; the external system never gets a
    database handle and retries return the original product snapshot.
    """
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.backend.domain.d6_data_transfer import ProductImportRef

    created = updated = skipped = 0
    products = []
    for raw in req.rows:
        values = dict(raw)
        external_id = str(values.pop("external_id", "") or values.get("id", ""))
        if not values.get("name"):
            skipped += 1
            continue
        ref = None
        if external_id:
            ref = await db.scalar(select(ProductImportRef).where(
                ProductImportRef.tenant_id == req.tenant_id,
                ProductImportRef.source == req.source,
                ProductImportRef.external_id == external_id))
        allowed = {"name", "description", "image_url", "names", "descriptions",
                   "price_cents", "currency", "stock", "safety_stock", "weight_g",
                   "category_id", "option_names", "active", "slug", "tags",
                   "compare_at_price_cents", "product_kind"}
        if ref:
            row = await db.scalar(select(Product).where(
                Product.tenant_id == req.tenant_id, Product.id == ref.product_id))
            if row is None:
                ref = None
            else:
                await _tenant_category(db, req.tenant_id, values.get("category_id", ""))
                for key in allowed:
                    if key in values and key != "slug":
                        setattr(row, key, values[key])
                updated += 1
        if ref is None:
            await _tenant_category(db, req.tenant_id, values.get("category_id", ""))
            values["tenant_id"] = req.tenant_id
            values["slug"] = await _allocate_slug_for_import(
                db, req.tenant_id, values.get("name", ""), values.get("slug"))
            row = Product(**{k: v for k, v in values.items()
                             if k in allowed | {"tenant_id"}})
            db.add(row)
            await db.flush()
            created += 1
            if external_id:
                db.add(ProductImportRef(tenant_id=req.tenant_id,
                                        source=req.source,
                                        external_id=external_id,
                                        product_id=row.id))
        products.append(_product_dto(row))
    await db.flush()
    await db.commit()
    return {"created": created, "updated": updated, "skipped": skipped,
            "products": products}


async def _allocate_slug_for_import(db, tenant_id: str, name: str,
                                    slug: str | None):
    from MAPstore.services.shop_catalog.api import allocate_product_slug
    return await allocate_product_slug(db, tenant_id, name, slug=slug)


@router.get("/products", dependencies=[Depends(verify_internal)])
async def tenant_products(tenant_id: str, limit: int = 200,
                          db=Depends(get_db)):
    """Bounded tenant product snapshots for ERP and data-transfer jobs."""
    from MAPstore.backend.domain.catalog_models import Product
    limit = min(max(limit, 1), 500)
    rows = (await db.scalars(select(Product).where(
        Product.tenant_id == tenant_id).order_by(Product.created_at.desc())
        .limit(limit))).all()
    return {"products": [_product_dto(row) for row in rows]}


@router.get("/zone-price", dependencies=[Depends(verify_internal)])
async def zone_price(product_id: str, zone_id: str, db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import ProductZonePrice
    row = await db.scalar(select(ProductZonePrice).where(
        ProductZonePrice.product_id == product_id,
        ProductZonePrice.zone_id == zone_id))
    return {"price": {"price_cents": row.price_cents, "currency": row.currency}
            if row else None}


@router.get("/categories/{tenant_id}", dependencies=[Depends(verify_internal)])
async def categories(tenant_id: str, include_inactive: bool = False,
                     db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import ShopCategory
    stmt = select(ShopCategory).where(ShopCategory.tenant_id == tenant_id)
    if not include_inactive:
        stmt = stmt.where(ShopCategory.active.is_(True))
    rows = (await db.scalars(stmt.order_by(ShopCategory.sort_order,
                                           ShopCategory.name))).all()
    return {"categories": [{"id": c.id, "slug": c.slug, "name": c.name,
                             "names": c.names or {}, "description": c.description,
                             "parent_id": c.parent_id or "", "sort_order": c.sort_order,
                             "active": bool(c.active)} for c in rows]}


@router.post("/categories/list", dependencies=[Depends(verify_internal)])
async def categories_list(req: CategoriesListIn, db=Depends(get_db)):
    """POST form for callers that standardize all bulk reads on JSON."""
    return await categories(req.tenant_id, req.include_inactive, db)


@router.get("/products/by-slug", dependencies=[Depends(verify_internal)])
async def product_by_slug(tenant_id: str, slug: str, db=Depends(get_db)):
    """Resolve a tenant-local slug; never searches another tenant."""
    from MAPstore.backend.domain.catalog_models import Product
    row = await db.scalar(select(Product).where(
        Product.tenant_id == tenant_id, Product.slug == slug))
    if row is None:
        raise HTTPException(404, "product not found")
    return {"product": _product_dto(row)}


@router.post("/rating-summary", dependencies=[Depends(verify_internal)])
async def rating_summary(req: IdsIn, db=Depends(get_db)):
    from sqlalchemy import func, select
    from MAPstore.backend.domain.catalog_models import ProductReview
    rows = (await db.execute(select(
        ProductReview.product_id, func.avg(ProductReview.rating),
        func.count()).where(ProductReview.product_id.in_(req.product_ids),
                            ProductReview.status == "published")
        .group_by(ProductReview.product_id))).all()
    return {"ratings": {pid: {"average": round(float(avg or 0), 2), "count": int(cnt)}
                         for pid, avg, cnt in rows}}


@router.get("/products-search", dependencies=[Depends(verify_internal)])
async def products_search(tenant_id: str, query: str = "", db=Depends(get_db)):
    from sqlalchemy import or_, select
    from MAPstore.backend.domain.catalog_models import Product
    stmt = select(Product).where(Product.tenant_id == tenant_id,
                                 Product.active.is_(True))
    if query:
        like = f"%{query}%"
        stmt = stmt.where(or_(Product.name.ilike(like), Product.description.ilike(like)))
    rows = (await db.scalars(stmt.limit(100))).all()
    return {"products": [product_snapshot(p) for p in rows]}


@router.post("/products-brief", dependencies=[Depends(verify_internal)])
async def products_brief(req: IdsIn, db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.catalog_models import Product
    rows = (await db.scalars(select(Product).where(
        Product.id.in_(req.product_ids)))).all()
    return {"products": [product_snapshot(p) for p in rows]}


@router.post("/bundle-lines", dependencies=[Depends(verify_internal)])
async def bundle_lines(req: BundleLinesIn, db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.c4_product_model import ProductBundleItem
    from MAPstore.backend.domain.catalog_models import Product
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
    from MAPstore.backend.domain.catalog_models import ProductVariant
    rows = (await db.scalars(select(ProductVariant).where(
        ProductVariant.product_id.in_(req.product_ids),
        ProductVariant.active.is_(True))
        .order_by(ProductVariant.sort_order, ProductVariant.sku))).all()
    return {"variants": [variant_snapshot(v) for v in rows]}


@router.post("/variants/list", dependencies=[Depends(verify_internal)])
async def variants_list(req: VariantsListIn, db=Depends(get_db)):
    """Read variants for one tenant in one bounded RPC call."""
    from MAPstore.backend.domain.catalog_models import ProductVariant
    stmt = select(ProductVariant).where(
        ProductVariant.tenant_id == req.tenant_id,
        ProductVariant.product_id.in_(req.product_ids))
    if not req.include_inactive:
        stmt = stmt.where(ProductVariant.active.is_(True))
    rows = (await db.scalars(stmt.order_by(ProductVariant.product_id,
                                            ProductVariant.sort_order,
                                            ProductVariant.sku))).all()
    return {"variants": [variant_snapshot(v) for v in rows]}


async def _tenant_product(db, tenant_id: str, product_id: str):
    from MAPstore.backend.domain.catalog_models import Product
    row = await db.scalar(select(Product).where(
        Product.id == product_id, Product.tenant_id == tenant_id))
    if row is None:
        raise HTTPException(404, "product not found")
    return row


@router.post("/products/{product_id}/variants", dependencies=[Depends(verify_internal)])
async def variant_create(product_id: str, req: VariantCreateIn,
                         db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import ProductVariant
    await _tenant_product(db, req.tenant_id, product_id)
    exists = await db.scalar(select(ProductVariant).where(
        ProductVariant.tenant_id == req.tenant_id,
        ProductVariant.sku == req.sku))
    if exists:
        raise HTTPException(409, "variant sku already exists")
    row = ProductVariant(product_id=product_id, tenant_id=req.tenant_id,
                         **req.model_dump(exclude={"tenant_id"}))
    db.add(row)
    await db.flush()
    await db.commit()
    return {"variant": variant_snapshot(row)}


@router.put("/products/{product_id}/variants/{variant_id}",
           dependencies=[Depends(verify_internal)])
async def variant_update(product_id: str, variant_id: str, req: VariantUpdateIn,
                         db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import ProductVariant
    await _tenant_product(db, req.tenant_id, product_id)
    row = await db.scalar(select(ProductVariant).where(
        ProductVariant.id == variant_id, ProductVariant.product_id == product_id,
        ProductVariant.tenant_id == req.tenant_id))
    if row is None:
        raise HTTPException(404, "variant not found")
    values = req.model_dump(exclude_unset=True, exclude={"tenant_id"})
    if values.get("sku") and values["sku"] != row.sku:
        collision = await db.scalar(select(ProductVariant).where(
            ProductVariant.tenant_id == req.tenant_id,
            ProductVariant.sku == values["sku"], ProductVariant.id != row.id))
        if collision:
            raise HTTPException(409, "variant sku already exists")
    for key, value in values.items():
        setattr(row, key, value)
    await db.flush()
    await db.commit()
    return {"variant": variant_snapshot(row)}


@router.delete("/products/{product_id}/variants/{variant_id}",
              dependencies=[Depends(verify_internal)])
async def variant_delete(product_id: str, variant_id: str, tenant_id: str,
                         db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import ProductVariant
    from app.infra.service_client import OrderClient
    await _tenant_product(db, tenant_id, product_id)
    row = await db.scalar(select(ProductVariant).where(
        ProductVariant.id == variant_id, ProductVariant.product_id == product_id,
        ProductVariant.tenant_id == tenant_id))
    if row is None:
        raise HTTPException(404, "variant not found")
    if await OrderClient().variant_has_open_orders(variant_id):
        raise HTTPException(409, "cannot delete variant with open orders")
    await db.delete(row)
    await db.flush()
    await db.commit()
    return {"deleted": variant_id}


@router.get("/products/{product_id}/variants",
           dependencies=[Depends(verify_internal)])
async def product_variants(product_id: str, tenant_id: str,
                           include_inactive: bool = False,
                           db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import ProductVariant
    await _tenant_product(db, tenant_id, product_id)
    stmt = select(ProductVariant).where(
        ProductVariant.tenant_id == tenant_id,
        ProductVariant.product_id == product_id)
    if not include_inactive:
        stmt = stmt.where(ProductVariant.active.is_(True))
    rows = (await db.scalars(stmt.order_by(ProductVariant.sort_order,
                                            ProductVariant.sku))).all()
    return {"variants": [variant_snapshot(v) for v in rows]}


@router.get("/products/stats", dependencies=[Depends(verify_internal)])
async def product_stats(tenant_id: str, db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    total, active, stock, reserved = (await db.execute(select(
        func.count(Product.id),
        func.coalesce(func.sum(func.cast(Product.active, Integer)), 0),
        func.coalesce(func.sum(Product.stock), 0),
        func.coalesce(func.sum(Product.reserved_stock), 0),
    ).where(Product.tenant_id == tenant_id))).one()
    low = await db.scalar(select(func.count(Product.id)).where(
        Product.tenant_id == tenant_id, Product.stock <= Product.safety_stock))
    variants = await db.scalar(select(func.count(ProductVariant.id)).where(
        ProductVariant.tenant_id == tenant_id))
    return {"products": {"total": int(total or 0), "active": int(active or 0),
                          "available": int(stock or 0),
                          "reserved": int(reserved or 0),
                          "low_stock": int(low or 0)},
            "variants": {"total": int(variants or 0)}}


@router.get("/products/low-stock", dependencies=[Depends(verify_internal)])
async def low_stock_products(tenant_id: str, limit: int = 200,
                             db=Depends(get_db)):
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    limit = min(max(limit, 1), 500)
    products = (await db.scalars(select(Product).where(
        Product.tenant_id == tenant_id,
        Product.stock <= Product.safety_stock).order_by(Product.stock)
        .limit(limit))).all()
    variants = (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == tenant_id,
        ProductVariant.stock <= ProductVariant.safety_stock,
        ProductVariant.active.is_(True)).order_by(ProductVariant.stock)
        .limit(limit))).all()
    return {"products": [_product_dto(row) for row in products],
            "variants": [variant_snapshot(row) for row in variants]}


@router.get("/shipping-zones/{zone_id}/references",
            dependencies=[Depends(verify_internal)])
async def shipping_zone_references(zone_id: str, tenant_id: str,
                                   db=Depends(get_db)):
    """Return Catalog-owned references to an Order-owned shipping-zone id."""
    from MAPstore.backend.domain.catalog_models import Product, ProductZonePrice

    products = await db.scalar(select(func.count(Product.id)).where(
        Product.tenant_id == tenant_id, Product.zone_id == zone_id))
    prices = await db.scalar(select(func.count(ProductZonePrice.id)).where(
        ProductZonePrice.zone_id == zone_id))
    return {"referenced": bool(products or prices),
            "products": int(products or 0), "zone_prices": int(prices or 0)}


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
    ok = await _adjust_owned_stock(
        db, [line.model_dump() for line in req.lines], release=req.release,
        fulfill_reserved=req.fulfill_reserved)
    if ok.get("ok"):
        await db.commit()
    else:
        await db.rollback()
        if req.idempotency_key:
            # 失败不占用幂等键，调用方修正后可用同一键重试
            from app.infra.redis_client import get_redis
            r = await get_redis()
            await r.delete(f"stock:adjust:{req.idempotency_key}")
    return ok


@router.post("/review-invites", dependencies=[Depends(verify_internal)])
async def review_invites(req: ReviewInvitesIn, db=Depends(get_db)):
    from sqlalchemy import select
    from MAPstore.backend.domain.c6_ugc_models import ReviewInviteOutbox
    order = req.order
    written = 0
    for item in req.items:
        existing = await db.scalar(select(ReviewInviteOutbox).where(
            ReviewInviteOutbox.tenant_id == (order.get("seller_tenant_id") or order.get("tenant_id", "")),
            ReviewInviteOutbox.order_item_id == item["id"]))
        if existing:
            continue
        db.add(ReviewInviteOutbox(
            tenant_id=order.get("seller_tenant_id") or order.get("tenant_id", ""),
            order_id=order["id"], order_item_id=item["id"],
            user_id=order.get("user_id", ""), product_id=item.get("product_id", ""),
            status="pending"))
        written += 1
    await db.commit()
    return {"written": written}
