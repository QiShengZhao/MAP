"""3E3-1 Model Registry authority.

The registry is the transactional source of truth for model identity, versions,
artifacts, capabilities, benchmark evidence, cost, providers and deployments.
It deliberately lives in its own domain module so importing the platform does
not turn the legacy ``models.py`` file into another cross-context hotspot.

Every entity carries tenant, environment, registry version and lineage fields.
Foreign keys describe the local registry graph; lineage JSON remains available
for links to datasets, training runs, evaluations and experiments that may live
in another authority or logical database.
"""
from __future__ import annotations

from datetime import datetime
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Float,
    ForeignKeyConstraint,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
    event,
    inspect,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


MODEL_TYPES: frozenset[str] = frozenset({
    "external", "open_weight", "fine_tuned", "distilled",
    "reward", "embedding", "rerank", "judge",
})
MODEL_STATUSES: tuple[str, ...] = ("draft", "active", "retired")
MODEL_VERSION_STATUSES: tuple[str, ...] = (
    "draft", "evaluated", "approved", "retired")
ARTIFACT_STATUSES: tuple[str, ...] = ("pending", "verified", "revoked")
CAPABILITY_STATUSES: tuple[str, ...] = ("active", "deprecated")
BENCHMARK_STATUSES: tuple[str, ...] = ("pending", "passed", "failed")
COST_STATUSES: tuple[str, ...] = ("active", "expired")
PROVIDER_STATUSES: tuple[str, ...] = ("active", "inactive")
DEPLOYMENT_STATUSES: tuple[str, ...] = (
    "registered", "evaluated", "shadow", "canary", "serving", "retired")

# Canary is intentionally present in the contract for the 3D experiment path;
# ordinary deployments still follow the straight registered/evaluated/shadow/
# serving/retired path.  No transition may skip a gate.
DEPLOYMENT_TRANSITIONS: dict[str, frozenset[str]] = {
    "registered": frozenset({"evaluated"}),
    "evaluated": frozenset({"shadow"}),
    "shadow": frozenset({"canary", "serving"}),
    "canary": frozenset({"serving"}),
    "serving": frozenset({"retired"}),
    "retired": frozenset(),
}


def _nonempty(column: str, constraint: str) -> CheckConstraint:
    return CheckConstraint(
        f"length(trim({column})) > 0", name=constraint)


