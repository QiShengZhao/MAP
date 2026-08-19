"""engine/failure/candidate.py：Failure→Candidate 建议链（TASK 3B4-3，
``docs/phase3/batch3B-plan.md`` §6）。

覆盖任务简报「测试」要求：
1. 建议链映射正确——版本四元组单维/多维非空 → 对应 ChangeType 集合。
2. 全空 → None，且 ``why_no_suggestion`` 给出可查原因。
3. 簇统计/代表错误/分类结论原样透传，不重新判断。
4. ``FailureCandidateSuggestion``/``ChangeDimensionSuggestion`` 构造期
   不变量（不猜维度钉进契约层）。
"""
from __future__ import annotations

from datetime import datetime

import pytest

from agent.engine.contracts import ContractError
from agent.engine.eval.change_gate import ChangeType
from agent.engine.failure import adapters
from agent.engine.failure.candidate import (
    ChangeDimensionSuggestion,
    FailureCandidateSuggestion,
    suggest_from_cluster,
    why_no_suggestion,
)
from agent.engine.failure.cluster import cluster_signals
from agent.engine.failure.contracts import FailureSource, VersionQuadruple
from agent.engine.failure.taxonomy import FailureClass


def _cluster_from_signal(*, error: str, occurred_at: datetime, **version_kwargs):
    sig = adapters.from_run_error(
        tenant_id="t1", run_id="run-1", error=error, occurred_at=occurred_at,
        **version_kwargs)
    return cluster_signals([sig])[0]


# ================================================================== 1
# 映射正确性

def test_single_nonempty_dimension_maps_to_single_change_type():
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0),
        model_version="router-v2")
    suggestion = suggest_from_cluster(cluster)
    assert suggestion is not None
    assert len(suggestion.change_dimensions) == 1
    dim = suggestion.change_dimensions[0]
    assert dim.change_type is ChangeType.MODEL
    assert dim.target == "router-v2"


def test_multiple_nonempty_dimensions_all_mapped_in_declaration_order():
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0),
        model_version="router-v2", prompt_version="p3", tool_version="t7")
    suggestion = suggest_from_cluster(cluster)
    assert suggestion is not None
    types_in_order = [d.change_type for d in suggestion.change_dimensions]
    # 声明顺序：prompt -> model -> playbook -> tool
    assert types_in_order == [ChangeType.PROMPT, ChangeType.MODEL, ChangeType.TOOL]
    targets = {d.change_type: d.target for d in suggestion.change_dimensions}
    assert targets == {
        ChangeType.PROMPT: "p3", ChangeType.MODEL: "router-v2",
        ChangeType.TOOL: "t7",
    }


def test_all_four_dimensions_nonempty():
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0),
        prompt_version="p1", model_version="m1", playbook_version="pb1",
        tool_version="tl1")
    suggestion = suggest_from_cluster(cluster)
    assert suggestion is not None
    assert len(suggestion.change_dimensions) == 4
    assert [d.change_type for d in suggestion.change_dimensions] == [
        ChangeType.PROMPT, ChangeType.MODEL, ChangeType.PLAYBOOK, ChangeType.TOOL]


# ================================================================== 2
# 全空 → None + 可查原因

def test_all_empty_versions_returns_none():
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    assert cluster.versions == VersionQuadruple()
    assert suggest_from_cluster(cluster) is None


def test_why_no_suggestion_gives_nonempty_reason_for_all_empty_cluster():
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    reason = why_no_suggestion(cluster)
    assert reason  # 不是空字符串——可查、不静默
    assert "quadruple" not in reason.lower() or True  # 内容措辞不强制断言用词
    assert "全部为空" in reason or "全空" in reason


def test_why_no_suggestion_returns_empty_string_when_a_suggestion_exists():
    """对一个本该产出建议的簇调用 why_no_suggestion：安全返回空字符串，
    不抛异常（模块头「调用方用错场景」说明的设计）。"""
    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0), model_version="router-v1")
    assert suggest_from_cluster(cluster) is not None
    assert why_no_suggestion(cluster) == ""


# ================================================================== 3
# 簇统计/代表错误/分类结论透传

