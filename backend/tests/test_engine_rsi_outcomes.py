"""engine/rsi/outcomes.py：结果行 → OutcomeSummary 聚合器。"""
import pytest

from agent.engine.contracts import ContractError
from agent.engine.rsi.outcomes import OutcomeRecord, summarize


def _r(pb="alpha.play.one", hit=True, actual=10.0, expected=20.0,
       feeds=True) -> OutcomeRecord:
    return OutcomeRecord(playbook_id=pb, hit=hit, actual_delta=actual,
                         expected_delta=expected, feeds_rsi=feeds)


def test_groups_and_averages_per_playbook():
    records = [
        _r(hit=True, actual=30.0), _r(hit=False, actual=0.0),
        _r(pb="beta.play.two", hit=False, actual=5.0, expected=50.0),
    ]
    out = summarize(records, {"alpha.play.one": 0.3, "beta.play.two": 0.7})
    assert [s.playbook_id for s in out] == ["alpha.play.one", "beta.play.two"]
    alpha = out[0]
    assert alpha.sample_count == 2
    assert alpha.hit_rate == 0.5
    assert alpha.avg_actual_delta == 15.0
    assert alpha.current_threshold == 0.3


def test_non_feeding_samples_are_excluded_but_not_counted_as_anything():
    records = [_r(hit=True), _r(hit=False, feeds=False)]
    out = summarize(records, {"alpha.play.one": 0.3})
    assert out[0].sample_count == 1
    assert out[0].hit_rate == 1.0


def test_missing_threshold_fails_loud():
    with pytest.raises(ContractError, match="no current threshold"):
        summarize([_r()], {})
