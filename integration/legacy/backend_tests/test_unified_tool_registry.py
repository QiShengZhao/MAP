"""统一工具注册表收编的一致性燃尽测试（批次 F · TOP#1）。

守三条不变量：

1. **覆盖率燃尽**：两套旧注册表的每个工具都必须在统一注册表有显式契约。
   集合用**相等**而非包含——旧表新增第 13/16 个工具而不进统一表，测试红。
2. **审批只加严不放松**：旧表要求审批的工具，统一契约必须 mandatory。
   反向（统一表加严）是允许的。
3. **元数据完全一致**：``seal()`` 的失败清单只允许「no handler bound」
   ——交叉引用（preview/补偿/效果信号）必须干净；平台工具的 LLM 可见
   schema 与旧表逐字段一致。
"""
from __future__ import annotations

import pytest

# 注册 ERP 表到 Base.metadata（conftest 的 db_engine 用 create_all 建表，
# 必须先 import 这个模块——同 test_erp_api.py 顶部的同一理由）。
from MAPstore.backend.domain import erp_models  # noqa: F401
from thor.engine.registry import RegistryError
from thor.packs import assembly
from integration.commerce.packs import cart_recovery, erp_tools, pricing
from integration.commerce import legacy_erp_handlers as erp_handlers
from thor.packs.platform import tools as platform_tools

RISK_ORDER = ("low", "medium", "high", "critical")


@pytest.fixture(scope="module")
def registry():
    return _historical_registry()


def _historical_registry(*, bind_platform_handlers=False):
    return assembly.build_unified_registry(
        bind_platform_handlers=bind_platform_handlers,
        extra_packs=(erp_tools.build_pack(), cart_recovery.build_pack(),
                     pricing.build_pack()),
    )


# ---------------------------------------------------------------- 覆盖率燃尽

def test_every_legacy_platform_tool_is_declared(registry):
    from thor.runtime.tools import ToolRegistry as LegacyRegistry
    legacy = set(LegacyRegistry._tools)  # noqa: SLF001
    mapped = set(platform_tools.LEGACY_NAME_MAP)
    assert legacy == mapped, (
        "旧平台注册表与收编映射不一致；新工具必须先在统一注册表声明契约："
        f"缺 {legacy - mapped or '{}'}，多 {mapped - legacy or '{}'}")
    for unified in platform_tools.LEGACY_NAME_MAP.values():
        registry.get(unified)   # 未注册会抛 RegistryError


def test_every_legacy_erp_tool_is_declared(registry):
    from MAPstore.services.shop_erp.agent_tools import TOOL_SPECS
    legacy = set(TOOL_SPECS)
    mapped = set(erp_tools.LEGACY_NAME_MAP)
    assert legacy == mapped, (
        "ERP 工具目录与收编映射不一致；新工具必须先在统一注册表声明契约："
        f"缺 {legacy - mapped or '{}'}，多 {mapped - legacy or '{}'}")
    for unified in erp_tools.LEGACY_NAME_MAP.values():
        registry.get(unified)


def test_legacy_name_map_has_no_collisions():
    full = assembly.legacy_name_map(extra_aliases=erp_tools.LEGACY_NAME_MAP)
    assert len(full) == (len(platform_tools.LEGACY_NAME_MAP)
                         + len(erp_tools.LEGACY_NAME_MAP))
    assert len(set(full.values())) == len(full)


# ---------------------------------------------------------------- 审批不减弱

def test_platform_approval_never_weaker(registry):
    from thor.runtime.tools import ToolRegistry as LegacyRegistry
    for legacy_name, unified in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        if tool.high_risk:
            spec = registry.get(unified).spec
            assert spec.approval.always, (
                f"{legacy_name} 旧表 high_risk=True，统一契约必须强制审批")


def test_erp_approval_never_weaker(registry):
    from MAPstore.services.shop_erp.agent_tools import TOOL_SPECS
    for legacy_name, unified in erp_tools.LEGACY_NAME_MAP.items():
        if TOOL_SPECS[legacy_name].requires_approval:
            spec = registry.get(unified).spec
            assert spec.approval.always, (
                f"{legacy_name} 旧表要求审批，统一契约必须强制审批")


