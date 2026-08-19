"""intelligence/eval_registry/hard_examples.py：Hard Example 自动入
Regression Dataset（TASK 3B4-3，``docs/phase3/batch3B-plan.md`` §6）。

覆盖任务简报「测试」要求：
1. 幂等入库——同簇两次推荐只产生一行。
2. 准入不满足（count 不够 / classifier_unavailable）→ 显式跳过，不落库。
3. 落库的 case 可被 3B0-3 service 组装回 ``contracts.EvalCase``（端到端
   一条：失败簇 → EvalRegistryCase 行 → EvalCase）。
4. 不建新表：落的是既有 ``eval_registry_cases`` 表，``dataset_key`` 区分。
"""
from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import func, select

from app.domain.eval_models import EvalRegistryCase
from agent.engine.contracts import EvalCase
from agent.engine.failure import adapters
from agent.engine.failure.cluster import cluster_signals
from agent.engine.failure.taxonomy import FailureClass
from agent.intelligence.eval_registry import hard_examples as he
from agent.intelligence.eval_registry import service as eval_service

pytestmark = pytest.mark.asyncio

TENANT = "tenant-hard-examples"


def _make_cluster(*, n: int, error: str = "agent turn loop exceeded max_turns=30",
                  model_version: str = "router-v1", tenant_id: str = "t1"):
    t0 = datetime(2026, 8, 17, 9, 0, 0)
    signals = [
        adapters.from_run_error(
            tenant_id=tenant_id, run_id=f"run-{i}", error=error,
            occurred_at=datetime(2026, 8, 17, 9, i, 0),
            model_version=model_version)
        for i in range(n)
    ]
    return cluster_signals(signals)[0]


# ================================================================== 1
# 幂等入库

async def test_promoting_same_cluster_twice_produces_one_row(db_session):
    cluster = _make_cluster(n=3)
    outcome1 = await he.promote_cluster_to_case(
        db_session, cluster, tenant_id=TENANT, domain="d1")
    outcome2 = await he.promote_cluster_to_case(
        db_session, cluster, tenant_id=TENANT, domain="d1")

    assert outcome1.status == he.STATUS_PROMOTED
    assert outcome2.status == he.STATUS_PROMOTED
    assert outcome1.case is not None and outcome2.case is not None
    assert outcome1.case.id == outcome2.case.id

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.case_key == he.hard_example_case_key(cluster.signature)
        ))).scalar_one()
    assert count == 1


async def test_reflagged_promotion_refreshes_snapshot_in_place(db_session):
    """同簇重推时统计增长（比如 count 从 3 涨到 5），刷新而不是长出新行。"""
    cluster_a = _make_cluster(n=3)
    await he.promote_cluster_to_case(db_session, cluster_a, tenant_id=TENANT)

    cluster_b = _make_cluster(n=5)
    assert cluster_b.signature == cluster_a.signature
    outcome = await he.promote_cluster_to_case(db_session, cluster_b, tenant_id=TENANT)
    assert outcome.status == he.STATUS_PROMOTED
    assert outcome.case.input_snapshot["cluster_stats"]["count"] == 5

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT,
            EvalRegistryCase.case_key == he.hard_example_case_key(cluster_a.signature)
        ))).scalar_one()
    assert count == 1


async def test_case_key_is_deterministic_function_of_signature():
    cluster = _make_cluster(n=3)
    key1 = he.hard_example_case_key(cluster.signature)
    key2 = he.hard_example_case_key(cluster.signature)
    assert key1 == key2
    assert key1.startswith("hard_example:")
    assert len(key1) <= 128


# ================================================================== 2
# 准入不满足 → 显式跳过

async def test_below_min_count_is_skipped_explicitly_without_db_write(db_session):
    cluster = _make_cluster(n=2)  # 默认阈值 3
    outcome = await he.promote_cluster_to_case(db_session, cluster, tenant_id=TENANT)
    assert outcome.status == he.STATUS_SKIPPED_BELOW_MIN_COUNT
    assert outcome.case is None
    assert "2" in outcome.reason and "3" in outcome.reason

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT))).scalar_one()
    assert count == 0


