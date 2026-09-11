"""Local-only TrainingJob/TrainingRun to Registry artifact-admission vertical.

This module is an executable composition root, not a trainer.  It writes a
queued ``TrainingRun`` through the existing submission boundary, and admits an
artifact only after an external worker has durably marked the bound job/run as
``succeeded``.  Provider, GPU and object-store access remain explicit injected
dependencies; no method manufactures a training-complete result.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
import inspect
from collections.abc import AsyncIterator, Iterable
from typing import Any

from sqlalchemy import select

from agent.intelligence.model_registry.artifact_admission import (
    ModelArtifactAdmissionReceipt, ModelRegistryArtifactAdmissionService,
)
from agent.intelligence.model_registry.service import ModelAdmissionError
from agent.intelligence.training.artifact_object_storage_authority import (
    ArtifactObjectStorageVerificationAuthority,
)
from agent.intelligence.training.artifact_verification import (
    ArtifactObjectStoreVerificationService,
)
from agent.domain.training_models import TrainingJob, TrainingRun

from .submission_service import TrainingSubmissionService


class LocalTrainingVerticalError(ValueError):
    """Stable, secret-free local vertical configuration or receipt failure."""


_RUN_LINEAGE_FIELDS = frozenset({
    "mode", "submission_fingerprint", "dataset_version_id",
    "training_config_id", "code_version", "seed",
})
_PUBLIC_ADMISSION_REASONS = frozenset({
    "training_artifact_run_invalid",
    "artifact scope is invalid",
    "artifact admission conflicts",
    "artifact admission identity is invalid",
    "artifact_verification_authority_missing",
    "artifact_verification_authority_unavailable",
    "artifact_verification_receipt_invalid",
})


def _same(actual: Any, expected: Any) -> bool:
    return type(actual) is type(expected) and actual == expected


def _run_has_submission_identity(run: TrainingRun, job: TrainingJob,
                                 model_version_id: str) -> bool:
    """Accept only a submitted run externally completed for this model version."""
    lineage = run.lineage
    fingerprint = lineage.get("submission_fingerprint") if type(lineage) is dict else None
    return (
        run.status == "succeeded" and job.status == "succeeded" and
        _same(run.training_job_id, job.id) and
        _same(run.training_config_id, job.config_id) and
        _same(run.tenant_id, job.tenant_id) and _same(run.env, job.env) and
        _same(run.dataset_version_id, job.dataset_version_id) and
        _same(run.base_model, job.base_model) and _same(run.seed, job.seed) and
        _same(run.code_version, job.code_version) and
        _same(run.model_version_id, model_version_id) and
        _same(run.version, 1) and type(lineage) is dict and
        frozenset(lineage) == _RUN_LINEAGE_FIELDS and
        lineage.get("mode") in {"api", "local"} and
        type(fingerprint) is str and len(fingerprint) == 64 and
        all(char in "0123456789abcdef" for char in fingerprint) and
        _same(lineage.get("dataset_version_id"), job.dataset_version_id) and
        _same(lineage.get("training_config_id"), job.config_id) and
        _same(lineage.get("code_version"), job.code_version) and
        _same(lineage.get("seed"), job.seed)
    )


class TrainingRunArtifactAdmissionGuard:
    """Read-only authority binding a Registry artifact to a completed run.

    It is injected into ``ModelRegistryArtifactAdmissionService`` and runs in
    the Registry transaction, before any byte read or model mutation.  The
    worker that transitions statuses and binds ``model_version_id`` remains
    outside this boundary.
    """

    async def validate(self, *, session: Any, tenant_id: str, env: str,
                       model_version_id: str, training_run_id: str) -> bool:
        try:
            run = await session.scalar(select(TrainingRun).where(
                TrainingRun.id == training_run_id,
                TrainingRun.tenant_id == tenant_id,
                TrainingRun.env == env))
            if run is None:
                return False
            job = await session.scalar(select(TrainingJob).where(
                TrainingJob.id == run.training_job_id,
                TrainingJob.tenant_id == tenant_id,
                TrainingJob.env == env))
        except Exception:
            return False
        return job is not None and _run_has_submission_identity(
            run, job, model_version_id)


def _safe_submission_receipt(value: Any) -> dict[str, Any] | None:
    """Return the submission service's public outcome only in an exact form."""
    if type(value) is not dict or type(value.get("passed")) is not bool:
        return None
    if value["passed"] is False:
        fields = frozenset(value)
        if fields not in ({"passed", "reason"}, {"passed", "reason", "job_id"}):
            return None
        if type(value.get("reason")) is not str or not value["reason"]:
            return None
        if "job_id" in value and (type(value["job_id"]) is not str or not value["job_id"]):
            return None
        return dict(value)
    if frozenset(value) != {"passed", "view", "idempotent"}:
        return None
    if type(value["idempotent"]) is not bool:
        return None
    view = value["view"]
    if type(view) is not dict or frozenset(view) != {
            "run_id", "job_id", "tenant_id", "env", "status", "mode",
            "submission_fingerprint", "idempotent"}:
        return None
    fingerprint = view.get("submission_fingerprint")
    if (view.get("mode") not in {"api", "local"} or view.get("status") != "queued" or
            view.get("idempotent") is not value["idempotent"] or
            type(fingerprint) is not str or len(fingerprint) != 64 or
            any(char not in "0123456789abcdef" for char in fingerprint)):
        return None
    return {"passed": True, "view": dict(view), "idempotent": value["idempotent"]}