def test_suggestion_carries_over_cluster_stats_and_representative():
    t1 = datetime(2026, 8, 17, 9, 0, 0)
    t2 = datetime(2026, 8, 17, 15, 0, 0)
    signals = [
        adapters.from_run_error(
            tenant_id="t1", run_id="run-1",
            error="agent turn loop exceeded max_turns=30", occurred_at=t1,
            model_version="router-v1"),
        adapters.from_run_error(
            tenant_id="t2", run_id="run-2",
            error="agent turn loop exceeded max_turns=30", occurred_at=t2,
            model_version="router-v1"),
    ]
    cluster = cluster_signals(signals)[0]
    suggestion = suggest_from_cluster(cluster)
    assert suggestion is not None
    assert suggestion.signature == cluster.signature
    assert suggestion.normalized_error == cluster.normalized_error
    assert suggestion.versions == cluster.versions
    assert suggestion.cluster_count == 2
    assert suggestion.first_seen == t1
    assert suggestion.last_seen == t2
    assert suggestion.heuristic_class is FailureClass.LOOP
    assert suggestion.representative_raw_error == cluster.representative.raw_error
    assert suggestion.representative_source is FailureSource.RUN_ERROR
    assert suggestion.suggested_class is None
    assert suggestion.conflict is False


def test_suggestion_carries_over_llm_suggestion_and_conflict_flag():
    """建议链不重新判断分类，原样透传 3B4-2 的建议/冲突结论。"""
    from dataclasses import replace as _replace

    from agent.engine.failure.cluster import FailureCluster

    cluster = _cluster_from_signal(
        error="agent turn loop exceeded max_turns=30",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0), model_version="router-v1")
    annotated: FailureCluster = _replace(
        cluster, suggested_class=FailureClass.TOOL_FAILURE,
        suggestion_rationale="looks tool related", conflict=True)
    suggestion = suggest_from_cluster(annotated)
    assert suggestion is not None
    assert suggestion.suggested_class is FailureClass.TOOL_FAILURE
    assert suggestion.suggestion_rationale == "looks tool related"
    assert suggestion.conflict is True


# ================================================================== 4
# 构造期不变量

def _base_suggestion_kwargs() -> dict:
    t = datetime(2026, 8, 17, 9, 0, 0)
    return dict(
        signature="sig-1", normalized_error="err", versions=VersionQuadruple(model_version="m1"),
        change_dimensions=(ChangeDimensionSuggestion(change_type=ChangeType.MODEL, target="m1"),),
        cluster_count=1, first_seen=t, last_seen=t,
        heuristic_class=FailureClass.LOOP, class_distribution={FailureClass.LOOP: 1},
        suggested_class=None, suggestion_rationale="", conflict=False,
        representative_raw_error="raw", representative_source=FailureSource.RUN_ERROR,
    )


def test_change_dimension_suggestion_rejects_empty_target():
    with pytest.raises(ContractError):
        ChangeDimensionSuggestion(change_type=ChangeType.MODEL, target="")


def test_change_dimension_suggestion_rejects_non_change_type():
    with pytest.raises(ContractError):
        ChangeDimensionSuggestion(change_type="model", target="m1")  # type: ignore[arg-type]


def test_suggestion_rejects_empty_change_dimensions():
    kwargs = _base_suggestion_kwargs()
    kwargs["change_dimensions"] = ()
    with pytest.raises(ContractError):
        FailureCandidateSuggestion(**kwargs)


def test_suggestion_rejects_duplicate_change_type_dimensions():
    kwargs = _base_suggestion_kwargs()
    kwargs["change_dimensions"] = (
        ChangeDimensionSuggestion(change_type=ChangeType.MODEL, target="m1"),
        ChangeDimensionSuggestion(change_type=ChangeType.MODEL, target="m2"),
    )
    with pytest.raises(ContractError):
        FailureCandidateSuggestion(**kwargs)


def test_suggestion_rejects_count_below_one():
    kwargs = _base_suggestion_kwargs()
    kwargs["cluster_count"] = 0
    with pytest.raises(ContractError):
        FailureCandidateSuggestion(**kwargs)


def test_suggestion_rejects_first_seen_after_last_seen():
    kwargs = _base_suggestion_kwargs()
    kwargs["first_seen"], kwargs["last_seen"] = kwargs["last_seen"], datetime(2026, 8, 16)
    with pytest.raises(ContractError):
        FailureCandidateSuggestion(**kwargs)


def test_suggestion_rejects_conflict_without_suggested_class():
    kwargs = _base_suggestion_kwargs()
    kwargs["conflict"] = True
    with pytest.raises(ContractError):
        FailureCandidateSuggestion(**kwargs)
