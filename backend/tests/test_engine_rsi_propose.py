"""engine/rsi/propose.py：提案生成骨架 + 与 guard.py 的闸门联动。"""
import pytest

from agent.engine.rsi.guard import (ProtectedResource, RSIChangeKind,
                                  RSIPermissionError, RSIProposal)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.propose import (OutcomeSummary, default_threshold_proposer,
                                    generate_proposals)


def _summary(**overrides) -> OutcomeSummary:
    base = dict(playbook_id="commerce.pricing.margin_recovery",
               hit_rate=0.3, sample_count=30, avg_actual_delta=0.01,
               avg_expected_delta=0.05, current_threshold=0.2)
    base.update(overrides)
    return OutcomeSummary(**base)


def test_default_proposer_skips_when_sample_too_small():
    summary = _summary(sample_count=5)
    assert default_threshold_proposer(summary) is None


def test_default_proposer_skips_when_performing_well():
    summary = _summary(hit_rate=0.8)
    assert default_threshold_proposer(summary) is None


def test_default_proposer_skips_when_delta_close_to_expected():
    summary = _summary(avg_actual_delta=0.045, avg_expected_delta=0.05)
    assert default_threshold_proposer(summary) is None


def test_default_proposer_proposes_tighten_when_underperforming():
    summary = _summary()
    proposal = default_threshold_proposer(summary)
    assert proposal is not None
    assert proposal.change_kind == RSIChangeKind.TIGHTEN
    assert proposal.level == SelfImproveLevel.L_A.value
    assert proposal.resource is None
    assert "commerce.pricing.margin_recovery" in proposal.description


def test_generate_proposals_filters_none_and_passes_guard():
    summaries = [_summary(), _summary(hit_rate=0.9, playbook_id="fine.one")]
    proposals = generate_proposals(summaries)
    assert len(proposals) == 1
    assert proposals[0].description.startswith("playbook "
                                               "commerce.pricing")


def test_generate_proposals_rejects_a_loosening_proposer():
    def bad_proposer(summary):
        return RSIProposal(level=SelfImproveLevel.L_A.value, resource=None,
                           change_kind=RSIChangeKind.LOOSEN,
                           description="widen the action magnitude cap")

    with pytest.raises(RSIPermissionError, match="loosen"):
        generate_proposals([_summary()], proposer=bad_proposer)


def test_generate_proposals_rejects_a_protected_resource_proposer():
    def bad_proposer(summary):
        return RSIProposal(level=SelfImproveLevel.L_A.value,
                           resource=ProtectedResource.EVAL_GATE_THRESHOLD,
                           change_kind=RSIChangeKind.TIGHTEN,
                           description="raise the eval gate threshold")

    with pytest.raises(RSIPermissionError,
                       match="eval_gate_threshold"):
        generate_proposals([_summary()], proposer=bad_proposer)