@asynccontextmanager
async def _session_from(factory: Any) -> AsyncIterator[Any]:
    try:
        context = factory()
        if inspect.isawaitable(context):
            context = await context
        async with context as session:
            yield session
    except LocalTrainingVerticalError:
        raise
    except Exception as exc:
        raise LocalTrainingVerticalError("local training session is unavailable") from exc


class LocalTrainingArtifactOrchestrator:
    """Two explicit local phases: queue, then admit an externally completed run."""

    def __init__(self, session_factory: Any, *, trainer_adapter: Any,
                 object_storage: Any, artifact_bucket: str,
                 mode: str | None = None,
                 authority: str = "object-storage-sha256",
                 authority_version: str = "v1",
                 max_object_bytes: int = 512 * 1024 * 1024) -> None:
        if not callable(session_factory):
            raise LocalTrainingVerticalError("local training session factory is required")
        try:
            byte_authority = ArtifactObjectStorageVerificationAuthority(
                storage=object_storage, bucket=artifact_bucket,
                max_object_bytes=max_object_bytes)
            self._verifier = ArtifactObjectStoreVerificationService(byte_authority)
        except Exception as exc:
            raise LocalTrainingVerticalError("artifact verification authority is invalid") from exc
        self._session_factory = session_factory
        self._trainer_adapter = trainer_adapter
        self._mode = mode
        self._authority = authority
        self._authority_version = authority_version
        self._run_guard = TrainingRunArtifactAdmissionGuard()

    async def submit(self, *, training_job_id: str, tenant_id: str,
                     env: str) -> dict[str, Any]:
        """Persist or replay one queued run; never execute its descriptor."""
        async with _session_from(self._session_factory) as session:
            try:
                async with session.begin():
                    result = await TrainingSubmissionService(
                        session, self._trainer_adapter, mode=self._mode).submit(
                            training_job_id=training_job_id, tenant_id=tenant_id, env=env)
                    receipt = _safe_submission_receipt(result)
                    if receipt is None:
                        raise LocalTrainingVerticalError("training submission receipt is invalid")
                    return receipt
            except LocalTrainingVerticalError:
                raise
            except Exception as exc:
                raise LocalTrainingVerticalError("training submission failed") from exc

    async def admit_completed_artifact(
            self, *, tenant_id: str, env: str, model_version_id: str,
            artifact_id: str, training_run_id: str, eval_suite: Any,
            benchmarks: Iterable[Any],
            required_benchmarks: Iterable[str] | None = None,
    ) -> ModelArtifactAdmissionReceipt:
        """Verify and admit only a separately completed, scope-bound run."""
        async with _session_from(self._session_factory) as session:
            service = ModelRegistryArtifactAdmissionService(
                session, artifact_verifier=self._verifier,
                authority=self._authority, authority_version=self._authority_version,
                training_run_guard=self._run_guard)
            try:
                return await service.admit(
                    tenant_id=tenant_id, env=env, model_version_id=model_version_id,
                    artifact_id=artifact_id, training_run_id=training_run_id,
                    eval_suite=eval_suite, benchmarks=benchmarks,
                    required_benchmarks=required_benchmarks)
            except ModelAdmissionError as exc:
                reason = str(exc)
                # ``ModelAdmissionService`` includes some user-provided
                # benchmark names in its legacy errors.  A composition-boundary
                # response must never turn those into a public echo.
                if reason not in _PUBLIC_ADMISSION_REASONS:
                    reason = "artifact admission failed"
                raise LocalTrainingVerticalError(reason) from None
            except Exception:
                # ModelAdmissionError messages are already stable, but this
                # composition root deliberately never forwards injected storage
                # or worker exception content.
                raise LocalTrainingVerticalError("artifact admission failed") from None

    admit = admit_completed_artifact


__all__ = [
    "LocalTrainingArtifactOrchestrator", "LocalTrainingVerticalError",
    "TrainingRunArtifactAdmissionGuard",
]
