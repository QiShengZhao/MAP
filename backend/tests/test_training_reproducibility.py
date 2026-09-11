"""3E4-2 deterministic training orchestration and reproducibility gates."""

import pytest
from sqlalchemy import select

from thor.intelligence.training.reproducibility import (
    ReproducibilityError,
    ReproducibleTrainingRun,
    TrainingOrchestrator,
    TrainingSpec,
    compare_metrics,
    compare_reproducibility,
)
from thor.domain.dataset_models import Dataset, DatasetVersion
from thor.domain.training_models import TrainingConfig, TrainingJob, TrainingRun


def _spec(**overrides):
    values = dict(
        tenant_id="tenant-a", env="sim", kind="sft",
        base_model="base-model-v1", dataset_version="dataset-v1",
        training_config={"epochs": 2, "learning_rate": 0.001}, seed=17,
        code_version="git:abc123", training_config_id="config-v1",
    )
    values.update(overrides)
    return TrainingSpec(**values)


def _run(spec, **overrides):
    values = dict(checkpoint="checkpoint-v1", metrics={"loss": 0.25, "accuracy": 0.8})
    values.update(overrides)
    return ReproducibleTrainingRun(spec=spec, **values)


def test_same_spec_has_stable_scope_bound_fingerprint():
    one = _spec(training_config={"learning_rate": 0.001, "epochs": 2})
    two = _spec(training_config={"epochs": 2, "learning_rate": 0.001})
    assert one.fingerprint == two.fingerprint
    assert _spec(dataset_version="dataset-v2").fingerprint != one.fingerprint
    assert _spec(code_version="git:def456").fingerprint != one.fingerprint
    assert _spec(training_config={"epochs": 3}).fingerprint != one.fingerprint
    assert _spec(tenant_id="tenant-b").fingerprint != one.fingerprint
    assert _spec(env="prod").fingerprint != one.fingerprint
    preference = _spec(kind="preference")
    assert preference.kind == "preference"
    assert preference.request().dataset_version_id == "dataset-v1"


def test_spec_requires_training_scope_and_reproducibility_inputs():
    with pytest.raises(ReproducibilityError, match="base_model"):
        _spec(base_model="")
    with pytest.raises(ReproducibilityError, match="dataset_version"):
        _spec(dataset_version=None, dataset_version_id=None)
    with pytest.raises(ReproducibilityError, match="kind"):
        _spec(kind="distillation")
    with pytest.raises(ReproducibilityError, match="seed"):
        _spec(seed=-1)


def test_reproducibility_compares_metrics_with_explicit_threshold():
    first = _run(_spec())
    second = _run(_spec(), checkpoint="checkpoint-v2",
                  metrics={"loss": 0.251, "accuracy": 0.799})
    result = compare_reproducibility(first, second, threshold=0.002)
    assert result.passed
    assert result.max_delta == pytest.approx(0.001)
    assert result.compared_metrics == ("accuracy", "loss")

    failed = compare_metrics(first.metrics, {"loss": 0.3, "accuracy": 0.8},
                              threshold=0.01)
    assert not failed.passed
    assert "exceeds" in failed.reason

    with pytest.raises(ReproducibilityError, match="same seed"):
        compare_reproducibility(first, _run(_spec(seed=18)), threshold=0.01)
    with pytest.raises(ReproducibilityError, match="tenant and env"):
        compare_reproducibility(first, _run(_spec(tenant_id="tenant-b")),
                                threshold=0.01)


class _FakeTrainer:
    def __init__(self):
        self.requests = []

    def submit(self, request):
        self.requests.append(request)
        return {"checkpoint_id": "checkpoint-fake", "metrics": {"loss": 0.1}}


@pytest.mark.asyncio
async def test_orchestrator_uses_injected_trainer_and_persists_training_run(db_session):
    dataset = Dataset(tenant_id="tenant-a", name="sft", dataset_type="sft")
    db_session.add(dataset)
    await db_session.flush()
    dataset_version = DatasetVersion(
        dataset_id=dataset.id, tenant_id="tenant-a", env="sim", version=1,
        manifest_uri="s3://datasets/sft/v1", manifest_hash="a" * 64,
        status="frozen", is_frozen=True)
    db_session.add(dataset_version)
    config = TrainingConfig(
        tenant_id="tenant-a", env="sim", version=1, name="sft-config",
        config={"epochs": 2}, seed=17, code_version="git:abc123")
    db_session.add_all([config])
    await db_session.flush()
    job = TrainingJob(
        tenant_id="tenant-a", env="sim", version=1, name="sft-job",
        trigger="manual", status="queued", base_model="base-model-v1",
        dataset_version_id=dataset_version.id, config_id=config.id, seed=17,
        code_version="git:abc123")
    db_session.add(job)
    await db_session.flush()

    trainer = _FakeTrainer()
    spec = _spec(dataset_version=dataset_version.id,
                 training_config_id=config.id)
    result = await TrainingOrchestrator(trainer).execute(
        spec, session=db_session, training_job_id=job.id)
    await db_session.commit()

    assert len(trainer.requests) == 1
    assert trainer.requests[0].dataset_version_id == dataset_version.id
    assert result.fingerprint == spec.fingerprint
    stored = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.id == result.run_id))
    assert stored is not None
    assert stored.tenant_id == "tenant-a"
    assert stored.env == "sim"
    assert stored.base_model == spec.base_model
    assert stored.dataset_version_id == dataset_version.id
    assert stored.checkpoint_id == "checkpoint-fake"
    assert stored.metrics == {"loss": 0.1}
    assert stored.lineage["fingerprint"] == spec.fingerprint


@pytest.mark.asyncio
async def test_orchestrator_rejects_missing_trainer_output():
    class EmptyTrainer:
        def submit(self, _request):
            return {"metrics": {"loss": 0.1}}

    with pytest.raises(ReproducibilityError, match="checkpoint"):
        await TrainingOrchestrator(EmptyTrainer()).execute(_spec())
