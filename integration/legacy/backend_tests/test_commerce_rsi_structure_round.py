"""packs/commerce：RSI 结构级（L-C）第一轮合龙测试。

「早期单步剧本 → 结构提案（加一步）→ diff 摘要进人审描述 → human_confirmed
→ apply_structure_change → 回滚位真实」全链路的端到端测试，commerce 领域
实例（参照 ``test_commerce_rsi_round.py`` 对 L-A 的端到端手法）。
"""
from thor.engine.rsi.guard import RSIChangeKind, RSIPermissionError
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs import structure_rsi_round as sr


def test_structure_round_proposes_adding_message_step():
    report = sr.run_structure_round(sample_count=24, hit_rate=0.25)
    proposal = report.structure_proposal
    assert proposal is not None
    assert proposal.playbook_id == cr.PLAYBOOK_ID
    assert proposal.add_step == cr.TOOL_MESSAGE_SEND
    assert proposal.remove_step is None
    assert proposal.proposal.change_kind == RSIChangeKind.NEUTRAL
    assert proposal.proposal.resource is None
    assert cr.TOOL_MESSAGE_SEND in proposal.proposal.description


def test_structure_round_no_proposal_when_playbook_performs_well():
    report = sr.run_structure_round(sample_count=24, hit_rate=0.9)
    assert report.structure_proposal is None


def test_structure_round_no_proposal_when_sample_too_small():
    report = sr.run_structure_round(sample_count=5, hit_rate=0.25)
    assert report.structure_proposal is None


# ---------------------------------------------------------------- apply 步骤


async def test_apply_structure_round_lands_v2_with_message_step_and_rollback():
    report = sr.run_structure_round(sample_count=24, hit_rate=0.25)
    result = await sr.apply_structure_round(report, human_confirmed=True)

    assert result is not None and result.applied
    assert result.reason == "applied"

    new_playbook = result.change.new_playbook
    assert new_playbook.id == cr.PLAYBOOK_ID
    assert new_playbook.version == 2
    steps = tuple(a.tool for a in new_playbook.candidate_actions)
    assert steps == (cr.TOOL_COUPON_ISSUE, cr.TOOL_MESSAGE_SEND)

    # 结构 diff 是本次改动权威的诊断面
    assert result.change.diff.added_steps == (cr.TOOL_MESSAGE_SEND,)
    assert result.change.diff.removed_steps == ()
    assert result.change.diff.reordered is False

    # diff 摘要真的被塞进了人审能看到的门禁记录里，不是一句「结构变了」
    assert result.gate_report is not None
    assert cr.TOOL_MESSAGE_SEND in result.gate_report.descriptor.description
    assert "新增步骤" in result.gate_report.descriptor.description

    # 回滚位就是当前生效的 v1（只发券那一步）
    assert result.rollback == report.playbook
    assert result.rollback.version == 1
    assert result.gate_report.eval_report.gate_passed


async def test_apply_structure_round_requires_human_confirmation():
    report = sr.run_structure_round(sample_count=24, hit_rate=0.25)
    try:
        await sr.apply_structure_round(report, human_confirmed=False)
        assert False, "expected RSIPermissionError"
    except RSIPermissionError as exc:
        assert "human" in str(exc)


async def test_apply_structure_round_is_noop_without_proposal():
    report = sr.run_structure_round(sample_count=24, hit_rate=0.9)
    assert await sr.apply_structure_round(report, human_confirmed=True) is None
