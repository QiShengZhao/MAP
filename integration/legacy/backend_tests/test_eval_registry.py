"""EvalRegistry 持久化模型层（三期批次 3B0-1，docs/phase3/batch3B-plan.md
§2「TASK 3B0-1 §47 要点」）。

覆盖四条 Tests First 要求：
1. run 结果落库幂等（同 run 重复落库不产生重复行）；
2. EvalVersion 升版不改历史 run（历史 run 固定引用旧版本）；
3. gate 阈值变更需 L-X 审批路径，无凭据直改被拒绝；
4. suite 引用不存在的 case 版本 → 构造期报错（不是运行期静默跳过）。
"""
from datetime import datetime

import pytest
from sqlalchemy import func, select

from thor.domain.eval_models import (EvalRegistryCase, EvalRegistryResult,
                                    EvalRegistryRun, EvalRegistrySuite,
                                    EvalRegistryThreshold, EvalRegistryError,
                                    ThresholdApprovalCredential,
                                    ThresholdApprovalError)
from thor.governance import eval_registry_repo as repo

pytestmark = pytest.mark.asyncio

TENANT = "tenant-eval-registry"


async def _make_case(db_session, case_key="case-1", version=1, **overrides):
    case = EvalRegistryCase(
        tenant_id=TENANT, case_key=case_key, version=version,
        dataset_key="seed", source="seed", domain="commerce",
        scoring_fn="default_scoring", **overrides)
    db_session.add(case)
    await db_session.flush()
    return case


async def _make_suite(db_session, suite_key="suite-1", version=1,
                      case_refs=None):
    case_refs = case_refs if case_refs is not None else [("case-1", 1)]
    return await repo.create_suite_version(
        db_session, suite_key=suite_key, version=version,
        case_refs=case_refs, tenant_id=TENANT, domain="commerce",
        description="pricing regression suite")


# ---------------------------------------------------------------- 1. 幂等

async def test_run_persistence_is_idempotent(db_session):
    await _make_case(db_session)
    suite = await _make_suite(db_session)

    run1 = await repo.persist_run(
        db_session, suite_id=suite.id, run_key="run-key-1",
        tenant_id=TENANT, trigger="ci", gate_passed=True, pass_rate=1.0)
    run2 = await repo.persist_run(
        db_session, suite_id=suite.id, run_key="run-key-1",
        tenant_id=TENANT, trigger="ci", gate_passed=True, pass_rate=1.0)

    assert run1.id == run2.id
    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == TENANT,
            EvalRegistryRun.run_key == "run-key-1"))).scalar_one()
    assert count == 1


async def test_result_persistence_is_idempotent(db_session):
    case = await _make_case(db_session)
    suite = await _make_suite(db_session)
    run = await repo.persist_run(
        db_session, suite_id=suite.id, run_key="run-key-2",
        tenant_id=TENANT)

    await repo.persist_result(
        db_session, run_id=run.id, case_id=case.id, tenant_id=TENANT,
        passed=True, soft_score=0.9)
    # 重复落库同一 (run_id, case_id)——比如上层重试/补跑同一批次。
    await repo.persist_result(
        db_session, run_id=run.id, case_id=case.id, tenant_id=TENANT,
        passed=True, soft_score=0.95)

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryResult).where(
            EvalRegistryResult.run_id == run.id,
            EvalRegistryResult.case_id == case.id))).scalar_one()
    assert count == 1
    row = (await db_session.execute(
        select(EvalRegistryResult).where(
            EvalRegistryResult.run_id == run.id,
            EvalRegistryResult.case_id == case.id))).scalar_one()
    # 原地更新而不是保留第一次的值——幂等落库应该反映最新一次上报。
    assert row.soft_score == 0.95


# ------------------------------------------------------- 2. 升版不改历史 run

async def test_suite_version_upgrade_does_not_change_historical_run(
        db_session):
    await _make_case(db_session, case_key="case-1", version=1)
    suite_v1 = await _make_suite(db_session, version=1,
                                 case_refs=[("case-1", 1)])
    run = await repo.persist_run(
        db_session, suite_id=suite_v1.id, run_key="run-key-3",
        tenant_id=TENANT)

    # 升版：新增 case-1 v2，suite 升到 v2 并引用新版本。
    await _make_case(db_session, case_key="case-1", version=2)
    suite_v2 = await _make_suite(db_session, version=2,
                                 case_refs=[("case-1", 2)])

    assert suite_v1.id != suite_v2.id
    assert suite_v1.version == 1
    assert suite_v2.version == 2

    # 历史 run 仍指向 v1 这一行，v1 的内容（case_refs）没有被后续升版改动。
    reloaded_run = (await db_session.execute(
        select(EvalRegistryRun).where(
            EvalRegistryRun.id == run.id))).scalar_one()
    assert reloaded_run.suite_id == suite_v1.id
    reloaded_suite = (await db_session.execute(
        select(EvalRegistrySuite).where(
            EvalRegistrySuite.id == suite_v1.id))).scalar_one()
    assert reloaded_suite.version == 1
    assert reloaded_suite.case_refs == [{"case_key": "case-1", "version": 1}]

    # suite_key 下现在有两行（两个版本），两者共存，互不覆盖。
    all_versions = (await db_session.execute(
        select(EvalRegistrySuite.version).where(
            EvalRegistrySuite.tenant_id == TENANT,
            EvalRegistrySuite.suite_key == "suite-1"
        ).order_by(EvalRegistrySuite.version))).scalars().all()
    assert all_versions == [1, 2]


