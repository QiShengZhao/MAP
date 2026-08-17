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

from app.engine.registry import RegistryError
from app.packs import assembly
from app.packs.commerce import cart_recovery, erp_handlers, erp_tools, pricing
from app.packs.platform import tools as platform_tools

RISK_ORDER = ("low", "medium", "high", "critical")


@pytest.fixture(scope="module")
def registry():
    return assembly.build_unified_registry()


# ---------------------------------------------------------------- 覆盖率燃尽

def test_every_legacy_platform_tool_is_declared(registry):
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    legacy = set(LegacyRegistry._tools)  # noqa: SLF001
    mapped = set(platform_tools.LEGACY_NAME_MAP)
    assert legacy == mapped, (
        "旧平台注册表与收编映射不一致；新工具必须先在统一注册表声明契约："
        f"缺 {legacy - mapped or '{}'}，多 {mapped - legacy or '{}'}")
    for unified in platform_tools.LEGACY_NAME_MAP.values():
        registry.get(unified)   # 未注册会抛 RegistryError


def test_every_legacy_erp_tool_is_declared(registry):
    from services.shop_erp.agent_tools import TOOL_SPECS
    legacy = set(TOOL_SPECS)
    mapped = set(erp_tools.LEGACY_NAME_MAP)
    assert legacy == mapped, (
        "ERP 工具目录与收编映射不一致；新工具必须先在统一注册表声明契约："
        f"缺 {legacy - mapped or '{}'}，多 {mapped - legacy or '{}'}")
    for unified in erp_tools.LEGACY_NAME_MAP.values():
        registry.get(unified)


def test_legacy_name_map_has_no_collisions():
    full = assembly.legacy_name_map()
    assert len(full) == (len(platform_tools.LEGACY_NAME_MAP)
                         + len(erp_tools.LEGACY_NAME_MAP))
    assert len(set(full.values())) == len(full)


# ---------------------------------------------------------------- 审批不减弱

def test_platform_approval_never_weaker(registry):
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    for legacy_name, unified in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        if tool.high_risk:
            spec = registry.get(unified).spec
            assert spec.approval.always, (
                f"{legacy_name} 旧表 high_risk=True，统一契约必须强制审批")


def test_erp_approval_never_weaker(registry):
    from services.shop_erp.agent_tools import TOOL_SPECS
    for legacy_name, unified in erp_tools.LEGACY_NAME_MAP.items():
        if TOOL_SPECS[legacy_name].requires_approval:
            spec = registry.get(unified).spec
            assert spec.approval.always, (
                f"{legacy_name} 旧表要求审批，统一契约必须强制审批")


def test_erp_risk_never_lower(registry):
    from services.shop_erp.agent_tools import TOOL_SPECS
    for legacy_name, unified in erp_tools.LEGACY_NAME_MAP.items():
        legacy_rank = RISK_ORDER.index(TOOL_SPECS[legacy_name].risk)
        spec = registry.get(unified).spec
        assert spec.rank >= legacy_rank, (
            f"{legacy_name} 统一契约风险等级低于旧表（{spec.risk} < "
            f"{TOOL_SPECS[legacy_name].risk}）")


# ---------------------------------------------------------------- 元数据一致性

def test_platform_schemas_match_legacy(registry):
    """LLM 可见面切换时必须无感：schema 逐字段一致。"""
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    for legacy_name, unified in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        spec = registry.get(unified).spec
        assert spec.input_schema == tool.schema["parameters"], (
            f"{legacy_name}: 统一契约 input_schema 与旧表不一致")
        assert spec.description == tool.schema["description"], (
            f"{legacy_name}: description 与旧表不一致")


def test_seal_fails_only_for_unbound_handlers():
    """交叉引用必须干净——seal 的失败清单只允许「no handler bound」。"""
    registry = assembly.build_unified_registry()
    with pytest.raises(RegistryError) as exc:
        registry.seal()
    problems = [line.strip() for line in
                str(exc.value).splitlines()[1:] if line.strip()]
    bad = [p for p in problems if not p.endswith("no handler bound")]
    assert not bad, f"统一注册表存在交叉引用问题（不只是缺执行体）：{bad}"


def test_platform_handlers_delegate_to_legacy():
    """平台工具执行体 = 旧注册表同一函数对象（委托，非复制）。"""
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    registry = assembly.build_unified_registry(bind_platform_handlers=True)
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
    """已收编的 9 个 ERP 执行体 = 旧世界同一批纯函数（委托，非复制）。

    ``erp_handlers._erp_handlers()`` 内部包了一层薄适配（从统一 input
    dict 里取字段），本身不能拿函数恒等比较；这里只断言它们能正确调用
    到旧函数、产出与旧函数直接调用一致的结果——即委托关系成立。

    任务 L 绑的 4 个（snapshot/normalize/compliance/pricing.calculate）
    委托旧世界本来就独立的纯函数；任务 S 新绑的 5 个（pricing.recheck /
    fulfillment.prepare / fulfillment.recover / purchase.create_draft /
    replenishment.generate_plan）委托的是从 DB 写入/审批流里新提炼出来的
    ``services/shop_erp/erp_pure.py`` 纯函数——同样按「产出与提炼出的
    纯函数直接调用一致」校验委托关系。
    """
    import asyncio

    from services.shop_erp import agent_runtime as ar
    from services.shop_erp import erp_pure as pure

    bound = erp_handlers.build_erp_handlers()
    assert set(bound) == {
        "commerce.source.snapshot.capture", "commerce.product.normalize",
        "commerce.compliance.check", "commerce.pricing.calculate",
        "commerce.pricing.recheck", "commerce.fulfillment.prepare",
        "commerce.fulfillment.recover", "commerce.purchase.create_draft",
        "commerce.replenishment.generate_plan"}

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


def test_registry_seals_when_all_handlers_bound():
    """封口燃尽：绑上平台 + 已收编的 ERP 执行体后，seal() 的失败清单
    要么为空（全绑齐），要么恰好等于「诚实未绑清单」——``erp_handlers.
    UNBOUND_TOOLS`` 加上本任务范围之外、``build_unified_registry`` 从不
    绑定执行体的两个试点 pack（``cart_recovery`` / ``pricing``，任务 L
    只负责平台与 ERP 收口，这两个 pack 的执行体绑定不在本次范围内）。
    诚实清单，不能多也不能少。
    """
    registry = assembly.build_unified_registry(
        bind_platform_handlers=True, bind_erp_handlers=True)
    expected_unbound = (set(erp_handlers.UNBOUND_TOOLS)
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
