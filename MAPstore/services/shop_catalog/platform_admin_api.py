"""Platform-admin RPCs whose data is owned by Catalog."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from pydantic import ValidationError
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from MAPstore.core.config import settings
from MAPstore.backend.domain.catalog_models import (FxRate, OpsAutomationRun,
    PlatformContent, Product, ProductVariant, ShopCategory, ProductReview,
    ShopBlogPost, ShopNewsletterSubscriber, ShopReferral, ShopImage,
    ProductZonePrice, PurchaseOrder, PurchaseOrderLine)
from MAPstore.backend.domain.content_product_models import ShopBlogProductLink
from MAPstore.services.shop_catalog.content_products_api import (
    _public_links, _reference_public)
from MAPstore.services.shop_catalog.content_governance_api import (
    next_platform_content_status)
from MAPstore.runtime.management_audit import (
    decision_text, get_management_db_for, legacy_audit_feed, management_actor,
    record_management_event,
)
from MAPstore.core.db_bindings import CATALOG
from MAPstore.runtime.order_client import order_client


router = APIRouter(prefix="/internal/platform-admin", tags=["internal-platform-admin"])


def verify_internal(request: Request,
                   x_internal_token: str = Header(default="")) -> None:
    from MAPstore.core.service_credentials import require_commerce_service_request
    require_commerce_service_request(request, x_internal_token)


get_db = get_management_db_for(CATALOG, verify_internal)


def _blog_public(row: ShopBlogPost) -> dict:
    return {
        "id": row.id, "slug": row.slug, "title": row.title,
        "excerpt": row.excerpt, "body": row.body, "status": row.status,
        "cover_url": row.cover_url, "author": row.author, "tag": row.tag,
        "titles": row.titles or {}, "excerpts": row.excerpts or {},
        "bodies": row.bodies or {},
        "published_at": (row.published_at.isoformat()
                         if row.published_at else None),
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
    }


@router.get("/overview", dependencies=[Depends(verify_internal)])
async def catalog_overview(tenant_id: str = "", by_tenant: int = 0,
                           db=Depends(get_db)):
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    day0 = today - timedelta(days=6)
    active_variant = select(ProductVariant.id).where(
        ProductVariant.tenant_id == Product.tenant_id,
        ProductVariant.product_id == Product.id,
        ProductVariant.active.is_(True)).exists()
    product_filter = [Product.active.is_(True), ~active_variant,
                      Product.stock <= Product.safety_stock]
    variant_filter = [ProductVariant.active.is_(True),
                      ProductVariant.stock <= ProductVariant.safety_stock]
    if tenant_id:
        product_filter.append(Product.tenant_id == tenant_id)
        variant_filter.append(ProductVariant.tenant_id == tenant_id)
    low_products = await db.scalar(select(func.count()).select_from(Product)
                                   .where(*product_filter))
    low_variants = await db.scalar(select(func.count()).select_from(ProductVariant)
                                   .where(*variant_filter))
    automation_scope = []
    if tenant_id:
        automation_scope.append(OpsAutomationRun.tenant_id == tenant_id)
    active_runs = await db.scalar(select(func.count()).select_from(
        OpsAutomationRun).where(*automation_scope,
                                OpsAutomationRun.status == "running"))
    total_runs = await db.scalar(select(func.count()).select_from(
        OpsAutomationRun).where(*automation_scope))
    actions_today = 0
    for actions in (await db.scalars(select(OpsAutomationRun.actions).where(
            *automation_scope, OpsAutomationRun.created_at >= today))).all():
        actions_today += len(actions or [])
    result = {
        "low_stock": int((low_products or 0) + (low_variants or 0)),
        "automation": {"active_runs": int(active_runs or 0),
                       "total_runs": int(total_runs or 0),
                       "actions_today": actions_today},
    }
    if by_tenant:
        product_rows = (await db.execute(select(Product.tenant_id, func.count())
                .where(Product.active.is_(True), ~active_variant,
                       Product.stock <= Product.safety_stock)
                .group_by(Product.tenant_id))).all()
        variant_rows = (await db.execute(select(ProductVariant.tenant_id, func.count())
                .where(ProductVariant.active.is_(True),
                       ProductVariant.stock <= ProductVariant.safety_stock)
                .group_by(ProductVariant.tenant_id))).all()
        counts = {tid: int(count or 0) for tid, count in product_rows}
        for tid, count in variant_rows:
            counts[tid] = counts.get(tid, 0) + int(count or 0)
        result["by_tenant"] = counts
    return result


def _tenant(request: Request, fallback: str) -> str:
    return request.headers.get("x-platform-tenant-id") or fallback


def _product_public(row, stock_summary: dict | None = None) -> dict:
    summary = stock_summary or {}
    active_variant_count = int(summary.get("active_variant_count", 0))
    stock_source = "sku" if active_variant_count else "spu"
    effective_stock = (int(summary.get("variant_stock", 0))
                       if active_variant_count else int(row.stock or 0))
    effective_safety_stock = (int(summary.get("variant_safety_stock", 0))
                              if active_variant_count
                              else int(row.safety_stock or 0))
    low_stock = (bool(summary.get("low_variant_count", 0))
                 if active_variant_count
                 else effective_stock <= effective_safety_stock)
    return {"id": row.id, "slug": row.slug or row.id, "name": row.name,
            "description": row.description, "image_url": row.image_url,
            "price_cents": row.price_cents, "currency": row.currency,
            "stock": effective_stock, "spu_stock": int(row.stock or 0),
            "safety_stock": effective_safety_stock,
            "spu_safety_stock": int(row.safety_stock or 0),
            "stock_source": stock_source, "low_stock": low_stock,
            "variant_count": int(summary.get("variant_count", 0)),
            "active_variant_count": active_variant_count,
            "variant_stock": int(summary.get("variant_stock", 0)),
            "weight_g": row.weight_g, "option_names": row.option_names or [],
            "hs_code": row.hs_code,
            "country_of_origin": row.country_of_origin,
            "category_id": row.category_id or "", "zone_id": row.zone_id,
            "active": row.active, "compliance_required": row.compliance_required,
            "battery": row.battery, "certifications": row.certifications or [],
            "payment_provider": row.payment_provider,
            "waffo_product_id": row.waffo_product_id,
            "names": row.names or {}, "descriptions": row.descriptions or {},
            "compare_at_price_cents": row.compare_at_price_cents or 0,
            "tags": row.tags or [], "created_at": row.created_at.isoformat()}


async def _variant_stock_summaries(db, product_ids: list[str]) -> dict[str, dict]:
    """Return SKU-owned stock in one query; SPU stock is only a no-SKU fallback."""
    if not product_ids:
        return {}
    rows = (await db.execute(select(
        ProductVariant.product_id,
        func.count(ProductVariant.id).label("variant_count"),
        func.count(ProductVariant.id).filter(
            ProductVariant.active.is_(True)).label("active_variant_count"),
        func.coalesce(func.sum(ProductVariant.stock).filter(
            ProductVariant.active.is_(True)), 0).label("variant_stock"),
        func.coalesce(func.sum(ProductVariant.safety_stock).filter(
            ProductVariant.active.is_(True)), 0).label("variant_safety_stock"),
        func.count(ProductVariant.id).filter(
            ProductVariant.active.is_(True),
            ProductVariant.stock <= ProductVariant.safety_stock,
        ).label("low_variant_count"),
    ).where(ProductVariant.product_id.in_(product_ids)).group_by(
        ProductVariant.product_id))).all()
    return {row.product_id: dict(row._mapping) for row in rows}


async def _catalog_data_health(db, tenant_id: str) -> dict:
    product_scope = [Product.tenant_id == tenant_id] if tenant_id else []
    variant_scope = [ProductVariant.tenant_id == tenant_id] if tenant_id else []
    category_scope = [ShopCategory.tenant_id == tenant_id] if tenant_id else []
    active_variant = select(ProductVariant.id).where(
        ProductVariant.product_id == Product.id,
        ProductVariant.tenant_id == Product.tenant_id,
        ProductVariant.active.is_(True)).exists()
    counts = {
        "products": int(await db.scalar(select(func.count()).select_from(
            Product).where(*product_scope)) or 0),
        "active_products": int(await db.scalar(select(func.count()).select_from(
            Product).where(*product_scope, Product.active.is_(True))) or 0),
        "active_skus": int(await db.scalar(select(func.count()).select_from(
            ProductVariant).where(*variant_scope,
                                  ProductVariant.active.is_(True))) or 0),
        "categories": int(await db.scalar(select(func.count()).select_from(
            ShopCategory).where(*category_scope,
                                ShopCategory.active.is_(True))) or 0),
        "missing_category": int(await db.scalar(select(func.count()).select_from(
            Product).where(*product_scope, Product.active.is_(True),
                           Product.category_id == "")) or 0),
        "missing_image": int(await db.scalar(select(func.count()).select_from(
            Product).where(*product_scope, Product.active.is_(True),
                           Product.image_url == "")) or 0),
        "low_stock": int((await db.scalar(select(func.count()).select_from(
            Product).where(*product_scope, Product.active.is_(True),
                           ~active_variant,
                           Product.stock <= Product.safety_stock)) or 0) +
            (await db.scalar(select(func.count()).select_from(
                ProductVariant).where(*variant_scope,
                                      ProductVariant.active.is_(True),
                                      ProductVariant.stock <=
                                      ProductVariant.safety_stock)) or 0)),
    }
    alerts = []
    if counts["active_products"] == 0:
        alerts.append({"table": "products", "severity": "critical",
                       "message": "没有可售商品，商城无法完成下单"})
    for key, message in (
        ("missing_category", "在售商品缺少分类"),
        ("missing_image", "在售商品缺少主图"),
        ("low_stock", "商品或 SKU 已达到安全库存线"),
    ):
        if counts[key]:
            alerts.append({"table": key, "severity": "warning",
                           "message": f"{message}：{counts[key]}"})
    return {"store_status": ("active" if counts["active_products"] else
                              "greenfield"),
            "counts": counts, "alerts": alerts,
            "ok": not any(a["severity"] == "critical" for a in alerts)}


def _category_public(row) -> dict:
    return {"id": row.id, "slug": row.slug, "name": row.name,
            "names": row.names or {}, "description": row.description,
            "parent_id": row.parent_id or "", "sort_order": row.sort_order,
            "active": bool(row.active), "created_at": row.created_at.isoformat()}


def _review_public(row) -> dict:
    return {"id": row.id, "product_id": row.product_id,
            "tenant_id": row.tenant_id,
            "rating": row.rating, "title": row.title, "body": row.body,
            "display_name": row.display_name or "Anonymous",
            "status": row.status, "reply": row.reply,
            "photos": row.photos or [], "created_at": row.created_at.isoformat(),
            "reviewed_by": row.reviewed_by or "",
            "reviewed_at": (row.updated_at.isoformat()
                            if row.status != "pending" and row.updated_at else None)}


async def _review_snapshot(row) -> dict:
    """Add a fail-closed purchase fact from Order's verified RPC response."""
    snapshot = _review_public(row)
    snapshot["verified_purchase"] = False
    snapshot["verification_state"] = "unverified"
    try:
        purchase = await order_client.review_item(row.order_item_id, row.user_id)
    except Exception:
        # A missing Order response is not evidence of a purchase.
        snapshot["verification_state"] = "unavailable"
        return snapshot
    if (purchase and purchase.get("verified_purchase")
            and purchase.get("order_id") == row.order_id
            and purchase.get("product_id") == row.product_id
            and purchase.get("seller_tenant_id") == row.tenant_id):
        snapshot["verified_purchase"] = True
        snapshot["verification_state"] = "verified"
    return snapshot


