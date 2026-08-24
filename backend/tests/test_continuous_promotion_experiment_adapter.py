"""3G3 read-only bridge to the persisted 3D Experiment authority."""
from datetime import datetime, timezone

import pytest

from agent.intelligence.continuous.experiment_promotion_adapter import (
    ExperimentPromotionAuthority,
    ExperimentPromotionAuthorityError,
)
from agent.intelligence.continuous.promotion import (
    ControlledPromotionService,
    PromotionReceipt,
    PromotionRequest,
)
from agent.intelligence.experiment.service import (
    ExperimentServiceError,
    create_experiment,
    record_result,
)
from app.domain.optimization_models import OptimizationCandidateRecord


def _request(*, experiment_id, experiment_version, candidate_id, **overrides):
    value = {
        "trigger_id": "trigger-1", "tenant_id": "tenant-3g3", "env": "prod",
        "suite_key": "tool-suite", "suite_version": 1,
        "candidate_id": candidate_id, "candidate_version": "v2",
        "experiment_id": experiment_id, "experiment_version": experiment_version,
        "gate_id": "gate-1", "gate_version": "g1", "experiment_passed": True,
        "guardrails_passed": True, "pacing_allowed": True, "suite_frozen": False,
        "authorization_ref": "scope-approved", "observation_window": 60,
        "occurred_at": datetime.now(timezone.utc),
    }
    value.update(overrides)
    return PromotionRequest(**value)


async def _completed_experiment(db_session, *, env="prod", sim_evidence=False):
    candidate = OptimizationCandidateRecord(
        tenant_id="tenant-3g3", job_id="job-1", candidate_key="candidate-1",
        change_type="prompt", rsi_level="L4", target="tool-suite", params={},
        payload={}, status="evaluated",
    )
    db_session.add(candidate)
    await db_session.flush()
    experiment = await create_experiment(
        db_session, tenant_id="tenant-3g3", name="promotion-proof",
        domain="commerce", env=env, mode="ab", candidate_id=candidate.id,
        variants=[
            {"key": "control", "is_control": True, "allocation": 0.5},
            {"key": "candidate", "candidate_id": candidate.id, "allocation": 0.5,
             "payload": {"candidate_version": "v2"}},
        ],
    )
    await record_result(
        db_session, experiment_id=experiment.id,
        result={"verdict": "passed"}, sample_env=env,
        for_promotion=not sim_evidence, for_sim_promotion=sim_evidence)
    return candidate, experiment


def _service(authority):
    def must_not_promote(**_kwargs):
        raise AssertionError("production promotion must stay disabled")

    return ControlledPromotionService(
        experiment_checker=authority, guardrail_checker=lambda request: True,
        pacing_checker=lambda request, now: True,
        suite_freeze_checker=lambda request: False,
        scope_authorizer=lambda request, now: True,
        promotion_adapter=must_not_promote,
        rollback_adapter=lambda **kwargs: None,
        downgrade_adapter=lambda **kwargs: None,
        human_approval_checker=lambda **kwargs: False,
        enabled=True,
    )


@pytest.mark.asyncio
async def test_read_only_3d_receipt_can_gate_3g3_but_never_enables_prod(db_session):
    candidate, experiment = await _completed_experiment(db_session)
    authority = ExperimentPromotionAuthority(db_session)
    receipt = await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert receipt.passed is True
    assert receipt.experiment_version.startswith("3d:")
    assert await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2") == receipt
    experiment.result = {
        "sample_env": "prod", "promotion_eligible": True, "verdict": "passed",
        "secret_ref": "vault://must-not-escape", "nested": {"token": "opaque-token"},
    }
    await db_session.flush()
    secret_safe = await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert "vault://must-not-escape" not in repr(secret_safe.as_dict())
    assert "opaque-token" not in repr(secret_safe.as_dict())

    # The authoritative receipt admits the experiment check, but the existing
    # 3G3 production boundary still refuses automatic promotion.
    result = await _service(authority).promote(_request(
        experiment_id=experiment.id, experiment_version=secret_safe.experiment_version,
        candidate_id=candidate.id))
    assert result.status == "manual_review"
    assert result.error_code == "prod_auto_disabled"


