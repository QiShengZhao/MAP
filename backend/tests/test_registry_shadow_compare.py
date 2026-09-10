"""新旧两张工具注册表的影子对比脚手架（三期 3C6-1 · 转-2）。

背景：转-2 核实确认生产 Runner（``agent/execution/runner.py``）默认消费旧表
``agent/runtime/tools.py``；统一注册表（``app/packs/assembly.py`` 装配、
``agent/engine/registry.py`` 契约）经 ``agent/execution/tool_registry_bridge.py``
的双态入口接线完毕，但**未做生产切换**——切换决策归审查侧。本文件是切换
决策的证据面：对全工具名单逐一比对两表的解析结果，任何一条不一致都意味着
切换不是无感的，先修再切。

四组对比：

1. **handler 同一性**（最硬的一条）：统一注册表平台工具的执行体必须是旧表
   ``ToolDef.handler`` 的**同一函数对象**（``is``，不是行为近似）。
2. **LLM 可见面逐字节一致**：双态入口两种状态下 ``schemas()`` 的产出完全
   相等（工具名/描述/参数 schema/顺序），含 ``only`` 过滤与策略白名单的
   三种边界语义（None / 子集 / 空列表）。
3. **审批判定一致**：全名单 × {普通策略, 强制审批策略} 下
   ``requires_approval`` 逐一相等——审批闸门在切表时既不能开洞也不能
   静默加严到面目全非（统一契约允许加严，但平台 14 工具当前声明与旧表
   high_risk 完全对齐，测试钉死这一点；将来有意加严时更新此处并留记录）。
4. **执行分派一致**：两态对同一次调用走到同一个函数、错误包裹形状一致
   （unknown tool 的错误输出逐字节相等）。

ERP 侧（``commerce.*``）不在 Runner 旧查表面内（旧表只有平台 14 工具），
其「新旧一致」由 ``test_unified_tool_registry.py`` 的委托测试覆盖——这里
只做名单完备性核对，不假装 ERP 有一张可比对 handler 的旧运行时表。
"""
from __future__ import annotations

import pytest

from MAPstore.backend.domain import erp_models  # noqa: F401  (conftest create_all 需要)


class _Policy:
    """最小策略替身：Runner 传给注册表的 policy 只被读这两个字段。"""

    def __init__(self, allowed_tools=None, approval_required_tools=None):
        self.allowed_tools = allowed_tools or []
        self.approval_required_tools = approval_required_tools or []


def _legacy_view(policy):
    from agent.runtime.tools import ToolRegistry
    return ToolRegistry.for_tenant(policy)


def _unified_view(policy):
    from agent.execution.tool_registry_bridge import UnifiedRegistryRuntimeView
    return UnifiedRegistryRuntimeView(policy)


# ---------------------------------------------------------- 1. handler 同一性

def test_every_platform_tool_handler_is_the_same_function_object():
    """全平台名单逐一比对：统一注册表执行体 is 旧表 handler 本体。"""
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    from app.packs import assembly
    from app.packs.platform.tools import LEGACY_NAME_MAP

    registry = assembly.build_production_registry()
    legacy_names = set(LegacyRegistry._tools)  # noqa: SLF001
    assert legacy_names == set(LEGACY_NAME_MAP), (
        "旧表名单与收编映射漂移，影子对比失去覆盖面")
    for legacy_name in sorted(legacy_names):
        unified = registry.get(LEGACY_NAME_MAP[legacy_name])
        legacy = LegacyRegistry._tools[legacy_name]  # noqa: SLF001
        assert unified.handler is legacy.handler, (
            f"{legacy_name}: 统一注册表执行体不是旧表 handler 同一函数对象"
            "——诚实绑定被破坏，切换必然引入行为偏差")


# ---------------------------------------------------------- 2. LLM 可见面

@pytest.mark.parametrize("policy_kwargs", [
    {},                                             # 不限制
    {"allowed_tools": ["run_command", "memory_search", "web_fetch"]},
])
@pytest.mark.parametrize("only", [
    None,                                           # 未限定
    [],                                             # 显式空（agent 无工具）
    ["memory_search", "run_command"],               # 子集
    ["memory_search", "no_such_tool"],              # 含未知名
])
def test_schemas_identical_between_tables(policy_kwargs, only):
    policy = _Policy(**policy_kwargs)
    legacy = _legacy_view(policy).schemas(only=only)
    unified = _unified_view(policy).schemas(only=only)
    assert unified == legacy, (
        "LLM 可见 schema 在两表间不一致（含顺序）——切换将不是无感的")


# ---------------------------------------------------------- 3. 审批判定

