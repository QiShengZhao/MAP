"""统一工具注册表装配：四个声明源合成一张表。

批次 F 缺口 TOP#1 的落地点。四个源：

- ``packs/platform/tools.py``     平台通用 12 工具（契约收编自旧注册表）
- ``packs/commerce/erp_tools.py`` ERP 业务 15+1 工具（契约收编自旧目录）
- ``packs/commerce/cart_recovery.py`` / ``pricing.py`` 首批 agent 的试点工具

**迁移期注册表不封口**：``seal()`` 要求所有工具绑定执行体，而 ERP 工具的
执行体还内嵌在 ``agent_runtime.py`` 的流程 lambda 里（拆出来是 TOP#8
dispatch_event 改造的事）。当前不变量退一步为：**元数据必须完全一致**——
``seal()`` 的失败清单里只允许出现「no handler bound」，任何交叉引用问题
（preview 缺失、补偿工具未注册、效果信号未登记）都是立即要修的 bug。
``tests/test_unified_tool_registry.py`` 把这条固化为断言。

平台工具的执行体直接委托旧注册表的 handler——同一个函数对象，不是复制：
双写期两边行为天然一致，切流只是换查表处。
"""
from __future__ import annotations

from app.engine.registry import Handler, ToolRegistry
from app.packs.commerce import cart_recovery, pricing
from app.packs.commerce import erp_tools
from app.packs.platform import tools as platform_tools


def _platform_handlers() -> dict[str, Handler]:
    """统一名 → 旧注册表 handler（同一函数对象，委托而非复制）。

    延迟导入：``agent.runtime.tools`` 拉起 SandboxManager / MemoryService
    等重依赖，纯元数据校验的调用方（测试、CI 断言）不该被拖着初始化。
    """
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    out: dict[str, Handler] = {}
    for legacy_name, unified_name in platform_tools.LEGACY_NAME_MAP.items():
        tool = LegacyRegistry._tools.get(legacy_name)  # noqa: SLF001
        if tool is not None:
            out[unified_name] = tool.handler
    return out


def build_unified_registry(*, bind_platform_handlers: bool = False
                           ) -> ToolRegistry:
    """装配统一注册表（不封口，见模块注记）。

    ``bind_platform_handlers=True`` 时绑定平台工具执行体；默认不绑，
    供只做元数据校验的场景使用（避免重依赖导入）。
    """
    registry = ToolRegistry()
    handlers = _platform_handlers() if bind_platform_handlers else {}
    registry.register_pack(platform_tools.build_pack(), handlers)
    registry.register_pack(erp_tools.build_pack())
    registry.register_pack(cart_recovery.build_pack())
    registry.register_pack(pricing.build_pack())
    return registry


def legacy_name_map() -> dict[str, str]:
    """全量旧名 → 统一名映射（平台 + ERP），切流兼容层与测试共用。"""
    return {**platform_tools.LEGACY_NAME_MAP, **erp_tools.LEGACY_NAME_MAP}
