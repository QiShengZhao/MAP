"""engine/rsi/pacing.py：部署限速（plan.md §6「限速被绕过 = 0 次，须有测试」）。"""
from datetime import datetime, timedelta

import pytest

from agent.engine.contracts import (CandidateAction, ContractError,
                                  ExpectedEffect, Playbook, Trigger)
from agent.engine.rsi.guard import RSIPermissionError
from agent.engine.rsi.pacing import (DeploymentRecord, PacingContext,
                                   PacingPolicy, PacingViolation,
                                   assert_pacing_allows,
                                   min_redeploy_interval_seconds)

NOW = datetime(2026, 6, 1)
DAY = timedelta(days=1)


def _playbook(observation_window: str = "7d",
              activation_lag: str = "0s") -> Playbook:
    return Playbook(
        id="alpha.play.one", version=1, domain="alpha",
        trigger=Trigger.of("alpha.metric.rate", "rate >= 0.3"),
        activation_lag=activation_lag, observation_window=observation_window,
        attribution="holdout",
        candidate_actions=(CandidateAction(tool="alpha.thing.adjust"),),
        expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                       direction="up", min_delta=1.0))


def _ctx(history=(), *, cap: int = 5, env: str = "prod",
         now: datetime = NOW) -> PacingContext:
    return PacingContext(policy=PacingPolicy(weekly_cap=cap), now=now,
                         env=env, history=tuple(history))


def _record(days_ago: float, playbook_id: str = "alpha.play.one",
            env: str = "prod") -> DeploymentRecord:
    return DeploymentRecord(playbook_id=playbook_id, env=env,
                            deployed_at=NOW - timedelta(days=days_ago))


# ---------------------------------------------------------------- 规则 1：间隔

def test_first_deployment_passes():
    assert_pacing_allows(_playbook(), _ctx())


def test_redeploy_within_interval_is_blocked():
    # 7d 窗口 × 2 = 14 天最小间隔；10 天前部署过 → 拦
    with pytest.raises(PacingViolation, match="minimum redeploy interval"):
        assert_pacing_allows(_playbook(), _ctx([_record(days_ago=10)]))


def test_redeploy_after_interval_passes():
    assert_pacing_allows(_playbook(), _ctx([_record(days_ago=15)]))


def test_interval_includes_activation_lag():
    # (2d lag + 7d window) × 2 = 18 天；15 天前部署过 → 仍拦。
    # 效果要到 settle 时点才可判——比规划的 2×window 下限只严不松。
    pb = _playbook(activation_lag="2d")
    assert min_redeploy_interval_seconds(pb, PacingPolicy(weekly_cap=5)) \
        == 2 * (2 + 7) * 86400
    with pytest.raises(PacingViolation):
        assert_pacing_allows(pb, _ctx([_record(days_ago=15)]))


def test_other_playbooks_history_does_not_block_interval():
    assert_pacing_allows(
        _playbook(), _ctx([_record(days_ago=1, playbook_id="alpha.play.two")]))


# ---------------------------------------------------------------- 规则 2：周上限

def test_weekly_cap_blocks_even_with_clean_interval():
    # 三个不同剧本近 7 天各部署一次，cap=3 → 第四次拦（间隔规则本身放行）
    history = [_record(days_ago=i + 1, playbook_id=f"alpha.play.p{i}")
               for i in range(3)]
    with pytest.raises(PacingViolation, match="weekly .* cap"):
        assert_pacing_allows(_playbook(), _ctx(history, cap=3))


def test_weekly_cap_counts_only_trailing_seven_days():
    history = [_record(days_ago=8, playbook_id="alpha.play.p0"),
               _record(days_ago=9, playbook_id="alpha.play.p1"),
               _record(days_ago=1, playbook_id="alpha.play.p2")]
    assert_pacing_allows(_playbook(), _ctx(history, cap=2))


# ---------------------------------------------------------------- env 隔离

def test_sim_history_does_not_throttle_prod():
    assert_pacing_allows(
        _playbook(), _ctx([_record(days_ago=1, env="sim")], env="prod"))


def test_prod_history_does_not_throttle_sim():
    assert_pacing_allows(
        _playbook(), _ctx([_record(days_ago=1, env="prod")], env="sim"))


# ---------------------------------------------------------------- 配置下限

def test_policy_rejects_interval_factor_below_plan_floor():
    with pytest.raises(ContractError, match="interval_factor"):
        PacingPolicy(weekly_cap=5, interval_factor=1.5)


def test_policy_rejects_nonpositive_cap():
    with pytest.raises(ContractError, match="weekly_cap"):
        PacingPolicy(weekly_cap=0)


def test_violation_is_a_permission_error():
    # 限速违规必须走响亮通道（与 L-X 拦截同族），不允许被静默吞掉
    assert issubclass(PacingViolation, RSIPermissionError)


# ---------------------------------------------------------------- apply 接线