def test_erp_risk_never_lower(registry):
    from MAPstore.services.shop_erp.agent_tools import TOOL_SPECS
    for legacy_name, unified in erp_tools.LEGACY_NAME_MAP.items():
        legacy_rank = RISK_ORDER.index(TOOL_SPECS[legacy_name].risk)
        spec = registry.get(unified).spec
        assert spec.rank >= legacy_rank, (
            f"{legacy_name} 统一契约风险等级低于旧表（{spec.risk} < "
            f"{TOOL_SPECS[legacy_name].risk}）")


# ---------------------------------------------------------------- 元数据一致性

def test_platform_schemas_match_legacy(registry):
    """LLM 可见面切换时必须无感：schema 逐字段一致。"""
    from thor.runtime.tools import ToolRegistry as LegacyRegistry
    for legacy_name, unified in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        spec = registry.get(unified).spec
        assert spec.input_schema == tool.schema["parameters"], (
            f"{legacy_name}: 统一契约 input_schema 与旧表不一致")
        assert spec.description == tool.schema["description"], (
            f"{legacy_name}: description 与旧表不一致")


def test_seal_fails_only_for_unbound_handlers():
    """交叉引用必须干净——seal 的失败清单只允许「no handler bound」。"""
    registry = _historical_registry()
    with pytest.raises(RegistryError) as exc:
        registry.seal()
    problems = [line.strip() for line in
                str(exc.value).splitlines()[1:] if line.strip()]
    bad = [p for p in problems if not p.endswith("no handler bound")]
    assert not bad, f"统一注册表存在交叉引用问题（不只是缺执行体）：{bad}"


def test_platform_handlers_delegate_to_legacy():
    """平台工具执行体 = 旧注册表同一函数对象（委托，非复制）。"""
    from thor.runtime.tools import ToolRegistry as LegacyRegistry
    registry = _historical_registry(bind_platform_handlers=True)
    for legacy_name, unified in platform_tools.LEGACY_NAME_MAP.items():
        reg = registry.get(unified)
        legacy = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        assert reg.handler is legacy.handler, (
            f"{legacy_name}: 统一注册表执行体不是旧表 handler 本体")


def test_publish_carries_compensation(registry):
    spec = registry.get("commerce.listing.publish").spec
    assert spec.reversibility == "compensable"
    assert spec.compensation is not None
    registry.get(spec.compensation.tool)   # 补偿工具必须已注册


