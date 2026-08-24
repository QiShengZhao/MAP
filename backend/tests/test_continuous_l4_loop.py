"""3G local L4 simulation loop composition."""
from datetime import datetime, timezone

import pytest

from agent.intelligence.continuous.automation import (
    AutomationTrigger, CandidateBatch, CandidateProposal, ContinuousAutomation,
    GateDecision, PaceBudgetDecision,
)
from agent.intelligence.continuous.l4_loop import (
    ContinuousL4Loop, ContinuousL4LoopError,
)
from agent.intelligence.continuous.promotion import (
    ControlledPromotionService, DowngradeReceipt, PromotionReceipt,
    PromotionRequest, RollbackReceipt,
)


NOW = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


class Ports:
    def __init__(self) -> None:
        self.candidates = 0
        self.experiments = 0
        self.promotions = 0

    def candidate(self, request):
        self.candidates += 1
        return CandidateBatch(
            job_id="job-1", candidates=(CandidateProposal("candidate-1"),),
            scope=(request.trigger.tenant_id, request.trigger.env,
                   request.trigger.source, request.trigger.version),
        )

    @staticmethod
    def gate(_request):
        return GateDecision(True, False, True)

    @staticmethod
    def pacing(_request):
        return PaceBudgetDecision(True)

    def experiment(self, request):
        self.experiments += 1
        return {"experiment_id": "experiment-1", "tenant_id": request.trigger.tenant_id,
                "env": request.trigger.env, "mode": "shadow"}

    def promote(self, *, request, promotion_id, **_kwargs):
        self.promotions += 1
        return PromotionReceipt(
            True, promotion_id, request.tenant_id, request.env,
            request.candidate_id, request.candidate_version)


def _trigger(**overrides):
    values = dict(
        event_id="event-1", tenant_id="tenant-1", env="sim",
        source="drift-monitor", version="v1", trigger="drift_alert",
        occurred_at=NOW,
    )
    values.update(overrides)
    return AutomationTrigger(**values)


def _request(trigger, automation, **overrides):
    values = dict(
        trigger_id=trigger.event_id, tenant_id=trigger.tenant_id, env=trigger.env,
        suite_key="suite", suite_version=1,
        candidate_id=automation.candidate_ids[0], candidate_version="v2",
        experiment_id=automation.experiment_id, experiment_version="e1",
        gate_id="gate-1", gate_version="g1", experiment_passed=True,
        guardrails_passed=True, pacing_allowed=True, suite_frozen=False,
        authorization_ref="sim-whitelist-1", observation_window=60,
        occurred_at=NOW,
    )
    values.update(overrides)
    return PromotionRequest(**values)


def _loop(ports, *, request_authority=None, promotion_enabled=True):
    automation = ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate,
        pacing_budget=ports.pacing, experiment_service=ports.experiment,
        candidate_enabled=True, experiment_enabled=True, clock=lambda: NOW,
    )
    promotion = ControlledPromotionService(
        experiment_checker=lambda request: True,
        guardrail_checker=lambda request: True,
        pacing_checker=lambda request, now: True,
        suite_freeze_checker=lambda request: False,
        scope_authorizer=lambda request, now: True,
        promotion_adapter=ports.promote,
        rollback_adapter=lambda request, promotion_id, **kwargs: RollbackReceipt(
            True, promotion_id, request.tenant_id, request.env,
            request.candidate_id, request.candidate_version),
        downgrade_adapter=lambda request, promotion_id, **kwargs: DowngradeReceipt(
            True, "L3", promotion_id, request.tenant_id, request.env,
            request.candidate_id, request.candidate_version),
        human_approval_checker=lambda **kwargs: True,
        enabled=promotion_enabled, clock=lambda: NOW,
    )
    return ContinuousL4Loop(
        automation=automation, promotion=promotion,
        request_authority=request_authority or _request,
    )


@pytest.mark.asyncio
async def test_sim_loop_runs_candidate_experiment_and_promotion_once_then_replays():
    ports = Ports()
    loop = _loop(ports)
    first = await loop.run(_trigger())
    second = await loop.run(_trigger())
    assert first.status == "promoted" and first.fail_closed is False
    assert second.status == "promoted" and second.replayed is True
    assert (ports.candidates, ports.experiments, ports.promotions) == (1, 1, 1)
    assert first.promotion.evidence.lineage["experiment_id"] == "experiment-1"


@pytest.mark.asyncio
async def test_prod_never_calls_automation_or_promotion():
    ports = Ports()
    result = await _loop(ports).run(_trigger(env="prod"))
    assert result.status == "manual_review" and result.fail_closed is True
    assert (ports.candidates, ports.experiments, ports.promotions) == (0, 0, 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("tenant_id", "tenant-2"), ("candidate_id", "candidate-2"),
    ("experiment_id", "experiment-2"), ("env", "prod"),
    ("automatic", False), ("policy_level", "L5"),
])
async def test_request_authority_scope_mutations_fail_before_promotion(field, value):
    ports = Ports()

    def authority(trigger, automation):
        return _request(trigger, automation, **{field: value})

    with pytest.raises(ContinuousL4LoopError):
        await _loop(ports, request_authority=authority).run(_trigger())
    assert ports.promotions == 0


@pytest.mark.asyncio
async def test_gate_denial_stops_before_experiment_and_promotion():
    ports = Ports()
    ports.gate = lambda _request: GateDecision(False, False, True)
    result = await _loop(ports).run(_trigger())
    assert result.status == "automation_stopped"
    assert result.automation.status == "gate_denied"
    assert ports.experiments == ports.promotions == 0


@pytest.mark.asyncio
async def test_promotion_denial_is_not_cached_and_can_retry_safely():
    ports = Ports()
    loop = _loop(ports, promotion_enabled=False)
    first = await loop.run(_trigger())
    second = await loop.run(_trigger())
    assert first.status == second.status == "disabled"
    assert second.replayed is False
    assert ports.candidates == 1 and ports.experiments == 1
    assert ports.promotions == 0
