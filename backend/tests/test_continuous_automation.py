"""3G2 bounded auto-candidate/auto-experiment orchestration tests."""
from datetime import datetime, timedelta, timezone

import pytest

from agent.intelligence.continuous.automation import (
    AutomationError,
    AutomationTrigger,
    CandidateBatch,
    CandidateProposal,
    ContinuousAutomation,
    GateDecision,
    PaceBudgetDecision,
)


NOW = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)


def _trigger(*, event_id="event-1", tenant_id="tenant-1", env="sim",
             source="drift-monitor", version="v1", trigger="drift_alert",
             occurred_at=None, metadata=None):
    return AutomationTrigger(
        event_id=event_id, tenant_id=tenant_id, env=env, source=source,
        version=version, trigger=trigger,
        occurred_at=occurred_at or NOW, metadata=metadata or {})


class Ports:
    def __init__(self, *, gate=None, pacing=True, experiment_id="exp-1"):
        self.gate = gate or GateDecision(True, False, True)
        self.pacing = pacing
        self.experiment_id = experiment_id
        self.candidates = 0
        self.gates = 0
        self.experiments = 0

    def candidate(self, request):
        self.candidates += 1
        return CandidateBatch(
            job_id=f"job-{request.trigger.event_id}",
            candidates=(CandidateProposal("candidate-1", {"safe": True}),),
            scope=(request.trigger.tenant_id, request.trigger.env,
                   request.trigger.source, request.trigger.version))

    def gate_check(self, request):
        self.gates += 1
        return self.gate

    def pace(self, request):
        return PaceBudgetDecision(self.pacing) if isinstance(self.pacing, bool) else self.pacing

    def experiment(self, request):
        self.experiments += 1
        return {"experiment_id": self.experiment_id, "mode": request.mode,
                "tenant_id": request.trigger.tenant_id, "env": request.trigger.env}


def _automation(ports, **kwargs):
    return ContinuousAutomation(
        candidate_factory=ports.candidate, gate=ports.gate_check,
        pacing_budget=ports.pace, experiment_service=ports.experiment,
        clock=lambda: NOW, **kwargs)


@pytest.mark.asyncio
async def test_flags_default_off_do_not_call_adapters():
    ports = Ports()
    automation = _automation(ports)
    result = await automation.handle(_trigger())
    assert result.status == "disabled"
    assert ports.candidates == ports.gates == ports.experiments == 0


@pytest.mark.asyncio
async def test_happy_path_has_full_lineage_and_can_replay():
    ports = Ports()
    automation = _automation(ports, candidate_enabled=True, experiment_enabled=True)
    result = await automation.handle(_trigger(trigger="failure_cluster"))
    assert result.status == "experiment_created"
    assert result.experiment_id == "exp-1"
    assert result.lineage["trigger"]["trigger"] == "failure_cluster"
    assert result.lineage["optimization_job"]["job_id"] == "job-event-1"
    assert result.lineage["candidates"] == [{"candidate_id": "candidate-1"}]
    assert result.lineage["gate"][0]["passed"] is True
    assert result.lineage["experiment"]["experiment_id"] == "exp-1"
    assert automation.replay("event-1", tenant_id="tenant-1", env="sim") == result


@pytest.mark.asyncio
@pytest.mark.parametrize("scope", [None, ("tenant-2", "sim", "drift-monitor", "v1")])
async def test_candidate_scope_missing_or_mismatched_fails_closed(scope):
    ports = Ports()

    def bad_candidate(request):
        output = {
            "job_id": "job-bad",
            "candidates": [{"candidate_id": "candidate-bad", "payload": {}}],
        }
        if scope is not None:
            output["scope"] = scope
        return output

    ports.candidate = bad_candidate
    automation = _automation(ports, candidate_enabled=True)
    result = await automation.handle(_trigger())
    assert result.status == "failed" and result.reason == "candidate_adapter_error"
    assert ports.gates == 0