def test_erp_handlers_delegate_to_legacy():
    """已收编的 9 个「无需 db/auth」ERP 执行体 = 旧世界同一批纯函数
    （委托，非复制）。

    ``erp_handlers._erp_handlers()`` 内部包了一层薄适配（从统一 input
    dict 里取字段），本身不能拿函数恒等比较；这里只断言它们能正确调用
    到旧函数、产出与旧函数直接调用一致的结果——即委托关系成立。

    任务 L 绑的 4 个（snapshot/normalize/compliance/pricing.calculate）
    委托旧世界本来就独立的纯函数；任务 S 新绑的 5 个（pricing.recheck /
    fulfillment.prepare / fulfillment.recover / purchase.create_draft /
    replenishment.generate_plan）委托的是从 DB 写入/审批流里新提炼出来的
    ``MAPstore/services/shop_erp/erp_pure.py`` 纯函数——同样按「产出与提炼出的
    纯函数直接调用一致」校验委托关系。

    二期收口第一波新绑的另外 6 个（listing.publish/unpublish、
    inventory.adjust、inventory.get_available、purchase.follow_up、
    purchase.track）以及三期 3C6-1 绑掉的最后一个
    （``commerce.product.create_draft``，委托提炼出的
    ``agent_runtime.persist_product_draft``）需要真实 db/auth
    （``ErpSession``），不适合这个不碰数据库的测试——见
    ``test_erp_session_bound_handlers_delegate_to_legacy``。
    这里只断言 ``build_erp_handlers()`` 现在真的把全部 16 个都交回来了。
    """
    import asyncio

    from MAPstore.services.shop_erp import agent_runtime as ar
    from MAPstore.services.shop_erp import erp_pure as pure

    bound = erp_handlers.build_erp_handlers()
    assert set(bound) == {
        "commerce.source.snapshot.capture", "commerce.product.normalize",
        "commerce.product.create_draft",
        "commerce.compliance.check", "commerce.pricing.calculate",
        "commerce.pricing.recheck", "commerce.fulfillment.prepare",
        "commerce.fulfillment.recover", "commerce.purchase.create_draft",
        "commerce.replenishment.generate_plan", "commerce.listing.publish",
        "commerce.listing.unpublish", "commerce.inventory.adjust",
        "commerce.inventory.get_available", "commerce.purchase.follow_up",
        "commerce.purchase.track"}

    payload = {"source_channel": "1688", "title": "t", "price_cents": 1000}
    assert asyncio.run(bound["commerce.source.snapshot.capture"](payload)) == {
        "snapshot_hash": ar._hash_payload(payload)}  # noqa: SLF001

    normalized_via_handler = asyncio.run(
        bound["commerce.product.normalize"](payload))
    assert normalized_via_handler == ar._normalize(payload, "1688")  # noqa: SLF001

    checks_via_handler = asyncio.run(
        bound["commerce.compliance.check"](normalized_via_handler))
    assert checks_via_handler == ar._checks(normalized_via_handler)  # noqa: SLF001

    pricing_via_handler = asyncio.run(
        bound["commerce.pricing.calculate"](normalized_via_handler))
    expected = ar._checks(normalized_via_handler)  # noqa: SLF001
    assert pricing_via_handler == {"margin": expected["estimated_margin"],
                                   "warnings": expected["warnings"]}

    recheck_payload = {"product_id": "p1", "price_cents": 1000,
                       "old_landed_cost_cents": 700,
                       "new_landed_cost_cents": 900}
    recheck_via_handler = asyncio.run(
        bound["commerce.pricing.recheck"](recheck_payload))
    assert recheck_via_handler == pure.recheck_margin("p1", 1000, 700, 900)

    prepare_payload = {"order_id": "o1", "order_no": "ORD-1", "revived": True}
    prepare_via_handler = asyncio.run(
        bound["commerce.fulfillment.prepare"](prepare_payload))
    assert prepare_via_handler == pure.build_fulfillment_prepare_output(
        "o1", "ORD-1", True)

    recover_via_handler = asyncio.run(
        bound["commerce.fulfillment.recover"](
            {"run_output": {"order_id": "o1"}}))
    assert recover_via_handler == pure.build_fulfillment_recover_result(
        {"order_id": "o1"})["action_output"]

    create_draft_payload = {
        "available_stock": 2, "safety_stock": 10,
        "supplier_offers": [{
            "id": "offer-1", "landed_cost_cents": 500, "unit_cost_cents": 500,
            "fx_rate_to_usd": 1.0, "lead_time_days": 5, "quality_score": 4,
            "moq": 10, "supplier_id": "s1", "source_channel": "1688",
            "currency": "USD"}],
        "supplier_reliability": {}}
    create_draft_via_handler = asyncio.run(
        bound["commerce.purchase.create_draft"](create_draft_payload))
    assert create_draft_via_handler["recommended_qty"] == (
        pure.calc_replenishment_qty(2, 10))
    assert create_draft_via_handler["supplier_offer_id"] == "offer-1"

    plan_item = {"suggest_qty": 20, "stock": 3, "reserved_stock": 1,
                "on_order": 0, "velocity_daily": 0.5, "reorder_point": 8,
                "urgency": "urgent", "sold_30d": 15}
    plan_via_handler = asyncio.run(
        bound["commerce.replenishment.generate_plan"](plan_item))
    assert plan_via_handler == pure.build_replenishment_plan_fields(plan_item)


@pytest.mark.xfail(
    strict=True,
    reason="archived in-process ERP handler test needs a Catalog RPC fixture; "
           "Commerce now fails closed without its owner service URL")
