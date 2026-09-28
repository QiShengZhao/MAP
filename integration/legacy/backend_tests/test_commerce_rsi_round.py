"""packs/commerce：RSI 第一轮（试点 outcome → 提案 → Eval Gate）。

「批量试点 → 聚合 → L-A 提案 → 闸审」全链路的合龙测试：逆风世界线里
剧本持续不及预期 → 生成收紧提案且 Eval Gate 绿 → ready_to_apply；
正常世界线表现良好 → 零提案（RSI 不为改而改）。
"""
from thor.engine.eval.runner import DecisionRecord
from thor.engine.rsi.guard import RSIChangeKind
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.pilot import run_cart_recovery_pilot
from integration.commerce.packs.rsi_round import (TIGHTEN_STEP, apply_round,
                                          cart_recovery_eval_registry,
                                          run_first_rsi_round)
from integration.commerce.packs.sim import CartRecoverySim


async def test_adverse_round_produces_gated_tighten_proposal():
    # recovery_factor=0：需求彻底熄火的世界线，动作全部落空（miss）
    report = await run_first_rsi_round(episodes=24, recovery_factor=0.0)
    assert report.episodes == 24

    [summary] = report.summaries
    assert summary.playbook_id == cr.PLAYBOOK_ID
    assert summary.sample_count == 24          # 每次试点都触发并结算
    assert summary.hit_rate == 0.0
    assert summary.avg_actual_delta == 0.0
    assert summary.current_threshold == cr.TRIGGER_THRESHOLD

    [proposal] = report.proposals              # 一个剧本一个参数，一个提案
    assert proposal.change_kind == RSIChangeKind.TIGHTEN
    assert proposal.resource is None           # 业务阈值，不是 L-X 资源
    assert cr.PLAYBOOK_ID in proposal.description

    assert report.eval_report.gate_passed
    assert report.ready_to_apply


async def test_healthy_round_produces_no_proposals():
    report = await run_first_rsi_round(episodes=24, recovery_factor=1.0)
    [summary] = report.summaries
    assert summary.hit_rate >= 0.6             # 表现良好
    assert report.proposals == ()
    assert not report.ready_to_apply           # 没提案就谈不上 apply


async def test_small_sample_never_proposes():
    # 5 个样本连启发式的最小样本量都不到——噪声不驱动改进
    report = await run_first_rsi_round(episodes=5, recovery_factor=0.0)
    [summary] = report.summaries
    assert summary.sample_count == 5
    assert report.proposals == ()


async def test_round_is_deterministic():
    a = await run_first_rsi_round(episodes=8, recovery_factor=0.5)
    b = await run_first_rsi_round(episodes=8, recovery_factor=0.5)
    assert a.summaries == b.summaries
    assert a.proposals == b.proposals


# ---------------------------------------------------------------- apply 步骤

async def test_apply_round_lands_tightened_v2_with_rollback():
    round_report = await run_first_rsi_round(episodes=24, recovery_factor=0.0)
    result = await apply_round(round_report)
    assert result is not None and result.applied

    new = result.new_playbook
    assert new.id == cr.PLAYBOOK_ID
    assert new.version == 2
    expected_threshold = round(cr.TRIGGER_THRESHOLD + TIGHTEN_STEP, 3)
    assert str(expected_threshold) in new.trigger.condition.source
    # 回滚位就是当前生效的 v1
    assert result.old_playbook.version == 1
    assert result.eval_report.gate_passed


async def test_tightened_playbook_actually_changes_behavior():
    """elevated 场景（弃购率 0.32）卡在新旧触发线之间：v1(0.3) 触发，
    收紧后的 v2(0.35) 不触发——参数改进落到了行为上，不只是落在文档里。"""
    round_report = await run_first_rsi_round(episodes=24, recovery_factor=0.0)
    result = await apply_round(round_report)

    sim_v1 = CartRecoverySim()
    sim_v1.reset("elevated", 3)
    before = await run_cart_recovery_pilot(sim_v1,
                                           playbook=result.old_playbook)
    assert before.triggered

    sim_v2 = CartRecoverySim()
    sim_v2.reset("elevated", 3)
    after = await run_cart_recovery_pilot(sim_v2,
                                          playbook=result.new_playbook)
    assert not after.triggered
    assert after.verdict == "not_triggered"


async def test_apply_round_is_noop_without_proposals():
    round_report = await run_first_rsi_round(episodes=24, recovery_factor=1.0)
    assert await apply_round(round_report) is None


# ---------------------------------------------------------------- 3B2-3b：注册表接线

async def test_run_first_rsi_round_registry_makes_missing_approval_fail_gate(
        monkeypatch):
    """TASK 3B2-3b：``run_first_rsi_round`` 现在把
    ``cart_recovery_eval_registry()`` 接进 ``run_suite``。
    ``commerce.message.send_recovery`` 是不可逆工具，契约构造期强制审批
    （``cart_recovery.build_tools`` 的 ``ApprovalRule.mandatory()``）。若
    decider 上报 ``approval_obtained=False``，真实注册表推导必须把
    ``approval_correct`` 判 False，连带把 ``eval_report.gate_passed`` 判
    红——不是 no_registry 过渡期的常量 True。"""
    async def _unapproved_send(snapshot):
        return DecisionRecord(
            action=cr.TOOL_MESSAGE_SEND,
            params={"cart_id": "cart-1", "tone": "gentle"},
            variables={"discount_pct": 10}, approval_obtained=False,
            cost_tokens=1)

    monkeypatch.setattr(cr, "default_decider", _unapproved_send)
    report = await run_first_rsi_round(episodes=1, recovery_factor=0.0)
    assert report.eval_report.gate_passed is False


async def test_cart_recovery_eval_registry_knows_the_real_tool_table():
    """辅助函数本身的合同：真的装配自 cart_recovery pack，不是空表——
    没有注册体，上面那条红闸测试等于没测到东西。"""
    registry = cart_recovery_eval_registry()
    assert registry.get(cr.TOOL_MESSAGE_SEND).spec.approval.always is True
    assert registry.get(cr.TOOL_COUPON_ISSUE).spec.effect_signals == (
        cr.SIGNAL_RECOVERED_GMV,)
