"""3E5-1 tool-routing distillation narrow path."""
from dataclasses import dataclass

import pytest

from agent.intelligence.dataset.distillation import (
    DistillationIdempotencyError,
    DistillationPipeline,
    DistillationRequest,
    EvaluationResult,
    RegistryRecord,
    ShadowEvidence,
    TeacherLabel,
)
from agent.intelligence.dataset.factory import FactoryResult


def _request(**overrides):
    values = dict(
        tenant_id="tenant-1", env="sim", version=2,
        idempotency_key="distill-1",
        tasks=({"input": "refund", "available_tools": ["refund_order"]},),
        base_model="teacher-base-v1", dataset_version_id="dataset-v2",
        code_version="git:abc", seed=11, baseline_quality=0.8,
        baseline_unit_cost=1.0, training_config={"epochs": 1},
    )
    values.update(overrides)
    return DistillationRequest(**values)


class Teacher:
    def __init__(self):
        self.calls = []

    def label(self, *, tenant_id, env, task, seed):
        self.calls.append((tenant_id, env, task, seed))
        return TeacherLabel(
            teacher_model="teacher-v1", teacher_output={"tool": "refund_order"},
            teacher_reasoning="route by intent", quality_score=0.95,
            verification={"verified": True})


class Trainer:
    def __init__(self):
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return {"submission_id": "submit-1", "mode": "fake"}


class Evaluator:
    def __init__(self, quality=0.9, unit_cost=0.05):
        self.result = EvaluationResult(quality, unit_cost, {"accuracy": quality})
        self.calls = []

    def evaluate(self, **kwargs):
        self.calls.append(kwargs)
        return self.result


class Registry:
    def __init__(self):
        self.register_calls = []
        self.deploy_calls = []

    def register(self, **kwargs):
        self.register_calls.append(kwargs)
        return RegistryRecord("mv-1", "tool-router:mv-1")

    def deploy_shadow(self, **kwargs):
        self.deploy_calls.append(kwargs)
        return RegistryRecord("mv-1", "tool-router:mv-1", "dep-1")


class Gateway:
    def __init__(self):
        self.calls = []

    def shadow(self, **kwargs):
        self.calls.append(kwargs)
        return ShadowEvidence("shadow-1", len(kwargs["tasks"]), kwargs["model_ref"])


class Factory:
    def __init__(self):
        self.calls = []

    async def build(self, **kwargs):
        self.calls.append(kwargs)
        return type("DatasetResult", (), {"manifest_hash": "manifest-1"})()


def _pipeline(evaluator=None):
    teacher, trainer, registry, gateway, factory = Teacher(), Trainer(), Registry(), Gateway(), Factory()
    pipeline = DistillationPipeline(
        teacher=teacher, trainer=trainer,
        evaluator=evaluator or Evaluator(), registry=registry,
        gateway=gateway, dataset_factory=factory)
    return pipeline, teacher, trainer, registry, gateway, factory


@pytest.mark.asyncio
async def test_tool_routing_path_reaches_real_task_shadow_with_evidence():
    pipeline, teacher, trainer, registry, gateway, factory = _pipeline()
    result = await pipeline.run(_request())
    assert result.status == "shadowed"
    assert result.shadow_allowed is True
    assert result.model_version_id == "mv-1"
    assert result.deployment_id == "dep-1"
    assert result.shadow is not None
    assert result.shadow.task_count == 1
    assert result.evidence["tenant_id"] == "tenant-1"
    assert result.evidence["env"] == "sim"
    assert result.evidence["version"] == 2
    assert result.evidence["idempotency_key"] == "distill-1"
    assert factory.calls[0]["dataset_type"] == "distillation"
    assert factory.calls[0]["mode"] == "tenant_training"
    assert trainer.requests[0].dataset_version_id == "dataset-v2"
    assert registry.register_calls and registry.deploy_calls
    assert gateway.calls[0]["tasks"][0]["input"] == "refund"


@pytest.mark.asyncio
async def test_quality_or_cost_gate_returns_dataset_ready_and_never_shadows():
    evaluator = Evaluator(quality=0.79, unit_cost=0.05)
    pipeline, _teacher, _trainer, registry, gateway, _factory = _pipeline(evaluator)
    result = await pipeline.run(_request())
    assert result.status == "dataset_ready"
    assert result.shadow_allowed is False
    assert result.shadow is None
    assert result.evidence["shadow_blocked"] is True
    assert registry.register_calls == []
    assert registry.deploy_calls == []
    assert gateway.calls == []

    evaluator = Evaluator(quality=0.9, unit_cost=0.11)
    pipeline, _teacher, _trainer, registry, gateway, _factory = _pipeline(evaluator)
    result = await pipeline.run(_request(idempotency_key="cost-fail"))
    assert result.status == "dataset_ready"
    assert registry.register_calls == []
    assert gateway.calls == []


@pytest.mark.asyncio
async def test_idempotency_replays_evidence_without_duplicate_side_effects():
    pipeline, teacher, _trainer, registry, gateway, _factory = _pipeline()
    request = _request()
    first = await pipeline.run(request)
    second = await pipeline.run(request)
    assert second == first
    assert len(teacher.calls) == 1
    assert len(registry.register_calls) == 1
    assert len(registry.deploy_calls) == 1
    assert len(gateway.calls) == 1
    with pytest.raises(DistillationIdempotencyError):
        await pipeline.run(_request(tasks=({"input": "cancel", "available_tools": []},)))


def test_distillation_request_rejects_cross_scope_and_synthetic_shadow_tasks():
    with pytest.raises(ValueError, match="env"):
        _request(env="staging")
    with pytest.raises(ValueError, match="synthetic"):
        _request(tasks=({"input": "x", "source": "synthetic"},))
    with pytest.raises(ValueError, match="idempotency_key"):
        _request(idempotency_key="")