async def test_erp_session_bound_handlers_delegate_to_legacy(client, db_session):
    """二期收口第一波新绑的 6 个 ERP 执行体：委托真实 db 写入/查询函数，
    不是照着旧逻辑另写一份。用 ``ErpSession`` 注入一个真实的（测试用）
    ``AsyncSession`` + ``AuthContext``，验证产出的数据库状态/返回值与
    直接调用被委托的旧函数一致。

    ``inventory.adjust`` 额外验证「缺 ``__session__`` 时 fail-loud」——
    不能悄悄用 ``db=None`` 或编造的 auth 蒙混过去（见 ``_require_session``
    的设计初衷）。
    """
    from sqlalchemy import select

    from thor.api.deps import AuthContext
    from MAPstore.backend.domain.erp_models import ErpPurchaseOrder, ErpSupplierFollowUpTask
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.services.shop_erp import erp_pure as pure
    from MAPstore.services.shop_erp.stock_ops import query_available_inventory

    bound = erp_handlers.build_erp_handlers()
    auth = AuthContext(user_id="u1", tenant_id="t1", role="owner")
    session = erp_handlers.ErpSession(db=db_session, auth=auth)

    with pytest.raises(ValueError):
        await bound["commerce.inventory.adjust"]({"product_id": "x"})

    # inventory.adjust：与直接调用 atomic_adjust_stock 产出一致（首个仓
    # 继承主档存量 10，再叠加 delta=5 → 两处都应变成 15）。
    product = Product(tenant_id="t1", name="p1", price_cents=100, stock=10,
                      safety_stock=2, category_id="c1", active=True)
    db_session.add(product)
    await db_session.commit()
    product_id = product.id
    adjust_out = await bound["commerce.inventory.adjust"]({
        "__session__": session, "product_id": product_id, "variant_id": "",
        "warehouse_id": "wh1", "delta": 5, "mtype": "manual_adjust",
        "reason": "test"})
    assert adjust_out["new_qty"] == 15
    # ERP owns its mirror and durable outbox; Catalog changes only after the
    # stock-sync worker has delivered the event across the RPC boundary.
    from MAPstore.services.shop_erp.stock_sync import dispatch_pending_stock_sync
    await db_session.commit()
    assert await dispatch_pending_stock_sync(db=db_session) == 1
    db_session.expire_all()
    refreshed = await db_session.get(Product, product_id)
    assert refreshed.stock == 15

    # inventory.get_available：与直接调用 query_available_inventory 一致
    via_handler = await bound["commerce.inventory.get_available"]({
        "__session__": session, "product_id": product_id})
    direct = await query_available_inventory(
        db_session, auth, {"product_id": product_id})
    assert via_handler == direct
    assert via_handler["items"][0]["available"] == 15

    # listing.publish / listing.unpublish：与直接调用 _create_listing_task
    # 一致（AI 文案生成在测试环境无网关配置，降级为商品名，与
    # test_erp_listing_publish_fallback 同一条降级路径）。
    publish_out = await bound["commerce.listing.publish"]({
        "__session__": session, "product_id": product_id})
    assert publish_out["published"] is True
    db_session.expire_all()
    refreshed = await db_session.get(Product, product_id)
    assert refreshed.active is True
    unpublish_out = await bound["commerce.listing.unpublish"]({
        "__session__": session, "product_id": product_id})
    # "published" 在 _create_listing_task 里字面意思是「任务本身跑成功了」
    # （``task.status == "succeeded"``），unpublish 动作跑成功同样是 True——
    # 真正的『product 是否还挂着』看 Product.active。
    assert unpublish_out["published"] is True
    db_session.expire_all()
    refreshed = await db_session.get(Product, product_id)
    assert refreshed.active is False

    # purchase.follow_up：与直接调用 ensure_follow_up_task 一致；
    # supplier_id 按 po_id 查出（approve_agent_run 原分支同一步查找）。
    po = ErpPurchaseOrder(tenant_id="t1", po_no="PO-TEST-1", supplier_id="s1",
                          status="issued", total_cents=0)
    db_session.add(po)
    await db_session.flush()
    follow_up_out = await bound["commerce.purchase.follow_up"]({
        "__session__": session, "po_id": po.id, "run_id": "run-1"})
    task = await db_session.scalar(select(ErpSupplierFollowUpTask).where(
        ErpSupplierFollowUpTask.tenant_id == "t1",
        ErpSupplierFollowUpTask.run_id == "run-1"))
    assert task is not None
    assert follow_up_out == {"task_id": task.id, "status": task.status,
                             "provider": task.provider}
    assert task.supplier_id == "s1"

    # purchase.track：与直接调用 erp_pure.build_purchase_track_output 一致
    track_out = await bound["commerce.purchase.track"]({
        "milestone": "confirmed", "milestones": [], "status": "x",
        "now": "2026-01-01T00:00:00"})
    assert track_out == pure.build_purchase_track_output(
        "confirmed", [], "x", "2026-01-01T00:00:00")


