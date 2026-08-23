"""3F0 OPE -> real EvalRegistry repository adapter tests."""

from dataclasses import replace

import pytest
from sqlalchemy import func, select

from agent.intelligence.policy.eval_registry import (
    OPEEvalRegistryAdapter,
    OPEEvalRegistryError,
)
from agent.intelligence.policy.ope import OPEError, OffPolicyEvaluator
from app.domain.eval_models import (
    EvalRegistryCase,
    EvalRegistryEvaluator,
    EvalRegistryResult,
    EvalRegistryRun,
    EvalRegistrySuite,
)
from app.infra import eval_registry_repo as repo


pytestmark = pytest.mark.asyncio
TENANT = "tenant-policy-ope"


async def _scope(db_session):
    case = EvalRegistryCase(
        tenant_id=TENANT, case_key="ope-aggregate", version=1,
        dataset_key="policy_ope", source="policy_ope", domain="policy")
    db_session.add(case)
    await db_session.flush()
    suite = await repo.create_suite_version(
        db_session, suite_key="policy-ope", version=1,
        case_refs=[(case.case_key, case.version)], tenant_id=TENANT,
        domain="policy", description="offline policy evaluation")
    return suite, case


def _report(*, suite_id="", candidate_id="candidate-1", estimate=None):
    evaluator = OffPolicyEvaluator(
        tenant_id=TENANT, env="sim", policy_version="policy-v7",
        suite_key="policy-ope", suite_id=suite_id,
        candidate_id=candidate_id)
    events = [
        {"tenant_id": TENANT, "env": "sim", "context": {"x": 1},
         "action": "a", "reward": 1.0, "propensity": 0.5},
        {"tenant_id": TENANT, "env": "sim", "context": {"x": 2},
         "action": "a", "reward": 0.5, "propensity": 0.5},
    ]
    report = evaluator.snips(events, {"a": 1.0})
    return replace(report, estimate=estimate) if estimate is not None else report


async def test_ope_persists_evaluator_run_result_and_reads_back(db_session):
    suite, case = await _scope(db_session)
    report = _report(suite_id=suite.id)
    written = await OPEEvalRegistryAdapter().persist(
        db_session, report, case_id=case.id)

    assert written.idempotent is False
    assert written.evaluator.kind == "policy_ope"
    assert written.evaluator.config["env"] == "sim"
    assert written.evaluator.config["policy_version"] == "policy-v7"
    assert written.run.tenant_id == TENANT
    assert written.run.candidate_id == "candidate-1"
    assert written.run.trigger == "ope"
    assert written.result.tenant_id == TENANT
    assert written.result.evaluator_id == written.evaluator.id
    assert written.result.evidence["env"] == "sim"
    assert written.result.evidence["candidate_id"] == "candidate-1"
    assert written.result.evidence["policy_version"] == "policy-v7"
    assert written.result.evidence["sample_count"] == report.sample_count
    assert written.result.evidence["effective_sample_size"] == report.effective_sample_size
    assert written.result.evidence["snips"] == report.estimate
    assert written.result.soft_score == 0.0
    assert written.result.variance == 0.0
    assert written.result.evidence["confidence_interval"] is None
    assert written.result.evidence["confidence_interval_method"] == "unavailable"
    assert written.result.passed is False
    assert written.result.compliance is False
    assert written.result.evidence["decision"] == "not_applicable"
    assert written.run.pass_rate is None
    assert written.run.visible_pass_rate is None
    assert written.run.gate_passed is None
    assert written.result.evidence["lineage"]["run_key"] == written.run.run_key
    assert written.result.evidence["lineage"]["run_identity"]["case_id"] == case.id


