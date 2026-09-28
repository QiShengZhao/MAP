"""批次 F 第一阶段：事件→剧本触发器（TRIGGER_TABLE）的收编验收测试。

目标不是重新验证业务逻辑（test_erp_agent.py 已经覆盖），而是验证
「结构化收编」本身没有改变行为：
  1. TRIGGER_TABLE 覆盖了原 6 个 if-else 分支里判断可以声明式收编的 4 个，
     其余 2 个在 UNCOLLECTED_EVENT_TYPES 里有据可查的理由——合起来覆盖全部 6 个。
  2. 每个 trigger.tool（统一注册表名）在 app.packs.assembly.build_unified_registry()
     里都能查到。
  3. 未注册的事件类型（也不匹配 purchase_order.* 前缀、也不是
     agent.source_import.requested）落到 fallback，返回 None。
  4. dispatch_event 通过新的 TRIGGER_TABLE 分发路径产出的 run/action，与
     手写复算的「原分支应该产出什么」等价（挑 order.paid 与 inventory.adjusted
     两个分支做输出对比）。
  5. build_input 是纯函数：同样输入多次调用结果一致，且不触碰 db/event 之外
     的任何状态（用一个哨兵 dict 验证没有被就地修改，从而验证无副作用）。
"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import ErpAgentAction, ErpAgentApproval, ErpAgentRun
from MAPstore.backend.domain.catalog_models import Product
from thor.packs.assembly import build_unified_registry
from MAPstore.services.shop_erp.erp_triggers import (
    TRIGGER_TABLE, UNCOLLECTED_EVENT_TYPES, _build_input_passthrough,
    _inventory_build_input,
)
from MAPstore.services.shop_erp.agent_dispatch import dispatch_event


ORIGINAL_SIX_EVENT_TYPES = {
    "agent.source_import.requested",
    "order.paid",
    "fulfillment.failed",
    "supplier.offer.changed",
    "purchase_order.*",
    "inventory.adjusted",
}


class _FakeEvent:
    """dispatch_event 只读 event.tenant_id / event.event_type / event.payload。"""

    def __init__(self, tenant_id, event_type, payload):
        self.tenant_id = tenant_id
        self.event_type = event_type
        self.payload = payload


def test_trigger_table_plus_uncollected_covers_all_six_event_types():
    covered = set(TRIGGER_TABLE) | set(UNCOLLECTED_EVENT_TYPES)
    assert covered == ORIGINAL_SIX_EVENT_TYPES
    # 未收编的两条必须真的有非空理由，不是占位符。
    for reason in UNCOLLECTED_EVENT_TYPES.values():
        assert len(reason) > 20


def test_trigger_table_has_four_collected_entries():
    assert set(TRIGGER_TABLE) == {
        "order.paid", "fulfillment.failed",
        "supplier.offer.changed", "inventory.adjusted",
    }


def test_every_trigger_tool_exists_in_unified_registry():
    from integration.commerce.packs import erp_tools
    registry = build_unified_registry(extra_packs=(erp_tools.build_pack(),))
    for event_type, trigger in TRIGGER_TABLE.items():
        # 走一遍 registry.get 而不是 registry.names()：确保真的能按名取到，
        # 而不仅仅是字符串出现在某个集合里。
        resolved = registry.get(trigger.tool)
        assert resolved is not None, f"{event_type}: tool {trigger.tool!r} missing"
        assert resolved.spec.name == trigger.tool


def test_requires_approval_derived_from_spec_matches_legacy_hardcoded_values():
    # 原分支里手抄的字面量：order.paid=False, fulfillment.failed=True,
    # supplier.offer.changed=False, inventory.adjusted=True。
    expected = {
        "order.paid": False,
        "fulfillment.failed": True,
        "supplier.offer.changed": False,
        "inventory.adjusted": True,
    }
    for event_type, want in expected.items():
        assert TRIGGER_TABLE[event_type].requires_approval_from_spec == want


@pytest.mark.asyncio
async def test_unregistered_event_type_falls_back_to_none(db_session):
    event = _FakeEvent("tenant-x", "some.unregistered.event", {"a": 1})
    result = await dispatch_event(db_session, event)
    assert result is None


def test_build_input_passthrough_is_pure_and_side_effect_free():
    ctx = {"order_id": "o1", "order_no": "N-1", "revived": True}
    frozen_copy = dict(ctx)
    out1 = _build_input_passthrough(ctx)
    out2 = _build_input_passthrough(ctx)
    assert out1 == out2 == frozen_copy
    assert ctx == frozen_copy          # 没有被就地修改
    assert out1 is not ctx             # 返回的是拷贝，不是同一个对象


def test_inventory_build_input_is_pure_and_side_effect_free():
    ctx = {"product_id": "p1", "variant_id": "", "stock": 2, "safety_stock": 5,
           "extra_noise_key": "should be ignored"}
    frozen_copy = dict(ctx)
    out1 = _inventory_build_input(ctx)
    out2 = _inventory_build_input(ctx)
    assert out1 == out2 == {"product_id": "p1", "variant_id": "",
                             "stock": 2, "safety_stock": 5}
    assert ctx == frozen_copy


async def _register(client, email, tenant):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    reg = (await client.post("/v1/auth/register", json={
        **cred, "tenant_name": tenant})).json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return reg, {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_order_paid_dispatch_matches_original_branch_output(
        client, db_session):
    """行为等价性验证 1/2：order.paid 走 TRIGGER_TABLE 后，产出的
    run/action 与原 if-else 分支手写的期望值逐字段比对。"""
    reg, _h = await _register(client, "trig-order@x.com", "trig-order")
    tid = reg["tenant_id"]

    payload = {"order_id": "ord-1", "order_no": "SO-1", "revived": False}
    event = _FakeEvent(tid, "order.paid", payload)

    run_id = await dispatch_event(db_session, event)
    await db_session.commit()
    assert run_id is not None

    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.id == run_id))
    assert run.agent_type == "order_fulfillment_monitor"
    assert run.status == "completed"
    assert run.idempotency_key == "order-fulfillment:ord-1:paid"
    assert run.input_json == payload
    assert run.plan_json == {"steps": ["fulfillment.prepare"]}
    assert run.output_json == {
        "order_id": "ord-1", "order_no": "SO-1",
        "recommendation": "ready_for_batch_fulfillment", "revived": False,
    }

    actions = (await db_session.scalars(select(ErpAgentAction).where(
        ErpAgentAction.run_id == run.id))).all()
    assert len(actions) == 1
    action = actions[0]
    assert action.tool_name == "fulfillment.prepare"
    assert action.status == "succeeded"
    assert action.requires_approval is False
    assert action.input_json == payload
    assert action.output_json == run.output_json

    # 再派发一次同一事件，走幂等短路，不应该新建 run。
    dup_event = _FakeEvent(tid, "order.paid", payload)
    dup_run_id = await dispatch_event(db_session, dup_event)
    assert dup_run_id == run_id


@pytest.mark.asyncio
async def test_inventory_adjusted_dispatch_matches_original_branch_output(
        client, db_session):
    """行为等价性验证 2/2：inventory.adjusted 走 TRIGGER_TABLE 后，产出的
    run/action/approval 与原 if-else 分支手写的期望值逐字段比对。"""
    reg, h = await _register(client, "trig-inv@x.com", "trig-inv")
    tid = reg["tenant_id"]

    product = Product(tenant_id=tid, name="Trigger Mug", price_cents=1999,
                       stock=1, safety_stock=5, active=True)
    db_session.add(product)
    await db_session.commit()

    payload = {"product_id": product.id, "variant_id": ""}
    event = _FakeEvent(tid, "inventory.adjusted", payload)

    run_id = await dispatch_event(db_session, event)
    await db_session.commit()
    assert run_id is not None

    run = await db_session.scalar(select(ErpAgentRun).where(
        ErpAgentRun.id == run_id))
    assert run.agent_type == "replenishment_trigger"
    assert run.status == "awaiting_approval"
    assert run.idempotency_key == f"inventory-replenishment:{product.id}:"
    assert run.input_json == payload
    assert run.output_json == {
        "product_id": product.id, "variant_id": "",
        "available_stock": 1, "safety_stock": 5,
        "trigger": "inventory.adjusted",
    }
    assert run.plan_json["steps"] == [
        "inventory.get_available", "replenishment.generate_plan",
        "purchase.create_draft"]

    actions = (await db_session.scalars(select(ErpAgentAction).where(
        ErpAgentAction.run_id == run.id))).all()
    assert len(actions) == 1
    action = actions[0]
    assert action.tool_name == "purchase.create_draft"
    assert action.status == "proposed"
    assert action.requires_approval is True
    assert action.input_json == {"product_id": product.id, "variant_id": "",
                                  "stock": 1, "safety_stock": 5}
    assert run.plan_json["approval_action_id"] == action.id

    approvals = (await db_session.scalars(select(ErpAgentApproval).where(
        ErpAgentApproval.run_id == run.id))).all()
    assert len(approvals) == 1
    assert approvals[0].action_id == action.id
    assert approvals[0].status == "pending"

    # stock (1) 仍 <= safety_stock (5)：足量库存事件应该整体不建 run。
    ok_product = Product(tenant_id=tid, name="Well Stocked", price_cents=999,
                          stock=10, safety_stock=3, active=True)
    db_session.add(ok_product)
    await db_session.commit()
    ok_event = _FakeEvent(tid, "inventory.adjusted",
                          {"product_id": ok_product.id, "variant_id": ""})
    assert await dispatch_event(db_session, ok_event) is None
