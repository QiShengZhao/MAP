"""Local 3E training-to-artifact-to-registry composition, without a GPU/provider."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.intelligence.model_registry.service import BenchmarkEvidence
from thor.intelligence.training.local_vertical import (
    LocalTrainingArtifactOrchestrator, LocalTrainingVerticalError,
)
from thor.domain.dataset_models import Dataset, DatasetVersion
from thor.domain.model_registry_models import Model, ModelArtifact, ModelVersion
from thor.domain.training_models import LocalLoRAAdapter, TrainingConfig, TrainingJob, TrainingRun


PAYLOAD = b"local-training-artifact-v1"
TENANT = "tenant-local"
ENV = "sim"
RUN_ID = "run-local"
VERSION_ID = "model-version-local"
ARTIFACT_ID = "artifact-local"
URI = ("s3://map-models/models/tenant-local/env/sim/versions/"
       "model-version-local/runs/run-local/artifact.bin")


class _Storage:
    def __init__(self, payload=PAYLOAD):
        self.payload = payload
        self.calls: list[tuple[str, str]] = []

    async def get(self, key, *, bucket):
        self.calls.append((key, bucket))
        if isinstance(self.payload, Exception):
            raise self.payload
        return self.payload


def _suite():
    return SimpleNamespace(id="eval-local")


def _benchmarks():
    return [BenchmarkEvidence(
        eval_suite_id="eval-local", benchmark_name="held-out", metric_name="accuracy",
        passed=True, score=.95, threshold=.9, evidence={"eval_run": "local-eval"},
        tenant_id=TENANT, env=ENV)]


async def _seed(session):
    dataset = Dataset(
        id="dataset-local", tenant_id=TENANT, name="local", dataset_type="sft",
        status="approved", created_by="test")
    dataset_version = DatasetVersion(
        id="dataset-version-local", dataset_id=dataset.id, tenant_id=TENANT, env=ENV,
        version=1, manifest_uri="s3://datasets/local/manifest", manifest_hash="d" * 64,
        sample_count=1, quality_score=.99, status="frozen", is_frozen=True,
        created_by="test")
    config = TrainingConfig(
        id="config-local", tenant_id=TENANT, env=ENV, version=1, name="local",
        config={"epochs": 1}, seed=7, code_version="git:local")
    job = TrainingJob(
        id="job-local", tenant_id=TENANT, env=ENV, version=1, name="local",
        trigger="manual", status="queued", base_model="base-local",
        dataset_version_id=dataset_version.id, config_id=config.id, seed=7,
        code_version="git:local", lineage={"source": "test"})
    model = Model(
        id="model-local", tenant_id=TENANT, env=ENV, version=1, name="local",
        model_type="fine_tuned", status="active")
    version = ModelVersion(
        id=VERSION_ID, model_id=model.id, tenant_id=TENANT, env=ENV, version=1,
        model_ref="local-v1", status="draft", is_routable=False)
    artifact = ModelArtifact(
        id=ARTIFACT_ID, model_version_id=version.id, tenant_id=TENANT, env=ENV,
        version=1, artifact_uri=URI, content_hash=hashlib.sha256(PAYLOAD).hexdigest(),
        status="pending", lineage={"training_run_id": RUN_ID})
    session.add_all((dataset, dataset_version, config, job, model, version, artifact))
    await session.commit()


def _orchestrator(factory, storage):
    return LocalTrainingArtifactOrchestrator(
        factory, trainer_adapter=LocalLoRAAdapter(), object_storage=storage,
        artifact_bucket="map-models", mode="local")


async def _complete_external_worker(factory):
    async with factory() as session:
        job = await session.get(TrainingJob, "job-local")
        run = await session.scalar(select(TrainingRun).where(
            TrainingRun.training_job_id == job.id))
        assert run is not None
        # This simulates the separately-owned worker's durable completion
        # receipt.  The orchestrator never performs these mutations itself.
        job.transition("running")
        run.status = "running"
        await session.flush()
        job.transition("succeeded")
        run.status = "succeeded"
        run.model_version_id = VERSION_ID
        artifact = await session.get(ModelArtifact, ARTIFACT_ID)
        # The external worker/publisher, not the local orchestrator, binds the
        # registry artifact to the generated TrainingRun identity.
        artifact.artifact_uri = (
            f"s3://map-models/models/{TENANT}/env/{ENV}/versions/{VERSION_ID}/"
            f"runs/{run.id}/artifact.bin")
        artifact.lineage = {"training_run_id": run.id}
        await session.commit()
        return run.id


@pytest.mark.asyncio
async def test_local_vertical_queues_then_admits_exact_completed_run_idempotently(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        await _seed(session)
    storage = _Storage()
    service = _orchestrator(factory, storage)

    first = await service.submit(training_job_id="job-local", tenant_id=TENANT, env=ENV)
    replay = await service.submit(training_job_id="job-local", tenant_id=TENANT, env=ENV)
    assert first["passed"] is True and replay["idempotent"] is True
    assert first["view"]["mode"] == "local"
    assert "command" not in repr(first)
    async with factory() as session:
        assert await session.scalar(select(func.count()).select_from(TrainingRun)) == 1
    run_id = await _complete_external_worker(factory)
    receipt = await service.admit_completed_artifact(
        tenant_id=TENANT, env=ENV, model_version_id=VERSION_ID,
        artifact_id=ARTIFACT_ID, training_run_id=run_id,
        eval_suite=_suite(), benchmarks=_benchmarks())
    assert (receipt.status, receipt.is_routable, receipt.artifact_status) == (
        "evaluated", True, "verified")
    assert storage.calls == [(
        f"models/tenant-local/env/sim/versions/model-version-local/runs/{run_id}/artifact.bin",
        "map-models")]

    exact_replay = await service.admit(
        tenant_id=TENANT, env=ENV, model_version_id=VERSION_ID,
        artifact_id=ARTIFACT_ID, training_run_id=run_id,
        eval_suite=_suite(), benchmarks=_benchmarks())
    assert exact_replay.status == "evaluated"
    assert len(storage.calls) == 1


@pytest.mark.asyncio
async def test_uncompleted_or_unbound_run_fails_closed_before_byte_read(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        await _seed(session)
    storage = _Storage()
    service = _orchestrator(factory, storage)
    queued = await service.submit(training_job_id="job-local", tenant_id=TENANT, env=ENV)
    assert queued["passed"] is True

    with pytest.raises(LocalTrainingVerticalError, match="training_artifact_run_invalid"):
        await service.admit(
            tenant_id=TENANT, env=ENV, model_version_id=VERSION_ID,
            artifact_id=ARTIFACT_ID, training_run_id=RUN_ID,
            eval_suite=_suite(), benchmarks=_benchmarks())
    assert storage.calls == []
    async with factory() as session:
        version = await session.get(ModelVersion, VERSION_ID)
        artifact = await session.get(ModelArtifact, ARTIFACT_ID)
        assert (version.status, version.is_routable, artifact.status) == ("draft", False, "pending")


@pytest.mark.asyncio
async def test_scope_and_secret_shaped_inputs_do_not_reach_storage_or_leak(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        await _seed(session)
    storage = _Storage()
    service = _orchestrator(factory, storage)

    for kwargs in (
        {"tenant_id": "other"},
        {"training_run_id": "token=do-not-leak"},
    ):
        values = dict(tenant_id=TENANT, env=ENV, model_version_id=VERSION_ID,
                      artifact_id=ARTIFACT_ID, training_run_id=RUN_ID,
                      eval_suite=_suite(), benchmarks=_benchmarks())
        values.update(kwargs)
        with pytest.raises(LocalTrainingVerticalError) as error:
            await service.admit(**values)
        assert "do-not-leak" not in str(error.value)
    assert storage.calls == []
