"""ERP-only registry roster assertions retained outside Thor regressions."""

from MAPstore.backend.domain import erp_models  # noqa: F401 -- legacy ERP metadata

# ---------------------------------------------------------- ERP 名单完备性

def test_erp_side_has_no_runtime_table_to_compare_but_roster_is_complete():
    """ERP 侧没有旧运行时 handler 表可比对（旧世界是流程内嵌执行体）——
    诚实声明比对边界，同时核对名单完备：统一注册表 ERP pack 16 工具全部
    绑定执行体，且旧目录 15 工具逐一有统一契约（委托一致性由
    test_unified_tool_registry.py 的行为对比测试覆盖）。"""
    from integration.commerce.packs import erp_tools
    from integration.commerce import legacy_erp_handlers as erp_handlers

    bound = erp_handlers.build_erp_handlers()
    assert set(bound) == (set(erp_tools.LEGACY_NAME_MAP.values())
                          | {"commerce.listing.unpublish"})
    assert erp_handlers.UNBOUND_TOOLS == {}