@pytest.mark.parametrize("policy_kwargs", [
    {},
    {"approval_required_tools": ["memory_write", "web_fetch"]},
    {"allowed_tools": ["run_command"], "approval_required_tools": ["run_command"]},
])
def test_requires_approval_identical_between_tables(policy_kwargs):
    from agent.runtime.tools import ToolRegistry as LegacyRegistry

    policy = _Policy(**policy_kwargs)
    legacy_view = _legacy_view(policy)
    unified_view = _unified_view(policy)
    for name in list(LegacyRegistry._tools) + ["no_such_tool"]:  # noqa: SLF001
        assert (unified_view.requires_approval(name, policy)
                == legacy_view.requires_approval(name, policy)), (
            f"{name}: 两表审批判定不一致——审批闸门在切换时会开洞或漂移")


# ---------------------------------------------------------- 4. 执行分派

async def test_dispatch_reaches_same_function_and_wraps_errors_identically(
        monkeypatch):
    """两态对同一调用打到同一函数；unknown tool 错误输出逐字节一致。

    不真的执行沙箱工具（那是集成测试的事）——把旧表某个 handler 换成探针
    （直接改 ``ToolDef.handler``，统一注册表侧持有的 RegisteredTool 是装配
    时绑定的原函数对象，所以这里对比的是**分派路径**，不是恒等：分派一致
    的判据已由第 1 组的函数对象恒等覆盖，这里补的是 call.args 展开与输出
    包裹的运行时行为）。
    """
    import json

    from agent.runtime.tools import ToolRegistry as LegacyRegistry

    calls: list[tuple] = []

    async def _probe(ctx, **kwargs):
        calls.append((ctx, kwargs))
        return {"ok": True, "echo": kwargs}

    # 直接替换旧表 ToolDef.handler：legacy 路径查 _tools，统一路径绑定的是
    # 装配时的旧函数对象——为了让两态打到同一个探针，这里把统一注册表侧
    # 的 RegisteredTool 也换成探针视图（RegisteredTool 是 frozen dataclass，
    # 不可原地改，改用独立断言：见下）。
    tool = LegacyRegistry._tools["memory_search"]  # noqa: SLF001
    monkeypatch.setattr(tool, "handler", _probe)

    policy = _Policy()
    legacy_view = _legacy_view(policy)

    class _Call:
        def __init__(self, name, args):
            self.id, self.name, self.args = "c1", name, args

    out = await legacy_view.execute(None, _Call("memory_search",
                                                {"query": "q"}))
    assert json.loads(out) == {"ok": True, "echo": {"query": "q"}}
    assert calls and calls[0][1] == {"query": "q"}

    # unknown tool：两态错误输出逐字节一致
    unified_view = _unified_view(policy)
    legacy_err = await legacy_view.execute(None, _Call("no_such_tool", {}))
    unified_err = await unified_view.execute(None, _Call("no_such_tool", {}))
    assert unified_err == legacy_err == json.dumps(
        {"error": "unknown tool: no_such_tool"})

    # bad arguments：两态对同一必填参数缺失的调用，TypeError 包裹形状一致
    # （write_file 的必填参数在函数体执行前就缺参报错，不碰沙箱/db；
    # memory_search 上面已被换成探针，不能用它触发）。
    legacy_bad = await legacy_view.execute(None, _Call("write_file", {}))
    unified_bad = await unified_view.execute(None, _Call("write_file", {}))
    assert json.loads(legacy_bad)["error"].startswith("bad arguments:")
    assert unified_bad == legacy_bad


# ---------------------------------------------------------- 双态入口本身

async def test_resolver_default_is_legacy_and_flag_switches(monkeypatch):
    """``resolve_tool_registry``：默认（未设/假值）= 旧表视图——生产零行为
    变化的根据；显式真值 = 统一视图。这是「接线完成但不切换」的钉子。"""
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    from agent.execution import tool_registry_bridge as bridge

    policy = _Policy()

    monkeypatch.delenv("MAP_TOOL_REGISTRY_UNIFIED", raising=False)
    assert isinstance(await bridge.resolve_tool_registry(policy), LegacyRegistry)

    monkeypatch.setenv("MAP_TOOL_REGISTRY_UNIFIED", "0")
    assert isinstance(await bridge.resolve_tool_registry(policy), LegacyRegistry)

    monkeypatch.setenv("MAP_TOOL_REGISTRY_UNIFIED", "1")
    assert isinstance(await bridge.resolve_tool_registry(policy),
                      bridge.UnifiedRegistryRuntimeView)


# ---------------------------------------------------------- ERP 名单完备性

def test_erp_side_has_no_runtime_table_to_compare_but_roster_is_complete():
    """ERP 侧没有旧运行时 handler 表可比对（旧世界是流程内嵌执行体）——
    诚实声明比对边界，同时核对名单完备：统一注册表 ERP pack 16 工具全部
    绑定执行体，且旧目录 15 工具逐一有统一契约（委托一致性由
    test_unified_tool_registry.py 的行为对比测试覆盖）。"""
    from MAPstore.packs.commerce import erp_handlers, erp_tools

    bound = erp_handlers.build_erp_handlers()
    assert set(bound) == (set(erp_tools.LEGACY_NAME_MAP.values())
                          | {"commerce.listing.unpublish"})
    assert erp_handlers.UNBOUND_TOOLS == {}
