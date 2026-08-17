"""事件类型 → 剧本触发器 的声明式注册表（批次 F 第一阶段：结构化收编）。

背景（docs/phase2/plan.md §4 A0 第 4 条 / docs/phase2/dev/agent.md §1.2）：
``services/shop_erp/agent_dispatch.py`` 里原本是 6 个
``if event.event_type == ...`` 分支写死「这个事件该触发什么」——这正是
agent.md §1.2 点名的病灶：ERP agent 表面像 agent，实际是过程式 if-else，
没有可检视、可复用的「触发」结构。

本模块把「事件类型 → 该做什么」提炼成数据（``TRIGGER_TABLE``），
但**不改行为**：每个 handler 都是把原分支的代码逐字节搬过来，只是
把「构造 action 输入」这一步拆成独立的纯函数 ``build_input``，把
硬编码在分支里的 recommendation 字符串等，随代码一起挪进对应条目，
不做任何语义修改。去硬编码（接 LLM / Playbook DSL）是下一阶段的事。

``requires_approval_from_spec`` 是本次顺带纠正的一处「样子货」：原分支里
``requires_approval=True/False`` 是跟工具本身的 ``requires_approval`` 手动
抄一遍的字面量（4 个分支全部抄对了，纯属巧合式一致），这里改成从
``services.shop_erp.agent_tools.get_tool(...).requires_approval`` 派生，
不会再有「工具契约改了、调用点忘改」的漂移空间。

**双写对齐**：``legacy_tool`` 是 ``services.shop_erp.agent_tools.TOOL_SPECS``
里的旧目录名（落库 ``ErpAgentAction.tool_name`` 仍写旧名，产线行为不变）；
``tool`` 属性是统一注册表名（``commerce.*``），必须能在
``app.packs.commerce.erp_tools.LEGACY_NAME_MAP`` 里查到——
``test_erp_event_triggers.py`` 校验它确实存在于
``app.packs.assembly.build_unified_registry()``。

**未收编的事件类型**见 ``UNCOLLECTED_EVENT_TYPES``：不是偷懒漏掉，是读完代码
后判断结构不匹配（见各条注记），留在 ``agent_dispatch.py`` 的 if-else 里。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable

from sqlalchemy import select

from app.domain.erp_models import ErpAgentAction, ErpAgentApproval, ErpAgentRun
from app.domain.models import Product, ProductVariant
from app.packs.commerce.erp_tools import LEGACY_NAME_MAP
from services.shop_erp.agent_tools import get_tool


def _now() -> datetime:
    return datetime.utcnow()


BuildInput = Callable[[dict], dict]
Handler = Callable[[Any, Any, "EventTrigger"], Awaitable["str | None"]]


@dataclass(frozen=True)
class EventTrigger:
    """一个事件类型的剧本触发声明。

    ``build_input`` 必须是纯函数：输入一个已经组装好的普通 dict（事件
    payload，或 payload 与分支内 DB 读到的字段的合并），输出 action 的
    ``input_json``，不做任何 IO/DB/写库。``handler`` 才是真正执行 DB
    读写的地方——它的代码是原 if-else 分支的逐字节搬迁，只是签名统一为
    ``(db, event, trigger) -> agent_run_id | None``，供 ``TRIGGER_TABLE``
    按 ``event.event_type`` 精确匹配后分发。
    """

    event_type: str
    legacy_tool: str
    build_input: BuildInput
    handler: Handler
    replaces_lines: str  # 本条目替代 agent_dispatch.py 里原分支的行号区间

    @property
    def tool(self) -> str:
        """统一注册表名（commerce.*）。"""
        return LEGACY_NAME_MAP[self.legacy_tool]

    @property
    def requires_approval_from_spec(self) -> bool:
        """是否需要审批——从旧目录的工具契约派生，不在本条目里硬编码。"""
        return get_tool(self.legacy_tool).requires_approval


# ---------------------------------------------------------------- build_input

def _build_input_passthrough(ctx: dict) -> dict:
    """原样透传：多个分支的 action 输入就是事件 payload 本身。"""
    return dict(ctx)


def _inventory_build_input(ctx: dict) -> dict:
    """补货触发的 action 输入：product/variant id + 库存快照四个字段。"""
    return {"product_id": ctx["product_id"], "variant_id": ctx["variant_id"],
            "stock": ctx["stock"], "safety_stock": ctx["safety_stock"]}


# ---------------------------------------------------------------- handlers
# 以下每个 handler 都是 agent_dispatch.py 对应原分支的逐字节搬迁
# （见各自 docstring 里标注的原行号），只把「构造 input_json」这步
# 换成调用 trigger.build_input，以及把 requires_approval 从字面量换成
# trigger.requires_approval_from_spec（两者对每个分支取值恒等，见模块
# docstring）。

async def _handle_order_paid(db, event, trigger: EventTrigger) -> str | None:
    """替代原 order.paid 分支（agent_dispatch.py 原 35-65 行）。"""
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
    input_json = trigger.build_input(payload)
    run = ErpAgentRun(
        tenant_id=event.tenant_id, agent_type="order_fulfillment_monitor",
        status="completed", intent="Prepare fulfillment recommendation for paid order",
        idempotency_key=key, requested_by="system:order-agent",
        input_json=input_json,
        plan_json={"steps": ["fulfillment.prepare"]},
        output_json={"order_id": order_id, "order_no": payload.get("order_no"),
                     "recommendation": "ready_for_batch_fulfillment",
                     "revived": bool(payload.get("revived"))},
        started_at=_now(), completed_at=_now())
    db.add(run)
    await db.flush()
    spec = get_tool(trigger.legacy_tool)
    db.add(ErpAgentAction(
        tenant_id=event.tenant_id, run_id=run.id, tool_name=spec.name,
        risk_level=spec.risk, status="succeeded",
        requires_approval=trigger.requires_approval_from_spec,
        idempotency_key=f"{run.id}:{spec.name}",
        input_json=input_json, output_json=run.output_json,
        started_at=_now(), completed_at=_now()))
    return run.id


async def _handle_fulfillment_failed(db, event, trigger: EventTrigger) -> str | None:
    """替代原 fulfillment.failed 分支（agent_dispatch.py 原 66-102 行）。"""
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
    input_json = trigger.build_input(payload)
    run = ErpAgentRun(
        tenant_id=event.tenant_id, agent_type="fulfillment_exception",
        status="awaiting_approval",
        intent="Analyze failed fulfillment and prepare a safe recovery plan",
        idempotency_key=key, requested_by="system:fulfillment-agent",
        input_json=input_json,
        plan_json={"steps": ["fulfillment.recover", "inventory.get_available"]},
        output_json={"batch_id": batch_id,
                     "recommendation": "review stock, then retry shipment",
                     "error": payload.get("error", "")},
        started_at=_now())
    db.add(run)
    await db.flush()
    spec = get_tool(trigger.legacy_tool)
    action = ErpAgentAction(
        tenant_id=event.tenant_id, run_id=run.id, tool_name=spec.name,
        risk_level=spec.risk, status="proposed",
        requires_approval=trigger.requires_approval_from_spec,
        idempotency_key=f"{run.id}:{spec.name}",
        input_json=input_json, output_json={}, started_at=_now())
    db.add(action)
    await db.flush()
    db.add(ErpAgentApproval(
        tenant_id=event.tenant_id, run_id=run.id, action_id=action.id,
        status="pending", requested_by="system:fulfillment-agent"))
    run.plan_json["approval_action_id"] = action.id
    return run.id


async def _handle_supplier_offer_changed(db, event, trigger: EventTrigger) -> str | None:
    """替代原 supplier.offer.changed 分支（agent_dispatch.py 原 103-143 行）。"""
    payload = event.payload or {}
    product_id = str(payload.get("product_id") or "")
    if not product_id:
        return None
    key = (f"supplier-price-monitor:{payload.get('offer_id')}:"
           f"{payload.get('new_landed_cost_cents')}")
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
    input_json = trigger.build_input(payload)
    run = ErpAgentRun(
        tenant_id=event.tenant_id, agent_type="supplier_price_monitor",
        status="completed", intent="Recheck Shop margin after supplier price change",
        idempotency_key=key, requested_by="system:pricing-agent",
        input_json=input_json, output_json={
            "product_id": product_id, "old_cost": old_cost,
            "new_cost": new_cost, "margin": round(margin, 4),
            "risk": "high" if margin < 0.25 else "low",
            "recommendation": ("review Shop price" if margin < 0.25
                                else "no action")},
        started_at=_now(), completed_at=_now())
    db.add(run)
    await db.flush()
    spec = get_tool(trigger.legacy_tool)
    db.add(ErpAgentAction(
        tenant_id=event.tenant_id, run_id=run.id,
        tool_name=spec.name, risk_level=spec.risk,
        status="succeeded", requires_approval=trigger.requires_approval_from_spec,
        idempotency_key=f"{run.id}:{spec.name}",
        input_json=input_json, output_json=run.output_json,
        started_at=_now(), completed_at=_now()))
    return run.id


async def _handle_inventory_adjusted(db, event, trigger: EventTrigger) -> str | None:
    """替代原 inventory.adjusted 分支（agent_dispatch.py 原 186-247 行）。"""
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
    spec = get_tool(trigger.legacy_tool)
    action_input = trigger.build_input({
        "product_id": product_id, "variant_id": variant_id,
        "stock": stock, "safety_stock": safety})
    action = ErpAgentAction(
        tenant_id=event.tenant_id, run_id=run.id,
        tool_name=spec.name, risk_level=spec.risk,
        status="proposed", requires_approval=trigger.requires_approval_from_spec,
        idempotency_key=f"{run.id}:{spec.name}",
        input_json=action_input,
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


# ---------------------------------------------------------------- 注册表

TRIGGER_TABLE: dict[str, EventTrigger] = {
    "order.paid": EventTrigger(
        event_type="order.paid", legacy_tool="fulfillment.prepare",
        build_input=_build_input_passthrough, handler=_handle_order_paid,
        replaces_lines="agent_dispatch.py 原 35-65 行（order.paid 分支）"),
    "fulfillment.failed": EventTrigger(
        event_type="fulfillment.failed", legacy_tool="fulfillment.recover",
        build_input=_build_input_passthrough, handler=_handle_fulfillment_failed,
        replaces_lines="agent_dispatch.py 原 66-102 行（fulfillment.failed 分支）"),
    "supplier.offer.changed": EventTrigger(
        event_type="supplier.offer.changed", legacy_tool="pricing.recheck",
        build_input=_build_input_passthrough,
        handler=_handle_supplier_offer_changed,
        replaces_lines="agent_dispatch.py 原 103-143 行（supplier.offer.changed 分支）"),
    "inventory.adjusted": EventTrigger(
        event_type="inventory.adjusted", legacy_tool="purchase.create_draft",
        build_input=_inventory_build_input, handler=_handle_inventory_adjusted,
        replaces_lines="agent_dispatch.py 原 186-247 行（inventory.adjusted 分支）"),
}


# 读完代码后判断不宜本阶段收编的事件类型，及原因。诚实的部分收编好过
# 冒险的全收编——不是遗漏，是判断过的留白。
UNCOLLECTED_EVENT_TYPES: dict[str, str] = {
    "agent.source_import.requested": (
        "控制流形状与其余分支不同：不建新 ErpAgentRun/Action，而是查一个"
        "已排队（status=queued）的既有 run，委托"
        "services.shop_erp.agent_runtime.start_source_import 执行——"
        "agent_runtime.py 是并行会话领地，本阶段不碰；勉强塞进"
        "『build_input → 建 run → 建 action』的统一形状里，等于在不该动的"
        "模块边界上硬凑。见 agent_dispatch.py 原 19-34 行。"),
    "purchase_order.*": (
        "不是单一 event_type，是前缀匹配"
        "（event_type.startswith('purchase_order.')），且是有状态的多事件"
        "累加器：同一 po_id 的 issued/confirmed/cancelled/received 多次事件"
        "复用同一个 run，在已有的 run.output_json['milestones'] 列表上追加，"
        "而不是『一次事件建一个新 run』。这与 TRIGGER_TABLE 假设的『按"
        "event_type 精确查表、单次派发』模型不匹配——勉强收编要么破坏前缀"
        "匹配语义，要么破坏 milestones 累加状态（JSON 列而非 MutableDict，"
        "对写入顺序敏感）。留到下一阶段和 Playbook DSL 一起设计。"
        "见 agent_dispatch.py 原 144-185 行。"),
}
