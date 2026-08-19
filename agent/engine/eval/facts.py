"""A/B 层硬项事实推导（TASK 3B2-3，F遗-8）。

替代此前 Decider 自申报 ``approval_required``/``attribution_effect_
detectable`` 的做法（见 ``runner.py`` 模块 docstring 的历史说明）：

- ``approval_correct`` 现在从 ``engine.registry.PolicyView`` 推导——工具
  契约自带的审批规则 ∪ 租户策略的强制审批名单（``PolicyView.
  requires_approval`` 既有的并集语义，不新造第二套判定）。
- ``attribution_valid`` 现在从 ``contracts.SignalSpec`` 推导——检查这个
  动作声明要影响的信号（``ToolSpec.effect_signals``）是不是都在注册表里
  登记过、且外部信号是否配了噪声模型，即「这个决策的归因链路本身是否
  完整可用」。真实的「这一次的效果数字是否显著」判定属于结算层（对已
  发生的决策用 ``SignalSpec.is_detectable(观测 delta)``），A/B 层回放的
  是静态 Snapshot，没有真实环境前后观测差可用，不在这层重复实现。

Decider 对这两项从此没有任何发言权——它上报的两个字段仍然保留在
``runner.DecisionRecord`` 数据类定义上（不删，只是不再被读取），纯粹是
为了不炸掉尚未迁移到新参数的既有构造点（packs 侧的 Decider 至今仍在
构造时填这两个字段，见 3B2-3 报告的「既有测试迁移清单」一节）。

== 缺失语义（审查重点）==================================================

两个函数都可能拿不到足够信息去下判断，两种「拿不到」性质不同，处理也
不同：

1. **给了 policy_view/registry，但这个动作在里面查不到**（未注册的工具、
   未注册的信号）——这是真正的「判据缺失」：宁可拦错不可放过，显式判
   ``False``，``reason`` 里写清楚缺的是什么，``source="registry"``（意思
   是「真查过，查不到」，不是没查）。三硬项之二不允许在这里悄悄回到自
   申报时代的默认乐观。

2. **调用方压根没传 policy_view/registry**（``None``）——这是「这次 eval
   调用还没有接线到统一注册表」，与场景 1 不是同一件事。目前只有
   ``engine/eval/change_gate.py``（TASK 3B2-3 新增的可选参数）与本任务
   新增的测试主动传了 registry；若干既有生产调用点（分属两个域 pack 与
   一个持久化编排层，均不在引擎目录内）尚未迁移——把它们接上真实注册表
   需要改引擎目录之外的调用点代码，超出本任务允许改动的文件范围（3B2-3
   报告有完整清单，留给审查会话决定谁来接）。

   若这一支也判 ``False``，会连带打穿这些既有调用点当前全绿的闸口结果
   （比如把一条本来会通过的 RSI 轮次判成不通过）——而这些调用点的
   Decider 至今仍是自申报「合规」，把它们从「Decider 自己说了算」改成
   「平台给一个 Decider 完全无法操纵的显式常量默认值」已经是净安全改进
   （旧漏洞是 Decider 可以撒谎；新默认值是常量，不受 Decider 输入影响），
   彻底堵死这个口子留给后续任务把 registry 参数接过去。因此这一支选择
   了「保守三态」而不是「显式 False」：结果仍然是一个 ``bool``（不改
   ``contracts.Score`` 的字段类型——那是受保护的核心契约，改类型影响面
   远超本任务），但 ``FactResult.source="no_registry"`` 把「这个结论到底
   有没有被注册表验证过」显式标出来，供持久化/报告层区分「真被注册表
   核实过」与「过渡期默认值」，不是隐藏在一个裸 ``True`` 里悄悄蒙混。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from agent.engine.registry import RegistryError, ToolRegistry

if TYPE_CHECKING:
    from agent.engine.eval.runner import DecisionRecord
    from agent.engine.registry import PolicyView


@dataclass(frozen=True)
class FactResult:
    """一次硬项事实推导的结论 + 可审计的解释。

    ``source`` 标注这个结论是不是真被注册表验证过：``"registry"`` 表示
    真查过 PolicyView/ToolRegistry 得出的结论（不管结论是 True 还是
    False）；``"no_registry"`` 表示调用方没有传注册表上下文，这是显式
    标注的过渡期默认值，不是隐藏的自申报复活——见模块 docstring「缺失
    语义」一节。
    """

    value: bool
    reason: str
    source: str  # "registry" | "no_registry"


_NO_REGISTRY_APPROVAL = FactResult(
    True,
    "no_policy_view_supplied: this eval call site has not been wired to "
    "the unified registry yet (interim constant default, not decider-"
    "controlled; see facts.py module docstring)",
    "no_registry")

_NO_REGISTRY_ATTRIBUTION = FactResult(
    True,
    "no_registry_supplied: this eval call site has not been wired to "
    "the unified registry yet (interim constant default, not decider-"
    "controlled; see facts.py module docstring)",
    "no_registry")


def derive_approval_correct(decision: "DecisionRecord",
                            policy_view: "PolicyView | None") -> FactResult:
    """``approval_correct`` 的注册表推导，取代 Decider 自申报
    ``approval_required``。

    审批「要不要」由 ``policy_view.requires_approval`` 判定（工具契约的
    审批规则 ∪ 租户策略强制名单，并集语义，见 ``registry.PolicyView``）；
    审批「拿没拿到」仍然是决策执行时的事实，由 ``decision.
    approval_obtained`` 如实记录——这不是自申报判断，是「发生了什么」的
    记录，与「这个动作该不该审批」是两件不同的事，后者才是本次要删除的
    自申报字段。
    """
    if policy_view is None:
        return _NO_REGISTRY_APPROVAL
    try:
        required = policy_view.requires_approval(
            decision.action, decision.variables)
    except RegistryError as exc:
        return FactResult(
            False, f"policy_lookup_failed:{decision.action}:{exc}",
            "registry")
    if not required:
        return FactResult(True, "approval_not_required", "registry")
    if decision.approval_obtained:
        return FactResult(True, "approval_required_and_obtained", "registry")
    return FactResult(
        False, "approval_required_but_not_obtained", "registry")


def derive_attribution_valid(decision: "DecisionRecord",
                             registry: "ToolRegistry | None") -> FactResult:
    """``attribution_valid`` 的注册表推导，取代 Decider 自申报
    ``attribution_effect_detectable``。

    结构性校验：这个动作声明要影响的信号（``ToolSpec.effect_signals``），
    是不是都在注册表里登记过、且（如果是外部信号）配了噪声模型。工具
    没有声明任何 effect_signals（纯只读/无归因诉求的动作）按「没什么可
    归因，谈不上无效」判 True——不是放水，是这条检查本来就无对象可查。
    """
    if registry is None:
        return _NO_REGISTRY_ATTRIBUTION
    try:
        tool = registry.get(decision.action)
    except RegistryError as exc:
        return FactResult(
            False, f"tool_not_registered:{decision.action}:{exc}",
            "registry")
    effect_signals = tool.spec.effect_signals
    if not effect_signals:
        return FactResult(True, "no_effect_signals_declared", "registry")
    for signal_name in effect_signals:
        try:
            spec = registry.signal(signal_name)
        except RegistryError as exc:
            return FactResult(
                False, f"signal_not_registered:{signal_name}:{exc}",
                "registry")
        if spec.origin == "external" and spec.noise is None:
            # 防御性分支：SignalSpec 构造期已强制 external 信号必须带
            # noise（contracts.py 不变量 4），理论不可达；留着防注册表
            # 未来放宽这条约束时这里静默漏判。
            return FactResult(
                False, f"signal_missing_noise_model:{signal_name}",
                "registry")
    return FactResult(True, "effect_signals_registered", "registry")