@pytest.mark.asyncio
async def test_3d_receipt_fails_closed_on_version_scope_or_rollback_state(db_session):
    candidate, experiment = await _completed_experiment(db_session)
    authority = ExperimentPromotionAuthority(db_session)
    receipt = await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert await authority(_request(
        experiment_id=experiment.id, experiment_version="3d:forged",
        candidate_id=candidate.id)) is False
    assert await authority(_request(
        experiment_id=experiment.id, experiment_version=receipt.experiment_version,
        candidate_id=candidate.id, tenant_id="other-tenant")) is False
    with pytest.raises(ExperimentPromotionAuthorityError, match="candidate version"):
        await authority.issue_receipt(
            experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
            candidate_id=candidate.id, candidate_version="v3")
    assert await authority(_request(
        experiment_id=experiment.id, experiment_version=receipt.experiment_version,
        candidate_id=candidate.id, candidate_version="v3")) is False

    experiment.status = "stopped"
    await db_session.flush()
    assert await authority(_request(
        experiment_id=experiment.id, experiment_version=receipt.experiment_version,
        candidate_id=candidate.id)) is False


@pytest.mark.asyncio
@pytest.mark.parametrize("result", [
    {"sample_env": "prod", "promotion_eligible": True},
    {"sample_env": "prod", "promotion_eligible": True, "verdict": True},
    {"sample_env": "prod", "promotion_eligible": True, "verdict": "failed"},
    {"sample_env": "prod", "promotion_eligible": False, "verdict": "passed"},
])
async def test_3d_receipt_requires_explicit_authority_success_verdict(db_session, result):
    candidate, experiment = await _completed_experiment(db_session)
    experiment.result = result
    await db_session.flush()
    receipt = await ExperimentPromotionAuthority(db_session).issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert receipt.passed is False


@pytest.mark.asyncio
async def test_sim_evidence_is_distinct_from_prod_and_can_reach_injected_promotion_port(db_session):
    candidate, experiment = await _completed_experiment(
        db_session, env="sim", sim_evidence=True)
    authority = ExperimentPromotionAuthority(db_session)
    receipt = await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="sim",
        candidate_id=candidate.id, candidate_version="v2")
    assert receipt.passed is True
    assert await authority(_request(
        env="prod", experiment_id=experiment.id,
        experiment_version=receipt.experiment_version, candidate_id=candidate.id)) is False

    calls = []

    def injected_promotion(*, request, promotion_id, **_kwargs):
        calls.append((request.env, promotion_id))
        return PromotionReceipt(True, promotion_id, request.tenant_id, request.env,
                                request.candidate_id, request.candidate_version)

    service = _service(authority)
    service.promotion_adapter = injected_promotion
    result = await service.promote(_request(
        env="sim", experiment_id=experiment.id,
        experiment_version=receipt.experiment_version, candidate_id=candidate.id))
    assert result.status == "promoted"
    assert calls and calls[0][0] == "sim"


@pytest.mark.asyncio
async def test_authority_rejects_unknown_evidence_kind_and_sim_flag_type(db_session):
    candidate, experiment = await _completed_experiment(db_session)
    experiment.result = {
        "sample_env": "prod", "promotion_eligible": True,
        "verdict": "passed", "promotion_evidence_env": "unknown",
    }
    await db_session.flush()
    receipt = await ExperimentPromotionAuthority(db_session).issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert receipt.passed is False
    with pytest.raises(ExperimentServiceError, match="flags must be boolean"):
        await record_result(
            db_session, experiment_id=experiment.id, result={"verdict": "passed"},
            sample_env="prod", for_sim_promotion="yes")
    with pytest.raises(ExperimentServiceError, match="authority-owned"):
        await record_result(
            db_session, experiment_id=experiment.id,
            result={"promotion_evidence_env": "unknown"}, sample_env="prod")


@pytest.mark.asyncio
async def test_prod_evidence_cannot_cross_into_sim_and_old_record_result_call_stays_compatible(db_session):
    candidate, experiment = await _completed_experiment(db_session)
    authority = ExperimentPromotionAuthority(db_session)
    receipt = await authority.issue_receipt(
        experiment_id=experiment.id, tenant_id="tenant-3g3", env="prod",
        candidate_id=candidate.id, candidate_version="v2")
    assert await authority(_request(
        env="sim", experiment_id=experiment.id,
        experiment_version=receipt.experiment_version, candidate_id=candidate.id)) is False
    # The pre-existing call shape remains valid and cannot self-mark promotion
    # eligibility now that no authority evidence flag was supplied.
    updated = await record_result(
        db_session, experiment_id=experiment.id, result={"verdict": "passed"},
        sample_env="prod")
    assert updated.result["promotion_eligible"] is False
    assert "promotion_evidence_env" not in updated.result