async def test_run_key_is_bounded_and_lineage_retains_long_identity(db_session):
    suite, case = await _scope(db_session)
    report = replace(_report(suite_id=suite.id), policy_version="policy-" + "p" * 300)
    written = await OPEEvalRegistryAdapter().persist(
        db_session, report, case_id=case.id)

    assert written.run.run_key.startswith("ope-v1-")
    assert len(written.run.run_key) <= 128
    identity = written.result.evidence["lineage"]["run_identity"]
    assert identity["policy_version"] == report.policy_version
    assert identity["suite_id"] == suite.id
    assert identity["case_id"] == case.id


@pytest.mark.parametrize("estimate", [1.7, -0.4])
async def test_out_of_range_ope_estimate_is_not_a_soft_score(db_session, estimate):
    suite, case = await _scope(db_session)
    report = _report(suite_id=suite.id, estimate=estimate)
    written = await OPEEvalRegistryAdapter().persist(
        db_session, report, case_id=case.id)

    assert written.result.soft_score == 0.0
    assert written.result.evidence["snips"] == estimate


@pytest.mark.parametrize("variance", [float("nan"), float("inf"), -0.1])
async def test_invalid_variance_fails_before_any_registry_write(db_session, variance):
    suite, case = await _scope(db_session)
    report = replace(_report(suite_id=suite.id), diagnostics={"variance": variance})
    with pytest.raises(OPEEvalRegistryError, match="variance"):
        await OPEEvalRegistryAdapter().persist(db_session, report, case_id=case.id)

    for model in (EvalRegistryEvaluator, EvalRegistryRun, EvalRegistryResult):
        assert (await db_session.execute(
            select(func.count()).select_from(model).where(
                model.tenant_id == TENANT))).scalar_one() == 0


async def test_producer_ci_is_preserved_only_when_explicitly_supplied(db_session):
    suite, case = await _scope(db_session)
    report = replace(_report(suite_id=suite.id), diagnostics={
        "confidence_interval": [0.1, 0.9],
    })
    written = await OPEEvalRegistryAdapter().persist(
        db_session, report, case_id=case.id)
    assert written.confidence_interval == (0.1, 0.9)
    assert written.result.evidence["confidence_interval"] == [0.1, 0.9]
    assert written.result.evidence["confidence_interval_method"] == "producer"


async def test_same_run_key_is_idempotent_and_payload_change_conflicts(db_session):
    suite, case = await _scope(db_session)
    adapter = OPEEvalRegistryAdapter()
    report = _report(suite_id=suite.id)
    first = await adapter.persist(db_session, report, case_id=case.id)
    second = await adapter.persist(db_session, report, case_id=case.id)
    assert second.idempotent is True
    assert second.run.id == first.run.id
    assert second.result.id == first.result.id
    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == TENANT,
            EvalRegistryRun.run_key == first.run.run_key))).scalar_one()
    assert count == 1
    changed = _report(suite_id=suite.id, estimate=0.25)
    with pytest.raises(OPEEvalRegistryError, match="payload_conflict"):
        await adapter.persist(db_session, changed, case_id=case.id)


async def test_run_key_scope_and_suite_case_membership_are_strict(db_session):
    suite, case = await _scope(db_session)
    report = _report(suite_id=suite.id)
    adapter = OPEEvalRegistryAdapter()
    with pytest.raises(OPEEvalRegistryError, match="suite_scope_conflict"):
        await adapter.persist(
            db_session, replace(report, suite_key="other-suite"), case_id=case.id)

    unrelated = EvalRegistryCase(
        tenant_id=TENANT, case_key="not-in-suite", version=1,
        dataset_key="policy_ope", source="policy_ope", domain="policy")
    db_session.add(unrelated)
    await db_session.flush()
    with pytest.raises(OPEEvalRegistryError, match="case_not_in_suite"):
        await adapter.persist(db_session, report, case_id=unrelated.id)


