"""Training metadata authority and safe trainer adapter contracts (3E4-1).

The worker that actually performs training is deliberately outside this
module.  API adapters prepare provider requests containing only a
``secret_ref``; local adapters prepare an argv vector for an external worker
and never invoke a shell or a GPU in-process.
"""
from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Mapping, Protocol
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    Float,
    ForeignKey,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


TRAINING_TRIGGERS = frozenset({
    # Continuous-training scheduler triggers (3G1).  ``evaluation`` and
    # ``experiment`` remain accepted for existing 3E4 callers and stored job
    # lineage; they are compatibility values, not aliases for the scheduler.
    "manual", "scheduled", "threshold", "drift", "performance",
    "evaluation", "experiment",
})
JOB_STATUSES = ("queued", "running", "succeeded", "failed", "cancelled")
RUN_STATUSES = JOB_STATUSES
CHECKPOINT_STATUSES = ("pending", "verified", "revoked")
ARTIFACT_STATUSES = CHECKPOINT_STATUSES

_JOB_TRANSITIONS: dict[str, frozenset[str]] = {
    "queued": frozenset({"running", "cancelled"}),
    "running": frozenset({"succeeded", "failed", "cancelled"}),
    "succeeded": frozenset(),
    "failed": frozenset(),
    "cancelled": frozenset(),
}
_SAFE_TOKEN = re.compile(r"[\r\n;|&`$<>]")
_RAW_SECRET_TAG = re.compile(
    r"^(?:bearer|token|password|passwd|secret|credential|"
    r"authorization|api[_-]?key)\s*[:=]\s*.+$",
    re.IGNORECASE,
)
_SENSITIVE_REF_KEY = re.compile(
    r"(?:token|password|passwd|secret|credential|authorization|bearer|auth|"
    r"api[_-]?key|access[_-]?key|private[_-]?key|client[_-]?secret|cookie|"
    r"signature|sig)",
    re.IGNORECASE,
)


class TrainingContractError(ValueError):
    """Training metadata or adapter contract violation."""


class TrainerAdapterError(TrainingContractError):
    """Trainer adapter input is invalid or unsafe."""


class TrainingStateError(TrainingContractError):
    """A training job/run state transition is not permitted."""


def _validate_scope(tenant_id: str, env: str, version: int) -> None:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise ValueError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise ValueError(f"unsupported env: {env!r}")
    if not isinstance(version, int) or isinstance(version, bool) or version < 1:
        raise ValueError("version must be a positive integer")


