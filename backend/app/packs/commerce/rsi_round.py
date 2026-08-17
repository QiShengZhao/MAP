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

from app.engine.eval import scoring as scoring_registry
from app.engine.eval.e2e import EpisodeResult, PerturbationCheck
from app.engine.eval.runner import SuiteReport, run_suite
from app.engine.rsi.apply import ApplyResult, apply_threshold_proposal
from app.engine.rsi.deployment_history import (DeploymentHistoryRepo,
                                                load_pacing_context)
from app.engine.rsi.guard import RSIProposal
from app.engine.rsi.pacing import PacingContext, PacingPolicy
from app.engine.rsi.outcomes import OutcomeRecord, summarize
from app.engine.rsi.propose import OutcomeSummary, generate_proposals
from app.engine.contracts import EvalCase, Expr, Playbook, Snapshot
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
# ``sim_pacing`` 保持同步、保持原签名——``prompt_variants.py``/
# ``structure_rsi_round.py``/``sandbox_bridge_round.py`` 都在同步上下文
# 里直接调用它构造默认 pacing，改成 async 会连带炸穿这些既有调用点。
# 真正“从 repo 读史”的能力由下面的 ``sim_pacing_from_repo``（新增的异步
# 版本）提供——调用方需要接 repo 时显式换用它，不强迫所有既有调用点
# 一起变 async。
SIM_PACING_POLICY = PacingPolicy(weekly_cap=100)
_SIM_EPOCH = datetime(2026, 1, 1)

PERTURBATION_SCORING_NAME = "commerce.cart_recovery.scoring.perturbation"


def sim_pacing(history: tuple = (), now: datetime | None = None
               ) -> PacingContext:
    return PacingContext(policy=SIM_PACING_POLICY, now=now or _SIM_EPOCH,
                         env="sim", history=history)


async def sim_pacing_from_repo(history_repo: DeploymentHistoryRepo,
                               now: datetime | None = None) -> PacingContext:
    """``sim_pacing`` 的 repo 版本：真的从 ``history_repo`` 读部署史，而不
    是接一份调用方现造的静态列表——补 F-20 之后一直没人写的那道缺口：
    apply 成功后没有任何代码把记录写回，连续两次 apply 因此永远被判
    「首次部署」天然放行。``apply_round`` 传了 ``history_repo`` 时走这
    条路。"""
    return await load_pacing_context(
        history_repo, SIM_PACING_POLICY, env="sim", now=now or _SIM_EPOCH)


def _score_cart_recovery_episode(case: EvalCase, episode: EpisodeResult
                                 ) -> dict:
    """C 层扰动检查用的软项打分：本检查只关心「±50% 扰动下动作是否还
    落地」这条硬项（走 assertions），软项给固定满分——不重复 B 层
    ``_score_cart_recovery`` 已经覆盖的折扣效率判断。"""
    return {"self_consistency": 1.0, "action_efficiency": 1.0}


def build_perturbation_check(playbook: Playbook, *, seed: int = 7
                             ) -> PerturbationCheck:
    """cart_recovery 的 ±50% 扰动准入检查（docs/phase2/plan.md §3.4 硬
    规则 2，唯一领域实例的落地）。

    用 ``high_abandonment`` 场景——``recovery_factor`` 只影响结算阶段的
    挽回概率，不影响触发判定用的 ``abandoned_rate``，所以剧本在 0.5x/
    1.5x 两档扰动下都必然触发、必然发出至少一张券；断言据此写死
    ``coupons_issued_today >= 1``，验证的是「策略在环境参数大幅波动下
    仍然会真的采取行动」，不依赖某一组特定参数才work——过拟合到单一
    参数组合的策略在这里会被拦下。
    """
    scoring_registry.register(PERTURBATION_SCORING_NAME,
                              _score_cart_recovery_episode)
    case = EvalCase(
        id="high_abandonment", domain=cr.DOMAIN,
        input_snapshot=Snapshot(
            signals={cr.SIGNAL_ABANDONED_RATE: 0.45}, memory_hits=(),
            objective_id=cr.OBJECTIVE_ID,
            available_tools=(cr.TOOL_LIST_ABANDONED, cr.TOOL_COUPON_ISSUE,
                             cr.TOOL_COUPON_REVOKE, cr.TOOL_MESSAGE_PREVIEW,
                             cr.TOOL_MESSAGE_SEND),
            playbook_id=playbook.id, playbook_version=playbook.version,
            clock="2026-01-01T00:00:00"),
        assertions=(Expr.compile("after_coupons_issued_today >= 1"),),
        scoring=PERTURBATION_SCORING_NAME, n_repeats=1)

    async def episode(sim: CartRecoverySim) -> EpisodeResult:
        report = await run_cart_recovery_pilot(sim, playbook=playbook)
        return EpisodeResult(
            actions_taken=tuple(name for name, _ in report.executed),
            cost_tokens=0)

    return PerturbationCheck(
        case=case, environment_factory=CartRecoverySim,
        episode=episode, perturb_params={"recovery_factor": 1.0}, seed=seed)


async def apply_round(report: RsiRoundReport, *,
                      pacing: PacingContext | None = None,
                      history_repo: DeploymentHistoryRepo | None = None,
                      perturbation: PerturbationCheck | None | bool = None
                      ) -> ApplyResult | None:
    """把一轮的提案落成新版剧本（L-A 自动档，无需人审）。

    没有可应用的提案返回 None；有则走引擎 apply 全流程（限速 → 二次
    L-X 闸 → 方向核验 → 重建 v+1 → ±50% 扰动门 → Eval Gate 复核），返回
    带回滚位的结果。``pacing`` 缺省用 sim 上下文（按 ``history_repo`` 是
    否给出决定是否读真实历史）。

    ``perturbation`` 缺省（``None``）会自动为这次改动构造一份针对新版
    剧本的 ``PerturbationCheck``（``build_perturbation_check``）——
    commerce cart_recovery 是全仓唯一真正实例化的领域，「不跑扰动门就
    过不了闸」在这里默认生效，不需要调用方每次手动传。显式传
    ``False`` 才会跳过扰动门（保留给需要绕开仿真开销的场景，如单测里
    只想验证限速/L-X 这类与扰动门无关的分支）。"""
    if not report.ready_to_apply:
        return None
    [proposal] = report.proposals      # 当前一个剧本一个参数
    [summary] = report.summaries
    new_value = round(summary.current_threshold + TIGHTEN_STEP, 3)
    old_playbook = cr.build_playbook()
    new_playbook_preview = cr.build_playbook(
        threshold=new_value, version=old_playbook.version + 1)

    if pacing is not None:
        resolved_pacing = pacing
    elif history_repo is not None:
        resolved_pacing = await sim_pacing_from_repo(history_repo)
    else:
        resolved_pacing = sim_pacing()
    if perturbation is False:
        resolved_perturbation = None
    elif perturbation is None:
        resolved_perturbation = build_perturbation_check(new_playbook_preview)
    else:
        resolved_perturbation = perturbation

    return await apply_threshold_proposal(
        proposal,
        old_playbook=old_playbook,
        old_value=summary.current_threshold,
        new_value=new_value,
        tighter_direction="up",        # 触发线抬高 = 更少行动 = 保守
        rebuild=lambda value, version: cr.build_playbook(
            threshold=value, version=version),
        eval_suite=cr.build_eval_suite(),
        decider=cr.default_decider,
        pacing=resolved_pacing,
        history_repo=history_repo,
        perturbation=resolved_perturbation)
