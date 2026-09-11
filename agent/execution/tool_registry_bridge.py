"""Runner 工具解析的双态接线点（三期 3C6-1 · 转-2）。

转-2 核实结论：生产 Runner（``execution/runner.py``）此前一直消费旧注册表
``agent/runtime/tools.py``（``ToolRegistry.for_tenant`` → ``schemas`` /
``requires_approval`` / ``execute`` 一整条查表-分派链），统一注册表
（``agent/engine/registry.py`` + ``app/packs/assembly.py``）在执行路径上没有
任何消费方（此前唯一消费方是 ``trajectory_archive.py`` 的元数据查询）。
本模块就是缺的那段接线：给 Runner 一个**唯一**的查表入口
``resolve_tool_registry()``，两态可切：

- **默认（现状）**：返回旧注册表的 ``for_tenant`` 视图——行为与接线前
  逐字节一致，不做任何生产切换。
- **``MAP_TOOL_REGISTRY_UNIFIED=1``**：返回 ``UnifiedRegistryRuntimeView``
  ——以旧运行时接口适配统一注册表（``assembly.build_production_registry()``
  封口后的那张）。LLM 可见面保持旧名（``LEGACY_NAME_MAP`` 反向映射），
  schema 逐字段与旧表一致（由 ``tests/test_unified_tool_registry.py``
  钉死），执行体是**同一批函数对象**（``_platform_handlers`` 委托），
  因此两态在 Runner 侧应当不可区分——「应当」由影子对比测试
  （``tests/test_registry_shadow_compare.py``）逐工具验证，切换决策
  （把环境变量在生产打开）归审查侧，不在本模块内做。

为什么开关是环境变量而不是 ``app/config.py`` 的 settings 字段：3C6-1 的
任务边界明确不动 ``config.py``；等审查侧拍板切换时，把这个开关正式化成
settings 字段（或直接删掉双态、只留统一路径）都是那次变更的一部分。

范围诚实声明：本视图只覆盖 Runner 的工具面——旧注册表登记的 14 个平台
工具（它们的统一注册表执行体就是旧表 handler 本体，签名同为
``(ctx, **kwargs)``）。``commerce.*`` 工具的 handler 协议是
``(payload: dict)``（见 ``erp_handlers``），不属于 Runner 的旧查表面，
不在本视图内冒充可执行。另外 ``execution/workflow.py``（703/1370 两处）
也直接消费旧表——那是 workflow 引擎自己的解析点，切换时同样换成本模块
入口即可，本次只接 Runner（转-2 的核实对象）。
"""
from __future__ import annotations

import json
import os

_ENV_FLAG = "MAP_TOOL_REGISTRY_UNIFIED"
_TRUTHY = {"1", "true", "yes", "on"}

# 生产注册表进程内单例：封口后不可变，重复装配纯属浪费；延迟到第一次
# 统一态解析才装配（默认态完全不 import packs 的重依赖链）。
_production_registry = None


def _unified_registry():
    global _production_registry
    if _production_registry is None:
        from agent.packs import assembly
        _production_registry = assembly.build_production_registry()
    return _production_registry


class UnifiedRegistryRuntimeView:
    """以旧注册表运行时接口（``schemas``/``requires_approval``/``execute``）
    暴露统一注册表的平台工具子集。

    三条适配原则：

    1. **LLM 可见面用旧名**：存量 agent 配置（``tool_names``）、租户策略
       （``allowed_tools``/``approval_required_tools``）、历史轨迹里全是
       旧名；切表不改名，改名是另一个（需要迁移存量数据的）决策。
    2. **审批只加严不放松**：统一契约 ``ApprovalRule.always`` ∪ 租户策略
       强制名单，与旧表 ``high_risk or in policy list`` 的判定并集语义
       一致；带 ``when`` 条件的规则在「只有工具名」的判定面上拿不到真实
       变量，一律按需要审批处理（宁可多审，不可漏审）。
    3. **执行语义逐字节复刻旧表 ``execute``**：同样的 unknown-tool /
       TypeError / Exception 三段错误包裹——Runner 及其测试依赖这些错误
       输出的确切形状。
    """

    def __init__(self, policy) -> None:
        from agent.packs.platform.tools import LEGACY_NAME_MAP

        registry = _unified_registry()
        allowed = set(getattr(policy, "allowed_tools", None) or [])
        self._by_legacy_name = {}
        for legacy_name, unified_name in LEGACY_NAME_MAP.items():
            if allowed and legacy_name not in allowed:
                continue
            self._by_legacy_name[legacy_name] = registry.get(unified_name)

    def schemas(self, only=None):
        # None = 未限定（策略白名单内的全部工具）
        # [] = 显式限定为空（agent 未配置工具 → 不暴露任何工具）
        # ——与旧表 ToolRegistry.schemas 的语义逐字一致。
        if only is None:
            items = self._by_legacy_name.items()
        else:
            wanted = set(only)
            items = [(n, r) for n, r in self._by_legacy_name.items()
                     if n in wanted]
        return [{"type": "function", "function": {
            "name": legacy_name,
            "description": reg.spec.description,
            "parameters": reg.spec.input_schema,
        }} for legacy_name, reg in items]

    def requires_approval(self, name, policy):
        reg = self._by_legacy_name.get(name)
        if reg is None:
            return False
        approval = reg.spec.approval
        if approval.always or approval.when is not None:
            return True
        return name in (getattr(policy, "approval_required_tools", None) or [])

    async def execute(self, ctx, call):
        reg = self._by_legacy_name.get(call.name)
        if reg is None:
            return json.dumps({"error": f"unknown tool: {call.name}"})
        try:
            out = await reg.handler(ctx, **call.args)
            return out if isinstance(out, str) else json.dumps(
                out, ensure_ascii=False)
        except TypeError as e:
            return json.dumps({"error": f"bad arguments: {e}"})
        except Exception as e:
            return json.dumps({"error": str(e)})


async def resolve_tool_registry(policy, application_id="", env=None):
    """Runner 工具解析的唯一查表入口（双态客户端 + 控制面桥接）。

    三条路径：

    1. **application_id 非空** → 查控制面发现应用能力，返回
       ``ApplicationRegistryView``（平台工具 + 应用工具合并视图）。
       这是配置中心 → 执行层桥接的核心路径。
    2. **默认（未设/假值 ``MAP_TOOL_REGISTRY_UNIFIED``）** → 旧注册表
       ``ToolRegistry.for_tenant(policy)`` 视图——生产零行为变化。
    3. **``MAP_TOOL_REGISTRY_UNIFIED=1``** → 统一注册表适配视图。

    ``env`` 默认从 ``Settings.MAP_AGENT_ENV`` 读取（``"sim"``），仅在
    application_id 非空时用于控制面查询。
    """
    if application_id:
        from agent.control_plane.runtime_factory import (
            build_application_registry_view,
        )
        from map_platform.config import settings
        resolved_env = env or settings.MAP_AGENT_ENV.strip().lower()
        if os.getenv(_ENV_FLAG, "").strip().lower() in _TRUTHY:
            platform_view = UnifiedRegistryRuntimeView(policy)
        else:
            from agent.runtime.tools import ToolRegistry as LegacyRegistry
            platform_view = LegacyRegistry.for_tenant(policy)
        return await build_application_registry_view(
            platform_view, policy, application_id, resolved_env)

    if os.getenv(_ENV_FLAG, "").strip().lower() in _TRUTHY:
        return UnifiedRegistryRuntimeView(policy)
    from agent.runtime.tools import ToolRegistry as LegacyRegistry
    return LegacyRegistry.for_tenant(policy)
