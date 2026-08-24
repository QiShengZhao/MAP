"""3E5 Factory -> frozen Dataset Registry -> queued training narrow closure."""
from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.intelligence.dataset.distillation import (
    DistillationError,
    DistillationIdempotencyError,
    DistillationIntegrationError,
    DistillationPipeline,
    DistillationRequest,
    TeacherLabel,
)
from agent.intelligence.dataset.factory import DatasetFactory, DatasetRepository, RawSample
from agent.intelligence.training.submission_service import TrainingSubmissionService
from app.domain.dataset_models import Dataset, DatasetSample, DatasetSplit, DatasetVersion
from app.domain.training_models import TrainingConfig, TrainingJob, TrainingRun


def _request(**overrides):
    values = dict(
        tenant_id="tenant-1", env="sim", version=2,
        idempotency_key="distill-1",
        tasks=({"input": "refund", "available_tools": ["refund_order"]},),
        base_model="teacher-base-v1",
        code_version="git:abc", approved_by="reviewer-1",
        approval_reason="dataset reviewed", proposal_ref="proposal-3e5",
        seed=11, baseline_quality=0.8, baseline_unit_cost=1.0,
        training_config={"epochs": 1},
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
    def __init__(self, *, fails=False):
        self.requests = []
        self.fails = fails

    def submit(self, request):
        self.requests.append(request)
        if self.fails:
            raise RuntimeError("descriptor unavailable")
        return {"mode": "api", "status": "submitted", "request": {"provider": "fake"}}


def _pipeline(session, *, teacher=None, trainer=None):
    return DistillationPipeline(
        session=session, teacher=teacher or Teacher(), trainer=trainer or Trainer(),
        dataset_factory=DatasetFactory())


@pytest.mark.asyncio
async def test_distillation_persists_real_frozen_dataset_then_one_queued_run(db_engine):
    factory = async_sessionmaker(db_engine)  # exercise expire_on_commit readback
    teacher, trainer = Teacher(), Trainer()
    async with factory() as session:
        result = await _pipeline(session, teacher=teacher, trainer=trainer).run(_request())
        assert result.status == "training_queued"
        assert trainer.requests[0].dataset_version_id == result.dataset_version_id

    async with factory() as fresh:
        dataset = await fresh.get(DatasetVersion, result.dataset_version_id)
        job = await fresh.scalar(select(TrainingJob))
        config = await fresh.scalar(select(TrainingConfig))
        run = await fresh.scalar(select(TrainingRun))
        assert (dataset.tenant_id, dataset.env, dataset.status, dataset.is_frozen) == (
            "tenant-1", "sim", "frozen", True)
        assert (job.dataset_version_id, job.config_id, job.status) == (
            dataset.id, config.id, "queued")
        assert (run.training_job_id, run.training_config_id, run.dataset_version_id, run.status) == (
            job.id, config.id, dataset.id, "queued")


@pytest.mark.asyncio
async def test_distillation_replays_across_new_session_without_duplicate_factory_or_run(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as first_session:
        first_teacher, first_trainer = Teacher(), Trainer()
        first = await _pipeline(
            first_session, teacher=first_teacher, trainer=first_trainer).run(_request())
    async with factory() as replay_session:
        replay_teacher, replay_trainer = Teacher(), Trainer()
        replay = await _pipeline(
            replay_session, teacher=replay_teacher, trainer=replay_trainer).run(_request())
        assert replay.training_run_id == first.training_run_id
        assert replay.status == "training_queued"
        assert replay_teacher.calls == [] and replay_trainer.requests == []
    async with factory() as checked:
        assert await checked.scalar(select(func.count()).select_from(TrainingConfig)) == 1
        assert await checked.scalar(select(func.count()).select_from(TrainingJob)) == 1
        assert await checked.scalar(select(func.count()).select_from(TrainingRun)) == 1


@pytest.mark.asyncio
async def test_distillation_conflicting_same_idempotency_key_fails_before_new_mutation(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as initial:
        await _pipeline(initial).run(_request())
    async with factory() as conflict:
        teacher, trainer = Teacher(), Trainer()
        for conflicting in (
            _request(tasks=({"input": "cancel", "available_tools": []},)),
            _request(version=3),
            _request(baseline_quality=.81),
        ):
            with pytest.raises(DistillationIdempotencyError, match="idempotency_key"):
                await _pipeline(conflict, teacher=teacher, trainer=trainer).run(conflicting)
        assert teacher.calls == [] and trainer.requests == []
    async with factory() as checked:
        assert await checked.scalar(select(func.count()).select_from(TrainingConfig)) == 1
        assert await checked.scalar(select(func.count()).select_from(TrainingJob)) == 1
        assert await checked.scalar(select(func.count()).select_from(TrainingRun)) == 1
        assert await checked.scalar(select(func.count()).select_from(Dataset)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetVersion)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSplit)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSample)) == 1