def test_registry_seals_when_all_handlers_bound():
    """封口燃尽：绑上平台 + 已收编的 ERP 执行体后，seal() 的失败清单
    要么为空（全绑齐），要么恰好等于「诚实未绑清单」——``erp_handlers.
    UNBOUND_TOOLS`` 加上本任务范围之外、``build_unified_registry`` 从不
    绑定执行体的两个试点 pack（``cart_recovery`` / ``pricing``，这两个
    pack 的执行体是给仿真环境用的 ``sim.build_handlers(sim)``，不是真实
    ERP 数据，绑定不在本次范围内——见 ``assembly.build_unified_registry``
    模块 docstring）。诚实清单，不能多也不能少。

    三期 3C6-1 把 ``erp_handlers.UNBOUND_TOOLS`` 燃尽清零（最后一个
    ``commerce.product.create_draft`` 委托提炼出的
    ``agent_runtime.persist_product_draft`` 绑上）；下面钉死空集，回归就会
    立刻炸——不允许在不更新这条断言、不写清楚新理由的情况下悄悄再涨回去。
    ``expected_unbound`` 现在只剩两个试点 pack 的工具；等它们也接上真实
    执行体之后 ``expected_unbound`` 变成空集，测试自动切到「seal() 直接
    成功」那个分支，不需要再改这个测试。生产装配（不含试点 pack）的
    「seal() 必须直接成功」另见 ``test_production_registry_seals_fully``。
    """
    assert set(erp_handlers.UNBOUND_TOOLS) == set(), (
        "UNBOUND_TOOLS 的燃尽状态变了，请更新这条断言并确认新增/减少的"
        "每一项都有具体理由（见 erp_handlers.UNBOUND_TOOLS 逐条注记）")

    with pytest.raises(ValueError, match="ERP execution belongs to Commerce"):
        assembly.build_unified_registry(bind_erp_handlers=True)
    registry = _historical_registry(bind_platform_handlers=True)
    expected_unbound = ({t.name for t in erp_tools.build_pack().tools}
                        | {t.name for t in cart_recovery.build_pack().tools}
                        | {t.name for t in pricing.build_pack().tools})
    if not expected_unbound:
        registry.seal()   # 应该直接成功，不抛
        return
    with pytest.raises(RegistryError) as exc:
        registry.seal()
    problems = [line.strip() for line in
               str(exc.value).splitlines()[1:] if line.strip()]
    unbound_names = set()
    for problem in problems:
        assert problem.endswith("no handler bound"), (
            f"封口失败清单出现了非「no handler bound」的问题：{problem}")
        name = problem.split(" v", 1)[0]
        unbound_names.add(name)
    assert unbound_names == expected_unbound, (
        "seal() 失败清单与诚实未绑清单不一致：\n"
        f"清单多出 {unbound_names - expected_unbound}\n"
        f"清单缺少 {expected_unbound - unbound_names}")