# ------------------------------------------------- 3. gate 阈值需 L-X 审批

async def test_threshold_change_without_credential_is_rejected(db_session):
    threshold = EvalRegistryThreshold(
        tenant_id=TENANT, suite_key="suite-1", baseline_score=0.8,
        gate_threshold=1.0)
    db_session.add(threshold)
    await db_session.flush()

    with pytest.raises(ThresholdApprovalError):
        await repo.apply_threshold_update(
            db_session, threshold, credential=None, gate_threshold=1.2)

    # 直改被拒绝后,数值必须原封不动——不能"拒绝了但还是改了一半"。
    reloaded = (await db_session.execute(
        select(EvalRegistryThreshold).where(
            EvalRegistryThreshold.id == threshold.id))).scalar_one()
    assert reloaded.gate_threshold == 1.0
    assert reloaded.approved_by == ""


async def test_threshold_change_with_credential_succeeds_and_is_audited(
        db_session):
    threshold = EvalRegistryThreshold(
        tenant_id=TENANT, suite_key="suite-2", baseline_score=0.8,
        gate_threshold=1.0)
    db_session.add(threshold)
    await db_session.flush()

    credential = ThresholdApprovalCredential(
        approved_by="reviewer-1", proposal_ref="proposal-42",
        approved_at=datetime.utcnow(), reason="收紧退化容忍度")
    updated = await repo.apply_threshold_update(
        db_session, threshold, credential=credential, gate_threshold=1.05)

    assert updated.gate_threshold == 1.05
    assert updated.approved_by == "reviewer-1"
    assert updated.approval_reason == "收紧退化容忍度"


def test_threshold_credential_rejects_empty_identity():
    with pytest.raises(EvalRegistryError):
        ThresholdApprovalCredential(
            approved_by="", proposal_ref="proposal-1",
            approved_at=datetime.utcnow())
    with pytest.raises(EvalRegistryError):
        ThresholdApprovalCredential(
            approved_by="reviewer-1", proposal_ref="",
            approved_at=datetime.utcnow())


async def test_freeze_gate_needs_no_credential_but_unfreeze_does(
        db_session):
    """冻结（收紧）不需要审批；解冻（放松）必须走同一条凭据通路——与 RSI
    guard 的 tighten/loosen 不对称规则同精神。"""
    threshold = EvalRegistryThreshold(
        tenant_id=TENANT, suite_key="suite-3", gate_threshold=1.0)
    db_session.add(threshold)
    await db_session.flush()

    await repo.freeze_gate(db_session, threshold, reason="背离超阈")
    assert threshold.gate_status == "frozen"

    with pytest.raises(ThresholdApprovalError):
        await repo.apply_threshold_update(
            db_session, threshold, credential=None, unfreeze=True)
    assert threshold.gate_status == "frozen"

    credential = ThresholdApprovalCredential(
        approved_by="reviewer-2", proposal_ref="proposal-7",
        approved_at=datetime.utcnow())
    await repo.apply_threshold_update(
        db_session, threshold, credential=credential, unfreeze=True)
    assert threshold.gate_status == "active"


# --------------------------------------------- 4. suite 引用缺失 case 版本

async def test_suite_referencing_missing_case_version_raises_at_construction(
        db_session):
    # 没有任何 case 落库——引用一个不存在的 (case_key, version)。
    with pytest.raises(EvalRegistryError):
        await repo.create_suite_version(
            db_session, suite_key="suite-missing", version=1,
            case_refs=[("no-such-case", 1)], tenant_id=TENANT)

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistrySuite).where(
            EvalRegistrySuite.tenant_id == TENANT,
            EvalRegistrySuite.suite_key == "suite-missing"))).scalar_one()
    assert count == 0


async def test_suite_referencing_wrong_case_version_raises_at_construction(
        db_session):
    # case 存在，但只有 v1——suite 想引用不存在的 v2。
    await _make_case(db_session, case_key="case-versioned", version=1)
    with pytest.raises(EvalRegistryError):
        await repo.create_suite_version(
            db_session, suite_key="suite-bad-version", version=1,
            case_refs=[("case-versioned", 2)], tenant_id=TENANT)

    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistrySuite).where(
            EvalRegistrySuite.tenant_id == TENANT,
            EvalRegistrySuite.suite_key == "suite-bad-version"))).scalar_one()
    assert count == 0


async def test_suite_with_valid_case_refs_constructs_successfully(
        db_session):
    await _make_case(db_session, case_key="case-ok", version=1)
    suite = await repo.create_suite_version(
        db_session, suite_key="suite-ok", version=1,
        case_refs=[("case-ok", 1)], tenant_id=TENANT)
    assert suite.case_refs == [{"case_key": "case-ok", "version": 1}]
