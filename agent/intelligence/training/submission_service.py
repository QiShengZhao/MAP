"""Queued TrainingJob -> injected TrainerAdapter submission boundary (3E4).

The service persists metadata only.  ``TrainerAdapter`` implementations return
an API request descriptor or argv descriptor; this module never starts a
subprocess, opens a network connection, or invokes a GPU worker.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select

from agent.domain.dataset_models import DatasetVersion
from agent.domain.training_models import (
    TrainingConfig,
    TrainingJob,
    TrainingRequest,
    TrainingRun,
    TrainingSubmission,
    TrainerAdapterError,
    validate_secret_ref,
)


class TrainingSubmissionError(ValueError):
    """Invalid submission input or fail-closed persistence result."""


class _RunReadbackInvalid(RuntimeError):
    """Rollback the new-run SAVEPOINT without exposing persistence details."""


_SENSITIVE_KEYS = (
    "token", "password", "secret", "credential", "authorization",
    "api_key", "apikey", "private_key", "cookie",
)
_SHELL_META = re.compile(r"[\r\n;|&`$<>]")


def _reject(reason: str, **extra: Any) -> dict[str, Any]:
    return {"passed": False, "reason": reason, **extra}


def _required_scope(value: Any, name: str) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    value = value.strip()
    if name == "env" and value not in {"sim", "prod"}:
        return None
    return value


def _canonical(value: Any, *, field: str = "value") -> Any:
    if isinstance(value, Mapping):
        result = {}
        for key in sorted(value, key=lambda item: str(item)):
            result[str(key)] = _canonical(value[key], field=f"{field}.{key}")
        return result
    if isinstance(value, (list, tuple)):
        return [_canonical(item, field=field) for item in value]
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float) and math.isfinite(value):
        return value
    raise TrainingSubmissionError(f"{field} is not serializable")


def _fingerprint(value: Mapping[str, Any]) -> str:
    payload = json.dumps(_canonical(value), sort_keys=True,
                         separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def _is_sensitive_key(key: Any) -> bool:
    text = str(key).lower().replace("-", "_")
    return any(marker in text for marker in _SENSITIVE_KEYS)


def _public_request(value: Any, *, field: str = "request") -> Any:
    """Validate adapter output and remove the only allowed secret reference."""
    if isinstance(value, Mapping):
        clean = {}
        for key, item in value.items():
            key_text = str(key)
            if key_text.lower() == "secret_ref":
                try:
                    validate_secret_ref(item)
                except (TrainerAdapterError, TypeError, ValueError):
                    raise TrainingSubmissionError("unsafe submission")
                continue
            if _is_sensitive_key(key):
                raise TrainingSubmissionError("unsafe submission")
            clean[key_text] = _public_request(item, field=f"{field}.{key_text}")
        return clean
    if isinstance(value, (list, tuple)):
        return [_public_request(item, field=field) for item in value]
    if isinstance(value, str):
        if _SHELL_META.search(value):
            raise TrainingSubmissionError("unsafe submission")
        return value
    return _canonical(value, field=field)


def _normalize_submission(raw: Any) -> tuple[str, dict[str, Any]]:
    if isinstance(raw, TrainingSubmission):
        mode, status, request, command, shell = (
            raw.mode, raw.status, raw.request, raw.command, raw.shell)
    elif isinstance(raw, Mapping):
        mode = raw.get("mode")
        status = raw.get("status", "submitted")
        request = raw.get("request", {})
        command = raw.get("command", ())
        shell = raw.get("shell", False)
    else:
        mode = getattr(raw, "mode", None)
        status = getattr(raw, "status", "submitted")
        request = getattr(raw, "request", {})
        command = getattr(raw, "command", ())
        shell = getattr(raw, "shell", False)
    if mode not in {"api", "local"}:
        raise TrainingSubmissionError("unsupported adapter mode")
    if not isinstance(shell, bool) or shell is not False:
        raise TrainingSubmissionError("unsafe submission")
    if not isinstance(request, Mapping):
        raise TrainingSubmissionError("submission request must be a mapping")
    clean_request = _public_request(request)
    if isinstance(command, str) or not isinstance(command, Sequence):
        raise TrainingSubmissionError("submission command must be argv")
    clean_command = tuple(command)
    if any(not isinstance(item, str) or _SHELL_META.search(item)
           for item in clean_command):
        raise TrainingSubmissionError("unsafe submission")
    if mode == "local" and not clean_command:
        raise TrainingSubmissionError("local submission command is required")
    if mode == "api" and clean_command:
        raise TrainingSubmissionError("api submission cannot include command")
    if status != "submitted":
        raise TrainingSubmissionError("submission status is invalid")
    descriptor = {
        "mode": mode, "status": status.strip(),
        "request": clean_request,
        "command": list(clean_command),
    }
    return mode, descriptor


def _view(run: TrainingRun, *, mode: str, fingerprint: str,
          idempotent: bool) -> dict[str, Any]:
    return {
        "run_id": run.id,
        "job_id": run.training_job_id,
        "tenant_id": run.tenant_id,
        "env": run.env,
        "status": run.status,
        "mode": mode,
        "submission_fingerprint": fingerprint,
        "idempotent": idempotent,
    }


_RUN_LINEAGE_FIELDS = frozenset({
    "mode", "submission_fingerprint", "dataset_version_id",
    "training_config_id", "code_version", "seed",
})


def _exact_value(actual: Any, expected: Any) -> bool:
    """Reject bool-as-int and other values that only compare equal loosely."""
    return type(actual) is type(expected) and actual == expected


def _run_has_core_identity(run: TrainingRun, *, job: TrainingJob,
                           dataset: DatasetVersion, config: TrainingConfig) -> bool:
    expected = {
        "training_job_id": job.id,
        "tenant_id": job.tenant_id,
        "env": job.env,
        "version": 1,
        "training_config_id": config.id,
        "dataset_version_id": dataset.id,
        "base_model": job.base_model,
        "seed": job.seed,
        "code_version": job.code_version,
        "status": "queued",
    }
    return all(_exact_value(getattr(run, field, None), value)
               for field, value in expected.items())


def _run_has_replay_lineage_identity(run: TrainingRun, *, job: TrainingJob,
                                     dataset: DatasetVersion,
                                     config: TrainingConfig) -> bool:
    lineage = run.lineage
    if not isinstance(lineage, Mapping) or frozenset(lineage) != _RUN_LINEAGE_FIELDS:
        return False
    fingerprint = lineage.get("submission_fingerprint")
    return (
        lineage.get("mode") in {"api", "local"} and
        isinstance(fingerprint, str) and len(fingerprint) == 64 and
        all(char in "0123456789abcdef" for char in fingerprint) and
        _exact_value(lineage.get("dataset_version_id"), dataset.id) and
        _exact_value(lineage.get("training_config_id"), config.id) and
        _exact_value(lineage.get("code_version"), job.code_version) and
        _exact_value(lineage.get("seed"), job.seed)
    )


def _run_has_exact_identity(run: TrainingRun, *, job: TrainingJob,
                            dataset: DatasetVersion, config: TrainingConfig,
                            lineage: Mapping[str, Any]) -> bool:
    return (
        _run_has_core_identity(run, job=job, dataset=dataset, config=config) and
        _run_has_replay_lineage_identity(
            run, job=job, dataset=dataset, config=config) and
        all(_exact_value(run.lineage.get(field), value)
            for field, value in lineage.items())
    )


class TrainingSubmissionService:
    """Persist a queued descriptor without claiming worker/provider execution."""

    def __init__(self, session: Any, adapter: Any, *, mode: str | None = None):
        if (session is None or not callable(getattr(session, "scalar", None))
                or not callable(getattr(session, "scalars", None))):
            raise TrainingSubmissionError("async SQLAlchemy session is required")
        if adapter is None or not (callable(adapter) or hasattr(adapter, "submit")):
            raise TrainingSubmissionError("trainer adapter is required")
        if mode is not None and mode not in {"api", "local"}:
            raise TrainingSubmissionError("unsupported adapter mode")
        self.session = session
        self.adapter = adapter
        self.expected_mode = mode

    async def submit(self, *, training_job_id: str, tenant_id: str,
                     env: str) -> dict[str, Any]:
        tenant = _required_scope(tenant_id, "tenant_id")
        environment = _required_scope(env, "env")
        job_id = _required_scope(training_job_id, "training_job_id")
        if tenant is None or environment is None or job_id is None:
            return _reject("scope_required")

        try:
            job = await self.session.scalar(
                select(TrainingJob).where(TrainingJob.id == job_id))
            if job is None:
                return _reject("job_not_found", job_id=job_id)
            if (job.tenant_id, job.env) != (tenant, environment):
                return _reject("job_scope_mismatch", job_id=job_id)

            dataset = await self.session.scalar(
                select(DatasetVersion).where(DatasetVersion.id == job.dataset_version_id))
            if dataset is None:
                return _reject("dataset_not_found", job_id=job_id)
            if (dataset.tenant_id, dataset.env) != (tenant, environment):
                return _reject("dataset_scope_mismatch", job_id=job_id)
            if dataset.is_frozen is not True or dataset.status != "frozen":
                return _reject("dataset_not_frozen", job_id=job_id)

            config = await self.session.scalar(
                select(TrainingConfig).where(TrainingConfig.id == job.config_id))
            if config is None:
                return _reject("config_not_found", job_id=job_id)
            if (config.tenant_id, config.env) != (tenant, environment):
                return _reject("config_scope_mismatch", job_id=job_id)

            # This boundary only prepares a descriptor.  No provider response
            # or worker acknowledgement exists here, so both the job and run
            # must remain queued until an external worker updates them.
            if job.status != "queued":
                return _reject("job_not_queued", job_id=job_id)
            existing_runs = list((await self.session.scalars(select(TrainingRun).where(
                TrainingRun.training_job_id == job.id))).all())
            if len(existing_runs) > 1 or any(
                    not _run_has_core_identity(
                        run, job=job, dataset=dataset, config=config) or
                    not _run_has_replay_lineage_identity(
                        run, job=job, dataset=dataset, config=config)
                    for run in existing_runs):
                return _reject("run_identity_invalid", job_id=job_id)
            existing = existing_runs[0] if existing_runs else None

            request_config = dict(config.config)
            # The trainer contract receives only configuration, never the
            # TrainingConfig.secret_ref column.  Inline sensitive config keys
            # are rejected rather than passed to an injected adapter.
            request_config = _public_request(
                request_config, field="training_config")
            request = TrainingRequest(
                tenant_id=tenant, env=environment, base_model=job.base_model,
                dataset_version_id=dataset.id, config=request_config,
                seed=job.seed, code_version=job.code_version)
            submit = self.adapter.submit if hasattr(self.adapter, "submit") else self.adapter
            try:
                raw = submit(request)
            except Exception:
                return _reject("adapter_failed", job_id=job_id)
            if inspect.isawaitable(raw):
                try:
                    raw = await raw
                except Exception:
                    return _reject("adapter_failed", job_id=job_id)
            adapter_mode, descriptor = _normalize_submission(raw)
            if self.expected_mode is not None and adapter_mode != self.expected_mode:
                return _reject("adapter_mode_conflict", job_id=job_id)
            fingerprint = _fingerprint({
                "tenant_id": tenant, "env": environment,
                "job_id": job.id, "dataset_version_id": dataset.id,
                "training_config_id": config.id, "base_model": job.base_model,
                "seed": job.seed, "code_version": job.code_version,
                "submission": descriptor,
            })

            lineage = {
                "mode": adapter_mode,
                "submission_fingerprint": fingerprint,
                "dataset_version_id": dataset.id,
                "training_config_id": config.id,
                "code_version": job.code_version,
                "seed": job.seed,
            }
            if existing is not None:
                if _run_has_exact_identity(
                        existing, job=job, dataset=dataset, config=config,
                        lineage=lineage):
                    return {
                        "passed": True, "view": _view(
                            existing, mode=adapter_mode, fingerprint=fingerprint,
                            idempotent=True), "idempotent": True,
                    }
                return _reject("submission_conflict", job_id=job_id)

            try:
                async with self.session.begin_nested():
                    run = TrainingRun(
                        tenant_id=tenant, env=environment, version=1,
                        training_job_id=job.id, training_config_id=config.id,
                        base_model=job.base_model,
                        dataset_version_id=dataset.id, seed=job.seed,
                        code_version=job.code_version, status="queued",
                        lineage=lineage,
                    )
                    self.session.add(run)
                    await self.session.flush()
                    readback = await self.session.scalar(
                        select(TrainingRun).where(TrainingRun.id == run.id).execution_options(
                            populate_existing=True))
                    if (readback is None or not _run_has_exact_identity(
                            readback, job=job, dataset=dataset, config=config,
                            lineage=lineage)):
                        raise _RunReadbackInvalid()
            except _RunReadbackInvalid:
                return _reject("run_readback_invalid", job_id=job_id)
            return {
                "passed": True,
                "view": _view(readback, mode=adapter_mode,
                              fingerprint=fingerprint, idempotent=False),
                "idempotent": False,
            }
        except TrainingSubmissionError as exc:
            reason = str(exc)
            if reason == "unsupported adapter mode":
                return _reject(reason, job_id=job_id)
            return _reject("unsafe_submission", job_id=job_id)
        except Exception:
            # Never expose driver/provider details and never claim a run was
            # persisted when adapter or transaction processing failed.
            return _reject("submission_failed", job_id=job_id)

    execute = submit


__all__ = ["TrainingSubmissionError", "TrainingSubmissionService"]