@pytest.mark.asyncio
async def test_distillation_replay_rejects_tampered_config_before_teacher_or_trainer(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as initial:
        await _pipeline(initial).run(_request())
    async with factory() as tamper:
        config = await tamper.scalar(select(TrainingConfig))
        config.config = {"epochs": 99}
        await tamper.commit()
    async with factory() as replay:
        teacher, trainer = Teacher(), Trainer()
        with pytest.raises(DistillationIdempotencyError, match="durable identity"):
            await _pipeline(replay, teacher=teacher, trainer=trainer).run(_request())
        assert teacher.calls == [] and trainer.requests == []
        assert await replay.scalar(select(func.count()).select_from(TrainingRun)) == 1


@pytest.mark.asyncio
async def test_draft_dataset_cannot_submit_a_queued_run(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    built = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="draft-distillation",
        dataset_type="distillation", mode="tenant_training", samples=[RawSample(
            sample_id="draft-1", tenant_id="tenant-1", env="sim", source="teacher",
            consent_scope="own_models", payload={"task_type": "tool_routing", "input": {}},
            quality_score=.9, label_source="teacher", retention="90d",
            created_at=datetime(2026, 1, 1))])
    async with factory() as session:
        dataset = await DatasetRepository(session).persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="draft-distillation",
            dataset_type="distillation", version=1,
            manifest_uri="datasets/tenant-1/sim/draft/v1/manifest.json", result=built)
        async with session.begin():
            config = TrainingConfig(
                tenant_id="tenant-1", env="sim", version=1, name="draft-config",
                config={"epochs": 1}, seed=1, code_version="git:draft")
            session.add(config)
            await session.flush()
            job = TrainingJob(
                tenant_id="tenant-1", env="sim", version=1, name="draft-job",
                trigger="manual", status="queued", base_model="base",
                dataset_version_id=dataset.id, config_id=config.id, seed=1,
                code_version="git:draft")
            session.add(job)
            await session.flush()
            submitted = await TrainingSubmissionService(session, Trainer()).submit(
                training_job_id=job.id, tenant_id="tenant-1", env="sim")
            assert submitted == {"passed": False, "reason": "dataset_not_frozen", "job_id": job.id}
        assert await session.scalar(select(func.count()).select_from(TrainingRun)) == 0


@pytest.mark.asyncio
async def test_failed_descriptor_rolls_back_training_config_job_and_run(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    request = _request(idempotency_key="partial-retry")
    async with factory() as session:
        with pytest.raises(DistillationIntegrationError, match="training submission failed"):
            await _pipeline(session, trainer=Trainer(fails=True)).run(request)
    async with factory() as checked:
        # The frozen Factory Dataset is durable; Config/Job/Run rolled back.
        assert await checked.scalar(select(func.count()).select_from(DatasetVersion)) == 1
        assert await checked.scalar(select(func.count()).select_from(TrainingConfig)) == 0
        assert await checked.scalar(select(func.count()).select_from(TrainingJob)) == 0
        assert await checked.scalar(select(func.count()).select_from(TrainingRun)) == 0
    async with factory() as conflict:
        teacher, trainer = Teacher(), Trainer()
        for mutated in (
            _request(idempotency_key="partial-retry", version=3),
            _request(idempotency_key="partial-retry",
                     tasks=({"input": "cancel", "available_tools": []},)),
            _request(idempotency_key="partial-retry", baseline_quality=.81),
            _request(idempotency_key="partial-retry", approval_reason="different review"),
        ):
            with pytest.raises(DistillationIdempotencyError, match="durable identity"):
                await _pipeline(conflict, teacher=teacher, trainer=trainer).run(mutated)
        assert teacher.calls == [] and trainer.requests == []
    async with factory() as recovery:
        teacher, trainer = Teacher(), Trainer()
        result = await _pipeline(recovery, teacher=teacher, trainer=trainer).run(request)
        assert result.status == "training_queued"
        assert teacher.calls == []  # exact partial recovery never rebuilds samples
        assert len(trainer.requests) == 1
    async with factory() as verified:
        assert await verified.scalar(select(func.count()).select_from(Dataset)) == 1
        assert await verified.scalar(select(func.count()).select_from(DatasetVersion)) == 1
        assert await verified.scalar(select(func.count()).select_from(DatasetSplit)) == 1
        assert await verified.scalar(select(func.count()).select_from(DatasetSample)) == 1
        assert await verified.scalar(select(func.count()).select_from(TrainingConfig)) == 1
        assert await verified.scalar(select(func.count()).select_from(TrainingJob)) == 1
        assert await verified.scalar(select(func.count()).select_from(TrainingRun)) == 1


def test_distillation_request_requires_human_approval_evidence_and_scope():
    assert _request(
        approved_by=" reviewer-1 ", approval_reason=" dataset reviewed ",
        proposal_ref=" proposal-3e5 ").fingerprint == _request().fingerprint
    with pytest.raises(DistillationError, match="approved_by"):
        _request(approved_by="")
    with pytest.raises(DistillationError, match="env"):
        _request(env="staging")
    with pytest.raises(DistillationError, match="baseline_quality"):
        _request(baseline_quality=float("nan"))