async def test_apply_refuses_paced_out_deployment_before_running_eval():
    """apply 必须在跑 Eval 之前撞限速闸——decider 一次都不该被调。"""
    from agent.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
    from agent.engine.eval import scoring as scoring_registry
    from agent.engine.eval.runner import DecisionRecord
    from agent.engine.rsi.apply import apply_threshold_proposal
    from agent.engine.rsi.guard import RSIChangeKind, RSIProposal

    scoring_registry.register(
        "alpha.pacing.scoring", lambda case, d: {"self_consistency": 1.0,
                                                 "action_efficiency": 1.0})
    suite = EvalSuite(
        id="alpha.pacing.suite",
        cases=(EvalCase(
            id="alpha.pacing.case", domain="alpha",
            input_snapshot=Snapshot(
                signals={}, memory_hits=(), objective_id="alpha.obj",
                available_tools=("alpha.thing.adjust",),
                playbook_id="alpha.play.one", playbook_version=1,
                clock="2026-01-01"),
            assertions=(Expr.compile("value <= 1"),),
            scoring="alpha.pacing.scoring", n_repeats=1),),
        baseline_score=0.5, held_out_ratio=0.0)

    calls = []

    async def counting_decider(snapshot):
        calls.append(1)
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0})

    with pytest.raises(PacingViolation):
        await apply_threshold_proposal(
            RSIProposal(level="L-A", change_kind=RSIChangeKind.TIGHTEN,
                        description="tighten"),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up",
            rebuild=lambda v, ver: _playbook(), eval_suite=suite,
            decider=counting_decider,
            pacing=_ctx([_record(days_ago=1)]))
    assert not calls, "限速拦截后不得再消耗 Eval 成本"


async def test_second_apply_is_blocked_by_recorded_deployment_history():
    """端到端验证 DeploymentHistoryRepo 补上的缺口：此前全仓没有任何代码
    在 apply 成功后把这次部署写回任何地方，导致连续两次 apply 每次都被
    判「首次部署」天然放行。这里用 ``InMemoryDeploymentHistoryRepo`` +
    ``load_pacing_context`` 走一遍真实链路：第一次 apply 成功、通过
    ``history_repo`` 写回历史；紧接着（同一个 repo）发起的第二次 apply
    必须在 ``assert_pacing_allows`` 就被拦下——decider 一次都不该被调用，
    这是限速「先撞闸再谈 eval」纪律的延伸：限速本身要先看得见真实历史，
    不能永远读到一份空列表。"""
    from agent.engine.contracts import EvalCase, EvalSuite, Expr, Snapshot
    from agent.engine.eval import scoring as scoring_registry
    from agent.engine.eval.runner import DecisionRecord
    from agent.engine.rsi.apply import apply_threshold_proposal
    from agent.engine.rsi.deployment_history import (InMemoryDeploymentHistoryRepo,
                                                    load_pacing_context)
    from agent.engine.rsi.guard import RSIChangeKind, RSIProposal

    scoring_registry.register(
        "alpha.pacing2.scoring", lambda case, d: {"self_consistency": 1.0,
                                                   "action_efficiency": 1.0})
    suite = EvalSuite(
        id="alpha.pacing2.suite",
        cases=(EvalCase(
            id="alpha.pacing2.case", domain="alpha",
            input_snapshot=Snapshot(
                signals={}, memory_hits=(), objective_id="alpha.obj",
                available_tools=("alpha.thing.adjust",),
                playbook_id="alpha.play.one", playbook_version=1,
                clock="2026-01-01"),
            assertions=(Expr.compile("value <= 1"),),
            scoring="alpha.pacing2.scoring", n_repeats=1),),
        baseline_score=0.5, held_out_ratio=0.0)

    calls = []

    async def counting_decider(snapshot):
        calls.append(1)
        return DecisionRecord(action="alpha.thing.adjust",
                              variables={"value": 0})

    def _rebuild(value: float, version: int):
        return Playbook(
            id="alpha.play.one", version=version, domain="alpha",
            trigger=Trigger.of("alpha.metric.rate", f"rate >= {value}"),
            activation_lag="0s", observation_window="7d",
            attribution="holdout",
            candidate_actions=(CandidateAction(tool="alpha.thing.adjust"),),
            expected_effect=ExpectedEffect(signal="alpha.metric.gain",
                                           direction="up", min_delta=1.0))

    repo = InMemoryDeploymentHistoryRepo()
    policy = PacingPolicy(weekly_cap=10)

    first_pacing = await load_pacing_context(repo, policy, env="prod", now=NOW)
    result = await apply_threshold_proposal(
        RSIProposal(level="L-A", change_kind=RSIChangeKind.TIGHTEN,
                    description="tighten"),
        old_playbook=_playbook(), old_value=0.3, new_value=0.35,
        tighter_direction="up", rebuild=_rebuild,
        eval_suite=suite, decider=counting_decider, pacing=first_pacing,
        history_repo=repo)
    assert result.applied
    assert len(calls) == 1

    # 同一个 repo，立刻发起第二次 apply——若历史真的写回了，pacing 规则 1
    # （重部署间隔，默认 policy 下远大于 1 小时）必须拦住这次调用。
    second_pacing = await load_pacing_context(
        repo, policy, env="prod", now=NOW + timedelta(hours=1))
    with pytest.raises(PacingViolation, match="minimum redeploy interval"):
        await apply_threshold_proposal(
            RSIProposal(level="L-A", change_kind=RSIChangeKind.TIGHTEN,
                        description="tighten again"),
            old_playbook=_playbook(), old_value=0.3, new_value=0.35,
            tighter_direction="up", rebuild=_rebuild,
            eval_suite=suite, decider=counting_decider, pacing=second_pacing,
            history_repo=repo)
    assert len(calls) == 1, "第二次 apply 必须在 decider 之前被 pacing 拦住"
