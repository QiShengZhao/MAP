"""3E4 training-stage adapter: durable TrainingJob and TrainingRun submission."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.intelligence.continuous.training import (
    ApprovalEvidence,
    ContinuousTrainingService,
    InMemoryPacingLedger,
    TrainingJob as ContinuousJob,
    TriggerEvent,
)
from agent.intelligence.continuous.training_job_adapter import (
    SQLAlchemyTrainingJobStageAdapter,
)
from app.domain.dataset_models import Dataset, DatasetVersion
from app.domain.training_models import (
    ApiFineTuneAdapter,
    TrainingConfig,
    TrainingJob,
    TrainingRun,
)
from agent.intelligence.training.submission_service import TrainingSubmissionService


pytestmark = pytest.mark.asyncio
BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
TENANT = "tenant-3e4-job"
ENV = "sim"
TASK = "refund"
VERSION = 2


def _approval(*, tenant=TENANT, env=ENV, task=TASK, version=VERSION):
    return ApprovalEvidence(
        tenant_id=tenant, env=env, task_key=task, task_version=version,
        approved_by="reviewer", role="human_reviewer", granted=True,
        approved_at=BASE, reason="approved", proposal_ref="proposal-job-1",
    )


def _event(**overrides):
    values = dict(
        event_id="event-job-1", tenant_id=TENANT, env=ENV,
        task_key=TASK, task_version=VERSION, trigger="scheduled",
        occurred_at=BASE, approval=_approval(),
    )
    values.update(overrides)
    return TriggerEvent(**values)


def _job(event):
    return ContinuousJob(
        job_id=f"continuous-training:{event.event_id}",
        tenant_id=event.tenant_id, env=event.env, task_key=event.task_key,
        task_version=event.task_version, trigger=event.trigger, status="queued",
        lineage=event.as_lineage(),
        approval=event.approval.as_dict() if event.approval else None,
    )


async def _seed(db_session, *, tenant=TENANT, env=ENV, version=VERSION,
                frozen=True, config_tenant=TENANT, config_env=ENV,
                config_version=VERSION):
    dataset = Dataset(
        id="dataset-job-1", tenant_id=tenant, name="refund-job",
        dataset_type="sft", status="approved", created_by="test",
    )
    dataset_version = DatasetVersion(
        id="dataset-version-job-1", dataset_id=dataset.id, tenant_id=tenant,
        version=version, env=env, manifest_uri="s3://manifests/job-1",
        manifest_hash="h" * 64, sample_count=2, quality_score=.95,
        status="frozen" if frozen else "draft", is_frozen=frozen,
        created_by="test",
    )
    config = TrainingConfig(
        id="training-config-job-1", tenant_id=config_tenant, env=config_env,
        version=config_version, name="refund-config", config={"epochs": 1},
        seed=7, code_version="git:test", lineage={"source": "test"},
    )
    db_session.add_all([dataset, dataset_version, config])
    await db_session.flush()
    return dataset_version, config


def _context(dataset_version_id, *, passed=True):
    return {
        "dataset_build": {"passed": True, "dataset_version_id": dataset_version_id},
        "quality_gate": {"passed": passed, "dataset_version_id": dataset_version_id},
    }


def _submission(db_session, adapter=None):
    return TrainingSubmissionService(
        db_session,
        adapter or ApiFineTuneAdapter(
            provider="provider-a", endpoint_uri="https://provider.test/fine-tunes",
            secret_ref="vault://provider/token"),
    )


def _adapter(db_session, config_id, *, base_model="model-v1", submission=None):
    return SQLAlchemyTrainingJobStageAdapter(
        db_session, config_id=config_id, base_model=base_model, seed=7,
        code_version="git:test", name="refund-job",
        submission_service=submission or _submission(db_session),
    )


def _main_chain_service(db_session, config_id, *, base_model="model-v1",
                        model_eval=None):
    """Use the real durable training adapter behind the public coordinator."""
    async def _data_window(**_kwargs):
        return {"passed": True}

    async def _dataset_build(**_kwargs):
        return {"passed": True, "dataset_version_id": "dataset-version-job-1"}

    async def _quality_gate(**_kwargs):
        return {"passed": True, "dataset_version_id": "dataset-version-job-1"}

    return ContinuousTrainingService(
        enabled=True,
        clock=lambda: BASE + timedelta(minutes=1),
        pacing_ledger=InMemoryPacingLedger(),
        approval_checker=lambda **_kwargs: True,
        adapters={
            "data_window": _data_window,
            "dataset_build": _dataset_build,
            "quality_gate": _quality_gate,
            "training": _adapter(db_session, config_id, base_model=base_model),
            **({"model_eval": model_eval} if model_eval is not None else {}),
        },
    )


@pytest.mark.parametrize(
    "trigger", ["manual", "scheduled", "drift"])
async def test_training_stage_persists_baseline_triggers_with_one_queued_job_and_run(
        db_session, trigger):
    dataset_version, config = await _seed(db_session)
    event = _event(trigger=trigger, event_id=f"event-{trigger}")
    adapter = _adapter(db_session, config.id)

    result = await adapter(
        event=event, job=_job(event),
        context=_context(dataset_version.id), stage="training",
    )

    assert result["passed"] is True
    assert result["view"]["job"]["status"] == "queued"
    assert result["view"]["run"]["status"] == "queued"
    assert "secret_ref" not in repr(result)
    stored = await db_session.scalar(
        select(TrainingJob).where(TrainingJob.id == result["job_id"])
    )
    assert stored.trigger == trigger
    assert stored.lineage["trigger_event_id"] == event.event_id
    assert stored.lineage["dataset_version_id"] == dataset_version.id
    assert stored.lineage["training_config_id"] == config.id
    assert stored.lineage["approval_ref"] == "proposal-job-1"
    run = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.training_job_id == stored.id))
    assert run is not None
    assert (run.tenant_id, run.env, run.dataset_version_id,
            run.training_config_id, run.base_model, run.seed,
            run.code_version, run.status) == (
                TENANT, ENV, dataset_version.id, config.id, "model-v1", 7,
                "git:test", "queued")
    assert run.lineage["submission_fingerprint"] == result["view"]["run"]["submission_fingerprint"]


async def test_training_stage_is_idempotent_and_conflicts_before_mutation(db_session):
    dataset_version, config = await _seed(db_session)
    event = _event()
    adapter = _adapter(db_session, config.id)
    context = _context(dataset_version.id)

    first = await adapter(event=event, job=_job(event), context=context, stage="training")
    second = await adapter(event=event, job=_job(event), context=context, stage="training")
    assert first["passed"] is True and second["passed"] is True
    assert second["idempotent"] is True
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 1
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1

    conflict = await _adapter(db_session, config.id, base_model="model-other")(
        event=event, job=_job(event),
        context=_context(dataset_version.id),
        stage="training",
    )
    assert conflict == {"passed": False, "reason": "job_conflict", "job_id": first["job_id"]}
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 1
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


async def test_training_stage_rejects_quality_scope_freeze_and_config_failures(db_session):
    dataset_version, config = await _seed(db_session, frozen=False)
    event = _event()
    adapter = _adapter(db_session, config.id)
    result = await adapter(
        event=event, job=_job(event),
        context=_context(dataset_version.id), stage="training",
    )
    assert result["passed"] is False and result["reason"] == "dataset_not_frozen"
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 0

    await db_session.rollback()
    dataset_version, config = await _seed(
        db_session, config_tenant="tenant-other")
    result = await adapter(
        event=event, job=_job(event),
        context=_context(dataset_version.id), stage="training",
    )
    assert result["passed"] is False and result["reason"] == "config_scope_mismatch"
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 0


async def test_training_stage_requires_passed_quality_and_approval(db_session):
    dataset_version, config = await _seed(db_session)
    adapter = _adapter(db_session, config.id)
    event = _event(approval=None)
    result = await adapter(
        event=event, job=_job(event),
        context=_context(dataset_version.id), stage="training",
    )
    assert result["passed"] is False and result["reason"] == "approval_required"

    event = _event(event_id="event-quality-rejected")
    result = await adapter(
        event=event, job=_job(event),
        context=_context(dataset_version.id, passed=False), stage="training",
    )
    assert result["passed"] is False and result["reason"] == "quality_gate_not_passed"
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 0


async def test_submission_failure_keeps_durable_job_queued_for_exact_retry(db_session):
    dataset_version, config = await _seed(db_session)
    class RejectingSubmission:
        async def submit(self, **_kwargs):
            return {"passed": False, "reason": "adapter_failed"}

    event = _event(event_id="submission-retry")
    failed = await _adapter(
        db_session, config.id,
        submission=RejectingSubmission(),
    )(event=event, job=_job(event), context=_context(dataset_version.id))
    assert failed["passed"] is False
    assert failed["reason"] == "submission_rejected"
    stored = await db_session.scalar(select(TrainingJob).where(
        TrainingJob.id == failed["job_id"]))
    assert stored is not None and stored.status == "queued"
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 0

    retried = await _adapter(db_session, config.id)(
        event=event, job=_job(event), context=_context(dataset_version.id))
    assert retried["passed"] is True and retried["idempotent"] is False
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 1
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


async def test_existing_job_with_malformed_run_fails_before_resubmission(db_session):
    dataset_version, config = await _seed(db_session)
    event = _event(event_id="malformed-run")
    first = await _adapter(db_session, config.id)(
        event=event, job=_job(event), context=_context(dataset_version.id))
    assert first["passed"] is True
    run = await db_session.scalar(select(TrainingRun).where(
        TrainingRun.training_job_id == first["job_id"]))
    run.status = "running"
    await db_session.flush()

    blocked = await _adapter(db_session, config.id)(
        event=event, job=_job(event), context=_context(dataset_version.id))
    assert blocked == {
        "passed": False, "reason": "run_invalid", "job_id": first["job_id"],
    }
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 1
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


async def test_continuous_main_chain_returns_durable_secret_free_queued_receipt(
        db_session):
    dataset_version, config = await _seed(db_session)
    calls: list[str] = []

    async def _model_eval_bomb(**_kwargs):
        calls.append("model_eval")
        raise AssertionError("queued training must not claim model evaluation")

    report = await _main_chain_service(
        db_session, config.id, model_eval=_model_eval_bomb).run(_event())

    assert report.status == "training_queued"
    assert report.job is not None and report.job.status == "queued"
    assert [stage.stage for stage in report.stages] == [
        "data_window", "dataset_build", "quality_gate", "training"]
    assert report.stages[-1].status == "queued"
    assert calls == []
    receipt = report.stages[-1].output
    assert set(receipt) == {"passed", "job_id", "run_id", "view", "idempotent"}
    assert set(receipt["view"]["job"]) == {
        "job_id", "source_job_id", "tenant_id", "env", "version", "trigger",
        "status", "dataset_version_id", "config_id", "idempotent",
    }
    assert set(receipt["view"]["run"]) == {
        "run_id", "job_id", "tenant_id", "env", "status", "mode",
        "submission_fingerprint", "idempotent",
    }
    assert receipt["view"]["job"]["dataset_version_id"] == dataset_version.id
    assert receipt["view"]["job"]["config_id"] == config.id
    assert "secret_ref" not in repr(receipt)
    assert "command" not in repr(receipt)
    assert "request" not in repr(receipt)
    assert await db_session.scalar(select(func.count()).select_from(TrainingJob)) == 1
    assert await db_session.scalar(select(func.count()).select_from(TrainingRun)) == 1


async def test_continuous_main_chain_cross_session_replay_and_conflict_are_zero_duplicate(
        db_session, db_engines):
    dataset_version, config = await _seed(db_session)
    event = _event(event_id="main-chain-replay")
    first = await _main_chain_service(db_session, config.id).run(event)
    assert first.status == "training_queued"
    await db_session.commit()

    # A new coordinator, pacing ledger and SQLAlchemy session must use the
    # durable TrainingJob/Run identities rather than an in-memory snapshot.
    fresh_factory = async_sessionmaker(db_engines["platform"], expire_on_commit=False)
    async with fresh_factory() as fresh:
        replay = await _main_chain_service(fresh, config.id).run(event)
        assert replay.status == "training_queued"
        assert replay.stages[-1].output["idempotent"] is True
        assert await fresh.scalar(select(func.count()).select_from(TrainingJob)) == 1
        assert await fresh.scalar(select(func.count()).select_from(TrainingRun)) == 1

        conflict = await _main_chain_service(
            fresh, config.id, base_model="model-other").run(event)
        assert conflict.status == "failed"
        assert conflict.failed_stage == "training"
        assert conflict.error_code == "stage_rejected:training"
        assert await fresh.scalar(select(func.count()).select_from(TrainingJob)) == 1
        assert await fresh.scalar(select(func.count()).select_from(TrainingRun)) == 1
