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
from app.packs.commerce import erp_tools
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
