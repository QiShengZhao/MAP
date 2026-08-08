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
