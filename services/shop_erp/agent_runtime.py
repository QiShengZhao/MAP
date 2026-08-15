"""ERP Agent 运行时：计划、工具动作、审批和结果均可追踪。"""
import hashlib
import json
import time
from datetime import datetime

from sqlalchemy import select

from app.domain.erp_models import (
    ErpAgentAction, ErpAgentApproval, ErpAgentMemory, ErpAgentRun,
    ErpProductExtra,
    ErpSourceSnapshot, ErpSupplierOffer, ErpSupplierOfferPrice,
)
from app.domain.models import Product, ProductVariant
from services.shop_erp.agent_tools import get_tool, safe_plan
from services.shop_erp.agent_executor import execute_tool
from services.shop_erp.audit import record_audit
from services.shop_erp import erp_ai
from services.shop_erp.events import (enqueue_event,
                                       enqueue_price_changed)
from services.shop_erp.source_adapters import get_source_adapter


def _now() -> datetime:
    return datetime.utcnow()


def _hash_payload(payload: dict) -> str:
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                     separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _action(db, auth, run_id: str, name: str, *, status: str,
            input_json: dict, output_json: dict | None = None):
    spec = get_tool(name)
    action = ErpAgentAction(
        tenant_id=auth.tenant_id, run_id=run_id, tool_name=name,
        risk_level=spec.risk, status=status,
        requires_approval=spec.requires_approval,
        idempotency_key=f"{run_id}:{name}", input_json=input_json,
        output_json=output_json or {}, started_at=_now(),
        completed_at=_now() if status == "succeeded" else None)
    db.add(action)
    return action


def _normalize(payload: dict, channel: str) -> dict:
    payload = get_source_adapter(channel).normalize(payload)
    variants = []
    for index, raw in enumerate(payload.get("variants") or []):
        sku = str(raw.get("sku") or raw.get("external_sku") or
                  f"SOURCE-{index + 1}").strip()
        variants.append({
            "sku": sku,
            "options": raw.get("options") or {},
            "price_cents": int(raw.get("price_cents") or 0),
            "stock": 0,
            "safety_stock": int(raw.get("safety_stock") or 5),
            "weight_g": int(raw.get("weight_g") or 0),
        })
    return {
        "name": str(payload.get("title") or payload.get("name") or "").strip(),
        "description": str(payload.get("description") or "").strip(),
        "currency": str(payload.get("currency") or "USD").upper(),
        "price_cents": int(payload.get("price_cents") or 0),
        "supplier_cost_cents": int(payload.get("supplier_cost_cents") or 0),
        "shipping_cost_cents": int(payload.get("shipping_cost_cents") or 0),
        "tax_cost_cents": int(payload.get("tax_cost_cents") or 0),
        "fx_rate_to_usd": float(payload.get("fx_rate_to_usd") or 1),
        "quality_score": float(payload.get("quality_score") or 0),
        "moq": max(1, int(payload.get("moq") or 1)),
        "lead_time_days": max(0, int(payload.get("lead_time_days") or 0)),
        "available_qty": max(0, int(payload.get("available_qty") or 0)),
        "category_id": str(payload.get("category_id") or ""),
        "images": [str(x) for x in (payload.get("images") or []) if x],
        "certifications": payload.get("certifications") or [],
        "battery": bool(payload.get("battery", False)),
        "variants": variants,
    }


def _checks(normalized: dict) -> dict:
    warnings: list[str] = []
    certifications = normalized["certifications"]
    if normalized["battery"] and not certifications:
        warnings.append("battery product has no certifications")
    cost = normalized["supplier_cost_cents"] + normalized["shipping_cost_cents"]
    price = normalized["price_cents"]
    margin = ((price - cost) / price) if price > 0 else 0
    if price <= 0:
        warnings.append("price_cents must be positive")
    if cost > 0 and margin < 0.25:
        warnings.append("estimated gross margin is below 25%")
    return {"warnings": warnings, "risk": "high" if warnings else "low",
            "estimated_margin": round(margin, 4)}


