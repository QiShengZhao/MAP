"""3E/3G local completed-run -> Registry -> shadow lifecycle."""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from agent.intelligence.continuous.model_lifecycle_adapters import (
    CompletedTrainingRunReceipt,
    LocalModelLifecycleAdapters,
    LocalModelLifecycleError,
)
from agent.intelligence.continuous.training import (
    ApprovalEvidence,
    ContinuousTrainingService,
    TriggerEvent,
)


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
HASH_A = "a" * 64
HASH_B = "b" * 64
HASH_C = "c" * 64
HASH_D = "d" * 64


def _event(*, model_kind: str = "distilled", env: str = "sim") -> TriggerEvent:
    task_key = f"{model_kind}-model"
    return TriggerEvent(
        event_id=f"{model_kind}-event-1", tenant_id="tenant-1", env=env,
        task_key=task_key, task_version=2, trigger="manual", occurred_at=NOW,
        approval=ApprovalEvidence(
            tenant_id="tenant-1", env=env, task_key=task_key, task_version=2,
            approved_by="reviewer-1", approved_at=NOW, role="human_reviewer",
            granted=True, reason="local lifecycle", proposal_ref="change-1"))


def _training_output():
    return {
        "passed": True, "job_id": "persistent-job-1", "run_id": "run-1",
        "view": {"run": {
            "run_id": "run-1", "job_id": "persistent-job-1",
            "tenant_id": "tenant-1", "env": "sim", "status": "queued",
        }},
    }


def _durable_training_output(job):
    """Exact secret-free receipt produced by the SQL submission boundary."""
    return {
        "passed": True, "job_id": "persistent-job-1", "run_id": "run-1",
        "view": {
            "job": {
                "job_id": "persistent-job-1", "source_job_id": job.job_id,
                "tenant_id": "tenant-1", "env": "sim", "version": 2,
                "trigger": "manual", "status": "queued",
                "dataset_version_id": "dataset-v1", "config_id": "config-v1",
                "idempotent": False,
            },
            "run": {
                "run_id": "run-1", "job_id": "persistent-job-1",
                "tenant_id": "tenant-1", "env": "sim", "status": "queued",
                "mode": "local", "submission_fingerprint": HASH_A,
                "idempotent": False,
            },
        },
        "idempotent": False,
    }


class _Completion:
    def __init__(self, model_kind="distilled", *, malformed=False):
        self.model_kind = model_kind
        self.malformed = malformed
        self.calls = 0

    async def read(self, *, run_id, tenant_id, env):
        self.calls += 1
        if self.malformed:
            return {"status": "succeeded", "run_id": run_id}
        return CompletedTrainingRunReceipt(
            run_id=run_id, job_id="persistent-job-1", tenant_id=tenant_id,
            env=env, task_version=2, model_kind=self.model_kind,
            model_version_id=f"{self.model_kind}-model-v1",
            artifact_id=f"{self.model_kind}-artifact-1",
            artifact_sha256=HASH_A, lineage_sha256=HASH_B)


class _Registry:
    def __init__(self):
        self.calls = 0

    async def admit(self, *, completion, event):
        self.calls += 1
        return {
            "run_id": completion.run_id, "tenant_id": event.tenant_id,
            "env": event.env, "model_version_id": completion.model_version_id,
            "artifact_id": completion.artifact_id, "status": "evaluated",
            "is_routable": True, "admission_sha256": HASH_C,
        }


class _Shadow:
    def __init__(self, *, serving=False):
        self.serving = serving
        self.calls = 0

    async def submit(self, *, evaluation, event):
        self.calls += 1
        return {
            "tenant_id": event.tenant_id, "env": event.env,
            "model_version_id": evaluation["model_version_id"],
            "experiment_id": f"shadow-{evaluation['model_kind']}-1",
            "status": "completed", "serving_enabled": self.serving,
            "observation_sha256": HASH_D,
        }


class _Lineage:
    def __init__(self):
        self.calls = 0

    async def record(self, *, event, evaluation, shadow):
        self.calls += 1
        return {
            "tenant_id": event.tenant_id, "env": event.env,
            "run_id": evaluation["run_id"],
            "model_version_id": evaluation["model_version_id"],
            "experiment_id": shadow["experiment_id"],
            "lineage_sha256": HASH_B, "recorded": True,
        }


