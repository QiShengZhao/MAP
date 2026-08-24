"""3E4 queued TrainingJob -> Trainer submission/TrainingRun narrow service."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from agent.intelligence.training.submission_service import (
    TrainingSubmissionService,
)
from app.domain.dataset_models import Dataset, DatasetVersion
from app.domain.training_models import (
    ApiFineTuneAdapter,
    LocalLoRAAdapter,
    TrainingConfig,
    TrainingJob,
    TrainingRun,
    TrainingSubmission,
)


pytestmark = pytest.mark.asyncio
BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
TENANT = "tenant-submit"
ENV = "sim"


async def _seed(db_session, *, tenant=TENANT, env=ENV, frozen=True,
                job_status="queued"):
    dataset = Dataset(
        id="dataset-submit", tenant_id=tenant, name="submit-sft",
        dataset_type="sft", status="approved", created_by="test",
    )
    version = DatasetVersion(
        id="dataset-version-submit", dataset_id=dataset.id, tenant_id=tenant,
        version=1, env=env, manifest_uri="s3://datasets/submit/v1",
        manifest_hash="s" * 64, sample_count=2, quality_score=.95,
        status="frozen" if frozen else "draft", is_frozen=frozen,
        created_by="test",
    )
    config = TrainingConfig(
        id="training-config-submit", tenant_id=tenant, env=env, version=7,
        name="submit-config", config={"epochs": 1}, seed=11,
        code_version="git:submit", created_at=BASE,
    )
    job = TrainingJob(
        id="training-job-submit", tenant_id=tenant, env=env, version=1,
        name="submit-job", trigger="scheduled", status=job_status,
        base_model="base-model-v1", dataset_version_id=version.id,
        config_id=config.id, seed=11, code_version="git:submit",
        lineage={"source": "test"},
    )
    db_session.add_all([dataset, version, config, job])
    await db_session.flush()
    return job, version, config


def _api():
    return ApiFineTuneAdapter(
        provider="provider-a", endpoint_uri="https://provider.test/fine-tunes",
        secret_ref="vault://provider/token",
    )


def _local():
    return LocalLoRAAdapter()


async def test_api_submission_persists_queued_run_without_provider_payload(db_session):
    job, version, config = await _seed(db_session)
    result = await TrainingSubmissionService(db_session, _api()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)

    assert result["passed"] is True
    assert result["view"]["mode"] == "api"
    assert result["view"]["status"] == "queued"
    assert "secret_ref" not in result["view"]
    assert "request" not in result["view"]
    run = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.training_job_id == job.id))
    assert run is not None
    assert run.status == "queued"
    assert run.tenant_id == TENANT and run.env == ENV
    assert run.dataset_version_id == version.id
    assert run.training_config_id == config.id
    assert run.lineage["mode"] == "api"
    assert run.lineage["dataset_version_id"] == version.id
    assert run.lineage["training_config_id"] == config.id
    assert "secret_ref" not in run.lineage
    assert "request" not in run.lineage
    assert "endpoint_uri" not in run.lineage
    assert job.status == "queued"


async def test_local_submission_persists_argv_mode_without_command(db_session):
    job, _version, _config = await _seed(db_session)
    result = await TrainingSubmissionService(db_session, _local()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result["passed"] is True
    assert result["view"]["mode"] == "local"
    assert "command" not in result["view"]
    run = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.training_job_id == job.id))
    assert run.lineage["mode"] == "local"
    assert "command" not in run.lineage


async def test_submission_is_idempotent_and_mode_conflict_is_before_mutation(db_session):
    job, _version, _config = await _seed(db_session)
    api = TrainingSubmissionService(db_session, _api())
    first = await api.submit(training_job_id=job.id, tenant_id=TENANT, env=ENV)
    second = await api.submit(training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert first["passed"] is True and second["passed"] is True
    assert second["idempotent"] is True
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1

    conflict = await TrainingSubmissionService(db_session, _local()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert conflict["passed"] is False
    assert conflict["reason"] == "submission_conflict"
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


@pytest.mark.parametrize("mutation", ["base_model", "lineage_extra"])
async def test_existing_run_identity_is_checked_before_adapter_replay(
        db_session, mutation):
    job, _version, _config = await _seed(db_session)
    first = await TrainingSubmissionService(db_session, _api()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert first["passed"] is True
    run = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.training_job_id == job.id))
    if mutation == "base_model":
        run.base_model = "untrusted-model"
    else:
        run.lineage = {**run.lineage, "untrusted": "extra"}
    await db_session.flush()

    class CountingAdapter:
        calls = 0

        def submit(self, request):
            self.calls += 1
            return _api().submit(request)

    counting = CountingAdapter()
    result = await TrainingSubmissionService(db_session, counting).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result == {
        "passed": False, "reason": "run_identity_invalid", "job_id": job.id,
    }
    assert counting.calls == 0
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


async def test_new_run_is_populate_existing_read_back_before_success(
        db_session, monkeypatch):
    job, _version, _config = await _seed(db_session)
    original_scalar = db_session.scalar
    saw_run_readback = False

    async def forged_scalar(statement, *args, **kwargs):
        nonlocal saw_run_readback
        value = await original_scalar(statement, *args, **kwargs)
        if (statement.get_execution_options().get("populate_existing") is True
                and isinstance(value, TrainingRun)):
            saw_run_readback = True
            value.status = "running"
        return value

    monkeypatch.setattr(db_session, "scalar", forged_scalar)
    result = await TrainingSubmissionService(db_session, _api()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert saw_run_readback is True
    assert result == {
        "passed": False, "reason": "run_readback_invalid", "job_id": job.id,
    }
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0


@pytest.mark.parametrize("case", ["scope", "frozen", "status"])
async def test_submission_preconditions_fail_without_mutation(db_session, case):
    if case == "scope":
        job, _version, _config = await _seed(db_session, tenant="tenant-other")
        result = await TrainingSubmissionService(db_session, _api()).submit(
            training_job_id=job.id, tenant_id=TENANT, env=ENV)
    elif case == "frozen":
        job, _version, _config = await _seed(db_session, frozen=False)
        result = await TrainingSubmissionService(db_session, _api()).submit(
            training_job_id=job.id, tenant_id=TENANT, env=ENV)
    else:
        job, _version, _config = await _seed(db_session, job_status="running")
        result = await TrainingSubmissionService(db_session, _api()).submit(
            training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result["passed"] is False
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0
    assert job.status in {"queued", "running"}


@pytest.mark.parametrize("adapter", ["raise", "shell", "sensitive"])
async def test_bad_adapter_output_is_atomic_and_secret_free(db_session, adapter):
    job, _version, _config = await _seed(db_session)

    class BadAdapter:
        mode = "local"

        def submit(self, _request):
            if adapter == "raise":
                raise RuntimeError("provider failure")
            if adapter == "shell":
                return TrainingSubmission(mode="local", command=("sh",), shell=True)
            return {"mode": "api", "request": {"token": "raw-secret"}}

    result = await TrainingSubmissionService(db_session, BadAdapter()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result["passed"] is False
    assert result["reason"] in {"adapter_failed", "unsafe_submission"}
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0
    assert job.status == "queued"


@pytest.mark.parametrize("status", ["queued", "failed", "completed"])
async def test_non_submitted_descriptor_status_is_rejected_without_run(
        db_session, status):
    job, _version, _config = await _seed(db_session)

    class NonSubmittedAdapter:
        def submit(self, _request):
            return {"mode": "api", "status": status, "request": {}}

    result = await TrainingSubmissionService(
        db_session, NonSubmittedAdapter()).submit(
            training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result == {
        "passed": False, "reason": "unsafe_submission", "job_id": job.id,
    }
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0
    assert job.status == "queued"


@pytest.mark.parametrize("secret_ref", [
    "vault://user:pass@vault/provider",
    "vault://provider/token?token=raw-secret",
    "vault://provider/token#signature=raw-secret",
    "Bearer raw-secret",
    "token:raw-secret",
])
async def test_unsafe_secret_ref_from_adapter_is_rejected_without_echo_or_mutation(
        db_session, secret_ref):
    job, _version, _config = await _seed(db_session)

    class UnsafeAdapter:
        def submit(self, _request):
            return {"mode": "api", "request": {"secret_ref": secret_ref}}

    result = await TrainingSubmissionService(db_session, UnsafeAdapter()).submit(
        training_job_id=job.id, tenant_id=TENANT, env=ENV)
    assert result == {
        "passed": False, "reason": "unsafe_submission", "job_id": job.id,
    }
    assert secret_ref not in repr(result)
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0
    assert job.status == "queued"


async def test_database_failure_does_not_leave_run_or_transition_job(
        db_session, monkeypatch):
    job, _version, _config = await _seed(db_session)
    job_id = job.id

    async def broken_flush(*_args, **_kwargs):
        raise RuntimeError("database unavailable")

    monkeypatch.setattr(db_session, "flush", broken_flush)
    result = await TrainingSubmissionService(db_session, _api()).submit(
        training_job_id=job_id, tenant_id=TENANT, env=ENV)
    monkeypatch.undo()
    assert result == {
        "passed": False, "reason": "submission_failed", "job_id": job_id,
    }
    stored_job = await db_session.scalar(
        select(TrainingJob).where(TrainingJob.id == job_id))
    assert stored_job.status == "queued"
