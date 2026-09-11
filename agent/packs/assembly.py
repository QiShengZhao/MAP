"""统一工具注册表装配：四个声明源合成一张表。

批次 F 缺口 TOP#1 的落地点。四个源：

- ``packs/platform/tools.py``     平台通用 12 工具（契约收编自旧注册表）
- ``packs/commerce/erp_tools.py`` ERP 业务 15+1 工具（契约收编自旧目录）
- ``packs/commerce/cart_recovery.py`` / ``pricing.py`` 首批 agent 的试点工具

批次 F wave-5 任务 L（A0 收尾）之前，注册表不封口：``seal()`` 要求所有
工具绑定执行体，而 ERP 工具的执行体大部分还内嵌在 ``agent_runtime.py`` 的
流程 lambda、``api.py`` 的审批端点分支等地方，拆干净是 TOP#8
dispatch_event 改造的事。任务 L 把能诚实绑定的 4 个 ERP 纯函数执行体
（``packs/commerce/erp_handlers.py``）接了进来，其余 12 个逐条记在
``erp_handlers.UNBOUND_TOOLS`` 里；任务 S 与二期收口第一波燃尽到 1 个；
三期 3C6-1 绑掉最后一个（``commerce.product.create_draft``），
``UNBOUND_TOOLS`` 清零，ERP 执行体 16/16 全绑——``build_production_
registry()`` 自此可以真正 ``seal()`` 成功。**当前不变量**：默认装配
（``build_unified_registry``，含未绑执行体的试点 pack）``seal()`` 的失败
清单只允许出现「no handler bound」，且清单必须与 ``UNBOUND_TOOLS`` ∪
试点 pack 工具集一致；任何交叉引用问题（preview 缺失、补偿工具未注册、
效果信号未登记）都是立即要修的 bug。``tests/test_unified_tool_registry.py``
把这条固化为断言。

平台工具与已收编 ERP 工具的执行体，都是直接委托旧世界的函数对象
（同一个 function，不是复制）：双写期两边行为天然一致，切流只是换查表处。
"""
from __future__ import annotations

from agent.engine.registry import Handler, ToolRegistry
from agent.packs.platform import tools as platform_tools

# Commerce packs are optional: the standalone agent connects to X applications
# via the control plane (application_id → bindings → connectors). When MAPstore
# is present (monolith/test harness), commerce tools are bundled directly; when
# absent, only platform tools are assembled and application tools come from the
# control-plane connector runtime.
try:
    from MAPstore.packs.commerce import cart_recovery, pricing
    from MAPstore.packs.commerce import erp_handlers, erp_tools
    _HAS_COMMERCE_PACK = True
except ImportError:
    _HAS_COMMERCE_PACK = False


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


def build_unified_registry(*, bind_platform_handlers: bool = False,
                           bind_erp_handlers: bool = False) -> ToolRegistry:
    """装配统一注册表（默认不封口，见模块注记）。

    ``bind_platform_handlers=True`` 时绑定平台工具执行体；
    ``bind_erp_handlers=True`` 时绑定 ERP 工具里已收编的 4 个执行体
    （见 ``erp_handlers.build_erp_handlers``）。两者默认都不绑，供只做
    元数据校验的场景使用（避免重依赖导入）。即便两者都 True，
    ``erp_handlers.UNBOUND_TOOLS`` 里的工具仍然没有 handler——
    ``registry.seal()`` 会照实报错，不是本函数的 bug。
    """
    registry = ToolRegistry()
    platform_handlers = _platform_handlers() if bind_platform_handlers else {}
    registry.register_pack(platform_tools.build_pack(), platform_handlers)
    if _HAS_COMMERCE_PACK:
        erp_bound = erp_handlers.build_erp_handlers() if bind_erp_handlers else {}
        registry.register_pack(erp_tools.build_pack(), erp_bound)
        registry.register_pack(cart_recovery.build_pack())
        registry.register_pack(pricing.build_pack())
    return registry


def build_production_registry() -> ToolRegistry:
    """生产装配（三期 3C6-1）：平台 + ERP 两个 pack 全量绑定执行体并封口。

    与 ``build_unified_registry`` 的两点差别，都是刻意的：

    - **不含 ``cart_recovery`` / ``pricing`` 两个试点 pack**——它们的执行体
      是仿真环境的 ``sim.build_handlers(sim)``（作用在 sim 世界对象上），
      把仿真执行体绑进生产注册表等于让假 handler 冒充真的，「诚实绑定」
      明确禁止；试点 pack 的契约声明校验继续由 ``build_unified_registry``
      + 既有测试覆盖，不因此失守。
    - **``seal()`` 必须成功**：``erp_handlers.UNBOUND_TOOLS`` 已清零
      （ERP 16/16，平台 14/14），封口失败是立即要修的 bug，没有可吞的
      合法场景——所以这里直接让 ``RegistryError`` 往上炸，不 try/except。

    返回的是封口后的注册表：不可再注册、跨引用校验（preview 只读性、补偿
    工具存在性、效果信号登记）已全部通过。生产切换（Runner 换查表处）见
    ``agent/execution/tool_registry_bridge.py``——本函数只负责装配，不做
    切换决策。
    """
    registry = ToolRegistry()
    registry.register_pack(platform_tools.build_pack(), _platform_handlers())
    if _HAS_COMMERCE_PACK:
        registry.register_pack(erp_tools.build_pack(),
                               erp_handlers.build_erp_handlers())
    return registry.seal()


def legacy_name_map() -> dict[str, str]:
    """全量旧名 → 统一名映射（平台 + ERP），切流兼容层与测试共用。"""
    base = dict(platform_tools.LEGACY_NAME_MAP)
    if _HAS_COMMERCE_PACK:
        base.update(erp_tools.LEGACY_NAME_MAP)
    return base
