"""SQLAlchemy-backed 3E4 training-stage adapter.

This adapter persists a queued ``TrainingJob``, then invokes the existing
injected ``TrainingSubmissionService`` to persist a queued ``TrainingRun``.
It never starts a trainer, GPU, provider, model registry, or deployment path.
The caller owns the outer transaction; SAVEPOINTs prevent failed writes from
being reported as a completed local submission.
"""
from __future__ import annotations

import hashlib
from collections.abc import Mapping
import inspect
from typing import Any

from sqlalchemy import select

from agent.intelligence.continuous.training import TriggerEvent
from app.domain.dataset_models import DatasetVersion
from app.domain.training_models import TrainingConfig, TrainingJob, TrainingRun


class TrainingJobStageAdapterError(ValueError):
    """Invalid training-stage input or persistence contract."""


_SENSITIVE_MARKERS = (
    "token", "password", "secret", "credential", "authorization",
    "api_key", "apikey", "private_key", "cookie",
)


def _reject(reason: str, *, job_id: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = {"passed": False, "reason": reason}
    if job_id:
        result["job_id"] = job_id
    return result


def _mapping(value: Any, name: str) -> Mapping[str, Any] | None:
    return value if isinstance(value, Mapping) else None


def _safe_text(value: Any, name: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if any(marker in value.lower().replace("-", "_")
           for marker in _SENSITIVE_MARKERS):
        return None
    return value


def _persistent_id(source_job_id: str) -> str:
    """Fit the Continuous job identity into TrainingJob.id's 36-char field."""
    if len(source_job_id) <= 36:
        return source_job_id
    return "ctj-" + hashlib.sha256(source_job_id.encode()).hexdigest()[:32]


def _safe_lineage(*, event: TriggerEvent, source_job_id: str,
                  dataset_version_id: str, config_id: str,
                  approval_ref: str) -> dict[str, Any] | None:
    values = {
        "source_job_id": source_job_id,
        "trigger_event_id": event.event_id,
        "trigger": event.trigger,
        "tenant_id": event.tenant_id,
        "env": event.env,
        "task_key": event.task_key,
        "task_version": event.task_version,
        "dataset_version_id": dataset_version_id,
        "training_config_id": config_id,
        "approval_ref": approval_ref,
    }
    for key, value in values.items():
        if isinstance(value, str) and any(
                marker in value.lower().replace("-", "_")
                for marker in _SENSITIVE_MARKERS):
            return None
    return values


def _view(record: TrainingJob, *, source_job_id: str,
          idempotent: bool = False) -> dict[str, Any]:
    """Return an intentionally secret-free projection of a TrainingJob."""
    return {
        "job_id": record.id,
        "source_job_id": source_job_id,
        "tenant_id": record.tenant_id,
        "env": record.env,
        "version": record.version,
        "name": record.name,
        "trigger": record.trigger,
        "status": record.status,
        "dataset_version_id": record.dataset_version_id,
        "config_id": record.config_id,
        "lineage": dict(record.lineage),
        "idempotent": idempotent,
    }


def _run_view(record: TrainingRun, *, mode: str, fingerprint: str,
              idempotent: bool) -> dict[str, Any]:
    return {
        "run_id": record.id,
        "job_id": record.training_job_id,
        "tenant_id": record.tenant_id,
        "env": record.env,
        "status": record.status,
        "mode": mode,
        "submission_fingerprint": fingerprint,
        "idempotent": idempotent,
    }


def _run_has_expected_identity(run: TrainingRun, *, job: TrainingJob) -> bool:
    lineage = run.lineage if isinstance(run.lineage, Mapping) else None
    return (
        run.training_job_id == job.id and
        (run.tenant_id, run.env, run.dataset_version_id,
         run.training_config_id, run.base_model, run.seed,
         run.code_version, run.status) == (
             job.tenant_id, job.env, job.dataset_version_id,
             job.config_id, job.base_model, job.seed,
             job.code_version, "queued") and
        isinstance(lineage, Mapping) and
        lineage.get("dataset_version_id") == job.dataset_version_id and
        lineage.get("training_config_id") == job.config_id and
        lineage.get("code_version") == job.code_version and
        lineage.get("seed") == job.seed
    )


def _submission_binding(value: Any, *, run: TrainingRun) -> tuple[str, str, bool] | None:
    """Validate the existing submission authority's secret-free success view."""
    if type(value) is not dict or frozenset(value) != {"passed", "view", "idempotent"}:
        return None
    if value["passed"] is not True or type(value["idempotent"]) is not bool:
        return None
    view = value["view"]
    if type(view) is not dict or frozenset(view) != {
            "run_id", "job_id", "tenant_id", "env", "status", "mode",
            "submission_fingerprint", "idempotent"}:
        return None
    mode = view.get("mode")
    fingerprint = view.get("submission_fingerprint")
    if (mode not in {"api", "local"} or not isinstance(fingerprint, str) or
            len(fingerprint) != 64 or any(char not in "0123456789abcdef" for char in fingerprint) or
            view.get("idempotent") is not value["idempotent"] or
            (view.get("run_id"), view.get("job_id"), view.get("tenant_id"),
             view.get("env"), view.get("status")) != (
                 run.id, run.training_job_id, run.tenant_id, run.env, "queued")):
        return None
    lineage = run.lineage if isinstance(run.lineage, Mapping) else {}
    if lineage.get("mode") != mode or lineage.get("submission_fingerprint") != fingerprint:
        return None
    return mode, fingerprint, value["idempotent"]


class SQLAlchemyTrainingJobStageAdapter:
    """Persist a validated, queued TrainingJob for the ``training`` stage."""

    def __init__(self, session: Any, *, config_id: str,
                 base_model: str, seed: int, code_version: str,
                 name: str | None = None, submission_service: Any) -> None:
        if session is None or not callable(getattr(session, "scalar", None)):
            raise TrainingJobStageAdapterError("async SQLAlchemy session is required")
        config_id = _safe_text(config_id, "config_id")
        base_model = _safe_text(base_model, "base_model")
        code_version = _safe_text(code_version, "code_version")
        if config_id is None or base_model is None or code_version is None:
            raise TrainingJobStageAdapterError("training stage configuration is required")
        if isinstance(seed, bool) or not isinstance(seed, int) or seed < 0:
            raise TrainingJobStageAdapterError("training stage seed is invalid")
        if name is not None and _safe_text(name, "name") is None:
            raise TrainingJobStageAdapterError("training stage name is invalid")
        if not callable(getattr(submission_service, "submit", None)):
            raise TrainingJobStageAdapterError("training submission authority is required")
        self.session = session
        self.config_id = config_id
        self.base_model = base_model
        self.seed = seed
        self.code_version = code_version
        self.name = name.strip() if isinstance(name, str) and name.strip() else None
        self.submission_service = submission_service

    async def _runs_for_job(self, job_id: str) -> list[TrainingRun]:
        return list((await self.session.scalars(select(TrainingRun).where(
            TrainingRun.training_job_id == job_id))).all())

    async def _submit_and_read(self, *, record: TrainingJob,
                               job_idempotent: bool) -> dict[str, Any]:
        existing_runs = await self._runs_for_job(record.id)
        if len(existing_runs) > 1 or any(
                not _run_has_expected_identity(run, job=record)
                for run in existing_runs):
            return _reject("run_invalid", job_id=record.id)
        try:
            submitted = self.submission_service.submit(
                training_job_id=record.id, tenant_id=record.tenant_id,
                env=record.env)
            if inspect.isawaitable(submitted):
                submitted = await submitted
        except Exception:
            return _reject("submission_failed", job_id=record.id)
        if not isinstance(submitted, Mapping) or submitted.get("passed") is not True:
            # A rejected descriptor creates no run and leaves the durable Job
            # queued so the next event replay can retry this same authority.
            current_runs = await self._runs_for_job(record.id)
            if current_runs:
                return _reject("run_invalid", job_id=record.id)
            return _reject("submission_rejected", job_id=record.id)
        runs = await self._runs_for_job(record.id)
        if len(runs) != 1 or not _run_has_expected_identity(runs[0], job=record):
            return _reject("run_invalid", job_id=record.id)
        binding = _submission_binding(submitted, run=runs[0])
        if binding is None:
            return _reject("submission_receipt_invalid", job_id=record.id)
        mode, fingerprint, run_idempotent = binding
        return {
            "passed": True, "job_id": record.id, "run_id": runs[0].id,
            "view": {
                "job": _view(record, source_job_id=record.lineage["source_job_id"],
                             idempotent=job_idempotent),
                "run": _run_view(runs[0], mode=mode, fingerprint=fingerprint,
                                 idempotent=run_idempotent),
            },
            "idempotent": job_idempotent and run_idempotent,
        }

    async def __call__(self, *, event: TriggerEvent, job: Any,
                       context: Mapping[str, Any], stage: str = "training",
                       **_kwargs: Any) -> dict[str, Any]:
        if stage != "training":
            return _reject("invalid_stage")
        if not isinstance(event, TriggerEvent):
            return _reject("event_required")
        if not isinstance(context, Mapping):
            return _reject("context_required")

        source_job_id = _safe_text(getattr(job, "job_id", None), "job_id")
        if source_job_id is None:
            return _reject("job_required")
        persistent_id = _persistent_id(source_job_id)
        if any((getattr(job, field, None) != expected) for field, expected in (
                ("tenant_id", event.tenant_id), ("env", event.env),
                ("task_key", event.task_key),
                ("task_version", event.task_version),
                ("trigger", event.trigger))):
            return _reject("job_scope_mismatch", job_id=persistent_id)

        quality = _mapping(context.get("quality_gate"), "quality_gate")
        if quality is None or quality.get("passed") is not True:
            return _reject("quality_gate_not_passed", job_id=persistent_id)
        build = _mapping(context.get("dataset_build"), "dataset_build")
        if build is None or build.get("passed") is not True:
            return _reject("dataset_build_not_passed", job_id=persistent_id)
        dataset_id = quality.get("dataset_version_id")
        if dataset_id != build.get("dataset_version_id"):
            return _reject("dataset_context_mismatch", job_id=persistent_id)
        dataset_id = _safe_text(dataset_id, "dataset_version_id")
        if dataset_id is None:
            return _reject("dataset_required", job_id=persistent_id)

        approval = getattr(event, "approval", None)
        if approval is None:
            return _reject("approval_required", job_id=persistent_id)
        if getattr(approval, "granted", None) is not True:
            return _reject("approval_not_granted", job_id=persistent_id)
        if (getattr(approval, "tenant_id", None), getattr(approval, "env", None),
                getattr(approval, "task_key", None),
                getattr(approval, "task_version", None)) != event.scope:
            return _reject("approval_scope_mismatch", job_id=persistent_id)
        approval_ref = _safe_text(getattr(approval, "proposal_ref", None), "approval_ref")
        if approval_ref is None:
            return _reject("approval_ref_required", job_id=persistent_id)

        try:
            dataset = await self.session.scalar(
                select(DatasetVersion).where(DatasetVersion.id == dataset_id))
            if dataset is None:
                return _reject("dataset_not_found", job_id=persistent_id)
            if (dataset.tenant_id, dataset.env, dataset.version) != (
                    event.tenant_id, event.env, event.task_version):
                return _reject("dataset_scope_mismatch", job_id=persistent_id)
            if dataset.is_frozen is not True or dataset.status != "frozen":
                return _reject("dataset_not_frozen", job_id=persistent_id)

            config = await self.session.scalar(
                select(TrainingConfig).where(TrainingConfig.id == self.config_id))
            if config is None:
                return _reject("config_not_found", job_id=persistent_id)
            if (config.tenant_id, config.env) != (event.tenant_id, event.env):
                return _reject("config_scope_mismatch", job_id=persistent_id)

            lineage = _safe_lineage(
                event=event, source_job_id=source_job_id,
                dataset_version_id=dataset.id, config_id=config.id,
                approval_ref=approval_ref)
            if lineage is None:
                return _reject("unsafe_lineage", job_id=persistent_id)

            expected = {
                "id": persistent_id, "tenant_id": event.tenant_id,
                "env": event.env, "version": event.task_version,
                "name": self.name or f"continuous:{persistent_id}",
                "trigger": event.trigger, "status": "queued",
                "base_model": self.base_model, "dataset_version_id": dataset.id,
                "config_id": config.id, "seed": self.seed,
                "code_version": self.code_version, "secret_ref": "",
                "lineage": lineage, "metadata_json": {},
            }
            existing = await self.session.scalar(
                select(TrainingJob).where(TrainingJob.id == persistent_id))
            if existing is not None:
                if all(getattr(existing, field) == value
                       for field, value in expected.items()):
                    return await self._submit_and_read(
                        record=existing, job_idempotent=True)
                return _reject("job_conflict", job_id=persistent_id)

            record = TrainingJob(**expected)
            async with self.session.begin_nested():
                self.session.add(record)
                await self.session.flush()
            # Re-read the exact durable Job before the submission authority
            # sees it; a flush-only object is not evidence of persisted scope.
            stored = await self.session.scalar(select(TrainingJob).where(
                TrainingJob.id == record.id))
            if stored is None or not all(getattr(stored, field) == value
                                         for field, value in expected.items()):
                return _reject("job_readback_invalid", job_id=persistent_id)
            return await self._submit_and_read(record=stored, job_idempotent=False)
        except Exception:
            # Do not echo SQL/driver details: they may contain identifiers or
            # provider payloads.  The SAVEPOINT has already rolled back.
            return _reject("database_error", job_id=persistent_id)


TrainingJobStageAdapter = SQLAlchemyTrainingJobStageAdapter


__all__ = [
    "SQLAlchemyTrainingJobStageAdapter", "TrainingJobStageAdapter",
    "TrainingJobStageAdapterError",
]
