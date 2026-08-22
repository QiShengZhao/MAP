"""ERP 领域事件到 Agent 任务的受控分发。

批次 F 第一阶段（docs/phase2/plan.md §4 A0 第 4 条）：原来 6 个
``if event.event_type == ...`` 分支写死的触发逻辑，已收编 4 个进
``MAPstore.packs.commerce.erp_triggers.TRIGGER_TABLE``（声明式：事件类型 →
剧本触发器）。剩下 2 个——``agent.source_import.requested`` 与
``purchase_order.*`` 前缀分支——原样留在这里，原因见
``erp_triggers.UNCOLLECTED_EVENT_TYPES``。
"""
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (
    ErpAgentAction, ErpAgentApproval, ErpAgentRun, ErpReplenishmentPlan,
)
from MAPstore.packs.commerce.erp_triggers import TRIGGER_TABLE
from MAPstore.services.shop_erp import erp_pure as pure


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
        from MAPstore.runtime.auth import AuthContext
        from MAPstore.services.shop_erp.agent_runtime import start_source_import
        auth = AuthContext(user_id=run.requested_by,
                           tenant_id=event.tenant_id, role="system")
        await start_source_import(db, auth, run.input_json,
                                  existing_run_id=run.id)
        return run.id
    trigger = TRIGGER_TABLE.get(event.event_type)
    if trigger is not None:
        return await trigger.handler(db, event, trigger)
    if event.event_type.startswith("purchase_order."):
        payload = event.payload or {}
        po_id = str(payload.get("po_id") or "")
        if not po_id:
            return None
        milestone = event.event_type.split(".", 1)[1]
        now = _now()
        key = f"purchase-order-track:{po_id}"
        run = await db.scalar(select(ErpAgentRun).where(
            ErpAgentRun.tenant_id == event.tenant_id,
            ErpAgentRun.idempotency_key == key))
        if run is None:
            run = ErpAgentRun(
                tenant_id=event.tenant_id, agent_type="purchase_order_monitor",
                status=pure.PURCHASE_TRACK_STATUS_MAP.get(milestone, "tracking"),
                intent="Track purchase order execution milestones",
                idempotency_key=key, requested_by="system:purchase-agent",
                input_json=payload, plan_json={"steps": ["purchase.track"]},
                output_json={"po_no": payload.get("po_no"),
                             "supplier_id": payload.get("supplier_id"),
                             "milestones": []}, started_at=now)
            db.add(run)
            await db.flush()
        # 里程碑追加 + 状态推导已提炼为 erp_pure.build_purchase_track_output
        # （委托，不是复制两份）——同一个函数也是统一注册表
        # commerce.purchase.track handler 的执行体，见该函数 docstring。
        track_fields = pure.build_purchase_track_output(
            milestone, run.output_json.get("milestones") or [],
            run.status, now.isoformat())
        run.output_json = {**run.output_json, **track_fields}
        run.status = track_fields["status"]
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
    return None
