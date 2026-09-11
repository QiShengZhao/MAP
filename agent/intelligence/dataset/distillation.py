"""Tool-routing distillation: Factory to durable queued-training metadata.

This module does not evaluate models, register artifacts, deploy, or shadow
traffic.  Its only successful outcome is a frozen DatasetVersion and a queued
TrainingRun produced through the existing submission authority.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Mapping, Protocol

from sqlalchemy import select

from agent.intelligence.dataset.factory import DatasetFactory, DatasetRepository, FactoryResult, RawSample
from agent.intelligence.dataset.types import validate_dataset_payload
from agent.intelligence.training.submission_service import TrainingSubmissionService
from agent.domain.dataset_models import Dataset, DatasetVersion
from agent.domain.training_models import TrainingConfig, TrainingJob, TrainingRequest, TrainingRun


class DistillationError(ValueError):
    """Invalid distillation input or adapter contract."""


class DistillationIntegrationError(RuntimeError):
    """An injected integration adapter failed or returned invalid evidence."""


class DistillationIdempotencyError(DistillationError):
    """A request reuses an idempotency key for a different input."""


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str)


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


async def _resolve(value: Any) -> Any:
    if inspect.isawaitable(value):
        return await value
    return value


@dataclass(frozen=True)
class DistillationRequest:
    """One tenant-scoped, versioned tool-routing distillation request."""

    tenant_id: str
    env: str
    version: int
    idempotency_key: str
    tasks: tuple[Mapping[str, Any], ...]
    base_model: str
    code_version: str
    approved_by: str
    approval_reason: str
    proposal_ref: str
    seed: int = 0
    baseline_quality: float = 0.0
    baseline_unit_cost: float = 1.0
    training_config: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not isinstance(self.tenant_id, str) or not self.tenant_id.strip():
            raise DistillationError("tenant_id is required")
        if self.env not in {"sim", "prod"}:
            raise DistillationError(f"unsupported env: {self.env!r}")
        if not isinstance(self.version, int) or isinstance(self.version, bool) or self.version < 1:
            raise DistillationError("version must be a positive integer")
        for value, field_name in ((self.idempotency_key, "idempotency_key"),
                                  (self.base_model, "base_model"),
                                  (self.code_version, "code_version"),
                                  (self.approved_by, "approved_by"),
                                  (self.approval_reason, "approval_reason"),
                                  (self.proposal_ref, "proposal_ref")):
            if not isinstance(value, str) or not value.strip():
                raise DistillationError(f"{field_name} is required")
        for field_name in ("approved_by", "approval_reason", "proposal_ref"):
            object.__setattr__(self, field_name, getattr(self, field_name).strip())
        if not self.tasks or any(not isinstance(task, Mapping) for task in self.tasks):
            raise DistillationError("tasks must be a non-empty mapping sequence")
        for task in self.tasks:
            if task.get("source") == "synthetic" or task.get("synthetic") is True:
                raise DistillationError("distillation tasks must be real, not synthetic")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool) or self.seed < 0:
            raise DistillationError("seed must be a non-negative integer")
        for value, field_name in ((self.baseline_quality, "baseline_quality"),
                                  (self.baseline_unit_cost, "baseline_unit_cost")):
            if (not isinstance(value, (int, float)) or isinstance(value, bool) or
                    not math.isfinite(float(value)) or value < 0):
                raise DistillationError(f"{field_name} must be non-negative")
        if self.baseline_unit_cost == 0:
            raise DistillationError("baseline_unit_cost must be positive")
        if not isinstance(self.training_config, Mapping):
            raise DistillationError("training_config must be a mapping")

    @property
    def fingerprint(self) -> str:
        return _digest({
            "tenant_id": self.tenant_id, "env": self.env,
            "version": self.version, "idempotency_key": self.idempotency_key,
            "tasks": list(self.tasks), "base_model": self.base_model,
            "code_version": self.code_version, "seed": self.seed,
            "baseline_quality": self.baseline_quality,
            "baseline_unit_cost": self.baseline_unit_cost,
            "approved_by": self.approved_by,
            "approval_reason": self.approval_reason,
            "proposal_ref": self.proposal_ref,
            "training_config": dict(self.training_config),
        })


@dataclass(frozen=True)
class TeacherLabel:
    teacher_model: str
    teacher_output: Mapping[str, Any]
    teacher_reasoning: str = ""
    quality_score: float = 0.0
    verification: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.teacher_model.strip() or not isinstance(self.teacher_output, Mapping):
            raise DistillationError("teacher_model and mapping teacher_output are required")
        if not 0 <= self.quality_score <= 1:
            raise DistillationError("teacher quality_score must be between 0 and 1")


@dataclass(frozen=True)
class DistillationRunResult:
    status: str
    tenant_id: str
    env: str
    version: int
    idempotency_key: str
    request_fingerprint: str
    dataset_manifest_hash: str
    dataset_version_id: str
    training_job_id: str
    training_run_id: str
    evidence: Mapping[str, Any] = field(default_factory=dict)


class TeacherAdapter(Protocol):
    def label(self, *, tenant_id: str, env: str, task: Mapping[str, Any],
              seed: int) -> TeacherLabel | Awaitable[TeacherLabel]: ...


class TrainerAdapter(Protocol):
    def submit(self, request: TrainingRequest) -> Any: ...


class DistillationPipeline:
    """Persist the Factory-to-queued-training distillation boundary.

    This is intentionally not an evaluator, Model Registry, deployment, or
    Gateway-shadow pipeline.  A successful result means only that one frozen
    Registry DatasetVersion and one queued TrainingRun were durably recorded.
    """

    def __init__(self, *, session: Any, teacher: TeacherAdapter,
                 trainer: TrainerAdapter,
                 dataset_factory: DatasetFactory | Any | None = None):
        if session is None or not callable(getattr(session, "scalar", None)):
            raise DistillationError("async SQLAlchemy session is required")
        self.session = session
        self.teacher = teacher
        self.trainer = trainer
        self.dataset_factory = dataset_factory or DatasetFactory()

    @staticmethod
    def _name(kind: str, request: DistillationRequest) -> str:
        return f"distillation-{kind}-{_digest((request.tenant_id, request.env, request.idempotency_key))[:24]}"

    @staticmethod
    def _id(kind: str, request: DistillationRequest) -> str:
        return str(uuid.uuid5(
            uuid.NAMESPACE_URL,
            f"map/distillation/{kind}/{request.tenant_id}/{request.env}/"
            f"{request.idempotency_key}/{request.version}"))

    def _manifest_uri(self, request: DistillationRequest) -> str:
        return (f"datasets/{request.tenant_id}/{request.env}/"
                f"{self._name('dataset', request)}/v{request.version}/"
                f"{request.fingerprint}/manifest.json")

    def _result(self, *, request: DistillationRequest, manifest_hash: str,
                dataset_version_id: str, training_job_id: str,
                training_run_id: str) -> DistillationRunResult:
        return DistillationRunResult(
            status="training_queued", tenant_id=request.tenant_id, env=request.env,
            version=request.version, idempotency_key=request.idempotency_key,
            request_fingerprint=request.fingerprint,
            dataset_manifest_hash=manifest_hash, dataset_version_id=dataset_version_id,
            training_job_id=training_job_id, training_run_id=training_run_id,
            evidence={
                "tenant_id": request.tenant_id, "env": request.env,
                "version": request.version, "idempotency_key": request.idempotency_key,
                "request_fingerprint": request.fingerprint,
                "dataset_manifest_hash": manifest_hash,
                "dataset_version_id": dataset_version_id,
                "training_job_id": training_job_id,
                "training_run_id": training_run_id, "queued": True,
            })

    async def _durable_replay(
            self, request: DistillationRequest
    ) -> tuple[DistillationRunResult | None, tuple[str, str] | None]:
        """Return only an exact, already-submitted durable request.

        The check runs before teacher/factory/trainer calls, so an exact fresh
        session replay cannot create another dataset, job, or submission.
        """
        if self.session.in_transaction():
            raise DistillationError("distillation transaction is active")
        async with self.session.begin():
            job = await self.session.scalar(select(TrainingJob).where(
                TrainingJob.tenant_id == request.tenant_id,
                TrainingJob.env == request.env,
                TrainingJob.name == self._name("job", request)))
            if job is None:
                config = await self.session.scalar(select(TrainingConfig).where(
                    TrainingConfig.tenant_id == request.tenant_id,
                    TrainingConfig.env == request.env,
                    TrainingConfig.name == self._name("config", request)))
                dataset_identity = await self.session.scalar(select(Dataset).where(
                    Dataset.tenant_id == request.tenant_id,
                    Dataset.name == self._name("dataset", request)))
                job_with_id = await self.session.scalar(select(TrainingJob).where(
                    TrainingJob.id == self._id("job", request)))
                config_with_id = await self.session.scalar(select(TrainingConfig).where(
                    TrainingConfig.id == self._id("config", request)))
                if config is not None or job_with_id is not None or config_with_id is not None:
                    raise DistillationIdempotencyError("idempotency_key durable identity conflicts")
                if dataset_identity is None:
                    return None, None
                versions = list((await self.session.scalars(select(DatasetVersion).where(
                    DatasetVersion.dataset_id == dataset_identity.id))).all())
                if len(versions) != 1:
                    raise DistillationIdempotencyError("idempotency_key durable identity conflicts")
                dataset = versions[0]
                if ((dataset_identity.tenant_id, dataset_identity.name,
                     dataset_identity.dataset_type, dataset.tenant_id, dataset.env,
                     dataset.version, dataset.manifest_uri, dataset.status,
                     dataset.is_frozen, dataset.approved_by, dataset.approval_reason,
                     dataset.proposal_ref, dataset.approved_at is not None) != (
                        request.tenant_id, self._name("dataset", request), "distillation",
                        request.tenant_id, request.env, request.version,
                        self._manifest_uri(request), "frozen", True,
                        request.approved_by, request.approval_reason,
                        request.proposal_ref, True) or
                        not isinstance(dataset.manifest_hash, str) or len(dataset.manifest_hash) != 64):
                    raise DistillationIdempotencyError("idempotency_key durable identity conflicts")
                return None, (dataset.id, dataset.manifest_hash)
            expected_job = {
                "id": self._id("job", request), "tenant_id": request.tenant_id,
                "env": request.env, "version": request.version,
                "name": self._name("job", request), "trigger": "manual",
                "status": "queued", "base_model": request.base_model,
                "seed": request.seed, "code_version": request.code_version,
                "config_id": self._id("config", request),
            }
            if any(getattr(job, key) != value for key, value in expected_job.items()):
                raise DistillationIdempotencyError("idempotency_key was already used for a different request")
            dataset = await self.session.scalar(select(DatasetVersion).where(
                DatasetVersion.id == job.dataset_version_id))
            dataset_identity = (None if dataset is None else await self.session.scalar(
                select(Dataset).where(Dataset.id == dataset.dataset_id)))
            config = await self.session.scalar(select(TrainingConfig).where(
                TrainingConfig.id == job.config_id))
            runs = list((await self.session.scalars(select(TrainingRun).where(
                TrainingRun.training_job_id == job.id))).all())
            if type(job.lineage) is not dict:
                raise DistillationIdempotencyError("idempotency_key durable identity conflicts")
            expected_config = {
                "id": self._id("config", request), "tenant_id": request.tenant_id,
                "env": request.env, "version": request.version,
                "name": self._name("config", request), "config": dict(request.training_config),
                "seed": request.seed, "code_version": request.code_version,
                "lineage": {"distillation_fingerprint": request.fingerprint},
            }
            expected_run_lineage = {
                "mode": job.lineage.get("submission_mode"),
                "submission_fingerprint": job.lineage.get("submission_fingerprint"),
                "dataset_version_id": dataset.id if dataset is not None else None,
                "training_config_id": config.id if config is not None else None,
                "code_version": request.code_version,
                "seed": request.seed,
            }
            submission_fingerprint = job.lineage.get("submission_fingerprint")
            if (dataset is None or dataset_identity is None or config is None or len(runs) != 1 or
                    (dataset.tenant_id, dataset.env, dataset.status, dataset.is_frozen) != (
                        request.tenant_id, request.env, "frozen", True) or
                    (dataset_identity.tenant_id, dataset_identity.name,
                     dataset_identity.dataset_type, dataset.version,
                     dataset.manifest_uri) != (
                        request.tenant_id, self._name("dataset", request),
                        "distillation", request.version, self._manifest_uri(request)) or
                    job.dataset_version_id != dataset.id or
                    job.lineage != {
                        "distillation_fingerprint": request.fingerprint,
                        "idempotency_key": request.idempotency_key,
                        "dataset_version_id": dataset.id,
                        "dataset_manifest_hash": dataset.manifest_hash,
                        "training_run_id": runs[0].id,
                        "submission_mode": job.lineage.get("submission_mode"),
                        "submission_fingerprint": submission_fingerprint,
                    } or
                    (dataset.approved_by, dataset.approval_reason, dataset.proposal_ref,
                     dataset.approved_at is not None) != (
                        request.approved_by, request.approval_reason, request.proposal_ref, True) or
                    any(getattr(config, key) != value for key, value in expected_config.items()) or
                    (runs[0].tenant_id, runs[0].env, runs[0].training_job_id,
                     runs[0].training_config_id, runs[0].dataset_version_id,
                     runs[0].version, runs[0].base_model, runs[0].seed,
                     runs[0].code_version, runs[0].status, runs[0].lineage) != (
                        request.tenant_id, request.env, job.id, config.id, dataset.id,
                        1, request.base_model, request.seed, request.code_version,
                        "queued", expected_run_lineage) or
                    job.lineage.get("training_run_id") != runs[0].id or
                    job.lineage.get("submission_mode") not in {"api", "local"} or
                    not isinstance(submission_fingerprint, str) or
                    len(submission_fingerprint) != 64 or
                    any(char not in "0123456789abcdef" for char in submission_fingerprint)):
                raise DistillationIdempotencyError("idempotency_key durable identity conflicts")
            return self._result(
                request=request, manifest_hash=dataset.manifest_hash,
                dataset_version_id=dataset.id, training_job_id=job.id,
                training_run_id=runs[0].id), None

    async def _create_frozen_dataset(self, request: DistillationRequest) -> tuple[str, str]:
        samples: list[RawSample] = []
        generation_time = datetime(2026, 1, 1, tzinfo=timezone.utc)
        for index, task in enumerate(request.tasks):
            label = await _resolve(self.teacher.label(
                tenant_id=request.tenant_id, env=request.env, task=task,
                seed=request.seed + index))
            if not isinstance(label, TeacherLabel):
                raise DistillationIntegrationError("teacher must return TeacherLabel")
            payload = {
                "input": dict(task),
                "teacher_output": dict(label.teacher_output),
                "teacher_model": label.teacher_model,
                "teacher_reasoning": label.teacher_reasoning,
                "verification": dict(label.verification),
                "task_type": "tool_routing",
            }
            # ``distillation`` is a registered schema; validate before any
            # factory or adapter side effect.
            validate_dataset_payload("distillation", payload)
            sample_id = f"distill-{_digest((request.fingerprint, index, payload))[:24]}"
            samples.append(RawSample(
                sample_id=sample_id, tenant_id=request.tenant_id, env=request.env,
                source="teacher", consent_scope="own_models", payload=payload,
                quality_score=label.quality_score, label_source="teacher",
                retention="90d", created_at=generation_time))

        dataset = await _resolve(self.dataset_factory.build(
            tenant_id=request.tenant_id, env=request.env,
            dataset_name=self._name("dataset", request),
            dataset_type="distillation", mode="tenant_training",
            samples=samples))
        if type(dataset) is not FactoryResult:
            raise DistillationIntegrationError("dataset factory returned invalid result")
        if dataset.training_eligible is not True:
            raise DistillationIntegrationError("factory dataset is not training eligible")
        dataset_name = self._name("dataset", request)
        manifest_uri = self._manifest_uri(request)
        repository = DatasetRepository(self.session)
        try:
            await repository.persist_factory_result(
                tenant_id=request.tenant_id, env=request.env, dataset_name=dataset_name,
                dataset_type="distillation", version=request.version,
                manifest_uri=manifest_uri, result=dataset)
            async with self.session.begin():
                persisted_dataset = await self.session.scalar(select(DatasetVersion).join(Dataset).where(
                    Dataset.tenant_id == request.tenant_id,
                    Dataset.name == dataset_name,
                    DatasetVersion.version == request.version))
                if (persisted_dataset is None or
                        (persisted_dataset.tenant_id, persisted_dataset.env,
                         persisted_dataset.manifest_hash) != (
                            request.tenant_id, request.env, dataset.manifest_hash)):
                    raise DistillationIntegrationError("dataset persistence scope mismatch")
                dataset_id = persisted_dataset.id
                dataset_status = persisted_dataset.status
                approval_matches = (
                    persisted_dataset.approved_by, persisted_dataset.approval_reason,
                    persisted_dataset.proposal_ref, persisted_dataset.approved_at is not None) == (
                        request.approved_by, request.approval_reason,
                        request.proposal_ref, True)
            if dataset_status == "draft":
                async with self.session.begin():
                    await repository.approve_version(
                        dataset_id, approved_by=request.approved_by,
                        reason=request.approval_reason, proposal_ref=request.proposal_ref)
                    await repository.freeze_version(dataset_id)
            elif dataset_status == "approved":
                if not approval_matches:
                    raise DistillationIdempotencyError("dataset approval evidence conflicts")
                async with self.session.begin():
                    await repository.freeze_version(dataset_id)
            elif dataset_status == "frozen":
                if not approval_matches:
                    raise DistillationIdempotencyError("dataset approval evidence conflicts")
        except DistillationIntegrationError:
            await self.session.rollback()
            raise
        except DistillationIdempotencyError:
            await self.session.rollback()
            raise
        except Exception as exc:
            await self.session.rollback()
            raise DistillationIntegrationError("dataset persistence failed") from exc
        async with self.session.begin():
            persisted_dataset = await self.session.scalar(select(DatasetVersion).where(
                DatasetVersion.id == dataset_id).execution_options(populate_existing=True))
            if (persisted_dataset is None or
                    (persisted_dataset.status, persisted_dataset.is_frozen) != ("frozen", True)):
                raise DistillationIntegrationError("dataset is not frozen")
            dataset_id = persisted_dataset.id
            dataset_manifest_hash = persisted_dataset.manifest_hash
        return dataset_id, dataset_manifest_hash

    async def run(self, request: DistillationRequest) -> DistillationRunResult:
        replay, partial = await self._durable_replay(request)
        if replay is not None:
            return replay
        if partial is None:
            dataset_id, dataset_manifest_hash = await self._create_frozen_dataset(request)
        else:
            dataset_id, dataset_manifest_hash = partial

        config = TrainingConfig(
            id=self._id("config", request), tenant_id=request.tenant_id, env=request.env,
            version=request.version, name=self._name("config", request),
            config=dict(request.training_config), seed=request.seed,
            code_version=request.code_version,
            lineage={"distillation_fingerprint": request.fingerprint})
        job = TrainingJob(
            id=self._id("job", request), tenant_id=request.tenant_id, env=request.env,
            version=request.version, name=self._name("job", request), trigger="manual",
            status="queued", base_model=request.base_model,
            # Only this Registry readback can become the training foreign key.
            dataset_version_id=dataset_id, config_id=config.id,
            seed=request.seed, code_version=request.code_version,
            lineage={"distillation_fingerprint": request.fingerprint,
                     "idempotency_key": request.idempotency_key,
                     "dataset_version_id": dataset_id,
                     "dataset_manifest_hash": dataset_manifest_hash})
        run_id: str | None = None
        try:
            async with self.session.begin():
                self.session.add_all((config, job))
                await self.session.flush()
                submission = await TrainingSubmissionService(
                    self.session, self.trainer).submit(
                        training_job_id=job.id, tenant_id=request.tenant_id, env=request.env)
                if submission.get("passed") is not True:
                    raise DistillationIntegrationError("training submission failed")
                run = await self.session.scalar(select(TrainingRun).where(
                    TrainingRun.id == submission["view"]["run_id"]))
                if (run is None or run.status != "queued" or
                        run.dataset_version_id != dataset_id):
                    raise DistillationIntegrationError("training run readback failed")
                run_id = run.id
                view = submission.get("view")
                if (not isinstance(view, Mapping) or view.get("run_id") != run.id or
                        view.get("mode") not in {"api", "local"} or
                        not isinstance(view.get("submission_fingerprint"), str)):
                    raise DistillationIntegrationError("training submission readback failed")
                job.lineage = {
                    "distillation_fingerprint": request.fingerprint,
                    "idempotency_key": request.idempotency_key,
                    "dataset_version_id": dataset_id,
                    "dataset_manifest_hash": dataset_manifest_hash,
                    "training_run_id": run.id,
                    "submission_mode": view["mode"],
                    "submission_fingerprint": view["submission_fingerprint"],
                }
                await self.session.flush()
        except DistillationIntegrationError:
            raise
        except Exception as exc:
            raise DistillationIntegrationError("training persistence failed") from exc
        if not isinstance(run_id, str) or not run_id:
            raise DistillationIntegrationError("training run readback failed")
        job_id = self._id("job", request)
        config_id = self._id("config", request)
        self.session.expunge_all()
        async with self.session.begin():
            readback = await self.session.scalar(select(TrainingRun).where(
                TrainingRun.id == run_id).execution_options(populate_existing=True))
            dataset_readback = await self.session.scalar(select(DatasetVersion).where(
                DatasetVersion.id == dataset_id).execution_options(populate_existing=True))
            job_readback = await self.session.scalar(select(TrainingJob).where(
                TrainingJob.id == job_id).execution_options(populate_existing=True))
            config_readback = await self.session.scalar(select(TrainingConfig).where(
                TrainingConfig.id == config_id).execution_options(populate_existing=True))
            if readback is None or dataset_readback is None or job_readback is None or config_readback is None:
                raise DistillationIntegrationError("training readback failed")
            expected_run_lineage = {
                "mode": job_readback.lineage.get("submission_mode"),
                "submission_fingerprint": job_readback.lineage.get("submission_fingerprint"),
                "dataset_version_id": dataset_readback.id,
                "training_config_id": config_readback.id,
                "code_version": request.code_version, "seed": request.seed,
            }
            expected_job_lineage = {
                "distillation_fingerprint": request.fingerprint,
                "idempotency_key": request.idempotency_key,
                "dataset_version_id": dataset_readback.id,
                "dataset_manifest_hash": dataset_readback.manifest_hash,
                "training_run_id": readback.id,
                "submission_mode": readback.lineage.get("mode"),
                "submission_fingerprint": readback.lineage.get("submission_fingerprint"),
            }
            if ((dataset_readback.tenant_id, dataset_readback.env,
                 dataset_readback.status, dataset_readback.is_frozen) != (
                    request.tenant_id, request.env, "frozen", True) or
                    (config_readback.tenant_id, config_readback.env, config_readback.version,
                     config_readback.name, config_readback.config, config_readback.seed,
                     config_readback.code_version, config_readback.lineage) != (
                        request.tenant_id, request.env, request.version,
                        self._name("config", request), dict(request.training_config),
                        request.seed, request.code_version,
                        {"distillation_fingerprint": request.fingerprint}) or
                    (job_readback.tenant_id, job_readback.env, job_readback.version,
                     job_readback.name, job_readback.trigger, job_readback.status,
                     job_readback.base_model, job_readback.dataset_version_id,
                     job_readback.config_id, job_readback.seed, job_readback.code_version,
                     job_readback.lineage) != (
                        request.tenant_id, request.env, request.version,
                        self._name("job", request), "manual", "queued",
                        request.base_model, dataset_readback.id, config_readback.id,
                        request.seed, request.code_version, expected_job_lineage) or
                    (readback.tenant_id, readback.env, readback.training_job_id,
                     readback.training_config_id, readback.dataset_version_id,
                     readback.version, readback.base_model, readback.seed,
                     readback.code_version, readback.status, readback.lineage) != (
                        request.tenant_id, request.env, job_readback.id,
                        config_readback.id, dataset_readback.id, 1,
                        request.base_model, request.seed, request.code_version,
                        "queued", expected_run_lineage) or
                    not isinstance(readback.lineage.get("submission_fingerprint"), str) or
                    len(readback.lineage["submission_fingerprint"]) != 64 or
                    any(char not in "0123456789abcdef"
                        for char in readback.lineage["submission_fingerprint"])):
                raise DistillationIntegrationError("training readback failed")
            result = self._result(
                request=request, manifest_hash=dataset_readback.manifest_hash,
                dataset_version_id=dataset_readback.id, training_job_id=job_readback.id,
                training_run_id=readback.id)
        return result


__all__ = [
    "DistillationError", "DistillationIdempotencyError",
    "DistillationIntegrationError", "DistillationPipeline",
    "DistillationRequest", "DistillationRunResult", "TeacherAdapter",
    "TeacherLabel", "TrainerAdapter",
]
