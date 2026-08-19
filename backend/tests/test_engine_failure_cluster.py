"""engine/failure/cluster.py：聚类窄通路 + LLM 辅助归类（TASK 3B4-2，
``docs/phase3/batch3B-plan.md`` §6）。

六块断言对应任务简报「测试」要求逐条覆盖：

1. 分组正确性——同错误不同实例归一簇 / 不同错误分簇。
2. 排序确定性——按计数降序，且与信号到达顺序无关。
3. fake caller 注入的建议路径——``classify_unknown_clusters`` 成功建议。
4. conflict 显式标记——建议与簇内既有非 UNKNOWN 少数派证据不一致。
5. classifier_unavailable 不丢簇不猜类——caller 抛异常 / 回复解析失败。
6. ``FailureCluster`` 构造期不变量（纯度断言的一部分——不猜类/不丢簇钉进
   契约层，不只是靠调用方规矩）。
"""
from __future__ import annotations

import json
from datetime import datetime

import pytest

from agent.engine.contracts import ContractError
from agent.engine.failure import adapters
from agent.engine.failure.cluster import (
    ClassifierModelTurn,
    ClassifierResponseError,
    ClassifierUnavailableError,
    FailureCluster,
    classify_unknown_clusters,
    cluster_signals,
)
from agent.engine.failure.contracts import FailureSignal, FailureSource, VersionQuadruple
from agent.engine.failure.taxonomy import FailureClass

# ``asyncio_mode = auto``（backend/pytest.ini）自动识别 async 测试，不加
# ``pytestmark``（同 test_engine_failure_taxonomy.py 的既有做法，理由见
# 该文件头注释：混同步/异步测试的文件加了反而触发误报警告）。


def _run_error(*, run_id: str, error: str, occurred_at: datetime,
               tenant_id: str = "t1", model_version: str = "router-v1"
               ) -> FailureSignal:
    return adapters.from_run_error(
        tenant_id=tenant_id, run_id=run_id, error=error,
        occurred_at=occurred_at, model_version=model_version)


# ================================================================== 1
# 分组正确性

def test_same_error_different_run_instances_land_in_one_cluster():
    """同一个错误的不同实例（不同 run_id/occurred_at/tenant）必须归一簇。"""
    signals = [
        _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 9, 0, 0)),
        _run_error(run_id="run-2", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 10, 0, 0), tenant_id="t2"),
        _run_error(run_id="run-3", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 11, 0, 0)),
    ]
    clusters = cluster_signals(signals)
    assert len(clusters) == 1
    assert clusters[0].count == 3
    assert clusters[0].heuristic_class is FailureClass.LOOP


def test_different_errors_land_in_different_clusters():
    signals = [
        _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 9, 0, 0)),
        _run_error(run_id="run-2", error="tenant budget exceeded: $12.00/$10.00",
                   occurred_at=datetime(2026, 8, 17, 9, 5, 0)),
    ]
    clusters = cluster_signals(signals)
    assert len(clusters) == 2
    sigs = {c.signature for c in clusters}
    assert len(sigs) == 2


def test_version_quadruple_difference_splits_into_separate_clusters():
    """signature 定义已含四元组——版本不同必须分簇，见 contracts.py 文档。"""
    signals = [
        _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 9, 0, 0), model_version="router-v1"),
        _run_error(run_id="run-2", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 9, 1, 0), model_version="router-v2"),
    ]
    clusters = cluster_signals(signals)
    assert len(clusters) == 2


