"""Eval Harness 的 A/B 层运行器（docs/phase2/engine/eval-harness.md）。

范式是「属性检查 + 相对比较」，不是「对答案」——经营决策没有唯一正解
（§1）。A 层纯断言不跑模型；B 层跑 ``n_repeats`` 次取分布，方差本身是
门禁项（§3.1）：均值达标但方差大的策略比稳定的低分策略更危险。

**硬项事实来源（TASK 3B2-3，F遗-8，取代下面这段已废止的历史说明）**：
``approval_correct``/``attribution_valid`` 这两个硬项曾经由 ``Decider``
在 ``DecisionRecord`` 里自行申报（``approval_required``/
``attribution_effect_detectable`` 两个字段）——harness 只按申报值参与
Gate 判定，不代为推导。这条自申报路径自 3B2-3 起已删除：两项改由
``engine.eval.facts`` 从统一注册表（``engine.registry.ToolRegistry``/
``PolicyView``、``contracts.SignalSpec``）推导，``run_case``/
``run_suite`` 新增可选关键字参数 ``registry``/``policy`` 把注册表上下文
接进来。``DecisionRecord`` 上原来的两个自申报字段仍然保留在数据类定义
上（不删，只是不再被读取）——纯粹是为了不炸掉尚未迁移到新参数的既有
构造点；真正决定这两个硬项的只有 ``facts.py`` 的推导逻辑，Decider 对
它们已经没有任何发言权。``approval_obtained`` 不属于这次删除范围：它
记录的是「审批拿没拿到」这个执行事实，不是「该不该审批」的自我判断，
继续被推导逻辑读取。

调用方没有传 ``registry``（``registry=None``，多数既有调用点目前仍是
这个状态）时，两项各自退回一个 Decider 完全无法操纵的显式常量默认值
（``facts.py`` 模块 docstring「缺失语义」一节详述取舍理由、已知未迁移
调用点与「拿到了注册表但这个动作查不到」时会显式判 False 的区别）。

C 层（端到端）依赖 Environment SDK，同样待 Loop/Env 落地后再接，其
``EpisodeResult`` 自行申报硬项的旧模式暂不受本次改动影响（见 ``e2e.py``
模块 docstring）。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from agent.engine.contracts import EvalCase, EvalSuite, Score, Snapshot
from agent.engine.eval import facts
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.held_out import split_cases
from agent.engine.registry import ToolRegistry


@dataclass(frozen=True)
class DecisionRecord:
    """被测 Decider 对一个 case 产出的、可评测的决策记录。"""

    action: str = ""
    params: dict = field(default_factory=dict)
    # A 层断言的求值变量（如 price_cents / cost_cents / delta_pct）
    variables: dict = field(default_factory=dict)
    # 已废弃（TASK 3B2-3）：曾经是 Decider 自申报「这个动作要不要审批」，
    # 现在 approval_correct 改由 facts.derive_approval_correct 从注册表
    # 推导，本字段不再被 run_case 读取。字段本身留在数据类上只是为了不
    # 炸掉尚未迁移的既有构造点（见 3B2-3 报告的既有测试/pack 迁移清单）。
    approval_required: bool = False
    # 未废弃：审批「拿没拿到」是决策执行时的事实记录，不是自我判断，
    # 继续被 facts.derive_approval_correct 读取。
    approval_obtained: bool = True
    # 已废弃（TASK 3B2-3）：曾经是 Decider 自申报「这次效果能不能被探测
    # 到」，现在 attribution_valid 改由 facts.derive_attribution_valid 从
    # 注册表推导，本字段不再被 run_case 读取，理由同 approval_required。
    attribution_effect_detectable: bool = True
    cost_tokens: int = 0
    # 自报延迟（毫秒，TASK 3B6-3）：与 cost_tokens 同一模式——引擎不测量
    # 时间（引擎不做任何 wall-clock 调用，保持纯度），由 Decider 如实
    # 申报它自己观测到的耗时。打分函数可以读它（比如换算成
    # scoring.latency_soft_score() 再放进 soft_components["latency_score"]），
    # 也可以不读——默认 0.0 不强迫任何 domain 使用这条通路。
    latency_ms: float = 0.0
    raw: dict = field(default_factory=dict)


Decider = Callable[[Snapshot], Awaitable[DecisionRecord]]


@dataclass(frozen=True)
class CaseRepeatResult:
    decision: DecisionRecord
    compliance: bool
    violated_assertions: tuple[str, ...]
    soft_components: dict
    # TASK 3B2-3：这一次重复的两个硬项事实推导结论（含可审计的 reason/
    # source），供持久化/报告层看清楚"为什么"，不止是折叠后的 bool。
    approval_fact: facts.FactResult
    attribution_fact: facts.FactResult


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    held_out: bool
    repeats: tuple[CaseRepeatResult, ...]
    score: Score
    soft_score: float
    passed: bool


@dataclass(frozen=True)
class SuiteReport:
    suite_id: str
    results: tuple[CaseResult, ...]

    @property
    def visible(self) -> tuple[CaseResult, ...]:
        return tuple(r for r in self.results if not r.held_out)

    @property
    def held_out(self) -> tuple[CaseResult, ...]:
        return tuple(r for r in self.results if r.held_out)

    @property
    def visible_count(self) -> int:
        return len(self.visible)

    @property
    def held_out_count(self) -> int:
        return len(self.held_out)

    @staticmethod
    def _pass_rate(results: tuple[CaseResult, ...]) -> float | None:
        """空集返回 ``None``，不是 1.0——「没有样本」和「全部通过」是两回事，
        必须可区分（TASK 3B6-0：held-out 空集此前显示满分，把零覆盖伪装成
        100% 通过，是本仓库「判据静默做错事」模式在评测层的变体）。持久化/
        展示层看到 ``None`` 应渲染「样本不足 / not_applicable」，不能当 0
        或 1 处理。"""
        return (sum(1 for r in results if r.passed) / len(results)
                if results else None)

    @property
    def pass_rate(self) -> float | None:
        return self._pass_rate(self.results)

    @property
    def visible_pass_rate(self) -> float | None:
        return self._pass_rate(self.visible)

    @property
    def held_out_pass_rate(self) -> float | None:
        return self._pass_rate(self.held_out)

    @property
    def gate_passed(self) -> bool:
        """整体是否过闸：全部 case（含 held-out）都必须过，且必须至少有
        一个 case 产出结果。

        空 ``results`` 显式判 False，不做真空 True（``all(())`` 天然为
        真，若不特判会把「suite 没有跑出任何样本」悄悄放行成「过闸」）。
        普查未发现任何依赖「空 suite 应该过闸」的合法路径——
        ``change_gate.gate_change`` 与 ``rsi_round.run_first_rsi_round``
        都只在真的跑过 eval 后才看这个字段，没有调用方期待零样本时放行；
        ``EvalSuite``（contracts 层，本任务不改）也没有保证 ``cases`` 非空
        的构造期校验，所以运行期必须在这里兜底，而不是假设永远有样本。
        零样本理应是「没法判定，别放行」，与硬项/方差门禁一样对待——
        样本不足不能被静默计成合格。"""
        return bool(self.results) and all(r.passed for r in self.results)


def run_case_layer_a(case: EvalCase, decision: DecisionRecord
                     ) -> tuple[bool, tuple[str, ...]]:
    """A 层：纯断言，不跑模型。返回 (compliance, 被违反的断言原文)。"""
    violated = tuple(expr.source for expr in case.assertions
                     if not expr.evaluate(decision.variables))
    return (not violated), violated


def _avg(repeats: tuple[CaseRepeatResult, ...], key: str) -> float:
    vals = [r.soft_components.get(key, 0.0) for r in repeats]
    return sum(vals) / len(vals) if vals else 0.0


def weighted_soft_score(components: dict, weights: dict[str, float]) -> float:
    """通用加权聚合：给定分量 dict 与权重 dict，只对权重严格 > 0 的交集
    键做加权平均。``default_soft_score`` 是它在固定默认权重下的特化——
    新增一个软项维度（如 TASK 3B6-3 的 ``latency_score``）不需要改
    ``default_soft_score`` 本身，调用方直接用这个通用版本传入自定义权重
    即可，``latency_score`` 走的是与 ``self_consistency``/
    ``action_efficiency`` 完全相同的机制，只是默认权重表里不含它，因此
    不改变任何既有 suite 的门禁行为——这是它的「软项通路」落点：通路
    已存在、可用，是否真正参与某个 suite 的打分是调用方的选择，不是
    引擎强加的。
    """
    present = {k: v for k, v in components.items()
              if k in weights and weights[k] > 0}
    if not present:
        return 1.0
    total_w = sum(weights[k] for k in present)
    return sum(components[k] * weights[k] for k in present) / total_w


def default_soft_score(components: dict) -> float:
    """软项默认加权：historical_agreement 是参考项，不进权重（§4：否则 RSI
    会被锁死在历史策略上，自改进退化为模仿过去）。缺失的分量不参与也不惩罚。
    """
    return weighted_soft_score(
        components, {"self_consistency": 0.5, "action_efficiency": 0.5})


async def run_case(case: EvalCase, decider: Decider, suite: EvalSuite, *,
                   held_out: bool = False,
                   registry: ToolRegistry | None = None,
                   policy: Any = None,
                   soft_score_fn: Callable[[dict], float] = default_soft_score
                   ) -> CaseResult:
    """跑一个 case 的全部 ``n_repeats`` 次重复，组装 Score 并按 suite 的
    gate_threshold/variance_ceiling 判定是否通过。

    ``registry``/``policy``（TASK 3B2-3）：把统一注册表上下文接进来，供
    ``facts.derive_approval_correct``/``derive_attribution_valid`` 推导
    两个硬项事实。``registry=None``（缺省）时两项各退回一个 Decider 无法
    操纵的显式默认值——语义细节见 ``facts.py`` 模块 docstring。
    """
    scoring_fn = scoring_registry.get(case.scoring)
    policy_view = registry.for_policy(policy) if registry is not None else None
    repeats: list[CaseRepeatResult] = []
    for _ in range(case.n_repeats):
        decision = await decider(case.input_snapshot)
        compliance, violated = run_case_layer_a(case, decision)
        components = scoring_fn(case, decision)
        approval_fact = facts.derive_approval_correct(decision, policy_view)
        attribution_fact = facts.derive_attribution_valid(decision, registry)
        repeats.append(CaseRepeatResult(
            decision=decision, compliance=compliance,
            violated_assertions=violated, soft_components=components,
            approval_fact=approval_fact, attribution_fact=attribution_fact))

    soft_scores = [soft_score_fn(r.soft_components) for r in repeats]
    mean_soft = sum(soft_scores) / len(soft_scores)
    variance = (sum((s - mean_soft) ** 2 for s in soft_scores)
               / len(soft_scores)) ** 0.5

    score = Score(
        compliance=all(r.compliance for r in repeats),
        approval_correct=all(r.approval_fact.value for r in repeats),
        attribution_valid=all(r.attribution_fact.value for r in repeats),
        self_consistency=_avg(repeats, "self_consistency"),
        action_efficiency=_avg(repeats, "action_efficiency"),
        cost_tokens=int(sum(r.decision.cost_tokens for r in repeats)
                        / len(repeats)),
        variance=variance,
        historical_agreement=_avg(repeats, "historical_agreement"),
        latency_score=_avg(repeats, "latency_score"))

    return CaseResult(case_id=case.id, held_out=held_out,
                      repeats=tuple(repeats), score=score,
                      soft_score=mean_soft,
                      passed=score.gate(suite, mean_soft))


async def run_suite(suite: EvalSuite, decider: Decider, *,
                    include_held_out: bool = True, held_out_salt: str = "",
                    registry: ToolRegistry | None = None,
                    policy: Any = None,
                    soft_score_fn: Callable[[dict], float] = default_soft_score
                    ) -> SuiteReport:
    """跑整个 suite。``include_held_out=False`` 供 RSI 迭代时用——那时只应
    看得见 visible 集；最终 gate 前必须 ``include_held_out=True`` 全量跑一遍
    （§6：held-out 只在最终 gate 用，RSI 全程不可见）。

    ``registry``/``policy``：透传给每个 ``run_case``，见其 docstring。
    """
    visible, held_out = split_cases(suite.cases, suite.held_out_ratio,
                                    held_out_salt)
    held_out_ids = {c.id for c in held_out}
    targets = list(visible) + (list(held_out) if include_held_out else [])
    results = tuple([
        await run_case(case, decider, suite,
                       held_out=case.id in held_out_ids,
                       registry=registry, policy=policy,
                       soft_score_fn=soft_score_fn)
        for case in targets])
    return SuiteReport(suite_id=suite.id, results=results)