async def test_custom_min_count_parameter_is_respected(db_session):
    cluster = _make_cluster(n=2)
    outcome = await he.promote_cluster_to_case(
        db_session, cluster, tenant_id=TENANT, min_count=2)
    assert outcome.status == he.STATUS_PROMOTED


async def test_classifier_unavailable_cluster_is_skipped_explicitly(db_session):
    import dataclasses

    cluster = _make_cluster(n=3)
    unavailable = dataclasses.replace(cluster, classifier_unavailable=True)
    outcome = await he.promote_cluster_to_case(db_session, unavailable, tenant_id=TENANT)
    assert outcome.status == he.STATUS_SKIPPED_CLASSIFIER_UNAVAILABLE
    assert outcome.case is None
    assert "classifier" in outcome.reason.lower()

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryCase).where(
            EvalRegistryCase.tenant_id == TENANT))).scalar_one()
    assert count == 0


async def test_unknown_heuristic_with_llm_suggestion_but_not_unavailable_is_admitted(db_session):
    """heuristic_class=UNKNOWN 但 classifier 给出了建议（未标 unavailable）
    ——允许准入,区别于「完全不知道」的 classifier_unavailable 情形。"""
    import dataclasses

    t0 = datetime(2026, 8, 17, 9, 0, 0)
    signals = [
        adapters.from_run_error(
            tenant_id="t1", run_id=f"run-{i}",
            error="segmentation fault in native extension xyz",
            occurred_at=datetime(2026, 8, 17, 9, i, 0))
        for i in range(3)
    ]
    cluster = cluster_signals(signals)[0]
    assert cluster.heuristic_class is FailureClass.UNKNOWN
    annotated = dataclasses.replace(
        cluster, suggested_class=FailureClass.TOOL_FAILURE,
        suggestion_rationale="native crash")
    outcome = await he.promote_cluster_to_case(db_session, annotated, tenant_id=TENANT)
    assert outcome.status == he.STATUS_PROMOTED


async def test_promote_requires_non_empty_tenant_id(db_session):
    cluster = _make_cluster(n=3)
    with pytest.raises(he.HardExampleError):
        await he.promote_cluster_to_case(db_session, cluster, tenant_id="")


# ================================================================== 3
# 端到端：落库 → 组装回 contracts.EvalCase

async def test_promoted_case_assembles_back_into_engine_eval_case(db_session):
    cluster = _make_cluster(n=4, model_version="router-v9")
    outcome = await he.promote_cluster_to_case(
        db_session, cluster, tenant_id=TENANT, domain="d1")
    assert outcome.case is not None

    eval_case = eval_service.case_from_registry(outcome.case)
    assert isinstance(eval_case, EvalCase)
    assert eval_case.domain == "d1"
    assert eval_case.assertions == ()
    assert eval_case.n_repeats == 1
    assert "hard_example" in eval_case.tags
    snapshot = outcome.case.input_snapshot
    assert snapshot["versions"]["model_version"] == "router-v9"
    assert snapshot["cluster_stats"]["count"] == 4


async def test_promoted_cases_are_listable_via_existing_dataset_key_query(db_session):
    """不新增 API——既有 service.list_cases(dataset_key=...) 直接可用。"""
    cluster = _make_cluster(n=3)
    await he.promote_cluster_to_case(db_session, cluster, tenant_id=TENANT)

    rows = await eval_service.list_cases(
        db_session, tenant_id=TENANT, dataset_key="hard_examples")
    assert len(rows) == 1
    assert rows[0].dataset_key == "hard_examples"
    assert rows[0].source == "production"


# ================================================================== 4
# 批量入口

async def test_batch_promotion_preserves_order_including_skips(db_session):
    admitted_cluster = _make_cluster(n=3, error="agent turn loop exceeded max_turns=30")
    skipped_cluster = _make_cluster(n=1, error="tenant budget exceeded: $1/$1")
    outcomes = await he.promote_clusters_to_cases(
        db_session, [admitted_cluster, skipped_cluster], tenant_id=TENANT)
    assert len(outcomes) == 2
    assert outcomes[0].status == he.STATUS_PROMOTED
    assert outcomes[1].status == he.STATUS_SKIPPED_BELOW_MIN_COUNT
