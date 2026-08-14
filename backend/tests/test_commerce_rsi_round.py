"""packs/commerce：RSI 第一轮（试点 outcome → 提案 → Eval Gate）。

「批量试点 → 聚合 → L-A 提案 → 闸审」全链路的合龙测试：逆风世界线里
剧本持续不及预期 → 生成收紧提案且 Eval Gate 绿 → ready_to_apply；
正常世界线表现良好 → 零提案（RSI 不为改而改）。
"""
from app.engine.rsi.guard import RSIChangeKind
from app.packs.commerce import cart_recovery as cr
from app.packs.commerce.rsi_round import run_first_rsi_round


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
