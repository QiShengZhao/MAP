"""采购到货逾期巡逻：确认时推导交期，逾期升级为 Agent 跟进任务。

巡逻以“受控 Agent”方式工作：每张逾期采购单生成一条
purchase_delivery_escalation Agent Run（awaiting_approval），
并发出 purchase.delivery_overdue 事件，由人工审批跟进动作。
"""
import asyncio
import logging
from datetime import datetime, timedelta

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (ErpAgentAction, ErpAgentApproval,
                                   ErpAgentRun, ErpPurchaseOrder,
                                   ErpSupplierOffer)
from MAPstore.core import database as db_mod
from MAPstore.core.db_bindings import ERP
from MAPstore.services.shop_erp.agent_tools import get_tool
from MAPstore.services.shop_erp.events import enqueue_event

log = logging.getLogger("shop_erp.purchase_patrol")

DEFAULT_LEAD_TIME_DAYS = 7


def _now() -> datetime:
    return datetime.utcnow()


async def derive_expected_at(db, po) -> datetime:
    """采购单交期：优先用户填写，否则按报价交期推导，默认 7 天。"""
    if po.expected_at:
        return po.expected_at
    days = DEFAULT_LEAD_TIME_DAYS
    if po.supplier_offer_id:
        offer = await db.scalar(select(ErpSupplierOffer).where(
            ErpSupplierOffer.tenant_id == po.tenant_id,
            ErpSupplierOffer.id == po.supplier_offer_id))
        if offer and offer.lead_time_days > 0:
            days = offer.lead_time_days
    return _now() + timedelta(days=days)


async def _escalate_overdue(db, po, now: datetime) -> bool:
    """把单张逾期采购单升级为 Agent 跟进任务；已有待审任务则跳过。

    幂等键带升级序号：待审任务存在时跳过；审批完成/驳回后可再次升级。
    """
    prefix = f"purchase-delivery-overdue:{po.id}"
    existing_runs = (await db.scalars(select(ErpAgentRun).where(
        ErpAgentRun.tenant_id == po.tenant_id,
        ErpAgentRun.agent_type == "purchase_delivery_escalation",
        ErpAgentRun.idempotency_key.like(f"{prefix}:%")))).all()
    if any(r.status == "awaiting_approval" for r in existing_runs):
        return False
    key = f"{prefix}:{len(existing_runs) + 1}"
    days_late = max(0, int((now - po.expected_at).total_seconds() // 86400))
    run = ErpAgentRun(
        tenant_id=po.tenant_id, agent_type="purchase_delivery_escalation",
        status="awaiting_approval",
        intent="Escalate overdue supplier delivery and prepare follow-up",
        idempotency_key=key, requested_by="system:purchase-agent",
        input_json={"po_id": po.id, "po_no": po.po_no,
                    "supplier_id": po.supplier_id},
        plan_json={"steps": ["purchase.follow_up"]},
        output_json={"po_id": po.id, "po_no": po.po_no, "days_late": days_late,
                     "expected_at": po.expected_at.isoformat()},
        started_at=now)
    db.add(run)
    await db.flush()
    spec = get_tool("purchase.follow_up")
    action = ErpAgentAction(
        tenant_id=po.tenant_id, run_id=run.id, tool_name=spec.name,
        risk_level=spec.risk, status="proposed", requires_approval=True,
        idempotency_key=f"{run.id}:{spec.name}",
        input_json={"po_id": po.id, "po_no": po.po_no, "days_late": days_late},
        output_json={}, created_at=now)
    db.add(action)
    await db.flush()
    db.add(ErpAgentApproval(
        tenant_id=po.tenant_id, run_id=run.id, action_id=action.id,
        status="pending", requested_by="system:purchase-agent"))
    run.plan_json = {**run.plan_json, "approval_action_id": action.id}
    await enqueue_event(
        db, tenant_id=po.tenant_id, event_type="purchase.delivery_overdue",
        idempotency_key=key, aggregate_type="purchase_order",
        aggregate_id=po.id,
        payload={"po_id": po.id, "po_no": po.po_no, "days_late": days_late})
    return True


async def patrol_tenant_overdue(db, tenant_id: str) -> int:
    """扫描单个租户的逾期未收货采购单（issued/partial 且超交期）。"""
    now = _now()
    rows = (await db.scalars(select(ErpPurchaseOrder).where(
        ErpPurchaseOrder.tenant_id == tenant_id,
        ErpPurchaseOrder.status.in_(["issued", "partial"]),
        ErpPurchaseOrder.expected_at.is_not(None),
        ErpPurchaseOrder.expected_at < now)
        .order_by(ErpPurchaseOrder.expected_at))).all()
    escalated = 0
    for po in rows:
        if await _escalate_overdue(db, po, now):
            escalated += 1
    return escalated


async def patrol_overdue_deliveries(limit: int = 50) -> int:
    """全局巡逻：跨租户扫描逾期采购单并升级（幂等，可重复调度）。"""
    escalated = 0
    async with db_mod.session_for(ERP) as db:
        tid_rows = (await db.scalars(
            select(ErpPurchaseOrder.tenant_id).distinct())).all()
        for tid in tid_rows[:limit]:
            escalated += await patrol_tenant_overdue(db, tid)
        await db.commit()
    return escalated


async def patrol_loop(interval_seconds: int = 60) -> None:
    while True:
        try:
            await patrol_overdue_deliveries()
        except Exception:  # noqa: BLE001
            log.exception("purchase delivery patrol failed")
        await asyncio.sleep(interval_seconds)
