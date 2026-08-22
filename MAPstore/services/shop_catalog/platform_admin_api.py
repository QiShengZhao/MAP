"""Platform-admin RPCs whose data is owned by Catalog."""
from __future__ import annotations

from datetime import datetime, timedelta

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from sqlalchemy import delete, func, select, update
from sqlalchemy.exc import IntegrityError

from app.config import settings
from MAPstore.backend.domain.catalog_models import (OpsAutomationRun,
    PlatformContent, Product, ProductVariant, ShopCategory, ProductReview,
    ShopBlogPost, ShopNewsletterSubscriber, ShopReferral, ShopImage,
    PurchaseOrder, PurchaseOrderLine)
from app.infra.db import get_db_for
from app.infra.db_bindings import CATALOG


router = APIRouter(prefix="/internal/platform-admin", tags=["internal-platform-admin"])
get_db = get_db_for(CATALOG)


def verify_internal(x_internal_token: str = Header(...)) -> None:
    if x_internal_token != settings.INTERNAL_TOKEN:
        raise HTTPException(403, "forbidden")


@router.get("/overview", dependencies=[Depends(verify_internal)])
async def catalog_overview(tenant_id: str = "", by_tenant: int = 0,
                           db=Depends(get_db)):
    today = datetime.utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    day0 = today - timedelta(days=6)
    product_filter = [Product.active.is_(True),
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
        rows = (await db.execute(select(Product.tenant_id, func.count())
                .where(Product.active.is_(True),
                       Product.stock <= Product.safety_stock)
                .group_by(Product.tenant_id))).all()
        result["by_tenant"] = {tid: int(count or 0) for tid, count in rows}
    return result


def _tenant(request: Request, fallback: str) -> str:
    return request.headers.get("x-platform-tenant-id") or fallback


def _product_public(row) -> dict:
    return {"id": row.id, "slug": row.slug or row.id, "name": row.name,
            "description": row.description, "image_url": row.image_url,
            "price_cents": row.price_cents, "currency": row.currency,
            "stock": row.stock, "safety_stock": row.safety_stock,
            "weight_g": row.weight_g, "option_names": row.option_names or [],
            "category_id": row.category_id or "", "zone_id": row.zone_id,
            "active": row.active, "compliance_required": row.compliance_required,
            "battery": row.battery, "certifications": row.certifications or [],
            "payment_provider": row.payment_provider,
            "waffo_product_id": row.waffo_product_id,
            "names": row.names or {}, "descriptions": row.descriptions or {},
            "compare_at_price_cents": row.compare_at_price_cents or 0,
            "tags": row.tags or [], "created_at": row.created_at.isoformat()}


def _category_public(row) -> dict:
    return {"id": row.id, "slug": row.slug, "name": row.name,
            "names": row.names or {}, "description": row.description,
            "parent_id": row.parent_id or "", "sort_order": row.sort_order,
            "active": bool(row.active), "created_at": row.created_at.isoformat()}


def _review_public(row) -> dict:
    return {"id": row.id, "product_id": row.product_id,
            "rating": row.rating, "title": row.title, "body": row.body,
            "display_name": row.display_name or "Anonymous",
            "status": row.status, "reply": row.reply,
            "photos": row.photos or [], "created_at": row.created_at.isoformat()}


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
        product_create, product_list, product_update, product_variants,
        variant_create, variant_delete, variant_update)
    tid = _tenant(request, "")
    parts = [p for p in path.strip("/").split("/") if p]
    method = request.method
    raw = await request.body()
    body = (await request.json() if raw and method in {"POST", "PUT"}
            and "application/json" in request.headers.get("content-type", "")
            else {})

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
        return {"runs": len(runs),
                "actions": sum(len(row.actions or []) for row in runs)}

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

    if parts[:1] == ["products"]:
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
            return {"products": result["products"],
                    "total": result.get("total", len(result["products"]))}
        if len(parts) == 1 and method == "POST":
            result = await product_create(ProductCreateIn(
                tenant_id=tid, product=body), db)
            return result.get("product", result)
        if len(parts) == 2 and parts[1] in {"batch", "batch-create"} and method == "POST":
            items = body.get("items", [])
            out = []
            for item in items:
                payload = item.get("data", item)
                if parts[1] == "batch" and item.get("product_id"):
                    row = await db.scalar(select(Product).where(
                        Product.id == item["product_id"], Product.tenant_id == tid))
                    if row:
                        for key, value in payload.items():
                            if hasattr(row, key):
                                setattr(row, key, value)
                        out.append(_product_public(row))
                else:
                    result = await product_create(ProductCreateIn(
                        tenant_id=tid, product=payload), db)
                    out.append(result.get("product", result))
            await db.commit()
            return {"products": out, "results": out}
        if len(parts) == 2 and method in {"GET", "PUT", "DELETE"}:
            pid = parts[1]
            row = await db.scalar(select(Product).where(
                Product.id == pid, Product.tenant_id == tid))
            if not row:
                raise HTTPException(404, "product not found")
            if method == "GET":
                return _product_public(row)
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
                # Products remain Catalog records; only their optional
                # category relation is removed.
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
        if method == "GET":
            stmt = select(ProductReview)
            status = request.query_params.get("status")
            if status: stmt = stmt.where(ProductReview.status == status)
            rows = (await db.scalars(stmt.order_by(ProductReview.created_at.desc()).limit(200))).all()
            return {"reviews": [_review_public(r) for r in rows]}
        if len(parts) in {2, 3} and (len(parts) == 2 or parts[2] == "moderate"):
            row = await db.scalar(select(ProductReview).where(
                ProductReview.id == parts[1]))
            if not row: raise HTTPException(404, "review not found")
            if method == "DELETE": await db.delete(row)
            else:
                row.status = body.get("status", body.get("action", row.status))
                row.reply = body.get("reply", row.reply)
            await db.commit()
            return {"ok": True, "id": row.id, "status": row.status,
                    "reply": row.reply}

    if parts[:2] == ["shop", "blog"]:
        if len(parts) == 2 and method == "GET":
            rows = (await db.scalars(select(ShopBlogPost).where(
                ShopBlogPost.tenant_id == tid).order_by(ShopBlogPost.created_at.desc()))).all()
            return {"posts": [{"id": r.id, "slug": r.slug, "title": r.title,
                               "excerpt": r.excerpt, "body": r.body, "status": r.status,
                               "cover_url": r.cover_url, "author": r.author,
                               "tag": r.tag, "created_at": r.created_at.isoformat()} for r in rows]}
        if len(parts) == 2 and method == "POST":
            row = ShopBlogPost(tenant_id=tid, **{k: body.get(k, "") for k in (
                "slug", "title", "excerpt", "body", "cover_url", "author", "tag")},
                status=body.get("status", "draft"), titles=body.get("titles", {}),
                excerpts=body.get("excerpts", {}), bodies=body.get("bodies", {}))
            db.add(row); await db.commit(); return {"id": row.id}
        if len(parts) == 3:
            row = await db.scalar(select(ShopBlogPost).where(
                ShopBlogPost.id == parts[2], ShopBlogPost.tenant_id == tid))
            if not row: raise HTTPException(404, "post not found")
            if method == "DELETE": await db.delete(row)
            else:
                for key, value in body.items():
                    if hasattr(row, key): setattr(row, key, value)
            await db.commit(); return {"ok": True}

    if parts[:2] == ["shop", "newsletter"] and method == "GET":
        rows = (await db.scalars(select(ShopNewsletterSubscriber).where(
            ShopNewsletterSubscriber.tenant_id == tid).order_by(
                ShopNewsletterSubscriber.created_at.desc()))).all()
        return {"subscribers": [{"id": r.id, "email": r.email, "lang": r.lang,
                                 "status": r.status, "created_at": r.created_at.isoformat()} for r in rows]}
    if parts[:2] == ["shop", "referrals"] and method == "GET":
        rows = (await db.scalars(select(ShopReferral).where(
            ShopReferral.tenant_id == tid).order_by(ShopReferral.created_at.desc()))).all()
        return {"referrals": [{"id": r.id, "email": r.email,
                               "friend_email": r.friend_email, "code": r.code,
                               "status": r.status, "created_at": r.created_at.isoformat()} for r in rows]}

    raise HTTPException(404, "catalog admin route not found")
