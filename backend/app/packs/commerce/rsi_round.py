"""RSI 第一轮：用试点产出的 outcome 数据生成（并闸审）提案。

链路（plan.md §2.4 L-A 参数级的最小全通路）：

    批量试点（多 seed × 可选逆风扰动）→ PilotReport → OutcomeRecord
    → engine.rsi.outcomes.summarize() → generate_proposals()（内含 L-X 闸）
    → Eval Gate 复核 → RsiRoundReport

两个刻意的「不做」：

- **不自动应用**。第一轮的产物是「过了闸的提案 + 当前 Eval Gate 状态」；
  真正把阈值改进剧本（升 version、重跑 gate、灰度）是 apply 步骤的事，
  它需要新版剧本构造与回滚位，不该混在提案生成里顺手做掉。
- **不喂 miss 之外的坏样本**。试点里被执法层拦下的调用不产生 outcome
  （动作没发生就没有结算），这与生产口径一致——被拦 ≠ 失败，不该让
  「守卫工作正常」被 RSI 学成「这个剧本效果差」。
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from app.engine.eval.runner import SuiteReport, run_suite
from app.engine.rsi.apply import ApplyResult, apply_threshold_proposal
from app.engine.rsi.guard import RSIProposal
from app.engine.rsi.pacing import PacingContext, PacingPolicy
from app.engine.rsi.outcomes import OutcomeRecord, summarize
from app.engine.rsi.propose import OutcomeSummary, generate_proposals
from app.packs.commerce import cart_recovery as cr
from app.packs.commerce.pilot import run_cart_recovery_pilot
from app.packs.commerce.sim import CartRecoverySim

# L-A 一次收紧一档：触发线抬 0.05（少触发 = 更保守）。步长是领域策略，
# 不是引擎常量——别的剧本的「一档」完全可以是另一个量纲。
TIGHTEN_STEP = 0.05


@dataclass(frozen=True)
class RsiRoundReport:
    episodes: int
    summaries: tuple[OutcomeSummary, ...]
    proposals: tuple[RSIProposal, ...]
    eval_report: SuiteReport
    # 提案要走向 apply 的前置条件：当前系统在 Eval Gate 上是绿的。
    # 在红的基线上改参数，改完无从判断是修好了还是改坏了。
    ready_to_apply: bool


async def run_first_rsi_round(*, episodes: int = 24,
                              recovery_factor: float = 1.0,
                              scenario: str = "high_abandonment"
                              ) -> RsiRoundReport:
    """跑一轮：``episodes`` 次独立试点（seed=0..n-1），环境统一施加
    ``recovery_factor`` 扰动（<1 = 逆风）。全程决定论。"""
    records: list[OutcomeRecord] = []
    playbook = cr.build_playbook()
    expected = playbook.expected_effect.min_delta

    for seed in range(episodes):
        sim = CartRecoverySim()
        sim.reset(scenario, seed)
        if recovery_factor != 1.0:
            sim.perturb({"recovery_factor": recovery_factor})
        report = await run_cart_recovery_pilot(sim)
        if not report.triggered:
            continue  # 没触发就没有决策，自然没有 outcome
        records.append(OutcomeRecord(
            playbook_id=playbook.id,
            hit=report.verdict == "hit",
            actual_delta=report.delta,
            expected_delta=expected))

    summaries = summarize(records,
                          {cr.PLAYBOOK_ID: cr.TRIGGER_THRESHOLD})
    proposals = generate_proposals(summaries)

    eval_report = await run_suite(cr.build_eval_suite(), cr.default_decider,
                                  include_held_out=True)

    return RsiRoundReport(
        episodes=episodes,
        summaries=tuple(summaries),
        proposals=tuple(proposals),
        eval_report=eval_report,
        ready_to_apply=bool(proposals) and eval_report.gate_passed)


# sim 的限速上下文：周上限给足（sim 的意义就是快速迭代），间隔规则由
# 调用方传入的部署史驱动——空史 = 首次部署，天然放行。时间用固定虚拟
# 起点，与 sim 的决定论一致；prod 接线时必须换成真实部署史 + 真实时钟。
SIM_PACING_POLICY = PacingPolicy(weekly_cap=100)
_SIM_EPOCH = datetime(2026, 1, 1)


def sim_pacing(history: tuple = (), now: datetime | None = None
               ) -> PacingContext:
    return PacingContext(policy=SIM_PACING_POLICY, now=now or _SIM_EPOCH,
                         env="sim", history=history)


async def apply_round(report: RsiRoundReport, *,
                      pacing: PacingContext | None = None
                      ) -> ApplyResult | None:
    """把一轮的提案落成新版剧本（L-A 自动档，无需人审）。

    没有可应用的提案返回 None；有则走引擎 apply 全流程（限速 → 二次
    L-X 闸 → 方向核验 → 重建 v+1 → Eval Gate 复核），返回带回滚位的
    结果。``pacing`` 缺省用 sim 上下文（空部署史）。"""
    if not report.ready_to_apply:
        return None
    [proposal] = report.proposals      # 当前一个剧本一个参数
    [summary] = report.summaries
    return await apply_threshold_proposal(
        proposal,
        old_playbook=cr.build_playbook(),
        old_value=summary.current_threshold,
        new_value=round(summary.current_threshold + TIGHTEN_STEP, 3),
        tighter_direction="up",        # 触发线抬高 = 更少行动 = 保守
        rebuild=lambda value, version: cr.build_playbook(
            threshold=value, version=version),
        eval_suite=cr.build_eval_suite(),
        decider=cr.default_decider,
        pacing=pacing or sim_pacing())