def _nonempty(value: Any, name: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{name} is required")


def validate_secret_ref(value: str | None) -> None:
    """Validate an opaque external secret handle without exposing its value."""
    if value is None or value == "":
        return
    _nonempty(value, "secret_ref")
    if (any(ch.isspace() for ch in value) or _SAFE_TOKEN.search(value)
            or value.lower().startswith(("sk-", "pk-", "token-", "token_"))
            or value.lower().startswith("bearer ")
            or _RAW_SECRET_TAG.search(value)):
        raise TrainerAdapterError("secret_ref must be an opaque reference")
    parsed = urlsplit(value)
    if not parsed.scheme or "://" not in value:
        raise TrainerAdapterError("secret_ref must be an opaque URI reference")
    if parsed.username is not None or parsed.password is not None:
        raise TrainerAdapterError("secret_ref must not contain URL userinfo")
    for key, item in parse_qsl(parsed.query, keep_blank_values=True):
        if (_SENSITIVE_REF_KEY.search(key) or _RAW_SECRET_TAG.search(item)
                or item.lower().startswith(("sk-", "pk-", "token-", "token_"))
                or item.lower().startswith("bearer ")):
            raise TrainerAdapterError("secret_ref contains sensitive query data")
    if (_SENSITIVE_REF_KEY.search(parsed.fragment)
            or _RAW_SECRET_TAG.search(parsed.fragment)
            or parsed.fragment.lower().startswith(("sk-", "pk-", "token-", "token_", "bearer "))):
        raise TrainerAdapterError("secret_ref contains sensitive fragment data")


# Private compatibility alias for existing domain callers.
_validate_secret_ref = validate_secret_ref


def _validate_uri(value: str, name: str) -> None:
    _nonempty(value, name)
    parsed = urlsplit(value)
    if parsed.username or parsed.password:
        raise TrainerAdapterError(f"{name} must not contain URL userinfo")
    for key, item in parse_qsl(parsed.query, keep_blank_values=True):
        if (_SENSITIVE_REF_KEY.search(key) or _RAW_SECRET_TAG.search(item)):
            raise TrainerAdapterError(f"{name} must not contain credential query data")
    if (_SENSITIVE_REF_KEY.search(parsed.fragment)
            or _RAW_SECRET_TAG.search(parsed.fragment)):
        raise TrainerAdapterError(f"{name} must not contain credential fragment data")


class _TrainingEntity:
    """Common constructor guard for fail-loud ORM contract objects."""

    def __init__(self, **kwargs: Any) -> None:
        columns = set(self.__table__.columns.keys())
        unknown = sorted(set(kwargs) - columns)
        if unknown:
            raise TypeError(f"unknown training fields: {unknown}")
        for key, value in kwargs.items():
            setattr(self, key, value)
        if all(hasattr(self, field) for field in ("tenant_id", "env", "version")):
            _validate_scope(self.tenant_id, self.env, self.version)


class TrainingJob(_TrainingEntity, Base):
    __tablename__ = "training_jobs"
    __table_args__ = (
        ForeignKeyConstraint(
            ["config_id", "tenant_id", "env"],
            ["training_configs.id", "training_configs.tenant_id",
             "training_configs.env"], ondelete="RESTRICT"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_training_jobs_id_tenant_env"),
        UniqueConstraint("tenant_id", "env", "name", "version",
                         name="uq_training_jobs_tenant_env_name_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_jobs_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_jobs_env"),
        CheckConstraint("version >= 1", name="ck_training_jobs_version"),
        CheckConstraint(
            "trigger IN ('manual','scheduled','threshold','drift','performance',"
            "'evaluation','experiment')",
            name="ck_training_jobs_trigger"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="ck_training_jobs_status"),
        CheckConstraint("seed >= 0", name="ck_training_jobs_seed"),
        Index("ix_training_jobs_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    trigger: Mapped[str] = mapped_column(String(24), nullable=False, default="manual")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    base_model: Mapped[str] = mapped_column(String(256), nullable=False)
    dataset_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="RESTRICT"),
        nullable=False, index=True)
    config_id: Mapped[str] = mapped_column(
        String(36), nullable=False, index=True)
    # The composite constraint below binds config ownership to the same
    # tenant/environment as the job; config_id itself remains a simple scalar
    # for compatibility with worker payloads.
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    code_version: Mapped[str] = mapped_column(String(256), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)
    updated_at: Mapped[Any] = mapped_column(DateTime, default=now, onupdate=now)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if hasattr(self, "trigger") and self.trigger not in TRAINING_TRIGGERS:
            raise ValueError(f"unsupported training trigger: {self.trigger!r}")
        if hasattr(self, "status") and self.status not in JOB_STATUSES:
            raise ValueError(f"unsupported training status: {self.status!r}")
        if hasattr(self, "secret_ref"):
            validate_secret_ref(self.secret_ref)

    def transition(self, status: str) -> None:
        if status not in JOB_STATUSES:
            raise TrainingStateError(f"unknown training status: {status!r}")
        if status not in _JOB_TRANSITIONS.get(self.status, frozenset()):
            raise TrainingStateError(
                f"invalid training job transition {self.status!r} -> {status!r}")
        self.status = status


@event.listens_for(TrainingJob, "before_update")
def _guard_job_state(_mapper: Any, _connection: Any, target: TrainingJob) -> None:
    state = inspect(target)
    history = state.attrs.status.history
    if history.has_changes():
        old = history.deleted[0] if history.deleted else target.status
        if target.status not in _JOB_TRANSITIONS.get(old, frozenset()):
            raise TrainingStateError(
                f"invalid training job transition {old!r} -> {target.status!r}")


class TrainingConfig(_TrainingEntity, Base):
    __tablename__ = "training_configs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_training_configs_id_tenant_env"),
        UniqueConstraint("tenant_id", "env", "name", "version",
                         name="uq_training_configs_tenant_env_name_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_configs_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_configs_env"),
        CheckConstraint("version >= 1", name="ck_training_configs_version"),
        CheckConstraint("seed >= 0", name="ck_training_configs_seed"),
        Index("ix_training_configs_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    code_version: Mapped[str] = mapped_column(String(256), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if hasattr(self, "config") and not isinstance(self.config, Mapping):
            raise ValueError("training config must be a mapping")
        if hasattr(self, "secret_ref"):
            validate_secret_ref(self.secret_ref)


class TrainingDataset(_TrainingEntity, Base):
    __tablename__ = "training_datasets"
    __table_args__ = (
        ForeignKeyConstraint(["dataset_version_id"], ["dataset_versions.id"],
                             ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "env", "dataset_version_id", "split", "version",
                         name="uq_training_datasets_scope_dataset_split_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_datasets_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_datasets_env"),
        CheckConstraint("version >= 1", name="ck_training_datasets_version"),
        CheckConstraint("split IN ('train','eval','test','validation','held_out')",
                        name="ck_training_datasets_split"),
        CheckConstraint("sample_count >= 0", name="ck_training_datasets_count"),
        Index("ix_training_datasets_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    dataset_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    split: Mapped[str] = mapped_column(String(16), nullable=False, default="train")
    sample_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    manifest_uri: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)


class TrainingRun(_TrainingEntity, Base):
    __tablename__ = "training_runs"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_training_runs_id_tenant_env"),
        ForeignKeyConstraint(
            ["model_version_id", "tenant_id", "env"],
            ["model_versions.id", "model_versions.tenant_id",
             "model_versions.env"], ondelete="SET NULL"),
        ForeignKeyConstraint(
            ["training_job_id", "tenant_id", "env"],
            ["training_jobs.id", "training_jobs.tenant_id", "training_jobs.env"],
            ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["training_config_id", "tenant_id", "env"],
            ["training_configs.id", "training_configs.tenant_id", "training_configs.env"],
            ondelete="RESTRICT"),
        UniqueConstraint("training_job_id", "version",
                         name="uq_training_runs_job_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_runs_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_runs_env"),
        CheckConstraint("version >= 1", name="ck_training_runs_version"),
        CheckConstraint("seed >= 0", name="ck_training_runs_seed"),
        CheckConstraint(
            "status IN ('queued','running','succeeded','failed','cancelled')",
            name="ck_training_runs_status"),
        Index("ix_training_runs_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    training_job_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    training_config_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    model_version_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    base_model: Mapped[str] = mapped_column(String(256), nullable=False)
    dataset_version_id: Mapped[str] = mapped_column(String(36), nullable=False)
    seed: Mapped[int] = mapped_column(Integer, nullable=False)
    checkpoint_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    code_version: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="queued")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    started_at: Mapped[Any] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[Any] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        if hasattr(self, "status") and self.status not in RUN_STATUSES:
            raise ValueError(f"unsupported training run status: {self.status!r}")


class Checkpoint(_TrainingEntity, Base):
    __tablename__ = "training_checkpoints"
    __table_args__ = (
        ForeignKeyConstraint(
            ["training_run_id", "tenant_id", "env"],
            ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
            ondelete="CASCADE"),
        UniqueConstraint("training_run_id", "step", "version",
                         name="uq_training_checkpoints_run_step_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_checkpoints_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_checkpoints_env"),
        CheckConstraint("version >= 1", name="ck_training_checkpoints_version"),
        CheckConstraint("step >= 0", name="ck_training_checkpoints_step"),
        CheckConstraint("status IN ('pending','verified','revoked')",
                        name="ck_training_checkpoints_status"),
        Index("ix_training_checkpoints_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    training_run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    step: Mapped[int] = mapped_column(Integer, nullable=False)
    artifact_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    metrics: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)


class TrainingMetric(_TrainingEntity, Base):
    __tablename__ = "training_metrics"
    __table_args__ = (
        ForeignKeyConstraint(
            ["training_run_id", "tenant_id", "env"],
            ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
            ondelete="CASCADE"),
        UniqueConstraint("training_run_id", "name", "step", "version",
                         name="uq_training_metrics_run_name_step_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_metrics_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_metrics_env"),
        CheckConstraint("version >= 1", name="ck_training_metrics_version"),
        CheckConstraint("step >= 0", name="ck_training_metrics_step"),
        CheckConstraint("value = value", name="ck_training_metrics_finite"),
        Index("ix_training_metrics_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    training_run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    value: Mapped[float] = mapped_column(Float, nullable=False)
    step: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    metric_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)


class TrainingArtifact(_TrainingEntity, Base):
    """Training artifact metadata; bytes remain in the model artifact store."""

    __tablename__ = "training_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(
            ["training_run_id", "tenant_id", "env"],
            ["training_runs.id", "training_runs.tenant_id", "training_runs.env"],
            ondelete="CASCADE"),
        UniqueConstraint("training_run_id", "artifact_uri", "version",
                         name="uq_training_artifacts_run_uri_version"),
        CheckConstraint("length(trim(tenant_id)) > 0",
                        name="ck_training_artifacts_tenant_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_training_artifacts_env"),
        CheckConstraint("version >= 1", name="ck_training_artifacts_version"),
        CheckConstraint("length(trim(artifact_uri)) > 0",
                        name="ck_training_artifacts_uri"),
        CheckConstraint("length(trim(content_hash)) > 0",
                        name="ck_training_artifacts_hash"),
        CheckConstraint("size_bytes >= 0", name="ck_training_artifacts_size"),
        CheckConstraint("status IN ('pending','verified','revoked')",
                        name="ck_training_artifacts_status"),
        Index("ix_training_artifacts_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    training_run_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    artifact_type: Mapped[str] = mapped_column(String(32), nullable=False, default="weights")
    artifact_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[Any] = mapped_column(DateTime, default=now)


class TrainerAdapter(Protocol):
    """External training adapter; implementations must not run GPU work here."""

    def submit(self, request: "TrainingRequest") -> "TrainingSubmission": ...


@dataclass(frozen=True)
class TrainingRequest:
    tenant_id: str
    env: str
    base_model: str
    dataset_version_id: str
    config: Mapping[str, Any]
    seed: int
    code_version: str

    def __post_init__(self) -> None:
        _validate_scope(self.tenant_id, self.env, 1)
        _nonempty(self.base_model, "base_model")
        _nonempty(self.dataset_version_id, "dataset_version_id")
        _nonempty(self.code_version, "code_version")
        if not isinstance(self.config, Mapping):
            raise TrainerAdapterError("training config must be a mapping")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool) or self.seed < 0:
            raise TrainerAdapterError("seed must be a non-negative integer")


@dataclass(frozen=True)
class TrainingSubmission:
    mode: str
    status: str = "submitted"
    request: Mapping[str, Any] = field(default_factory=dict)
    command: tuple[str, ...] = ()
    shell: bool = False


class ApiFineTuneAdapter:
    """Build a provider fine-tune request without network or secret access."""

    mode = "api"

    def __init__(self, *, provider: str, endpoint_uri: str, secret_ref: str):
        _nonempty(provider, "provider")
        _validate_uri(endpoint_uri, "endpoint_uri")
        validate_secret_ref(secret_ref)
        self.provider = provider
        self.endpoint_uri = endpoint_uri
        self.secret_ref = secret_ref

    def submit(self, request: TrainingRequest) -> TrainingSubmission:
        if not isinstance(request, TrainingRequest):
            raise TrainerAdapterError("submit requires TrainingRequest")
        return TrainingSubmission(
            mode=self.mode,
            request={
                "provider": self.provider, "endpoint_uri": self.endpoint_uri,
                "secret_ref": self.secret_ref,
                "tenant_id": request.tenant_id, "env": request.env,
                "base_model": request.base_model,
                "dataset_version_id": request.dataset_version_id,
                "config": dict(request.config), "seed": request.seed,
                "code_version": request.code_version,
            })

    prepare = submit


ProviderFineTuneAdapter = ApiFineTuneAdapter
FineTuneAPIAdapter = ApiFineTuneAdapter


@dataclass(frozen=True)
class LocalLoRACommandSpec:
    """An argv-only command description consumed by an external worker."""

    executable: str
    script: str
    base_model: str
    dataset_version_id: str
    output_uri: str
    seed: int
    config: Mapping[str, Any]

    def __post_init__(self) -> None:
        if self.executable not in {"python", "python3", "torchrun"}:
            raise TrainerAdapterError("local LoRA executable is not allowlisted")
        for value, name in ((self.script, "script"), (self.base_model, "base_model"),
                            (self.dataset_version_id, "dataset_version_id"),
                            (self.output_uri, "output_uri")):
            _nonempty(value, name)
            if _SAFE_TOKEN.search(value):
                raise TrainerAdapterError(f"{name} contains shell metacharacters")
        if not isinstance(self.seed, int) or isinstance(self.seed, bool) or self.seed < 0:
            raise TrainerAdapterError("seed must be a non-negative integer")
        if not isinstance(self.config, Mapping):
            raise TrainerAdapterError("LoRA config must be a mapping")

    @property
    def argv(self) -> tuple[str, ...]:
        config_json = json.dumps(dict(self.config), sort_keys=True,
                                  separators=(",", ":"))
        return (
            self.executable, self.script, "--base-model", self.base_model,
            "--dataset-version", self.dataset_version_id,
            "--output-uri", self.output_uri, "--seed", str(self.seed),
            "--config-json", config_json,
        )


class LocalLoRAAdapter:
    """Return an external argv spec; never invokes subprocess/GPU in-process."""

    mode = "local"

    def __init__(self, spec: LocalLoRACommandSpec | None = None):
        self.spec = spec

    def submit(self, request: TrainingRequest) -> TrainingSubmission:
        if not isinstance(request, TrainingRequest):
            raise TrainerAdapterError("submit requires TrainingRequest")
        spec = self.spec or LocalLoRACommandSpec(
            executable="python", script="scripts/train_lora.py",
            base_model=request.base_model,
            dataset_version_id=request.dataset_version_id,
            output_uri=f"s3://map-models/{request.tenant_id}/{request.dataset_version_id}",
            seed=request.seed, config=request.config)
        if spec.base_model != request.base_model or spec.dataset_version_id != request.dataset_version_id:
            raise TrainerAdapterError("LoRA command spec does not match training request")
        return TrainingSubmission(mode=self.mode, command=spec.argv, shell=False,
                                  request={"tenant_id": request.tenant_id,
                                           "env": request.env,
                                           "code_version": request.code_version})

    prepare = submit


__all__ = [
    "ARTIFACT_STATUSES", "ApiFineTuneAdapter", "Checkpoint",
    "FineTuneAPIAdapter", "JOB_STATUSES", "LocalLoRAAdapter",
    "LocalLoRACommandSpec", "ProviderFineTuneAdapter", "RUN_STATUSES",
    "TRAINING_TRIGGERS", "TrainerAdapter", "TrainerAdapterError",
    "TrainingConfig", "TrainingContractError", "TrainingDataset",
    "TrainingArtifact", "TrainingJob", "TrainingMetric", "TrainingRequest", "TrainingRun",
    "TrainingStateError", "TrainingSubmission", "validate_secret_ref",
]