def test_cluster_aggregates_count_first_last_seen_and_source_distribution():
    signals = [
        _run_error(run_id="run-1", error="tool blocked: dangerous command pattern",
                   occurred_at=datetime(2026, 8, 17, 9, 0, 0)),
        adapters.from_tool_blocked(
            tenant_id="t1", run_id="run-2",
            payload={"name": "shell.exec", "reason": "dangerous command pattern"},
            occurred_at=datetime(2026, 8, 17, 12, 0, 0)),
    ]
    # 两条来源不同、错误文本归一化后不同（一个来自 run_error 一个来自
    # tool_blocked，各自不同措辞），先各自验证独立分簇再分别检查聚合字段。
    clusters = cluster_signals(signals)
    assert len(clusters) == 2
    by_source = {c.representative.source: c for c in clusters}
    assert FailureSource.RUN_ERROR in by_source
    assert FailureSource.TOOL_BLOCKED in by_source
    run_error_cluster = by_source[FailureSource.RUN_ERROR]
    assert run_error_cluster.count == 1
    assert run_error_cluster.first_seen == run_error_cluster.last_seen
    assert dict(run_error_cluster.source_distribution) == {FailureSource.RUN_ERROR: 1}


def test_cluster_first_seen_and_last_seen_span_the_group():
    signals = [
        _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 9, 0, 0)),
        _run_error(run_id="run-2", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 15, 30, 0)),
        _run_error(run_id="run-3", error="agent turn loop exceeded max_turns=30",
                   occurred_at=datetime(2026, 8, 17, 11, 0, 0)),
    ]
    cluster = cluster_signals(signals)[0]
    assert cluster.first_seen == datetime(2026, 8, 17, 9, 0, 0)
    assert cluster.last_seen == datetime(2026, 8, 17, 15, 30, 0)
    # 代表样本取最早一条
    assert cluster.representative.run_id == "run-1"


def test_cluster_source_distribution_across_multiple_sources_same_signature():
    """不同来源但归一化后文本+四元组恰好相同，也应归一簇——source_distribution
    如实反映混合来源占比，不因为来源不同而拆簇（signature 不含 source）。
    """
    common_time = datetime(2026, 8, 17, 9, 0, 0)
    signals = [
        # 用 adapters.from_run_error 直接构造（不经 ``_run_error`` 局部
        # 帮助函数——它默认带 model_version="router-v1"，与下面
        # from_critic_blocked 的默认空版本不一致会导致四元组不同、
        # signature 不同、错误地拆成两个簇，这里两条信号必须版本对齐）。
        adapters.from_run_error(
            tenant_id="t1", run_id="run-1", error="policy blocked: not allowed",
            occurred_at=common_time),
        adapters.from_critic_blocked(
            tenant_id="t1", run_id="run-2",
            payload={"name": "x", "reason": "policy blocked: not allowed"},
            occurred_at=common_time),
    ]
    cluster = cluster_signals(signals)[0]
    assert cluster.count == 2
    assert dict(cluster.source_distribution) == {
        FailureSource.RUN_ERROR: 1, FailureSource.CRITIC_BLOCKED: 1}


def test_versions_exposed_on_cluster_for_downstream_candidate_chain():
    """3B4-3 的 Failure→Candidate 建议链直接读簇上的四元组，不下钻成员。"""
    sig = _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                     occurred_at=datetime(2026, 8, 17, 9, 0, 0), model_version="router-v3")
    cluster = cluster_signals([sig])[0]
    assert cluster.versions == VersionQuadruple(model_version="router-v3")


# ================================================================== 2
# 排序确定性

def test_clusters_sorted_by_count_descending():
    t = datetime(2026, 8, 17, 9, 0, 0)
    signals = []
    # 簇 A：1 次；簇 B：3 次；簇 C：2 次
    signals.append(_run_error(run_id="a1", error="tenant budget exceeded: $1/$1", occurred_at=t))
    for i in range(3):
        signals.append(_run_error(run_id=f"b{i}", error="agent turn loop exceeded max_turns=30", occurred_at=t))
    for i in range(2):
        signals.append(_run_error(run_id=f"c{i}", error="model rate limit hit", occurred_at=t))
    clusters = cluster_signals(signals)
    assert [c.count for c in clusters] == [3, 2, 1]