async def start_source_import(db, auth, payload: dict,
                              existing_run_id: str = "") -> dict:
    started_clock = time.perf_counter()
    channel = str(payload.get("source_channel") or "unknown").strip().lower()
    external_id = str(payload.get("external_product_id") or "").strip()
    if not channel or not external_id:
        raise ValueError("source_channel and external_product_id are required")
    snapshot_hash = _hash_payload(payload)
    idempotency = str(payload.get("idempotency_key") or
                      f"source-import:{channel}:{external_id}:{snapshot_hash}")
    existing = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == auth.tenant_id,
        ErpAgentRun.idempotency_key == idempotency))
    if existing:
        if existing.status != "queued" or existing.id != existing_run_id:
            return {"run_id": existing.id, "status": existing.status,
                    **(existing.output_json or {})}
        run = existing
        run.status = "running"
        run.started_at = _now()
    else:
        run = ErpAgentRun(
            tenant_id=auth.tenant_id, agent_type="source_import",
            status="running", intent="Import and prepare a supplier product",
            idempotency_key=idempotency, requested_by=auth.user_id,
            input_json=payload, started_at=_now())
        db.add(run)
        await db.flush()
    try:
        normalized = _normalize(payload, channel)
    except ValueError:
        run.status = "failed"
        run.error = f"unsupported source channel: {channel}"
        await db.commit()
        raise
    checks = _checks(normalized)
    memories = (await db.scalars(select(ErpAgentMemory).where(
        ErpAgentMemory.tenant_id == auth.tenant_id,
        ErpAgentMemory.agent_type == "source_import",
        ErpAgentMemory.scope_key == channel)
        .order_by(ErpAgentMemory.importance.desc(),
                  ErpAgentMemory.created_at.desc()).limit(10))).all()
    memory_payload = [m.content_json for m in memories]
    model_plan = await erp_ai.plan_source_import(
        auth.tenant_id, db, normalized, checks, memory=memory_payload)
    plan = safe_plan(model_plan)
    await execute_tool(
        db, auth, run.id, "source.snapshot.capture",
        {"source_channel": channel, "external_product_id": external_id},
        lambda _: {"snapshot_hash": snapshot_hash})
    normalized = await execute_tool(
        db, auth, run.id, "product.normalize", payload,
        lambda _: _normalize(payload, channel))
    checks = await execute_tool(
        db, auth, run.id, "compliance.check", normalized,
        lambda _: _checks(normalized))
    await execute_tool(
        db, auth, run.id, "pricing.calculate", normalized,
        lambda _: {"margin": checks["estimated_margin"],
                    "warnings": checks["warnings"]})

    previous_snapshot = await db.scalar(select(ErpSourceSnapshot).where(
        ErpSourceSnapshot.tenant_id == auth.tenant_id,
        ErpSourceSnapshot.source_channel == channel,
        ErpSourceSnapshot.external_product_id == external_id)
        .order_by(ErpSourceSnapshot.captured_at.desc()))
    product = None
    operation = "created"
    if previous_snapshot and previous_snapshot.product_id:
        product = await db.scalar(select(Product).where(
            Product.tenant_id == auth.tenant_id,
            Product.id == previous_snapshot.product_id))
        if product:
            operation = "updated" if not product.active else "proposed_update"
            if operation == "updated":
                product.name = normalized["name"] or external_id
                product.description = normalized["description"]
                # Agent 自动改价比人工改价更需要留痕（B8-5）：没人记得
                # 它什么时候动过谁的价，出了纠纷只能靠猜。
                await enqueue_price_changed(
                    db, tenant_id=auth.tenant_id, product_id=product.id,
                    old_cents=product.price_cents,
                    new_cents=normalized["price_cents"],
                    currency=normalized["currency"], source="agent_import")
                product.price_cents = normalized["price_cents"]
                product.currency = normalized["currency"]
                product.category_id = normalized["category_id"]
                product.image_url = (normalized["images"][0]
                                     if normalized["images"] else product.image_url)
    if product is None:
        product = Product(
            tenant_id=auth.tenant_id, name=normalized["name"] or external_id,
            description=normalized["description"],
            price_cents=normalized["price_cents"], currency=normalized["currency"],
            category_id=normalized["category_id"], image_url=(
                normalized["images"][0] if normalized["images"] else ""),
            stock=0, active=False)
        from services.shop_catalog.api import allocate_product_slug
        product.slug = await allocate_product_slug(
            db, auth.tenant_id, product.name)
        db.add(product)
    await db.flush()
    extra = await db.scalar(select(ErpProductExtra).where(
        ErpProductExtra.tenant_id == auth.tenant_id,
        ErpProductExtra.product_id == product.id))
    if extra is None:
        extra = ErpProductExtra(tenant_id=auth.tenant_id,
                                product_id=product.id)
        db.add(extra)
    if operation != "proposed_update":
        extra.source_channel = channel
        extra.source_url = str(payload.get("source_url") or "")
        extra.purchase_price_cents = normalized["supplier_cost_cents"]
        extra.tags = ["agent-import", channel]
    variant_rows = []
    existing_variants = {}
    if operation in ("updated", "proposed_update"):
        existing_variants = {v.sku: v for v in (await db.scalars(
            select(ProductVariant).where(
                ProductVariant.tenant_id == auth.tenant_id,
                ProductVariant.product_id == product.id))).all()}
    for variant in normalized["variants"]:
        row = existing_variants.get(variant["sku"])
        if row is None and operation == "proposed_update":
            variant_rows.append(None)
            continue
        if row is None:
            row = ProductVariant(tenant_id=auth.tenant_id,
                                 product_id=product.id, **variant)
            db.add(row)
        else:
            for key, value in variant.items():
                setattr(row, key, value)
        variant_rows.append(row)
    await db.flush()
    offer_inputs = list(zip(normalized["variants"], variant_rows)) or [
        ({"sku": ""}, None)]
    offer_ids = []
    changed_offers = []
    for variant, variant_row in offer_inputs:
        external_sku = str(variant.get("external_sku") or
                           variant.get("sku") or "")
        offer_id = str(payload.get("offer_id") or external_id)
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == auth.tenant_id,
            ErpSupplierOffer.source_channel == channel,
            ErpSupplierOffer.external_product_id == external_id,
            ErpSupplierOffer.offer_id == offer_id,
            ErpSupplierOffer.external_sku == external_sku))
        cost = int(variant.get("supplier_cost_cents") or
                   normalized["supplier_cost_cents"] or
                   variant.get("price_cents") or 0)
        previous_landed = None
        previous_currency = normalized["currency"]
        if offer is None:
            offer = ErpSupplierOffer(
                tenant_id=auth.tenant_id, source_channel=channel,
                external_product_id=external_id, offer_id=offer_id,
                external_sku=external_sku)
            db.add(offer)
        else:
            previous_landed = offer.landed_cost_cents
            previous_currency = offer.currency
        offer.seller_id = str(payload.get("seller_id") or "")
        offer.product_id = product.id
        offer.variant_id = variant_row.id if variant_row else ""
        offer.title = normalized["name"]
        offer.unit_cost_cents = cost
        offer.shipping_cost_cents = normalized["shipping_cost_cents"]
        offer.tax_cost_cents = normalized["tax_cost_cents"]
        offer.landed_cost_cents = (cost + offer.shipping_cost_cents
                                   + offer.tax_cost_cents)
        offer.fx_rate_to_usd = normalized["fx_rate_to_usd"]
        offer.currency = normalized["currency"]
        offer.moq = normalized["moq"]
        offer.lead_time_days = normalized["lead_time_days"]
        offer.available_qty = normalized["available_qty"]
        offer.quality_score = normalized["quality_score"]
        offer.source_url = str(payload.get("source_url") or "")
        offer.payload = payload
        await db.flush()
        price_hash = _hash_payload({"cost": cost,
                                    "currency": normalized["currency"]})
        last_price = await db.scalar(select(ErpSupplierOfferPrice).where(
            ErpSupplierOfferPrice.tenant_id == auth.tenant_id,
            ErpSupplierOfferPrice.offer_id == offer.id)
            .order_by(ErpSupplierOfferPrice.captured_at.desc()))
        if not last_price or last_price.source_hash != price_hash:
            db.add(ErpSupplierOfferPrice(
                tenant_id=auth.tenant_id, offer_id=offer.id,
                unit_cost_cents=cost, currency=normalized["currency"],
                source_hash=price_hash))
        offer_ids.append(offer.id)
        if (previous_landed is not None and
                (previous_landed != offer.landed_cost_cents or
                 previous_currency != offer.currency)):
            changed_offers.append({
                "offer_id": offer.id, "product_id": product.id,
                "source_channel": channel,
                "old_landed_cost_cents": previous_landed,
                "new_landed_cost_cents": offer.landed_cost_cents,
                "currency": offer.currency})
    _action(db, auth, run.id, "product.create_draft", status="succeeded",
            input_json=normalized,
            output_json={"product_id": product.id, "active": False,
                         "operation": operation})
    publish_action = _action(
        db, auth, run.id, "listing.publish", status="proposed",
        input_json={"product_id": product.id, "channel": "self"})
    await db.flush()
    db.add(ErpAgentApproval(
        tenant_id=auth.tenant_id, run_id=run.id, action_id=publish_action.id,
        status="pending", requested_by=auth.user_id))
    snapshot = ErpSourceSnapshot(
        tenant_id=auth.tenant_id, source_channel=channel,
        external_product_id=external_id,
        offer_id=str(payload.get("offer_id") or ""),
        seller_id=str(payload.get("seller_id") or ""),
        source_url=str(payload.get("source_url") or ""),
        snapshot_hash=snapshot_hash, payload=payload,
        status="normalized", product_id=product.id)
    db.add(snapshot)
    await db.flush()
    run.status = "awaiting_approval"
    planner_meta = ((model_plan or {}).get("_meta", {})
                    if isinstance(model_plan, dict) else {})
    run.planner_meta = planner_meta
    run.planner_used = bool(planner_meta and not planner_meta.get("fallback"))
    run.fallback_used = not run.planner_used
    run.duration_ms = int((time.perf_counter() - started_clock) * 1000)
    run.plan_json = {**plan,
                     "approval_action_id": publish_action.id}
    run.output_json = {"product_id": product.id, "snapshot_id": snapshot.id,
                       "operation": operation,
                       "offer_ids": offer_ids,
                       "warnings": checks["warnings"],
                       "estimated_margin": checks["estimated_margin"]}
    db.add(ErpAgentMemory(
        tenant_id=auth.tenant_id, agent_type="source_import",
        scope_key=channel, memory_type="source_observation", importance=2,
        content_json={"external_product_id": external_id,
                      "seller_id": str(payload.get("seller_id") or ""),
                      "margin": checks["estimated_margin"],
                      "warnings": checks["warnings"],
                      "supplier_cost_cents": normalized["supplier_cost_cents"],
                      "moq": normalized["moq"],
                      "lead_time_days": normalized["lead_time_days"]}))
    record_audit(db, auth, action=f"agent.source_import.{operation}",
                 entity_type="agent_run", entity_id=run.id,
                 after=run.output_json)
    await enqueue_event(
        db, tenant_id=auth.tenant_id, event_type="agent.source_import.created",
        idempotency_key=f"agent-run:{run.id}:created",
        aggregate_type="agent_run", aggregate_id=run.id,
        payload=run.output_json)
    for changed in changed_offers:
        await enqueue_event(
            db, tenant_id=auth.tenant_id,
            event_type="supplier.offer.changed",
            idempotency_key=f"supplier-offer:{changed['offer_id']}:snapshot:{snapshot.id}",
            aggregate_type="supplier_offer", aggregate_id=changed["offer_id"],
            payload=changed)
    await db.commit()
    return {"run_id": run.id, "status": run.status, **run.output_json}