@router.api_route("/{path:path}", methods=["GET", "POST", "PUT", "DELETE"],
                 dependencies=[Depends(verify_internal)])
async def catalog_admin_dispatch(path: str, request: Request,
                                 db=Depends(get_db)):
    """Compatibility adapter for the former platform commerce URLs.

    This lives in Catalog, so the platform process remains a transport-only
    facade while the mutations execute against the Catalog session.
    """
    from MAPstore.backend.domain.catalog_models import Product, ProductVariant
    from MAPstore.services.shop_catalog.internal_api import (
        ProductCreateIn, ProductListIn, ProductUpdateIn, VariantCreateIn,
        VariantUpdateIn, categories as catalog_categories,
        product_create, product_delete, product_list, product_update,
        product_variants,
        variant_create, variant_delete, variant_update)
    tid = _tenant(request, "")
    parts = [p for p in path.strip("/").split("/") if p]
    method = request.method
    raw = await request.body()
    body = (await request.json() if raw and method in {"POST", "PUT"}
            and "application/json" in request.headers.get("content-type", "")
            else {})

    audit_resources = {"reviews": (ProductReview, "product_review"),
                       "content-governance": (ShopBlogPost, "shop_blog_post"),
                       "content-products": (ShopBlogPost, "shop_blog_post")}
    if method == "GET" and parts and parts[0] in audit_resources and parts[-1] == "audit":
        model, kind = audit_resources[parts[0]]
        if len(parts) == 2:
            return await legacy_audit_feed(db, CATALOG, request, entity_types=(kind,))
        if len(parts) == 3:
            row = await db.get(model, parts[1])
            tenant = request.query_params.get("tenant_id", "")
            if row is None and not tenant:
                raise HTTPException(404, "entity not found; tenant_id required for retained audits")
            return await legacy_audit_feed(db, CATALOG, request, entity_types=(kind,),
                                           entity_id=parts[1], tenant_id=row.tenant_id if row else tenant)

    if parts == ["data-health"] and method == "GET":
        return await _catalog_data_health(db, tid)
    if parts == ["data-health", "seed-baseline"] and method == "POST":
        # Compatibility endpoint: health is now evaluated from live Catalog
        # facts and no mutable baseline is created.
        return {"report": await _catalog_data_health(db, tid),
                "baseline_seeded": False, "mode": "live_snapshot"}

    # PO is Catalog-owned: it adjusts the Catalog product projection directly
    # in one owner transaction.  The platform only forwards this legacy URL;
    # it does not import these models or open this database.
    if parts[:1] == ["purchase-orders"]:
        def po_line_public(line):
            return {"id": line.id, "product_id": line.product_id,
                    "variant_id": line.variant_id or "", "qty": line.qty,
                    "received_qty": line.received_qty,
                    "unit_cost_cents": line.unit_cost_cents}

        async def po_public(po):
            lines = (await db.scalars(select(PurchaseOrderLine).where(
                PurchaseOrderLine.po_id == po.id).order_by(
                PurchaseOrderLine.created_at))).all()
            return {"id": po.id, "po_no": po.po_no, "supplier": po.supplier or "",
                    "status": po.status,
                    "expected_at": po.expected_at.isoformat() if po.expected_at else None,
                    "received_at": po.received_at.isoformat() if po.received_at else None,
                    "note": po.note or "", "lines": [po_line_public(x) for x in lines]}

        if len(parts) == 1 and method == "GET":
            rows = (await db.scalars(select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tid).order_by(
                PurchaseOrder.created_at.desc()).limit(500))).all()
            return {"purchase_orders": [await po_public(po) for po in rows]}
        if len(parts) == 1 and method == "POST":
            lines = body.get("lines") or []
            if not lines:
                raise HTTPException(422, "lines required")
            for line in lines:
                product = await db.scalar(select(Product).where(
                    Product.id == line.get("product_id"), Product.tenant_id == tid))
                if product is None:
                    raise HTTPException(400, f"product not found: {line.get('product_id')}")
                variant_id = line.get("variant_id") or ""
                if variant_id:
                    variant = await db.scalar(select(ProductVariant).where(
                        ProductVariant.id == variant_id,
                        ProductVariant.product_id == product.id,
                        ProductVariant.tenant_id == tid))
                    if variant is None:
                        raise HTTPException(400, f"variant not found: {variant_id}")
            import random
            import time
            expected = body.get("expected_at")
            try:
                expected_at = (datetime.fromisoformat(expected.replace("Z", "+00:00")).replace(tzinfo=None)
                               if expected else None)
            except ValueError as exc:
                raise HTTPException(400, "invalid expected_at") from exc
            po = PurchaseOrder(tenant_id=tid,
                po_no=f"PO-{int(time.time() * 1000)}-{random.randint(100, 999)}",
                supplier=(body.get("supplier") or "").strip(), status="draft",
                expected_at=expected_at, note=(body.get("note") or "").strip())
            db.add(po); await db.flush()
            for line in lines:
                qty = int(line.get("qty") or 0)
                if qty <= 0:
                    raise HTTPException(422, "line qty must be positive")
                db.add(PurchaseOrderLine(po_id=po.id, product_id=line["product_id"],
                    variant_id=line.get("variant_id") or "", qty=qty,
                    unit_cost_cents=int(line.get("unit_cost_cents") or 0)))
            await db.commit()
            return await po_public(po)
        if len(parts) == 3 and method == "POST":
            po = await db.scalar(select(PurchaseOrder).where(
                PurchaseOrder.id == parts[1], PurchaseOrder.tenant_id == tid))
            if po is None:
                raise HTTPException(404, "purchase order not found")
            action = parts[2]
            if action == "submit":
                if po.status != "draft":
                    raise HTTPException(400, f"cannot submit from status {po.status}")
                po.status = "ordered"; await db.commit(); return await po_public(po)
            if action == "cancel":
                if po.status not in {"draft", "ordered"}:
                    raise HTTPException(400, f"cannot cancel from status {po.status}")
                po.status = "cancelled"; await db.commit(); return await po_public(po)
            if action == "receive":
                if po.status not in {"ordered", "partial"}:
                    raise HTTPException(400, f"cannot receive from status {po.status}")
                po_lines = {row.id: row for row in (await db.scalars(select(PurchaseOrderLine).where(
                    PurchaseOrderLine.po_id == po.id))).all()}
                for item in body.get("lines") or []:
                    line = po_lines.get(item.get("line_id")); qty = int(item.get("qty") or 0)
                    if line is None or qty <= 0 or qty > line.qty - line.received_qty:
                        raise HTTPException(400, "invalid receive line")
                    line.received_qty += qty
                    model = ProductVariant if line.variant_id else Product
                    key = line.variant_id or line.product_id
                    await db.execute(update(model).where(model.id == key).values(stock=model.stock + qty))
                if all(row.received_qty >= row.qty for row in po_lines.values()):
                    po.status = "received"; po.received_at = datetime.utcnow()
                elif any(row.received_qty for row in po_lines.values()):
                    po.status = "partial"
                await db.commit(); return await po_public(po)

    if parts == ["automation", "run"] and method == "POST":
        from MAPstore.backend.platform_services import shop_automation as auto
        run_tenant = body.get("tenant_id") or tid
        runs = await auto.run_kinds(db, run_tenant, body.get("kinds") or [])
        return {"runs": [auto._run_public(row) for row in runs],
                "actions": sum(len(row.actions or []) for row in runs)}
    if parts == ["automation", "runs"] and method == "GET":
        from MAPstore.backend.platform_services import shop_automation as auto
        limit = min(max(int(request.query_params.get("limit", 100)), 1), 500)
        rows = (await db.scalars(select(OpsAutomationRun).where(
            OpsAutomationRun.tenant_id == tid).order_by(
            OpsAutomationRun.created_at.desc()).limit(limit))).all()
        total = await db.scalar(select(func.count()).select_from(
            OpsAutomationRun).where(OpsAutomationRun.tenant_id == tid))
        return {"runs": [auto._run_public(row) for row in rows],
                "total": int(total or 0)}
    if parts == ["fx-rates"] and method == "GET":
        rows = (await db.scalars(select(FxRate).order_by(FxRate.currency))).all()
        return {"rates": {
            row.currency.upper(): float(row.rate_to_usd) for row in rows}}

    if parts[:1] == ["content"]:
        def public(row):
            return {"id": row.id, "content_type": row.content_type,
                    "handle": row.handle, "titles": row.titles or {},
                    "bodies": row.bodies or {}, "image_url": row.image_url,
                    "link_url": row.link_url, "sort_order": row.sort_order,
                    "active": bool(row.active),
                    "start_at": row.start_at.isoformat() if row.start_at else None,
                    "end_at": row.end_at.isoformat() if row.end_at else None,
                    "created_at": row.created_at.isoformat(),
                    "updated_at": row.updated_at.isoformat()}

        def parse_time(value):
            if not value:
                return None
            try:
                return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(
                    tzinfo=None)
            except ValueError as exc:
                raise HTTPException(422, f"invalid datetime: {value}") from exc

        if len(parts) == 1 and method == "GET":
            stmt = select(PlatformContent).where(PlatformContent.tenant_id == tid)
            content_type = request.query_params.get("type", "")
            active = request.query_params.get("active")
            if content_type:
                stmt = stmt.where(PlatformContent.content_type == content_type)
            if active is not None:
                stmt = stmt.where(PlatformContent.active.is_(
                    active.lower() in {"1", "true", "yes"}))
            rows = (await db.scalars(stmt.order_by(
                PlatformContent.sort_order,
                PlatformContent.created_at.desc()))).all()
            return {"items": [public(row) for row in rows]}
        if len(parts) == 1 and method == "POST":
            values = dict(body)
            values["start_at"] = parse_time(values.get("start_at"))
            values["end_at"] = parse_time(values.get("end_at"))
            row = PlatformContent(tenant_id=tid, **values)
            db.add(row)
            await db.commit()
            return public(row)
        if len(parts) == 2:
            row = await db.scalar(select(PlatformContent).where(
                PlatformContent.id == parts[1], PlatformContent.tenant_id == tid))
            if row is None:
                raise HTTPException(404, "content not found")
            if method == "DELETE":
                await db.delete(row)
                await db.commit()
                return {"ok": True}
            if method == "PUT":
                for key, value in body.items():
                    if key in {"start_at", "end_at"}:
                        value = parse_time(value)
                    if hasattr(row, key):
                        setattr(row, key, value)
                await db.commit()
                return public(row)

    if parts[:1] == ["content-governance"]:
        async def governance(row: ShopBlogPost) -> dict:
            links = list((await db.scalars(select(ShopBlogProductLink).where(
                ShopBlogProductLink.tenant_id == row.tenant_id,
                ShopBlogProductLink.post_id == row.id).order_by(
                    ShopBlogProductLink.created_at, ShopBlogProductLink.id))).all())
            return {**_blog_public(row), "tenant_id": row.tenant_id,
                    "source": {"model": "ShopBlogPost",
                               "content_type": "journal_article",
                               "owner_tenant_id": row.tenant_id,
                               "author": row.author or "",
                               "created_at": row.created_at.isoformat(),
                               "updated_at": row.updated_at.isoformat()},
                    "link_refs": [_reference_public(link) for link in links],
                    "links": await _public_links(db, links, lang="en",
                                                  country=None, zone_id=None)}

        if len(parts) == 1 and method == "GET":
            page = min(max(int(request.query_params.get("page", 1)), 1), 100000)
            page_size = min(max(int(request.query_params.get("page_size", 20)), 1), 100)
            status = request.query_params.get("status", "")
            tenant = request.query_params.get("tenant_id", "")
            stmt = select(ShopBlogPost)
            count_stmt = select(func.count()).select_from(ShopBlogPost)
            if status:
                if status not in {"draft", "submitted", "published", "rejected", "withdrawn"}:
                    raise HTTPException(422, "invalid content status")
                stmt = stmt.where(ShopBlogPost.status == status)
                count_stmt = count_stmt.where(ShopBlogPost.status == status)
            if tenant:
                stmt = stmt.where(ShopBlogPost.tenant_id == tenant)
                count_stmt = count_stmt.where(ShopBlogPost.tenant_id == tenant)
            total = int(await db.scalar(count_stmt) or 0)
            offset = (page - 1) * page_size
            rows = (await db.scalars(stmt.order_by(
                ShopBlogPost.updated_at.desc(), ShopBlogPost.id.desc()).offset(offset).limit(page_size))).all()
            return {"items": [await governance(row) for row in rows],
                    "page": page, "page_size": page_size, "total": total,
                    "has_more": offset + len(rows) < total}
        if len(parts) == 2 and method == "GET":
            row = await db.scalar(select(ShopBlogPost).where(
                ShopBlogPost.id == parts[1]))
            if not row:
                raise HTTPException(404, "content not found")
            return await governance(row)
        if len(parts) == 3 and method == "POST":
            row = await db.scalar(select(ShopBlogPost).where(
                ShopBlogPost.id == parts[1]).with_for_update())
            if not row:
                raise HTTPException(404, "content not found")
            action = parts[2]
            reason = decision_text(body.get("reason"), required=True)
            before = row.status
            row.status = next_platform_content_status(row.status, action)
            target = row.status
            if target == "published":
                row.published_at = datetime.utcnow()
            record_management_event(
                db, tenant_id=row.tenant_id, entity_type="shop_blog_post", entity_id=row.id,
                action=f"content.{action}", before={"status": before},
                after={"status": target}, reason=reason)
            await db.commit()
            return {**(await governance(row)), "decision_reason": reason,
                    "previous_status": before}

    if parts[:1] == ["products"]:
        if (len(parts) == 3 and parts[2] == "zone-prices"
                and method == "GET"):
            product = await db.scalar(select(Product).where(
                Product.id == parts[1], Product.tenant_id == tid))
            if product is None:
                raise HTTPException(404, "product not found")
            rows = (await db.scalars(select(ProductZonePrice).where(
                ProductZonePrice.product_id == product.id))).all()
            return {"prices": [{
                "id": row.id, "product_id": row.product_id,
                "zone_id": row.zone_id,
                "price_cents": int(row.price_cents or 0),
                "currency": row.currency,
            } for row in rows]}
        if (len(parts) == 4 and parts[2] == "zone-prices"
                and method == "PUT"):
            product = await db.scalar(select(Product).where(
                Product.id == parts[1], Product.tenant_id == tid))
            if product is None:
                raise HTTPException(404, "product not found")
            zone = await order_client.market_zone(
                tenant_id=tid, zone_id=parts[3])
            if zone is None:
                raise HTTPException(404, "zone not found")
            try:
                price_cents = int(body.get("price_cents", 0))
            except (TypeError, ValueError) as exc:
                raise HTTPException(422, "price_cents must be an integer") from exc
            if price_cents <= 0:
                raise HTTPException(422, "price_cents must be positive")
            currency = str(body.get("currency") or zone.currency
                           or "USD").strip().upper()
            row = await db.scalar(select(ProductZonePrice).where(
                ProductZonePrice.product_id == product.id,
                ProductZonePrice.zone_id == zone.id))
            if row is None:
                row = ProductZonePrice(product_id=product.id,
                    zone_id=zone.id, price_cents=price_cents,
                    currency=currency)
                db.add(row)
            else:
                row.price_cents = price_cents
                row.currency = currency
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "zone price already exists") from exc
            return {
                "id": row.id, "product_id": row.product_id,
                "zone_id": row.zone_id,
                "price_cents": int(row.price_cents or 0),
                "currency": row.currency,
            }
        if parts == ["products", "sync-waffo"] and method == "POST":
            from MAPstore.backend.platform_services import shop_waffo_sync
            return await shop_waffo_sync.sync_waffo_products(db, tid)
        if len(parts) == 3 and parts[2] == "waffo" and method == "GET":
            from MAPstore.backend.platform_services import shop_waffo_sync
            row = await db.scalar(select(Product).where(
                Product.id == parts[1], Product.tenant_id == tid))
            if not row:
                raise HTTPException(404, "product not found")
            return await shop_waffo_sync.lookup_waffo_product(db, row)
        if len(parts) == 2 and parts[1] == "upload-image" and method == "POST":
            form = await request.form()
            upload = form.get("file")
            if upload is None or not hasattr(upload, "read"):
                raise HTTPException(422, "file is required")
            content_type = (getattr(upload, "content_type", "") or "").lower()
            if not content_type.startswith("image/"):
                raise HTTPException(415, "image file required")
            data = await upload.read()
            if not data or len(data) > 2 * 1024 * 1024:
                raise HTTPException(422, "invalid image size")
            image = ShopImage(mime=content_type,
                              size=len(data), data=data)
            db.add(image); await db.commit()
            return {"id": image.id, "url": f"/v1/shop/images/{image.id}"}
        if len(parts) == 1 and method == "GET":
            result = await product_list(ProductListIn(
                tenant_id=tid, keyword=request.query_params.get("q", ""),
                category_id=request.query_params.get("category_id", ""),
                page=int(request.query_params.get("page", 1)),
                    page_size=min(int(request.query_params.get("page_size", 200)), 100)), db)
            summaries = await _variant_stock_summaries(
                db, [row["id"] for row in result["products"]])
            product_rows = (await db.scalars(select(Product).where(
                Product.id.in_([item["id"] for item in result["products"]])))).all()
            by_id = {row.id: row for row in product_rows}
            products = [_product_public(by_id[item["id"]],
                                        summaries.get(item["id"]))
                        for item in result["products"] if item["id"] in by_id]
            return {"products": products,
                    "total": result.get("total", len(result["products"]))}
        if len(parts) == 1 and method == "POST":
            result = await product_create(ProductCreateIn(
                tenant_id=tid, product=body), db)
            return result.get("product", result)
        if len(parts) == 2 and parts[1] in {"batch", "batch-create"} and method == "POST":
            items = body.get("items", [])
            results = []
            products = []
            for item in items:
                payload = item.get("data", item)
                created_product_id = ""
                try:
                    if parts[1] == "batch" and item.get("product_id"):
                        pid = str(item["product_id"])
                        row = await db.scalar(select(Product).where(
                            Product.id == pid, Product.tenant_id == tid))
                        if row is None:
                            raise HTTPException(404, "product not found")
                        await product_update(ProductUpdateIn(
                            tenant_id=tid, product_id=pid, patch=payload), db)
                        row = await db.scalar(select(Product).where(
                            Product.id == pid, Product.tenant_id == tid))
                        public = _product_public(row)
                        products.append(public)
                        results.append({"ok": True, "product": public})
                        continue

                    created = await product_create(ProductCreateIn(
                        tenant_id=tid, product=payload), db)
                    created_product_id = created["product"]["id"]
                    variants = []
                    for variant_payload in item.get("variants", []):
                        variant = await variant_create(
                            created_product_id,
                            VariantCreateIn(tenant_id=tid, **variant_payload),
                            db)
                        variants.append(variant["variant"])
                    row = await db.scalar(select(Product).where(
                        Product.id == created_product_id,
                        Product.tenant_id == tid))
                    # Batch-create returns the SPU master record and variants
                    # separately. Lists/details may expose effective SKU
                    # inventory, but this response keeps SPU stock truthful.
                    public = _product_public(row)
                    products.append(public)
                    results.append({"ok": True, "product": public,
                                    "variants": variants})
                except (HTTPException, IntegrityError, ValidationError,
                        TypeError, ValueError) as exc:
                    await db.rollback()
                    if created_product_id:
                        await product_delete(created_product_id, tid, db=db)
                    detail = (exc.detail if isinstance(exc, HTTPException)
                              else str(exc))
                    results.append({"ok": False, "error": str(detail)})
            return {"products": products, "results": results}
        if len(parts) == 2 and method in {"GET", "PUT", "DELETE"}:
            pid = parts[1]
            row = await db.scalar(select(Product).where(
                Product.id == pid, Product.tenant_id == tid))
            if not row:
                raise HTTPException(404, "product not found")
            if method == "GET":
                summaries = await _variant_stock_summaries(db, [row.id])
                return _product_public(row, summaries.get(row.id))
            if method == "DELETE":
                await db.execute(delete(ProductVariant).where(
                    ProductVariant.product_id == pid,
                    ProductVariant.tenant_id == tid))
                await db.delete(row); await db.commit(); return {"ok": True}
            result = await product_update(ProductUpdateIn(
                tenant_id=tid, product_id=pid, patch=body), db)
            return result.get("product", result)
        if len(parts) == 3 and parts[2] == "variants":
            pid = parts[1]
            if method == "GET":
                return await product_variants(pid, tenant_id=tid,
                                              include_inactive=True, db=db)
            result = await variant_create(pid, VariantCreateIn(
                tenant_id=tid, **body), db)
            return result.get("variant", result)

    if parts[:1] == ["variants"] and len(parts) == 2:
        vid = parts[1]
        row = await db.scalar(select(ProductVariant).where(
            ProductVariant.id == vid, ProductVariant.tenant_id == tid))
        if not row:
            raise HTTPException(404, "variant not found")
        if method == "DELETE":
            await variant_delete(row.product_id, vid, tenant_id=tid, db=db)
            return {"ok": True}
        result = await variant_update(row.product_id, vid, VariantUpdateIn(
            tenant_id=tid, **body), db)
        return result.get("variant", result)

    if parts[:1] == ["categories"]:
        if len(parts) == 1 and method == "GET":
            return await catalog_categories(tid, include_inactive=True, db=db)
        if len(parts) == 1 and method == "POST":
            # Category routes are case-insensitive externally.  Normalize at
            # the Catalog owner so every caller (including platform facade)
            # gets a stable lowercase URL key.
            slug = str(body.get("slug", "")).strip().lower()
            if not slug:
                raise HTTPException(400, "category slug required")
            if await db.scalar(select(ShopCategory.id).where(
                    ShopCategory.tenant_id == tid, ShopCategory.slug == slug)):
                raise HTTPException(409, "category slug already exists")
            parent_id = str(body.get("parent_id", "") or "")
            if parent_id:
                parent = await db.scalar(select(ShopCategory).where(
                    ShopCategory.id == parent_id, ShopCategory.tenant_id == tid))
                if parent is None:
                    raise HTTPException(404, "parent category not found")
                if parent.parent_id:
                    raise HTTPException(400, "category tree supports two levels")
            row = ShopCategory(tenant_id=tid, slug=slug,
                               name=body.get("name", ""),
                               names=body.get("names", {}),
                               description=body.get("description", ""),
                               parent_id=parent_id,
                               sort_order=body.get("sort_order", 0),
                               active=body.get("active", True))
            db.add(row)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "category slug already exists") from exc
            return _category_public(row)
        if len(parts) == 2:
            row = await db.scalar(select(ShopCategory).where(
                ShopCategory.id == parts[1], ShopCategory.tenant_id == tid))
            if not row: raise HTTPException(404, "category not found")
            if method == "DELETE":
                has_child = await db.scalar(select(ShopCategory.id).where(
                    ShopCategory.tenant_id == tid,
                    ShopCategory.parent_id == row.id))
                if has_child:
                    raise HTTPException(409, "cannot delete category with children")
                active_product = await db.scalar(select(Product.id).where(
                    Product.tenant_id == tid,
                    Product.category_id == row.id,
                    Product.active.is_(True)))
                if active_product:
                    raise HTTPException(
                        409, "cannot delete category used by active products")
                # Products remain Catalog records; only their optional
                # category relation is removed. Active listings are blocked
                # above so the sellable-catalog invariant cannot be broken.
                await db.execute(update(Product).where(
                    Product.tenant_id == tid, Product.category_id == row.id
                ).values(category_id=""))
                await db.delete(row); await db.commit(); return {"ok": True}
            if "parent_id" in body:
                parent_id = str(body["parent_id"] or "")
                if parent_id == row.id:
                    raise HTTPException(400, "category cannot be its own parent")
                if parent_id:
                    parent = await db.scalar(select(ShopCategory).where(
                        ShopCategory.id == parent_id,
                        ShopCategory.tenant_id == tid))
                    if parent is None:
                        raise HTTPException(404, "parent category not found")
                    if parent.parent_id:
                        raise HTTPException(400, "category tree supports two levels")
            for key in ("slug", "name", "names", "description", "parent_id", "sort_order", "active"):
                if key in body:
                    value = body[key]
                    if key == "slug":
                        value = str(value).strip().lower()
                        if not value:
                            raise HTTPException(400, "category slug required")
                        duplicate = await db.scalar(select(ShopCategory.id).where(
                            ShopCategory.tenant_id == tid,
                            ShopCategory.slug == value,
                            ShopCategory.id != row.id))
                        if duplicate:
                            raise HTTPException(409, "category slug already exists")
                    setattr(row, key, value)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "category slug already exists") from exc
            return _category_public(row)

    if parts[:1] == ["reviews"]:
        if len(parts) == 1 and method == "GET":
            status = request.query_params.get("status") or ""
            if status and status not in {"pending", "published", "rejected"}:
                raise HTTPException(422, "unsupported review status")
            try:
                page = int(request.query_params.get("page", "1"))
                page_size = int(request.query_params.get("page_size", "20"))
            except ValueError as exc:
                raise HTTPException(422, "page and page_size must be integers") from exc
            if page < 1 or page_size < 1 or page_size > 100:
                raise HTTPException(422, "page must be >= 1 and page_size must be 1..100")
            stmt = select(ProductReview)
            count_stmt = select(func.count()).select_from(ProductReview)
            if status:
                stmt = stmt.where(ProductReview.status == status)
                count_stmt = count_stmt.where(ProductReview.status == status)
            total = int(await db.scalar(count_stmt) or 0)
            offset = (page - 1) * page_size
            rows = (await db.scalars(stmt.order_by(
                ProductReview.created_at.desc(), ProductReview.id.desc()
            ).offset(offset).limit(page_size))).all()
            return {"reviews": [await _review_snapshot(r) for r in rows],
                    "page": page, "page_size": page_size, "total": total,
                    "has_more": offset + len(rows) < total}
        if len(parts) == 2 and method == "GET":
            row = await db.scalar(select(ProductReview).where(
                ProductReview.id == parts[1]))
            if not row:
                raise HTTPException(404, "review not found")
            return await _review_snapshot(row)
        if len(parts) == 2 and method == "DELETE":
            row = await db.scalar(select(ProductReview).where(
                ProductReview.id == parts[1]))
            if not row:
                raise HTTPException(404, "review not found")
            record_management_event(
                db, tenant_id=row.tenant_id, entity_type="product_review", entity_id=row.id,
                action="platform_review.deleted", before={"status": row.status}, after={})
            await db.delete(row)
            await db.commit()
            return {"ok": True, "id": row.id}
        if len(parts) == 3 and parts[2] == "moderate" and method == "POST":
            row = await db.scalar(select(ProductReview).where(
                ProductReview.id == parts[1]))
            if not row:
                raise HTTPException(404, "review not found")
            target = str(body.get("status") or body.get("action") or "").strip()
            if target not in {"published", "rejected"}:
                raise HTTPException(422, "review status must be published or rejected")
            reason = decision_text(body.get("reason"), required=True)
            if row.status != "pending":
                raise HTTPException(409, "review has already been moderated")
            before = row.status
            row.status = target
            row.reviewed_by = management_actor(db).actor_id
            row.updated_at = datetime.utcnow()
            record_management_event(
                db, tenant_id=row.tenant_id, entity_type="product_review", entity_id=row.id,
                action="platform_review.moderated", before={"status": before},
                after={"status": target}, reason=reason)
            await db.commit()
            return {**(await _review_snapshot(row)), "ok": True,
                    "decision_reason": reason}

    if parts[:2] == ["shop", "blog"]:
        if len(parts) == 2 and method == "GET":
            rows = (await db.scalars(select(ShopBlogPost).where(
                ShopBlogPost.tenant_id == tid).order_by(ShopBlogPost.created_at.desc()))).all()
            return {"posts": [_blog_public(row) for row in rows]}
        if len(parts) == 2 and method == "POST":
            status = body.get("status", "draft")
            if status not in {"draft", "published"}:
                raise HTTPException(400, "status must be draft or published")
            row = ShopBlogPost(tenant_id=tid, **{k: body.get(k, "") for k in (
                "slug", "title", "excerpt", "body", "cover_url", "author", "tag")},
                status=status, titles=body.get("titles", {}),
                excerpts=body.get("excerpts", {}), bodies=body.get("bodies", {}),
                published_at=datetime.utcnow() if status == "published" else None)
            db.add(row)
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "blog slug already exists") from exc
            return _blog_public(row)
        if len(parts) == 3:
            row = await db.scalar(select(ShopBlogPost).where(
                ShopBlogPost.id == parts[2], ShopBlogPost.tenant_id == tid))
            if not row: raise HTTPException(404, "post not found")
            if method == "DELETE":
                await db.delete(row)
            else:
                status = body.get("status", row.status)
                if status not in {"draft", "published"}:
                    raise HTTPException(400, "status must be draft or published")
                for key in ("slug", "title", "excerpt", "body", "cover_url",
                            "author", "tag", "titles", "excerpts", "bodies",
                            "status"):
                    if key in body:
                        setattr(row, key, body[key])
                if status == "published" and row.published_at is None:
                    row.published_at = datetime.utcnow()
            try:
                await db.commit()
            except IntegrityError as exc:
                await db.rollback()
                raise HTTPException(409, "blog slug already exists") from exc
            return {"ok": True} if method == "DELETE" else _blog_public(row)

    if parts[:2] == ["shop", "newsletter"] and method == "GET":
        rows = (await db.scalars(select(ShopNewsletterSubscriber).where(
            ShopNewsletterSubscriber.tenant_id == tid).order_by(
                ShopNewsletterSubscriber.created_at.desc()))).all()
        subscribers = [{"id": r.id, "email": r.email, "lang": r.lang,
                        "status": r.status, "created_at": r.created_at.isoformat()}
                       for r in rows]
        return {"total": len(subscribers), "subscribers": subscribers}
    if parts[:2] == ["shop", "referrals"] and method == "GET":
        rows = (await db.scalars(select(ShopReferral).where(
            ShopReferral.tenant_id == tid).order_by(ShopReferral.created_at.desc()))).all()
        referrals = [{"id": r.id, "email": r.email,
                      "friend_email": r.friend_email, "code": r.code,
                      "status": r.status, "created_at": r.created_at.isoformat()}
                     for r in rows]
        return {"total": len(referrals), "referrals": referrals}

    if parts == ["inventory"] and method == "GET":
        """SKU-level inventory owned and serialized by Catalog."""
        sku_level = request.query_params.get("sku_level", "1") != "0"
        products = (await db.scalars(select(Product).where(
            Product.tenant_id == tid).order_by(Product.name))).all()
        variants = (await db.scalars(select(ProductVariant).where(
            ProductVariant.tenant_id == tid,
            ProductVariant.active.is_(True)))).all()
        by_product: dict[str, list[ProductVariant]] = {}
        for variant in variants:
            by_product.setdefault(variant.product_id, []).append(variant)
        items = []
        for product in products:
            product_variants = by_product.get(product.id, [])
            if sku_level and product_variants:
                for variant in product_variants:
                    items.append({
                        "product_id": product.id,
                        "product_name": product.name,
                        "variant_id": variant.id,
                        "sku": variant.sku,
                        "options": variant.options or {},
                        "price_cents": variant.price_cents
                        or product.price_cents,
                        "currency": product.currency,
                        "stock": int(variant.stock or 0),
                        "safety_stock": int(variant.safety_stock or 0),
                        "low_stock": variant.stock <= variant.safety_stock,
                        "level": "sku",
                    })
                continue
            stock = (sum(int(variant.stock or 0)
                         for variant in product_variants)
                     if product_variants else int(product.stock or 0))
            items.append({
                "product_id": product.id,
                "product_name": product.name,
                "variant_id": None,
                "sku": "",
                "options": {},
                "price_cents": product.price_cents,
                "currency": product.currency,
                "stock": stock,
                "safety_stock": int(product.safety_stock or 0),
                "low_stock": (any(
                    variant.stock <= variant.safety_stock
                    for variant in product_variants)
                    if product_variants
                    else stock <= product.safety_stock),
                "level": "product",
            })
        return {
            "items": items,
            "sku_count": sum(item["level"] == "sku" for item in items),
            "low_stock_count": sum(item["low_stock"] for item in items),
        }

    raise HTTPException(404, "catalog admin route not found")