class ModelProvider(Base):
    """Provider endpoint/configuration owner for one tenant and environment."""

    __tablename__ = "model_providers"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_model_providers_id_tenant_env"),
        UniqueConstraint("tenant_id", "env", "name",
                         name="uq_model_providers_tenant_env_name"),
        _nonempty("tenant_id", "ck_model_providers_tenant_required"),
        _nonempty("env", "ck_model_providers_env_required"),
        _nonempty("name", "ck_model_providers_name_required"),
        CheckConstraint("version >= 1", name="ck_model_providers_version_positive"),
        CheckConstraint("status IN ('active','inactive')",
                        name="ck_model_providers_status"),
        Index("ix_model_providers_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    provider_type: Mapped[str] = mapped_column(String(32), nullable=False)
    endpoint_uri: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


_FORBIDDEN_PROVIDER_CONFIG_KEYS = frozenset({
    "secret", "secret_key", "token", "access_token", "api_token",
    "password", "passwd", "credential", "credentials", "api_key",
    "access_key", "private_key",
})


def _assert_provider_config_safe(config: object) -> None:
    """Reject credentials in registry JSON; keep only secret references."""
    if not isinstance(config, dict):
        return
    for key, value in config.items():
        normalized = str(key).strip().lower().replace("-", "_")
        if normalized.endswith("_ref") or normalized == "secret_ref":
            continue
        if normalized in _FORBIDDEN_PROVIDER_CONFIG_KEYS or any(
                part in normalized for part in ("token", "password", "secret")):
            if value not in (None, "", {}, []):
                raise ValueError(
                    "model provider config must use secret_ref/external config; "
                    f"裸 credential field {key!r} is forbidden")
        _assert_provider_config_safe(value)


@event.listens_for(ModelProvider, "before_insert")
def _provider_config_insert_guard(_mapper, _connection, target: ModelProvider) -> None:
    _assert_provider_config_safe(target.config)


@event.listens_for(ModelProvider, "before_update")
def _provider_config_update_guard(_mapper, _connection, target: ModelProvider) -> None:
    _assert_provider_config_safe(target.config)


class Model(Base):
    """Stable model identity; immutable versions live in ``ModelVersion``."""

    __tablename__ = "models"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_models_id_tenant_env"),
        UniqueConstraint("tenant_id", "env", "name",
                         name="uq_models_tenant_env_name"),
        _nonempty("tenant_id", "ck_models_tenant_required"),
        _nonempty("env", "ck_models_env_required"),
        _nonempty("name", "ck_models_name_required"),
        CheckConstraint(
            "model_type IN ('external','open_weight','fine_tuned','distilled',"
            "'reward','embedding','rerank','judge')",
            name="ck_models_type"),
        CheckConstraint("status IN ('draft','active','retired')",
                        name="ck_models_status"),
        CheckConstraint("version >= 1", name="ck_models_version_positive"),
        ForeignKeyConstraint(["provider_id", "tenant_id", "env"],
                             ["model_providers.id", "model_providers.tenant_id",
                              "model_providers.env"], ondelete="RESTRICT"),
        Index("ix_models_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    model_type: Mapped[str] = mapped_column(String(24), nullable=False)
    provider_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    @property
    def type(self) -> str:
        """Compatibility alias for callers that use ``model.type``."""
        return self.model_type

    @type.setter
    def type(self, value: str) -> None:
        self.model_type = value


class ModelVersion(Base):
    """A versioned model reference and its cross-authority lineage."""

    __tablename__ = "model_versions"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_model_versions_id_tenant_env"),
        UniqueConstraint("model_id", "version", name="uq_model_versions_model_version"),
        _nonempty("tenant_id", "ck_model_versions_tenant_required"),
        _nonempty("env", "ck_model_versions_env_required"),
        _nonempty("model_ref", "ck_model_versions_ref_required"),
        CheckConstraint("version >= 1", name="ck_model_versions_version_positive"),
        CheckConstraint("status IN ('draft','evaluated','approved','retired')",
                        name="ck_model_versions_status"),
        Index("ix_model_versions_tenant_env", "tenant_id", "env"),
        Index("ix_model_versions_routing", "tenant_id", "env", "is_routable"),
        ForeignKeyConstraint(["model_id", "tenant_id", "env"],
                             ["models.id", "models.tenant_id", "models.env"],
                             ondelete="CASCADE"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    model_ref: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="draft")
    is_routable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    approved_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ModelArtifact(Base):
    """Immutable-addressed artifact belonging to a model version."""

    __tablename__ = "model_artifacts"
    __table_args__ = (
        ForeignKeyConstraint(["model_version_id", "tenant_id", "env"],
                             ["model_versions.id", "model_versions.tenant_id",
                              "model_versions.env"], ondelete="CASCADE"),
        UniqueConstraint("model_version_id", "artifact_uri", name="uq_model_artifacts_version_uri"),
        _nonempty("tenant_id", "ck_model_artifacts_tenant_required"),
        _nonempty("env", "ck_model_artifacts_env_required"),
        _nonempty("artifact_uri", "ck_model_artifacts_uri_required"),
        _nonempty("content_hash", "ck_model_artifacts_hash_required"),
        CheckConstraint("version >= 1", name="ck_model_artifacts_version_positive"),
        CheckConstraint("size_bytes >= 0", name="ck_model_artifacts_size"),
        CheckConstraint("status IN ('pending','verified','revoked')",
                        name="ck_model_artifacts_status"),
        Index("ix_model_artifacts_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    artifact_type: Mapped[str] = mapped_column(String(32), nullable=False, default="weights")
    artifact_uri: Mapped[str] = mapped_column(String(512), nullable=False)
    content_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ModelCapability(Base):
    """A capability exposed by a model version (chat, embedding, tool use, …)."""

    __tablename__ = "model_capabilities"
    __table_args__ = (
        ForeignKeyConstraint(["model_version_id", "tenant_id", "env"],
                             ["model_versions.id", "model_versions.tenant_id",
                              "model_versions.env"], ondelete="CASCADE"),
        UniqueConstraint("model_version_id", "capability",
                         name="uq_model_capabilities_version_capability"),
        _nonempty("tenant_id", "ck_model_capabilities_tenant_required"),
        _nonempty("env", "ck_model_capabilities_env_required"),
        _nonempty("capability", "ck_model_capabilities_capability_required"),
        CheckConstraint("version >= 1", name="ck_model_capabilities_version_positive"),
        CheckConstraint("status IN ('active','deprecated')",
                        name="ck_model_capabilities_status"),
        Index("ix_model_capabilities_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    capability: Mapped[str] = mapped_column(String(64), nullable=False)
    input_schema: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    output_schema: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ModelBenchmark(Base):
    """Benchmark/evaluation evidence used by model routing admission."""

    __tablename__ = "model_benchmarks"
    __table_args__ = (
        ForeignKeyConstraint(["model_version_id", "tenant_id", "env"],
                             ["model_versions.id", "model_versions.tenant_id",
                              "model_versions.env"], ondelete="CASCADE"),
        UniqueConstraint("model_version_id", "benchmark_name", "metric_name",
                         name="uq_model_benchmarks_version_metric"),
        _nonempty("tenant_id", "ck_model_benchmarks_tenant_required"),
        _nonempty("env", "ck_model_benchmarks_env_required"),
        _nonempty("benchmark_name", "ck_model_benchmarks_name_required"),
        _nonempty("metric_name", "ck_model_benchmarks_metric_required"),
        CheckConstraint("version >= 1", name="ck_model_benchmarks_version_positive"),
        CheckConstraint("score >= 0", name="ck_model_benchmarks_score"),
        CheckConstraint("status IN ('pending','passed','failed')",
                        name="ck_model_benchmarks_status"),
        Index("ix_model_benchmarks_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    benchmark_name: Mapped[str] = mapped_column(String(128), nullable=False)
    metric_name: Mapped[str] = mapped_column(String(64), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False)
    threshold: Mapped[float | None] = mapped_column(Float, nullable=True)
    eval_suite_id: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="pending")
    evidence: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    evaluated_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ModelCost(Base):
    """Versioned input/output pricing used by cost-aware routing."""

    __tablename__ = "model_costs"
    __table_args__ = (
        ForeignKeyConstraint(["model_version_id", "tenant_id", "env"],
                             ["model_versions.id", "model_versions.tenant_id",
                              "model_versions.env"], ondelete="CASCADE"),
        UniqueConstraint("model_version_id", "currency", "unit",
                         name="uq_model_costs_version_currency_unit"),
        _nonempty("tenant_id", "ck_model_costs_tenant_required"),
        _nonempty("env", "ck_model_costs_env_required"),
        CheckConstraint("version >= 1", name="ck_model_costs_version_positive"),
        CheckConstraint("input_cost >= 0 AND output_cost >= 0",
                        name="ck_model_costs_nonnegative"),
        CheckConstraint("status IN ('active','expired')",
                        name="ck_model_costs_status"),
        Index("ix_model_costs_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    unit: Mapped[str] = mapped_column(String(32), nullable=False, default="1k_tokens")
    input_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    output_cost: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    effective_from: Mapped[datetime] = mapped_column(DateTime, default=now)
    effective_to: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ModelDeployment(Base):
    """A deployment admission record with an explicit fail-loud state machine."""

    __tablename__ = "model_deployments"
    __table_args__ = (
        ForeignKeyConstraint(["model_version_id", "tenant_id", "env"],
                             ["model_versions.id", "model_versions.tenant_id",
                              "model_versions.env"], ondelete="RESTRICT"),
        UniqueConstraint("tenant_id", "env", "name", "version",
                         name="uq_model_deployments_tenant_env_name_version"),
        _nonempty("tenant_id", "ck_model_deployments_tenant_required"),
        _nonempty("env", "ck_model_deployments_env_required"),
        _nonempty("name", "ck_model_deployments_name_required"),
        CheckConstraint("version >= 1", name="ck_model_deployments_version_positive"),
        CheckConstraint(
            "status IN ('registered','evaluated','shadow','canary','serving','retired')",
            name="ck_model_deployments_status"),
        CheckConstraint("routing_weight >= 0 AND routing_weight <= 1",
                        name="ck_model_deployments_routing_weight"),
        CheckConstraint("canary_percent >= 0 AND canary_percent <= 100",
                        name="ck_model_deployments_canary_percent"),
        Index("ix_model_deployments_tenant_env_status", "tenant_id", "env", "status"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    model_version_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="registered")
    endpoint_uri: Mapped[str] = mapped_column(String(512), nullable=False, default="")
    routing_weight: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    canary_percent: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    metadata_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(36), nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    retired_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

    def transition_to(self, target: str) -> None:
        """Advance exactly one permitted deployment state, or raise."""
        if target not in DEPLOYMENT_STATUSES:
            raise ValueError(f"unknown deployment status: {target}")
        allowed = DEPLOYMENT_TRANSITIONS.get(self.status, frozenset())
        if target not in allowed:
            raise ValueError(
                f"illegal deployment transition: {self.status} -> {target}")
        path = self.__dict__.setdefault("_status_transition_path", [self.status])
        path.append(target)
        self.status = target
        if target == "retired":
            self.retired_at = now()


class ModelRoutePolicy(Base):
    """Immutable provider-weight rollout history for one logical route.

    ``OptimizationCandidateRecord`` proves that a candidate passed the shared
    RSI gate; this table is the serving authority consumed by ``ModelRouter``.
    Superseded rows remain available for rollback and audit instead of being
    overwritten in place.
    """

    __tablename__ = "model_route_policies"
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_model_route_policies_id_tenant_env"),
        UniqueConstraint("tenant_id", "env", "target", "version",
                         name="uq_model_route_policies_scope_version"),
        UniqueConstraint("tenant_id", "env", "idempotency_key",
                         name="uq_model_route_policies_idempotency"),
        ForeignKeyConstraint(
            ["previous_policy_id", "tenant_id", "env"],
            ["model_route_policies.id", "model_route_policies.tenant_id",
             "model_route_policies.env"], ondelete="RESTRICT"),
        _nonempty("tenant_id", "ck_model_route_policies_tenant_required"),
        _nonempty("env", "ck_model_route_policies_env_required"),
        _nonempty("target", "ck_model_route_policies_target_required"),
        _nonempty("idempotency_key",
                  "ck_model_route_policies_idempotency_required"),
        CheckConstraint("version >= 1",
                        name="ck_model_route_policies_version_positive"),
        CheckConstraint("status IN ('active','superseded')",
                        name="ck_model_route_policies_status"),
        CheckConstraint("operation IN ('apply','rollback')",
                        name="ck_model_route_policies_operation"),
        Index("ix_model_route_policies_scope",
              "tenant_id", "env", "target"),
        Index(
            "uq_model_route_policies_active_scope",
            "tenant_id", "env", "target", unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(16), nullable=False, index=True)
    target: Mapped[str] = mapped_column(String(200), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False,
                                        default="active")
    operation: Mapped[str] = mapped_column(String(16), nullable=False,
                                           default="apply")
    weights: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    idempotency_key: Mapped[str] = mapped_column(String(64), nullable=False)
    source_job_id: Mapped[str] = mapped_column(String(64), nullable=False,
                                               default="")
    source_candidate_key: Mapped[str] = mapped_column(
        String(200), nullable=False, default="")
    previous_policy_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_by: Mapped[str] = mapped_column(String(200), nullable=False,
                                            default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


@event.listens_for(ModelRoutePolicy, "before_update")
def _route_policy_is_append_only(_mapper, _connection,
                                 target: ModelRoutePolicy) -> None:
    state = inspect(target)
    immutable = (
        "tenant_id", "env", "target", "version", "operation", "weights",
        "idempotency_key", "source_job_id", "source_candidate_key",
        "previous_policy_id", "lineage", "created_by", "created_at",
    )
    changed = [field for field in immutable
               if state.attrs[field].history.has_changes()]
    if changed:
        raise ValueError(
            f"model route policy history is immutable: {sorted(changed)}")
    status = state.attrs.status.history
    if status.has_changes():
        previous = status.deleted[0] if status.deleted else ""
        if previous != "active" or target.status != "superseded":
            raise ValueError(
                "model route policy status may only change active -> superseded")


@event.listens_for(ModelRoutePolicy, "before_delete")
def _route_policy_cannot_be_deleted(_mapper, _connection,
                                    _target: ModelRoutePolicy) -> None:
    raise ValueError("model route policy history cannot be deleted")


@event.listens_for(ModelDeployment, "before_insert")
def _deployment_must_start_registered(_mapper, _connection, target: ModelDeployment) -> None:
    if target.status != "registered":
        raise ValueError("model deployment must start registered")


@event.listens_for(ModelDeployment, "before_update")
def _deployment_status_transition_guard(_mapper, _connection,
                                        target: ModelDeployment) -> None:
    state = inspect(target)
    history = state.attrs.status.history
    if not history.has_changes():
        return
    path = target.__dict__.pop("_status_transition_path", None)
    if path is not None:
        for previous, next_status in zip(path, path[1:]):
            if next_status not in DEPLOYMENT_TRANSITIONS.get(previous, frozenset()):
                raise ValueError(
                    f"illegal deployment transition: {previous} -> {next_status}")
        return
    previous = history.deleted[0] if history.deleted else "registered"
    if target.status not in DEPLOYMENT_TRANSITIONS.get(previous, frozenset()):
        raise ValueError(
            f"illegal deployment transition: {previous} -> {target.status}")
