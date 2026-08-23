"""3G3 controlled auto-promotion contracts."""

from datetime import datetime, timedelta, timezone

import pytest

from agent.intelligence.continuous.promotion import (
    ControlledPromotionService,
    DowngradeReceipt,
    HumanApproval,
    Observation,
    PromotionReceipt,
    PromotionError,
    PromotionRequest,
    RollbackReceipt,
)


BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


class FakeClock:
    def __init__(self, now=BASE):
        self.now = now

    def __call__(self):
        return self.now


def _request(**overrides):
    value = dict(
        trigger_id="trigger-1", tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", experiment_id="experiment-1",
        experiment_version="e3", gate_id="gate-1", gate_version="g4",
        experiment_passed=True, guardrails_passed=True, pacing_allowed=True,
        suite_frozen=False, authorization_ref="merchant-auth-1",
        observation_window=3600, policy_level="L4", automatic=True,
        occurred_at=BASE)
    value.update(overrides)
    return PromotionRequest(**value)


def _approval(**overrides):
    value = dict(
        tenant_id="tenant-a", env="sim", suite_key="tool-suite",
        suite_version=2, candidate_id="candidate-1", candidate_version="v2",
        approved_by="reviewer-1", role="human_reviewer",
        approval_ref="human-approval-1", granted=True)
    value.update(overrides)
    return HumanApproval(**value)


def _service(calls, *, clock=None, enabled=True, weekly_quota=2,
             scope_authorized=True, promotion_adapter=None,
             human_approved=True, **overrides):
    clock = clock or FakeClock()
    promotion_adapter = promotion_adapter or _promotion_receipt(calls)
    service = ControlledPromotionService(
        experiment_checker=overrides.pop("experiment_checker", lambda request: True),
        guardrail_checker=overrides.pop("guardrail_checker", lambda request: True),
        pacing_checker=overrides.pop("pacing_checker", lambda request, now: True),
        suite_freeze_checker=overrides.pop("suite_freeze_checker", lambda request: False),
        scope_authorizer=overrides.pop("scope_authorizer", lambda request, now: scope_authorized),
        promotion_adapter=promotion_adapter,
        rollback_adapter=overrides.pop("rollback_adapter", _rollback_receipt(calls)),
        downgrade_adapter=overrides.pop("downgrade_adapter", _downgrade_receipt(calls)),
        human_approval_checker=overrides.pop("human_approval_checker", lambda **kwargs: human_approved),
        enabled=enabled, weekly_quota=weekly_quota, clock=clock, **overrides)
    service.test_clock = clock
    return service


def _promotion_receipt(calls):
    def adapter(*, request, promotion_id, **_kwargs):
        calls.append(("promote", {"request": request, "promotion_id": promotion_id}))
        return PromotionReceipt(True, promotion_id, request.tenant_id, request.env,
                                request.candidate_id, request.candidate_version)
    return adapter


def _rollback_receipt(calls):
    def adapter(*, request, promotion_id, **_kwargs):
        calls.append(("rollback", {"request": request, "promotion_id": promotion_id}))
        return RollbackReceipt(True, promotion_id, request.tenant_id, request.env,
                               request.candidate_id, request.candidate_version)
    return adapter


def _downgrade_receipt(calls):
    def adapter(*, request, promotion_id, **_kwargs):
        calls.append(("downgrade", {"request": request, "promotion_id": promotion_id}))
        return DowngradeReceipt(True, "L3", promotion_id, request.tenant_id,
                                request.env, request.candidate_id, request.candidate_version)
    return adapter


@pytest.mark.asyncio
async def test_sim_l4_auto_promotion_is_gated_and_replayable():
    calls = []
    result = await _service(calls).promote(_request())
    assert result.status == "promoted"
    assert result.fail_closed is False
    assert result.evidence.automatic is True
    assert result.evidence.lineage["trigger_id"] == "trigger-1"
    assert result.evidence.lineage["candidate_id"] == "candidate-1"
    assert result.evidence.lineage["experiment_id"] == "experiment-1"
    assert result.evidence.lineage["gate_id"] == "gate-1"
    assert calls[0][0] == "promote"


@pytest.mark.asyncio
@pytest.mark.parametrize("field", ["experiment_passed", "guardrails_passed", "pacing_allowed"])
async def test_failed_l4_policy_input_is_fail_closed(field):
    calls = []
    values = {field: False}
    result = await _service(calls).promote(_request(**values))
    assert result.status == "rejected"
    assert result.error_code == "policy_input_failed"
    assert calls == []