def _lifecycle(model_kind="distilled", **kwargs):
    completion = kwargs.get("completion") or _Completion(model_kind)
    registry = kwargs.get("registry") or _Registry()
    shadow = kwargs.get("shadow") or _Shadow()
    lineage = kwargs.get("lineage") or _Lineage()
    return LocalModelLifecycleAdapters(
        model_kind=model_kind, completion_authority=completion,
        registry_authority=registry, shadow_authority=shadow,
        lineage_authority=lineage), completion, registry, shadow, lineage


@pytest.mark.asyncio
@pytest.mark.parametrize("model_kind", ["distilled", "reward"])
async def test_same_persistent_lifecycle_supports_distilled_and_reward_models(model_kind):
    lifecycle, completion, registry, shadow, lineage = _lifecycle(model_kind)
    event = _event(model_kind=model_kind)
    evaluation = await lifecycle.model_eval(
        event=event, context={"training": _training_output()})
    observed = await lifecycle.shadow(
        event=event, context={"model_eval": evaluation})

    assert evaluation["passed"] is True and evaluation["model_kind"] == model_kind
    assert observed["status"] == "completed_shadow"
    assert observed["serving_enabled"] is False
    assert completion.calls == registry.calls == shadow.calls == lineage.calls == 1


@pytest.mark.asyncio
async def test_continuous_training_stops_queued_then_completed_receipt_runs_lifecycle():
    lifecycle, *_ = _lifecycle("distilled")
    calls = []

    def pre_stage(*, stage, **_kwargs):
        calls.append(stage)
        return {
            "passed": True, "stage": stage,
            "dataset_version_id": "dataset-v1",
        }

    def training(*, stage, job, **_kwargs):
        calls.append(stage)
        return _durable_training_output(job)

    adapters = {
        "data_window": pre_stage, "dataset_build": pre_stage,
        "quality_gate": pre_stage, "training": training,
        **lifecycle.as_stage_adapters(),
    }
    service = ContinuousTrainingService(
        adapters=adapters, approval_checker=lambda **_kwargs: True,
        enabled=True, clock=lambda: NOW)

    report = await service.run(_event())

    assert report.status == "training_queued"
    assert [stage.stage for stage in report.stages] == [
        "data_window", "dataset_build", "quality_gate", "training",
    ]
    assert report.stages[-1].status == "queued"
    assert calls == ["data_window", "dataset_build", "quality_gate", "training"]

    # A later worker-owned succeeded receipt resumes the second half through
    # the exact same durable training receipt; the first call never pretends
    # that queued means completed.
    queued = _durable_training_output(report.job)
    evaluation = await lifecycle.model_eval(
        event=_event(), context={"training": queued})
    observed = await lifecycle.shadow(
        event=_event(), context={"model_eval": evaluation})
    assert observed["status"] == "completed_shadow"
    assert observed["serving_enabled"] is False
    assert observed["lineage_sha256"] == HASH_B


@pytest.mark.asyncio
async def test_malformed_completion_fails_before_registry_or_shadow():
    completion = _Completion(malformed=True)
    lifecycle, _, registry, shadow, lineage = _lifecycle(
        completion=completion)

    with pytest.raises(LocalModelLifecycleError, match="completed training receipt"):
        await lifecycle.model_eval(
            event=_event(), context={"training": _training_output()})

    assert completion.calls == 1
    assert registry.calls == shadow.calls == lineage.calls == 0


@pytest.mark.asyncio
async def test_serving_shadow_or_prod_event_is_rejected_fail_closed():
    serving = _Shadow(serving=True)
    lifecycle, *_ = _lifecycle(shadow=serving)
    evaluation = await lifecycle.model_eval(
        event=_event(), context={"training": _training_output()})

    with pytest.raises(LocalModelLifecycleError, match="shadow receipt"):
        await lifecycle.shadow(
            event=_event(), context={"model_eval": evaluation})
    with pytest.raises(LocalModelLifecycleError, match="sim TriggerEvent"):
        await lifecycle.model_eval(
            event=_event(env="prod"), context={"training": _training_output()})