def test_sort_order_is_independent_of_input_arrival_order():
    t = datetime(2026, 8, 17, 9, 0, 0)
    signals = []
    for i in range(3):
        signals.append(_run_error(run_id=f"b{i}", error="agent turn loop exceeded max_turns=30", occurred_at=t))
    for i in range(2):
        signals.append(_run_error(run_id=f"c{i}", error="model rate limit hit", occurred_at=t))
    signals.append(_run_error(run_id="a1", error="tenant budget exceeded: $1/$1", occurred_at=t))

    forward = cluster_signals(signals)
    reversed_input = cluster_signals(list(reversed(signals)))
    assert [c.signature for c in forward] == [c.signature for c in reversed_input]


def test_cluster_signals_empty_input_returns_empty_list():
    assert cluster_signals([]) == []


# ================================================================== 3/4/5
# LLM 辅助归类：建议 / conflict / classifier_unavailable

def _unknown_cluster(*, extra_member_class: FailureClass | None = None) -> FailureCluster:
    """构造一个 heuristic_class=UNKNOWN 的簇；``extra_member_class`` 非
    None 时额外掺入一个直接构造（绕过 adapters）、带非 UNKNOWN
    ``failure_class`` 的少数派信号，用于制造 conflict 场景所需的『簇内
    已存在的非 UNKNOWN 关键词证据』（见 cluster.py 模块头「conflict」一节：
    这类少数派在真实数据里源于分类规则表跨时间演进，测试里直接构造是
    最贴近现实的复现方式，不是绕过契约的取巧）。

    掺入少数派时特意放两条 UNKNOWN 信号 + 一条少数派信号（2:1），不是
    1:1——众数打平规则（见 ``cluster.py::_mode_failure_class``）在计数
    并列时故意偏向更具体的类而非 UNKNOWN，1:1 会让整簇的 ``heuristic_class``
    翻成那个"少数派"类，簇就不再落在 UNKNOWN 分支、也测不出 conflict 语义
    了。2:1 才是这里真正要验证的"多数不知道、少数已知道"场景。
    """
    sig = adapters.from_run_error(
        tenant_id="t1", run_id="run-1",
        error="segmentation fault in native extension xyz",
        occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    assert sig.failure_class is FailureClass.UNKNOWN
    members = [sig]
    if extra_member_class is not None:
        second_unknown = adapters.from_run_error(
            tenant_id="t1", run_id="run-2",
            error="segmentation fault in native extension xyz",
            occurred_at=datetime(2026, 8, 17, 9, 5, 0))
        assert second_unknown.failure_class is FailureClass.UNKNOWN
        minority = FailureSignal(
            source=FailureSource.RUN_ERROR, failure_class=extra_member_class,
            tenant_id="t1", run_id="run-3",
            occurred_at=datetime(2026, 8, 17, 9, 10, 0),
            raw_error=sig.raw_error, normalized_error=sig.normalized_error,
            versions=sig.versions,
        )
        members.extend([second_unknown, minority])
    return cluster_signals(members)[0]


class _FakeCaller:
    """测试专用 fake ``ClassifierCaller``：注入固定回复文本或异常。"""

    def __init__(self, *, content: str | None = None,
                 raises: Exception | None = None):
        self._content = content
        self._raises = raises
        self.calls: list[tuple[dict, ...]] = []

    async def __call__(self, messages: tuple[dict, ...]) -> ClassifierModelTurn:
        self.calls.append(messages)
        if self._raises is not None:
            raise self._raises
        return ClassifierModelTurn(content=self._content, cost_usd=0.01)


async def test_successful_suggestion_path_no_conflict_when_no_minority_evidence():
    """建议成功：簇内没有任何非 UNKNOWN 少数派证据 → conflict 恒 False，
    heuristic_class 不被覆写（仍是 UNKNOWN），suggested_class/理由被填充。
    """
    cluster = _unknown_cluster()
    caller = _FakeCaller(content=json.dumps(
        {"failure_class": "tool_failure", "rationale": "看起来是原生扩展崩溃，归为工具失败"}))
    result = await classify_unknown_clusters([cluster], caller)
    assert len(result) == 1
    updated = result[0]
    assert updated.suggested_class is FailureClass.TOOL_FAILURE
    assert updated.suggestion_rationale == "看起来是原生扩展崩溃，归为工具失败"
    assert updated.conflict is False
    assert updated.classifier_unavailable is False
    assert updated.heuristic_class is FailureClass.UNKNOWN  # 不覆写
    assert len(caller.calls) == 1


async def test_suggestion_agreeing_with_minority_evidence_is_not_a_conflict():
    cluster = _unknown_cluster(extra_member_class=FailureClass.TOOL_FAILURE)
    caller = _FakeCaller(content=json.dumps(
        {"failure_class": "tool_failure", "rationale": "与既有少数派证据一致"}))
    result = await classify_unknown_clusters([cluster], caller)
    updated = result[0]
    assert updated.suggested_class is FailureClass.TOOL_FAILURE
    assert updated.conflict is False


async def test_suggestion_disagreeing_with_minority_evidence_is_flagged_conflict():
    """簇内已有非 UNKNOWN 少数派证据（POLICY_FAILURE），LLM 建议了不同的类
    （TOOL_FAILURE）→ 必须显式标 conflict，两个结论都不能被静默丢弃。
    """
    cluster = _unknown_cluster(extra_member_class=FailureClass.POLICY_FAILURE)
    caller = _FakeCaller(content=json.dumps(
        {"failure_class": "tool_failure", "rationale": "怀疑是工具层问题"}))
    result = await classify_unknown_clusters([cluster], caller)
    updated = result[0]
    assert updated.suggested_class is FailureClass.TOOL_FAILURE
    assert updated.conflict is True
    # 少数派证据仍然如实保留在分布里，没有被覆盖或删除
    assert updated.class_distribution.get(FailureClass.POLICY_FAILURE) == 1
    assert updated.heuristic_class is FailureClass.UNKNOWN


async def test_classifier_unavailable_on_caller_exception_keeps_cluster_unknown():
    """caller 抛异常（模拟网络/限流/超时）→ 簇不丢，不猜类，只标
    classifier_unavailable。
    """
    cluster = _unknown_cluster()
    caller = _FakeCaller(raises=ClassifierUnavailableError("provider timeout"))
    result = await classify_unknown_clusters([cluster], caller)
    assert len(result) == 1
    updated = result[0]
    assert updated.classifier_unavailable is True
    assert updated.suggested_class is None
    assert updated.conflict is False
    assert updated.heuristic_class is FailureClass.UNKNOWN


async def test_classifier_unavailable_on_unparseable_response_keeps_cluster_unknown():
    """回复不是合法 JSON → 解析失败同样落 classifier_unavailable，不丢簇。"""
    cluster = _unknown_cluster()
    caller = _FakeCaller(content="I'm not sure, sorry, no JSON here.")
    result = await classify_unknown_clusters([cluster], caller)
    updated = result[0]
    assert updated.classifier_unavailable is True
    assert updated.suggested_class is None


async def test_classifier_unavailable_on_invalid_failure_class_value():
    """回复是合法 JSON 但 failure_class 不是 14 个枚举值之一 → 同样不可用，
    不能把非法值硬转成某个 FailureClass 猜一个。
    """
    cluster = _unknown_cluster()
    caller = _FakeCaller(content=json.dumps(
        {"failure_class": "totally_made_up_class", "rationale": "x"}))
    result = await classify_unknown_clusters([cluster], caller)
    updated = result[0]
    assert updated.classifier_unavailable is True
    assert updated.suggested_class is None


async def test_non_unknown_clusters_pass_through_without_calling_llm():
    """heuristic_class 不是 UNKNOWN 的簇不该被送去问 LLM——省成本，也符合
    「对 UNKNOWN 簇给出建议分类」的范围限定。
    """
    sig = _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30",
                     occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    cluster = cluster_signals([sig])[0]
    assert cluster.heuristic_class is FailureClass.LOOP
    caller = _FakeCaller(content="should never be called")
    result = await classify_unknown_clusters([cluster], caller)
    assert result[0] is cluster  # 原样透传，同一个对象
    assert len(caller.calls) == 0


async def test_classify_unknown_clusters_processes_mixed_batch_independently():
    """一批簇里既有 UNKNOWN 也有已分类的，互不影响；一个 UNKNOWN 簇分类
    失败不影响同批次其它簇。
    """
    known_sig = _run_error(run_id="k1", error="agent turn loop exceeded max_turns=30",
                           occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    unknown_cluster = _unknown_cluster()
    known_cluster = cluster_signals([known_sig])[0]

    caller = _FakeCaller(content=json.dumps(
        {"failure_class": "tool_failure", "rationale": "ok"}))
    result = await classify_unknown_clusters([known_cluster, unknown_cluster], caller)
    assert len(result) == 2
    assert result[0] is known_cluster
    assert result[1].suggested_class is FailureClass.TOOL_FAILURE
    assert len(caller.calls) == 1  # 只为那一个 UNKNOWN 簇调用了一次


# ================================================================== 6
# FailureCluster 构造期不变量（不猜类/不丢簇钉进契约层）

def _base_cluster_kwargs() -> dict:
    t = datetime(2026, 8, 17, 9, 0, 0)
    sig = _run_error(run_id="run-1", error="agent turn loop exceeded max_turns=30", occurred_at=t)
    return dict(
        signature=sig.signature(), normalized_error=sig.normalized_error,
        versions=sig.versions, heuristic_class=FailureClass.LOOP,
        class_distribution={FailureClass.LOOP: 1}, count=1,
        first_seen=t, last_seen=t,
        source_distribution={FailureSource.RUN_ERROR: 1},
        representative=sig,
    )


def test_cluster_rejects_count_mismatch_with_distributions():
    kwargs = _base_cluster_kwargs()
    kwargs["count"] = 2  # 与 source_distribution/class_distribution 之和(1)不符
    with pytest.raises(ContractError):
        FailureCluster(**kwargs)


def test_cluster_rejects_first_seen_after_last_seen():
    kwargs = _base_cluster_kwargs()
    kwargs["first_seen"], kwargs["last_seen"] = kwargs["last_seen"], datetime(2026, 8, 16)
    with pytest.raises(ContractError):
        FailureCluster(**kwargs)


def test_cluster_rejects_representative_not_matching_signature():
    kwargs = _base_cluster_kwargs()
    other = _run_error(run_id="other", error="tenant budget exceeded: $1/$1",
                       occurred_at=datetime(2026, 8, 17, 9, 0, 0))
    kwargs["representative"] = other
    with pytest.raises(ContractError):
        FailureCluster(**kwargs)


def test_cluster_rejects_classifier_unavailable_with_suggested_class_set():
    """classifier_unavailable=True 却带着 suggested_class：不猜类的字面
    落实——两者互斥是构造期不变量，不是靠调用方自觉遵守的约定。
    """
    kwargs = _base_cluster_kwargs()
    kwargs["heuristic_class"] = FailureClass.UNKNOWN
    kwargs["class_distribution"] = {FailureClass.UNKNOWN: 1}
    kwargs["classifier_unavailable"] = True
    kwargs["suggested_class"] = FailureClass.TOOL_FAILURE
    with pytest.raises(ContractError):
        FailureCluster(**kwargs)


def test_cluster_rejects_conflict_without_suggested_class():
    kwargs = _base_cluster_kwargs()
    kwargs["conflict"] = True  # 没有 suggested_class 却标了 conflict
    with pytest.raises(ContractError):
        FailureCluster(**kwargs)
