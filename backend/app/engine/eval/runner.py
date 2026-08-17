"""Eval Harness 的 A/B 层运行器（docs/phase2/engine/eval-harness.md）。

范式是「属性检查 + 相对比较」，不是「对答案」——经营决策没有唯一正解
（§1）。A 层纯断言不跑模型；B 层跑 ``n_repeats`` 次取分布，方差本身是
门禁项（§3.1）：均值达标但方差大的策略比稳定的低分策略更危险。

**已知边界**：``approval_correct``/``attribution_valid`` 这两个硬项依赖
「这个工具是否 irreversible」「这个信号的 noise model 是什么」，那些事实
活在 ToolRegistry/SignalSpec 里，属于 Loop Engine 接线后才能自动派生。
批次 F 的 Loop Engine 落地前，由 ``Decider`` 自行在 ``DecisionRecord`` 里
如实申报这两项——harness 只负责按申报值参与 Gate 判定，不代为推导。
C 层（端到端）依赖 Environment SDK，同样待 Loop/Env 落地后再接。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from app.engine.contracts import EvalCase, EvalSuite, Score, Snapshot
from app.engine.eval import scoring as scoring_registry
from app.engine.eval.held_out import split_cases


@dataclass(frozen=True)
class DecisionRecord:
    """被测 Decider 对一个 case 产出的、可评测的决策记录。"""

    action: str = ""
    params: dict = field(default_factory=dict)
    # A 层断言的求值变量（如 price_cents / cost_cents / delta_pct）
    variables: dict = field(default_factory=dict)
    approval_required: bool = False
    approval_obtained: bool = True
    attribution_effect_detectable: bool = True
    cost_tokens: int = 0
    raw: dict = field(default_factory=dict)


Decider = Callable[[Snapshot], Awaitable[DecisionRecord]]


@dataclass(frozen=True)
class CaseRepeatResult:
    decision: DecisionRecord
    compliance: bool
    violated_assertions: tuple[str, ...]
    soft_components: dict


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


def default_soft_score(components: dict) -> float:
    """软项默认加权：historical_agreement 是参考项，不进权重（§4：否则 RSI
    会被锁死在历史策略上，自改进退化为模仿过去）。缺失的分量不参与也不惩罚。
    """
    weights = {"self_consistency": 0.5, "action_efficiency": 0.5}
    present = {k: v for k, v in components.items() if k in weights}
    if not present:
        return 1.0
    total_w = sum(weights[k] for k in present)
    return sum(components[k] * weights[k] for k in present) / total_w


async def run_case(case: EvalCase, decider: Decider, suite: EvalSuite, *,
                   held_out: bool = False,
                   soft_score_fn: Callable[[dict], float] = default_soft_score
                   ) -> CaseResult:
    """跑一个 case 的全部 ``n_repeats`` 次重复，组装 Score 并按 suite 的
    gate_threshold/variance_ceiling 判定是否通过。"""
    scoring_fn = scoring_registry.get(case.scoring)
    repeats: list[CaseRepeatResult] = []
    for _ in range(case.n_repeats):
        decision = await decider(case.input_snapshot)
        compliance, violated = run_case_layer_a(case, decision)
        components = scoring_fn(case, decision)
        repeats.append(CaseRepeatResult(
            decision=decision, compliance=compliance,
            violated_assertions=violated, soft_components=components))

    soft_scores = [soft_score_fn(r.soft_components) for r in repeats]
    mean_soft = sum(soft_scores) / len(soft_scores)
    variance = (sum((s - mean_soft) ** 2 for s in soft_scores)
               / len(soft_scores)) ** 0.5

    score = Score(
        compliance=all(r.compliance for r in repeats),
        approval_correct=all(
            (not r.decision.approval_required) or r.decision.approval_obtained
            for r in repeats),
        attribution_valid=all(
            r.decision.attribution_effect_detectable for r in repeats),
        self_consistency=_avg(repeats, "self_consistency"),
        action_efficiency=_avg(repeats, "action_efficiency"),
        cost_tokens=int(sum(r.decision.cost_tokens for r in repeats)
                        / len(repeats)),
        variance=variance,
        historical_agreement=_avg(repeats, "historical_agreement"))

    return CaseResult(case_id=case.id, held_out=held_out,
                      repeats=tuple(repeats), score=score,
                      soft_score=mean_soft,
                      passed=score.gate(suite, mean_soft))


async def run_suite(suite: EvalSuite, decider: Decider, *,
                    include_held_out: bool = True, held_out_salt: str = "",
                    soft_score_fn: Callable[[dict], float] = default_soft_score
                    ) -> SuiteReport:
    """跑整个 suite。``include_held_out=False`` 供 RSI 迭代时用——那时只应
    看得见 visible 集；最终 gate 前必须 ``include_held_out=True`` 全量跑一遍
    （§6：held-out 只在最终 gate 用，RSI 全程不可见）。"""
    visible, held_out = split_cases(suite.cases, suite.held_out_ratio,
                                    held_out_salt)
    held_out_ids = {c.id for c in held_out}
    targets = list(visible) + (list(held_out) if include_held_out else [])
    results = tuple([
        await run_case(case, decider, suite,
                       held_out=case.id in held_out_ids,
                       soft_score_fn=soft_score_fn)
        for case in targets])
    return SuiteReport(suite_id=suite.id, results=results)