@pytest.mark.asyncio
async def test_authoritative_gate_and_freeze_adapters_cannot_be_self_reported():
    calls = []
    denied = await _service(calls, experiment_checker=lambda request: False).promote(_request())
    assert denied.error_code == "experiment_not_passed"
    frozen = await _service(calls, suite_freeze_checker=lambda request: True).promote(_request())
    assert frozen.error_code == "suite_frozen"
    assert calls == []


@pytest.mark.asyncio
async def test_scope_whitelist_and_prod_are_explicitly_restricted():
    calls = []
    not_whitelisted = await _service(calls, scope_authorized=False).promote(_request())
    assert not_whitelisted.status == "manual_review"
    assert not_whitelisted.error_code == "scope_not_authorized"
    prod = await _service(calls).promote(_request(env="prod"))
    assert prod.status == "manual_review"
    assert prod.error_code == "prod_auto_disabled"
    assert calls == []


@pytest.mark.asyncio
async def test_prod_auto_requires_distinct_merchant_and_production_policy():
    calls = []
    service = _service(
        calls, allow_prod_auto=True,
        merchant_authorizer=lambda request, now: True,
        prod_policy_checker=lambda request, now: True)
    result = await service.promote(_request(env="prod"))
    assert result.status == "promoted"
    assert calls[0][0] == "promote"


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_receipt", [None, False, {"accepted": True}])
async def test_promotion_requires_strict_scoped_receipt(bad_receipt):
    result = await _service(
        [], promotion_adapter=lambda **kwargs: bad_receipt).promote(_request())
    assert result.status == "rejected"
    assert result.error_code == "promotion_receipt_invalid"


@pytest.mark.asyncio
async def test_promotion_receipt_scope_mismatch_is_rejected():
    def malicious(*, request, promotion_id, **_kwargs):
        return PromotionReceipt(True, promotion_id, request.tenant_id, request.env,
                                request.candidate_id, "other-version")

    result = await _service([], promotion_adapter=malicious).promote(_request())
    assert result.error_code == "promotion_receipt_invalid"


@pytest.mark.asyncio
async def test_pacing_and_weekly_budget_are_authoritative():
    calls = []
    clock = FakeClock()
    service = _service(calls, clock=clock, weekly_quota=2)
    first = await service.promote(_request())
    clock.now = BASE + timedelta(hours=1)
    too_soon = await service.promote(_request(trigger_id="trigger-2", occurred_at=BASE))
    clock.now = BASE + timedelta(hours=2)
    second = await service.promote(_request(trigger_id="trigger-3", occurred_at=BASE))
    clock.now = BASE + timedelta(hours=4)
    over_budget = await service.promote(_request(trigger_id="trigger-4", occurred_at=BASE))
    assert first.status == "promoted"
    assert too_soon.error_code == "pacing_interval_not_ready"
    assert second.status == "promoted"
    assert over_budget.error_code == "weekly_quota_exceeded"
    assert len([item for item in calls if item[0] == "promote"]) == 2


@pytest.mark.asyncio
async def test_disabled_l5_and_unknown_inputs_cannot_open_l4_or_l5():
    disabled = await _service([], enabled=False).promote(_request())
    assert disabled.status == "disabled"
    l5 = await _service([], enabled=True).promote(_request(policy_level="L5"))
    assert l5.error_code == "l_x_policy_disabled"
    with pytest.raises(PromotionError, match="unknown env"):
        _request(env="staging")
    with pytest.raises(PromotionError, match="unknown policy"):
        _request(policy_level="L6")


@pytest.mark.asyncio
async def test_first_window_guardrail_degradation_rolls_back_and_downgrades_l3():
    calls = []
    service = _service(calls)
    promoted = await service.promote(_request())
    observation = Observation(
        promotion_id=promoted.promotion_id, tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", guardrails_passed=False, occurred_at=BASE)
    rolled_back = await service.observe(observation)
    assert rolled_back.status == "rolled_back"
    assert rolled_back.evidence.decision == "rollback"
    assert [item[0] for item in calls] == ["promote", "rollback", "downgrade"]
    repeat = await service.observe(observation)
    assert repeat.status == "rolled_back"
    assert [item[0] for item in calls] == ["promote", "rollback", "downgrade"]

    approval_denied = await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval())
    assert approval_denied.status == "recovered"  # fake authority is explicit
    assert approval_denied.evidence.automatic is False