async def test_diagnostics_and_urls_are_recursively_redacted(db_session):
    suite, case = await _scope(db_session)
    report = replace(_report(suite_id=suite.id), diagnostics={
        "token": "super-token", "nested": {"cookie": "session-cookie"},
        "endpoint": "https://user:password@example.com/private",
    })
    written = await OPEEvalRegistryAdapter().persist(
        db_session, report, case_id=case.id)
    rendered = str(written.result.evidence)
    assert "super-token" not in rendered
    assert "session-cookie" not in rendered
    assert "user:password@" not in rendered
    assert "[REDACTED]" in rendered


async def test_unsupported_or_no_support_report_writes_no_passing_record(db_session):
    suite, case = await _scope(db_session)
    adapter = OPEEvalRegistryAdapter()
    report = _report(suite_id=suite.id)
    with pytest.raises(OPEEvalRegistryError, match="no_policy_support"):
        await adapter.persist(
            db_session, replace(report, support_count=0), case_id=case.id)
    with pytest.raises(OPEEvalRegistryError, match="unsupported_estimator"):
        await adapter.persist(
            db_session, replace(report, estimator="unsupported"), case_id=case.id)
    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == TENANT))).scalar_one()
    assert count == 0


async def test_invalid_propensity_fails_before_registry_write(db_session):
    suite, case = await _scope(db_session)
    evaluator = OffPolicyEvaluator(
        tenant_id=TENANT, env="sim", policy_version="policy-v7",
        suite_key="policy-ope", suite_id=suite.id, candidate_id="candidate-1")
    with pytest.raises(OPEError, match="propensity"):
        evaluator.snips([{
            "tenant_id": TENANT, "env": "sim", "context": {},
            "action": "a", "reward": 1, "propensity": 0,
        }], {"a": 1.0})
    count = (await db_session.execute(
        select(func.count()).select_from(EvalRegistryRun).where(
            EvalRegistryRun.tenant_id == TENANT))).scalar_one()
    assert count == 0


async def test_repository_failure_is_stable_and_does_not_leak_exception(
        db_session, monkeypatch):
    suite, case = await _scope(db_session)
    report = _report(suite_id=suite.id)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("password=super-secret-token")

    monkeypatch.setattr(repo, "persist_run", broken)
    with pytest.raises(OPEEvalRegistryError, match="repository_failure"):
        await OPEEvalRegistryAdapter().persist(
            db_session, report, case_id=case.id)
    assert "super-secret-token" not in str(OPEEvalRegistryError("eval_registry_repository_failure"))
    assert (await db_session.execute(select(func.count()).select_from(EvalRegistryEvaluator)
                                     .where(EvalRegistryEvaluator.tenant_id == TENANT))).scalar_one() == 0
    assert (await db_session.execute(select(func.count()).select_from(EvalRegistryRun)
                                     .where(EvalRegistryRun.tenant_id == TENANT))).scalar_one() == 0
    assert (await db_session.execute(select(func.count()).select_from(EvalRegistryResult)
                                     .where(EvalRegistryResult.tenant_id == TENANT))).scalar_one() == 0


async def test_failure_after_run_flush_is_atomic(db_session, monkeypatch):
    suite, case = await _scope(db_session)
    report = _report(suite_id=suite.id)

    async def broken(*_args, **_kwargs):
        raise RuntimeError("cookie=secret-cookie")

    monkeypatch.setattr(repo, "persist_result", broken)
    with pytest.raises(OPEEvalRegistryError, match="repository_failure"):
        await OPEEvalRegistryAdapter().persist(
            db_session, report, case_id=case.id)
    for model in (EvalRegistryEvaluator, EvalRegistryRun, EvalRegistryResult):
        assert (await db_session.execute(
            select(func.count()).select_from(model).where(
                model.tenant_id == TENANT))).scalar_one() == 0


async def test_missing_registry_scope_is_fail_closed(db_session):
    report = _report(suite_id="missing-suite")
    with pytest.raises(OPEEvalRegistryError, match="scope_not_found"):
        await OPEEvalRegistryAdapter().persist(
            db_session, report, case_id="missing-case")