async def apply_source_update(db, auth, run: ErpAgentRun) -> dict:
    """审批后把 proposed_update 的源数据应用到现有主档。"""
    product_id = (run.output_json or {}).get("product_id", "")
    product = await db.scalar(select(Product).where(
        Product.tenant_id == auth.tenant_id, Product.id == product_id))
    if not product:
        raise ValueError("agent target product not found")
    channel = str((run.input_json or {}).get("source_channel") or "unknown")
    normalized = _normalize(run.input_json or {}, channel)
    product.name = normalized["name"] or product.name
    product.description = normalized["description"]
    await enqueue_price_changed(
        db, tenant_id=auth.tenant_id, product_id=product.id,
        old_cents=product.price_cents, new_cents=normalized["price_cents"],
        currency=normalized["currency"], source="agent_update")
    product.price_cents = normalized["price_cents"]
    product.currency = normalized["currency"]
    if normalized["images"]:
        product.image_url = normalized["images"][0]
    extra = await db.scalar(select(ErpProductExtra).where(
        ErpProductExtra.tenant_id == auth.tenant_id,
        ErpProductExtra.product_id == product.id))
    if extra:
        extra.purchase_price_cents = normalized["supplier_cost_cents"]
        extra.source_url = str((run.input_json or {}).get("source_url") or "")
    existing = {v.sku: v for v in (await db.scalars(select(ProductVariant).where(
        ProductVariant.tenant_id == auth.tenant_id,
        ProductVariant.product_id == product.id))).all()}
    for variant in normalized["variants"]:
        row = existing.get(variant["sku"])
        if row:
            row.options = variant["options"]
            await enqueue_price_changed(
                db, tenant_id=auth.tenant_id, product_id=product.id,
                variant_id=row.id, old_cents=row.price_cents,
                new_cents=variant["price_cents"], source="agent_update")
            row.price_cents = variant["price_cents"]
            row.weight_g = variant["weight_g"]
    await db.flush()
    return {"product_id": product.id, "updated_variants": len(normalized["variants"])}