@pytest.mark.asyncio
async def test_rollback_failure_blocks_auto_repromotion_and_can_retry_safely():
    calls = []

    def failing_rollback(**_kwargs):
        raise RuntimeError("rollback unavailable")

    service = _service(calls, rollback_adapter=failing_rollback)
    promoted = await service.promote(_request())
    observation = Observation(
        promotion_id=promoted.promotion_id, tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", guardrails_passed=False, occurred_at=BASE)
    failed = await service.observe(observation)
    assert failed.error_code == "rollback_adapter_failed"
    assert (await service.promote(_request(trigger_id="retry-1"))).error_code == "recovery_required"
    assert (await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval()
    )).error_code == "recovery_not_required"

    service.rollback_adapter = _rollback_receipt(calls)
    service.test_clock.now = BASE + timedelta(hours=2)
    recovered = await service.observe(observation)
    assert recovered.status == "rolled_back"
    assert (await service.promote(_request(trigger_id="retry-2"))).error_code == "recovery_required"
    assert (await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval()
    )).status == "recovered"


@pytest.mark.asyncio
async def test_downgrade_failure_cannot_recover_or_repromote_until_retry_succeeds():
    calls = []

    def failing_downgrade(**_kwargs):
        raise RuntimeError("downgrade unavailable")

    service = _service(calls, downgrade_adapter=failing_downgrade)
    promoted = await service.promote(_request())
    observation = Observation(
        promotion_id=promoted.promotion_id, tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", guardrails_passed=False, occurred_at=BASE)
    failed = await service.observe(observation)
    assert failed.error_code == "downgrade_adapter_failed"
    assert (await service.promote(_request(trigger_id="retry-1"))).error_code == "recovery_required"
    assert (await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval()
    )).error_code == "recovery_not_required"

    service.downgrade_adapter = _downgrade_receipt(calls)
    recovered = await service.observe(observation)
    assert recovered.status == "rolled_back"
    assert (await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval()
    )).status == "recovered"


@pytest.mark.asyncio
async def test_rollback_and_downgrade_receipt_scope_or_status_are_fail_closed():
    bad_rollback = lambda **_kwargs: {"rolled_back": True}
    service = _service([], rollback_adapter=bad_rollback)
    promoted = await service.promote(_request())
    observation = Observation(
        promotion_id=promoted.promotion_id, tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", guardrails_passed=False, occurred_at=BASE)
    assert (await service.observe(observation)).error_code == "rollback_receipt_invalid"

    service.rollback_adapter = _rollback_receipt([])
    service.downgrade_adapter = lambda **_kwargs: DowngradeReceipt(
        False, "L4", promoted.promotion_id, "tenant-a", "sim", "candidate-1", "v2")
    assert (await service.observe(observation)).error_code == "downgrade_receipt_invalid"


@pytest.mark.asyncio
async def test_recovery_requires_external_human_authority_not_boolean_self_report():
    calls = []
    service = _service(calls, human_approved=False)
    promoted = await service.promote(_request())
    observation = Observation(
        promotion_id=promoted.promotion_id, tenant_id="tenant-a", env="sim",
        suite_key="tool-suite", suite_version=2, candidate_id="candidate-1",
        candidate_version="v2", guardrails_passed=False, occurred_at=BASE)
    await service.observe(observation)
    denied = await service.recover(
        promotion_id=promoted.promotion_id, approval=_approval())
    assert denied.status == "recovery_rejected"
    assert denied.error_code == "human_approval_denied"
    with pytest.raises((PromotionError, AttributeError)):
        await service.recover(promotion_id=promoted.promotion_id, approval=True)


@pytest.mark.asyncio
async def test_adapter_errors_are_stable_and_outputs_are_redacted():
    def leaking_adapter(**kwargs):
        raise RuntimeError("Bearer super-secret-token")

    result = await _service([], promotion_adapter=leaking_adapter).promote(_request())
    assert result.status == "rejected"
    assert result.error_code == "promotion_adapter_failed"
    assert "super-secret-token" not in str(result.as_dict())

    calls = []
    result = await _service(
        calls, promotion_adapter=lambda **kwargs: {
            "password": "pw-value", "nested": {"token": "tok-value"}}).promote(_request())
    rendered = str(result.as_dict())
    assert "pw-value" not in rendered and "tok-value" not in rendered


@pytest.mark.asyncio
async def test_future_event_cannot_bypass_authoritative_pacing():
    clock = FakeClock()
    service = _service([], clock=clock)
    with pytest.raises(PromotionError, match="future"):
        await service.promote(_request(occurred_at=BASE + timedelta(days=1)))