@pytest.mark.asyncio
async def test_experiment_receipt_scope_and_mode_must_match_shadow_request():
    ports = Ports()
    ports.experiment = lambda request: {
        "experiment_id": "exp-bad", "tenant_id": request.trigger.tenant_id,
        "env": request.trigger.env, "mode": "simulation",
    }
    automation = _automation(ports, candidate_enabled=True, experiment_enabled=True)
    result = await automation.handle(_trigger())
    assert result.status == "failed" and result.reason == "experiment_adapter_error"


@pytest.mark.asyncio
async def test_prod_gate_pass_never_creates_automatic_experiment():
    ports = Ports()
    automation = _automation(ports, candidate_enabled=True, experiment_enabled=True)
    result = await automation.handle(_trigger(env="prod"))
    assert result.status == "human_review_required"
    assert ports.experiments == 0


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "gate, reason",
    [(GateDecision(False, False, True), "gate_failed"),
     (GateDecision(True, True, True), "suite_frozen"),
     (GateDecision(True, False, False), "divergence_unknown")],
)
async def test_suite_freeze_divergence_and_gate_are_fail_closed(gate, reason):
    ports = Ports(gate=gate)
    automation = _automation(ports, candidate_enabled=True, experiment_enabled=True)
    result = await automation.handle(_trigger())
    assert result.status == "gate_denied" and result.reason == reason
    assert ports.experiments == 0


@pytest.mark.asyncio
async def test_dedupe_uses_authoritative_clock_not_event_timestamp():
    ports = Ports()
    automation = _automation(ports, candidate_enabled=True, dedupe_window_seconds=3600)
    old = NOW - timedelta(days=90)
    first = await automation.handle(_trigger(occurred_at=old))
    assert first.status == "candidate_created"
    second = await automation.handle(_trigger(event_id="event-2", occurred_at=old))
    assert second.status == "duplicate"
    assert ports.candidates == 1


@pytest.mark.asyncio
async def test_hard_limits_and_injected_pacing_are_enforced():
    ports = Ports(pacing=False)
    automation = _automation(ports, candidate_enabled=True, max_triggers_per_week=1,
                             dedupe_window_seconds=0)
    denied = await automation.handle(_trigger())
    assert denied.status == "budget_denied" and ports.candidates == 0
    ports.pacing = True
    accepted = await automation.handle(_trigger(event_id="event-2"))
    assert accepted.status == "candidate_created"
    limited = await automation.handle(_trigger(event_id="event-3"))
    assert limited.status == "budget_denied"


@pytest.mark.asyncio
async def test_adapter_errors_are_stable_and_outputs_are_redacted():
    ports = Ports()

    def bad_candidate(request):
        raise RuntimeError("token=must-not-escape")

    automation = ContinuousAutomation(
        candidate_factory=bad_candidate, gate=ports.gate_check,
        pacing_budget=ports.pace, experiment_service=ports.experiment,
        candidate_enabled=True, clock=lambda: NOW)
    result = await automation.handle(_trigger(metadata={"api_token": "secret"}))
    assert result.status == "failed" and result.reason == "candidate_adapter_error"
    assert "must-not-escape" not in repr(result)
    assert "secret" not in repr(result)


def test_trigger_types_scope_and_replay_boundaries_fail_loud():
    with pytest.raises(AutomationError, match="unknown automation trigger"):
        _trigger(trigger="manual")
    with pytest.raises(AutomationError, match="unsupported env"):
        _trigger(env="qa")
    with pytest.raises(AutomationError, match="source is required"):
        _trigger(source="")


@pytest.mark.asyncio
async def test_event_id_cannot_cross_tenant_or_environment_on_replay():
    ports = Ports()
    automation = _automation(ports, candidate_enabled=True)
    await automation.handle(_trigger())
    isolated = await automation.handle(_trigger(tenant_id="tenant-2"))
    assert isolated.status == "candidate_created"
    assert automation.replay("event-1", tenant_id="tenant-2", env="sim") == isolated
    with pytest.raises(AutomationError, match="does not exist"):
        automation.replay("event-1", tenant_id="tenant-2", env="prod")