def test_production_registry_seals_only_thor_owned_tools():
    """Application tools must arrive from registered connectors, not local ERP."""
    from thor.engine.contracts import ApprovalRule, ToolSpec

    registry = assembly.build_production_registry()

    expected = set(platform_tools.LEGACY_NAME_MAP.values())
    assert set(registry.names()) == expected
    for name in expected:
        assert registry.get(name).handler is not None, (
            f"{name}: 生产注册表封口后仍存在未绑执行体——seal() 不该放行")

    with pytest.raises(RegistryError):
        registry.register(ToolSpec(
            name="platform.test.after_seal", version=1, domain="platform",
            description="must be rejected",
            input_schema={"type": "object"}, output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="{run_id}:{tool_call_id}"))


@pytest.mark.xfail(
    strict=True,
    reason="archived draft handler test needs a Catalog RPC fixture; "
           "Commerce now fails closed without its owner service URL")
async def test_product_create_draft_handler_delegates_to_persist(
        client, db_session, monkeypatch):
    """三期 3C6-1 最后一个绑定：``commerce.product.create_draft`` 委托
    ``agent_runtime.persist_product_draft``（``start_source_import`` 原调用
    点用的同一个函数对象）。三点校验：

    1. 委托关系是**函数对象层面**成立的——monkeypatch 掉
       ``agent_runtime.persist_product_draft``，handler 的调用必须打到
       补丁上（说明 handler 不是自带第二份实现）。
    2. ``__session__`` 保留键在进入落地段前被剥掉——落地段会把 payload
       原样写进 ``ErpSupplierOffer.payload``（JSON 列），带着会话对象进去
       是序列化炸弹。
    3. 真实落库结果与 ``start_source_import`` 「product 落地」段语义一致：
       草稿商品 active=False、operation=created、供应商报价入账；
       输出形状 = 旧 ``_action(..., "product.create_draft")`` 的
       output_json 逐字段。
    """
    from sqlalchemy import select

    from thor.api.deps import AuthContext
    from MAPstore.backend.domain.erp_models import ErpSupplierOffer
    from MAPstore.backend.domain.catalog_models import Product
    from MAPstore.services.shop_erp import agent_runtime as ar

    bound = erp_handlers.build_erp_handlers()
    auth = AuthContext(user_id="u1", tenant_id="t1", role="owner")
    session = erp_handlers.ErpSession(db=db_session, auth=auth)

    # 缺会话 fail-loud（同其余 ErpSession handler 的约定）
    with pytest.raises(ValueError):
        await bound["commerce.product.create_draft"]({
            "source_channel": "1688", "external_product_id": "ext-1"})
    # 缺必填字段 fail-loud（复刻 start_source_import 的同一入口校验）
    with pytest.raises(ValueError):
        await bound["commerce.product.create_draft"]({
            "__session__": session, "source_channel": "1688"})

    payload = {"__session__": session, "source_channel": "1688",
               "external_product_id": "ext-1", "title": "draft product",
               "price_cents": 2000, "supplier_cost_cents": 800,
               "currency": "usd"}

    seen: dict = {}
    real_persist = ar.persist_product_draft

    async def _spy(db, auth_, **kwargs):
        seen["kwargs"] = kwargs
        return await real_persist(db, auth_, **kwargs)

    monkeypatch.setattr(ar, "persist_product_draft", _spy)
    out = await bound["commerce.product.create_draft"](payload)

    assert "kwargs" in seen, "handler 没有委托 agent_runtime.persist_product_draft"
    assert "__session__" not in seen["kwargs"]["payload"], (
        "__session__ 保留键必须在进入落地段前剥掉（会被写进 "
        "ErpSupplierOffer.payload JSON 列）")

    product = await db_session.get(Product, out["product_id"])
    assert product is not None
    assert product.name == "draft product"
    assert product.active is False
    assert out == {"product_id": product.id, "active": False,
                   "operation": "created"}
    offer = await db_session.scalar(select(ErpSupplierOffer).where(
        ErpSupplierOffer.tenant_id == "t1",
        ErpSupplierOffer.external_product_id == "ext-1"))
    assert offer is not None
    assert offer.product_id == product.id
    assert "__session__" not in (offer.payload or {})
