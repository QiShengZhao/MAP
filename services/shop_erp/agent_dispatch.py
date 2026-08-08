"""ERP 领域事件到 Agent 任务的受控分发。"""
from datetime import datetime

from sqlalchemy import select

from app.domain.erp_models import (
    ErpAgentAction, ErpAgentApproval, ErpAgentRun, ErpReplenishmentPlan,
)
from app.domain.models import Product, ProductVariant
from services.shop_erp.agent_tools import get_tool


def _now() -> datetime:
    return datetime.utcnow()


async def dispatch_event(db, event) -> str | None:
    """处理可自动观察的事件，返回创建的 Agent Run ID。"""
    if event.event_type == "agent.source_import.requested":
        payload = event.payload or {}
        run_id = str(payload.get("run_id") or "")
        run = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.id == run_id,
            ErpAgentRun.status == "queued"))
        if not run:
            return run_id or None
        from app.api.deps import AuthContext
        from services.shop_erp.agent_runtime import start_source_import
        auth = AuthContext(user_id=run.requested_by,
                           tenant_id=event.tenant_id, role="system")
        await start_source_import(db, auth, run.input_json,
                                  existing_run_id=run.id)
        return run.id
    if event.event_type == "order.paid":
        payload = event.payload or {}
        order_id = str(payload.get("order_id") or "")
        if not order_id:
            return None
        key = f"order-fulfillment:{order_id}:paid"
        existing = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.idempotency_key == key))
        if existing:
            return existing.id
        run = ErpAgentRun(
            tenant_id=event.tenant_id, agent_type="order_fulfillment_monitor",
            status="completed", intent="Prepare fulfillment recommendation for paid order",
            idempotency_key=key, requested_by="system:order-agent",
            input_json=payload,
            plan_json={"steps": ["fulfillment.prepare"]},
            output_json={"order_id": order_id, "order_no": payload.get("order_no"),
                         "recommendation": "ready_for_batch_fulfillment",
                         "revived": bool(payload.get("revived"))},
            started_at=_now(), completed_at=_now())
        db.add(run)
        await db.flush()
        spec = get_tool("fulfillment.prepare")
        db.add(ErpAgentAction(
            tenant_id=event.tenant_id, run_id=run.id, tool_name=spec.name,
            risk_level=spec.risk, status="succeeded",
            requires_approval=False, idempotency_key=f"{run.id}:{spec.name}",
            input_json=payload, output_json=run.output_json,
            started_at=_now(), completed_at=_now()))
        return run.id
    if event.event_type == "fulfillment.failed":
        payload = event.payload or {}
        batch_id = str(payload.get("batch_id") or "")
        if not batch_id:
            return None
        key = f"fulfillment-exception:{batch_id}"
        existing = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.idempotency_key == key))
        if existing:
            return existing.id
        run = ErpAgentRun(
            tenant_id=event.tenant_id, agent_type="fulfillment_exception",
            status="awaiting_approval",
            intent="Analyze failed fulfillment and prepare a safe recovery plan",
            idempotency_key=key, requested_by="system:fulfillment-agent",
            input_json=payload,
            plan_json={"steps": ["fulfillment.recover", "inventory.get_available"]},
            output_json={"batch_id": batch_id,
                         "recommendation": "review stock, then retry shipment",
                         "error": payload.get("error", "")},
            started_at=_now())
        db.add(run)
        await db.flush()
        spec = get_tool("fulfillment.recover")
        action = ErpAgentAction(
            tenant_id=event.tenant_id, run_id=run.id, tool_name=spec.name,
            risk_level=spec.risk, status="proposed",
            requires_approval=True, idempotency_key=f"{run.id}:{spec.name}",
            input_json=payload, output_json={}, started_at=_now())
        db.add(action)
        await db.flush()
        db.add(ErpAgentApproval(
            tenant_id=event.tenant_id, run_id=run.id, action_id=action.id,
            status="pending", requested_by="system:fulfillment-agent"))
        run.plan_json["approval_action_id"] = action.id
        return run.id
    if event.event_type == "supplier.offer.changed":
        payload = event.payload or {}
        product_id = str(payload.get("product_id") or "")
        if not product_id:
            return None
        key = f"supplier-price-monitor:{payload.get('offer_id')}:{payload.get('new_landed_cost_cents')}"
        existing = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.idempotency_key == key))
        if existing:
            return existing.id
        product = await db.scalar(select(Product).where(
            Product.tenant_id == event.tenant_id, Product.id == product_id))
        if not product:
            return None
        old_cost = float(payload.get("old_landed_cost_cents") or 0)
        new_cost = float(payload.get("new_landed_cost_cents") or 0)
        margin = ((product.price_cents - new_cost) / product.price_cents
                  if product.price_cents else 0)
        run = ErpAgentRun(
            tenant_id=event.tenant_id, agent_type="supplier_price_monitor",
            status="completed", intent="Recheck Shop margin after supplier price change",
            idempotency_key=key, requested_by="system:pricing-agent",
            input_json=payload, output_json={
                "product_id": product_id, "old_cost": old_cost,
                "new_cost": new_cost, "margin": round(margin, 4),
                "risk": "high" if margin < 0.25 else "low",
                "recommendation": ("review Shop price" if margin < 0.25
                                    else "no action")},
            started_at=_now(), completed_at=_now())
        db.add(run)
        await db.flush()
        action = get_tool("pricing.recheck")
        db.add(ErpAgentAction(
            tenant_id=event.tenant_id, run_id=run.id,
            tool_name=action.name, risk_level=action.risk,
            status="succeeded", requires_approval=False,
            idempotency_key=f"{run.id}:pricing.recheck",
            input_json=payload, output_json=run.output_json,
            started_at=_now(), completed_at=_now()))
        return run.id
    if event.event_type.startswith("purchase_order."):
        payload = event.payload or {}
        po_id = str(payload.get("po_id") or "")
        if not po_id:
            return None
        milestone = event.event_type.split(".", 1)[1]
        status_map = {"issued": "awaiting_confirmation",
                      "confirmed": "tracking",
                      "cancelled": "completed",
                      "received": "completed"}
        now = _now()
        key = f"purchase-order-track:{po_id}"
        run = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.idempotency_key == key))
        if run is None:
            run = ErpAgentRun(
                tenant_id=event.tenant_id, agent_type="purchase_order_monitor",
                status=status_map.get(milestone, "tracking"),
                intent="Track purchase order execution milestones",
                idempotency_key=key, requested_by="system:purchase-agent",
                input_json=payload, plan_json={"steps": ["purchase.track"]},
                output_json={"po_no": payload.get("po_no"),
                             "supplier_id": payload.get("supplier_id"),
                             "milestones": []}, started_at=now)
            db.add(run)
            await db.flush()
        milestones = list(run.output_json.get("milestones") or [])
        milestones.append({"event": milestone, "at": now.isoformat()})
        run.output_json = {**run.output_json, "milestones": milestones,
                           "status": status_map.get(milestone, run.status)}
        run.status = status_map.get(milestone, run.status)
        if milestone in ("received", "cancelled"):
            run.completed_at = now
        action = ErpAgentAction(
            tenant_id=event.tenant_id, run_id=run.id, tool_name="purchase.track",
            risk_level="low", status="succeeded", requires_approval=False,
            idempotency_key=f"{run.id}:purchase.track:{milestone}",
            input_json=payload, output_json={"milestone": milestone},
            started_at=now, completed_at=now)
        db.add(action)
        return run.id
    if event.event_type != "inventory.adjusted":
        return None
    payload = event.payload or {}
    product_id = str(payload.get("product_id") or "")
    variant_id = str(payload.get("variant_id") or "")
    if not product_id:
        return None
    if variant_id:
        target = await db.scalar(select(ProductVariant).where(
            ProductVariant.tenant_id == event.tenant_id,
            ProductVariant.id == variant_id,
            ProductVariant.product_id == product_id))
        if not target:
            return None
        stock, safety = target.stock, target.safety_stock
    else:
        target = await db.scalar(select(Product).where(
            Product.tenant_id == event.tenant_id,
            Product.id == product_id))
        if not target:
            return None
        stock, safety = target.stock, target.safety_stock
    if stock > safety:
        return None
    existing = await db.scalar(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == event.tenant_id,
        ErpAgentRun.idempotency_key ==
        f"inventory-replenishment:{product_id}:{variant_id}"))
    if existing and existing.status in ("awaiting_approval", "completed"):
        return existing.id
    run = ErpAgentRun(
        tenant_id=event.tenant_id, agent_type="replenishment_trigger",
        status="awaiting_approval",
        intent="Evaluate low stock and prepare a replenishment plan",
        idempotency_key=f"inventory-replenishment:{product_id}:{variant_id}",
        requested_by="system:inventory-agent",
        input_json=payload, started_at=_now())
    db.add(run)
    await db.flush()
    spec = get_tool("purchase.create_draft")
    action = ErpAgentAction(
        tenant_id=event.tenant_id, run_id=run.id,
        tool_name=spec.name, risk_level=spec.risk,
        status="proposed", requires_approval=True,
        idempotency_key=f"{run.id}:purchase.create_draft",
        input_json={"product_id": product_id, "variant_id": variant_id,
                    "stock": stock, "safety_stock": safety},
        output_json={}, created_at=_now())
    db.add(action)
    await db.flush()
    db.add(ErpAgentApproval(
        tenant_id=event.tenant_id, run_id=run.id, action_id=action.id,
        status="pending", requested_by="system:inventory-agent"))
    run.plan_json = {"steps": ["inventory.get_available",
                                 "replenishment.generate_plan",
                                 "purchase.create_draft"],
                     "approval_action_id": action.id}
    run.output_json = {"product_id": product_id, "variant_id": variant_id,
                       "available_stock": stock, "safety_stock": safety,
                       "trigger": "inventory.adjusted"}
    return run.id
