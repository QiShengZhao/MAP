"""Agent Control Plane persistence authority (3J0-4).

These seven tables are owned by the dedicated ``agent_control`` logical
database.  They are deliberately separate from ERP/Admin domain models:
those services consume the strict wire contracts and an eventual RPC/API,
not these ORM classes.  Every relationship is tenant/environment scoped with
composite foreign keys so a valid identifier from another tenant cannot be
bound accidentally.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy import (
    Boolean, CheckConstraint, DateTime, ForeignKeyConstraint, Index, Integer,
    JSON, String, Text, UniqueConstraint, event, inspect,
)
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from thor.domain.models import Base, now, uid


CONTROL_ENVS = ("sim", "prod")
PROTOCOLS = ("http_api", "data_api", "kafka", "s3", "mcp")
ACCESS_MODES = ("read", "write")
RISK_LEVELS = ("low", "medium", "high", "critical")
CONTROL_STATUSES = ("active", "inactive", "retired")
BINDING_STATUSES = ("active", "revoked", "expired")
POLICY_EFFECTS = ("allow", "deny")
POLICY_STATUSES = ("active", "inactive", "retired")
DATA_CLASSIFICATIONS = ("public", "internal", "confidential", "restricted")
DATA_ACCESS_MODES = ("read_only", "read_write")

_CREDENTIAL_KEYS = frozenset({
    "secret", "token", "password", "passwd", "api_key", "apikey",
    "access_key", "private_key", "client_secret", "credential",
    "credentials", "authorization", "bearer",
})


def _nonempty(column: str, constraint: str) -> CheckConstraint:
    return CheckConstraint(
        f"length(trim({column})) > 0", name=constraint)


def _validate_scope(values: Mapping[str, Any]) -> None:
    if "tenant_id" in values and (
            not isinstance(values["tenant_id"], str)
            or not values["tenant_id"].strip()):
        raise ValueError("tenant_id is required")
    if "env" in values and values["env"] not in CONTROL_ENVS:
        raise ValueError(f"unsupported env: {values['env']!r}")
    if "version" in values and (
            not isinstance(values["version"], str)
            or not values["version"].strip()
            or len(values["version"]) > 64
            or any(char.isspace() for char in values["version"])):
        raise ValueError("version must be a non-empty version string")


def _validate_secret_ref(value: Any) -> None:
    if value in (None, ""):
        return
    if not isinstance(value, str) or not value.strip() or any(
            char.isspace() for char in value):
        raise ValueError("secret_ref must be an opaque non-whitespace reference")
    lowered = value.lower()
    if lowered.startswith(("sk-", "pk-", "token_", "bearer ", "password=")):
        raise ValueError("secret_ref looks like a credential value")
    if "://" not in value:
        raise ValueError("secret_ref must be an opaque URI reference")


def _reject_inline_credentials(value: Any, *, field: str = "config") -> None:
    if isinstance(value, Mapping):
        for key, nested in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in _CREDENTIAL_KEYS and nested not in (None, "", {}, []):
                raise ValueError(f"inline credential field {field}.{key} is forbidden")
            _reject_inline_credentials(nested, field=f"{field}.{key}")
    elif isinstance(value, (list, tuple)):
        for index, nested in enumerate(value):
            _reject_inline_credentials(nested, field=f"{field}[{index}]")


class _UTCInstant(TypeDecorator):
    """Aware application instants over the frozen UTC-naive SQL column.

    asyncpg cannot bind an aware datetime to TIMESTAMP WITHOUT TIME ZONE.
    Normalize at the storage boundary, including updates, and restore UTC on
    reads so validation never has to mutate a freshly loaded ORM entity.
    """

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("binding expires_at must include an explicit timezone")
        return value.astimezone(timezone.utc).replace(tzinfo=None)

    def process_result_value(self, value: datetime | None, dialect: Any) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None or value.utcoffset() is None:
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)


class _ControlPlaneEntity:
    """Fail-loud constructor shared by all control-plane ORM entities."""

    _enum_fields: Mapping[str, tuple[str, ...]] = {}

    def __init__(self, **kwargs: Any) -> None:
        unknown = sorted(set(kwargs) - set(self.__table__.columns.keys()))
        if unknown:
            raise TypeError(f"unknown control-plane fields: {unknown}")
        _validate_scope(kwargs)
        for field, allowed in self._enum_fields.items():
            if field in kwargs and kwargs[field] not in allowed:
                raise ValueError(f"unsupported {field}: {kwargs[field]!r}")
        if kwargs.get("access") == "write" and not str(
                kwargs.get("idempotency_key", "")).strip():
            raise ValueError("write capability requires idempotency_key")
        if kwargs.get("approval_required"):
            if not str(kwargs.get("approval_role", "")).strip():
                raise ValueError("approval_role is required when approval is required")
        elif "approval_role" in kwargs and str(kwargs["approval_role"]).strip():
            raise ValueError("approval_role requires approval_required")
        if (kwargs.get("access") == "write"
                and kwargs.get("risk_level") in {"high", "critical"}
                and not kwargs.get("approval_required")):
            raise ValueError("high/critical write capability requires approval")
        if "secret_ref" in kwargs:
            _validate_secret_ref(kwargs["secret_ref"])
        if "expires_at" in kwargs:
            expiry = kwargs["expires_at"]
            if expiry is None or expiry.tzinfo is None or expiry.utcoffset() is None:
                raise ValueError("binding expires_at must include an explicit timezone")
        if kwargs.get("revoked") and kwargs.get("status", "active") != "revoked":
            raise ValueError("revoked binding must have revoked status")
        for field in ("config", "metadata_json", "policy_json", "lineage", "details"):
            if field in kwargs:
                _reject_inline_credentials(kwargs[field], field=field)
        super().__init__(**kwargs)


class Application(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_applications"
    _enum_fields = {"status": CONTROL_STATUSES}
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_applications_id_scope"),
        UniqueConstraint("application_id", "tenant_id", "env",
                         name="uq_ac_applications_identity_scope"),
        _nonempty("tenant_id", "ck_ac_applications_tenant_required"),
        _nonempty("application_id", "ck_ac_applications_id_required"),
        _nonempty("name", "ck_ac_applications_name_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_applications_env"),
        _nonempty("version", "ck_ac_applications_version"),
        CheckConstraint("status IN ('active','inactive','retired')",
                        name="ck_ac_applications_status"),
        Index("ix_ac_applications_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    contract_version: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    manifest_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Capability(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_capabilities"
    _enum_fields = {
        "access": ACCESS_MODES, "risk_level": RISK_LEVELS,
        "status": CONTROL_STATUSES,
    }
    __table_args__ = (
        ForeignKeyConstraint(
            ["application_id", "tenant_id", "env"],
            ["agent_control_applications.application_id",
             "agent_control_applications.tenant_id",
             "agent_control_applications.env"], ondelete="CASCADE"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_capabilities_id_scope"),
        UniqueConstraint("application_id", "name", "version", "tenant_id", "env",
                         name="uq_ac_capabilities_identity_scope"),
        _nonempty("tenant_id", "ck_ac_capabilities_tenant_required"),
        _nonempty("application_id", "ck_ac_capabilities_app_required"),
        _nonempty("name", "ck_ac_capabilities_name_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_capabilities_env"),
        _nonempty("version", "ck_ac_capabilities_version"),
        CheckConstraint("access IN ('read','write')", name="ck_ac_capabilities_access"),
        CheckConstraint("risk_level IN ('low','medium','high','critical')",
                        name="ck_ac_capabilities_risk"),
        CheckConstraint("status IN ('active','inactive','retired')",
                        name="ck_ac_capabilities_status"),
        CheckConstraint(
            "access != 'write' OR length(trim(idempotency_key)) > 0",
            name="ck_ac_capabilities_write_idempotency"),
        CheckConstraint(
            "NOT (access = 'write' AND risk_level IN ('high','critical')) "
            "OR approval_required IS TRUE",
            name="ck_ac_capabilities_high_write_approval"),
        CheckConstraint(
            "approval_required IS FALSE OR length(trim(approval_role)) > 0",
            name="ck_ac_capabilities_approval_role"),
        Index("ix_ac_capabilities_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    access: Mapped[str] = mapped_column(String(8), nullable=False)
    operation_scope: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    risk_level: Mapped[str] = mapped_column(String(16), nullable=False)
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    input_schema: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    output_schema: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    timeout_ms: Mapped[int] = mapped_column(Integer, nullable=False, default=30_000)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class Connector(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_connectors"
    _enum_fields = {"protocol": PROTOCOLS, "status": CONTROL_STATUSES}
    __table_args__ = (
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_connectors_id_scope"),
        UniqueConstraint("connector_id", "tenant_id", "env",
                         name="uq_ac_connectors_identity_scope"),
        _nonempty("tenant_id", "ck_ac_connectors_tenant_required"),
        _nonempty("connector_id", "ck_ac_connectors_id_required"),
        _nonempty("endpoint", "ck_ac_connectors_endpoint_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_connectors_env"),
        _nonempty("version", "ck_ac_connectors_version"),
        CheckConstraint("protocol IN ('http_api','data_api','kafka','s3','mcp')",
                        name="ck_ac_connectors_protocol"),
        CheckConstraint("status IN ('active','inactive','retired')",
                        name="ck_ac_connectors_status"),
        Index("ix_ac_connectors_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    connector_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(512), nullable=False)
    secret_ref: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    config: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    retry_policy: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class DataSource(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_data_sources"
    _enum_fields = {
        "protocol": PROTOCOLS, "data_classification": DATA_CLASSIFICATIONS,
        "access_mode": DATA_ACCESS_MODES, "status": CONTROL_STATUSES,
    }
    __table_args__ = (
        ForeignKeyConstraint(
            ["connector_id", "tenant_id", "env"],
            ["agent_control_connectors.connector_id",
             "agent_control_connectors.tenant_id",
             "agent_control_connectors.env"], ondelete="RESTRICT"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_sources_id_scope"),
        UniqueConstraint("source_id", "tenant_id", "env",
                         name="uq_ac_sources_identity_scope"),
        _nonempty("tenant_id", "ck_ac_sources_tenant_required"),
        _nonempty("source_id", "ck_ac_sources_id_required"),
        _nonempty("endpoint", "ck_ac_sources_endpoint_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_sources_env"),
        _nonempty("version", "ck_ac_sources_version"),
        CheckConstraint("protocol IN ('http_api','data_api','kafka','s3','mcp')",
                        name="ck_ac_sources_protocol"),
        CheckConstraint(
            "data_classification IN ('public','internal','confidential','restricted')",
            name="ck_ac_sources_classification"),
        CheckConstraint("access_mode IN ('read_only','read_write')",
                        name="ck_ac_sources_access_mode"),
        CheckConstraint("status IN ('active','inactive','retired')",
                        name="ck_ac_sources_status"),
        Index("ix_ac_sources_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    connector_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    protocol: Mapped[str] = mapped_column(String(16), nullable=False)
    endpoint: Mapped[str] = mapped_column(String(512), nullable=False)
    schema_allowlist: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    table_allowlist: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    field_allowlist: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    data_classification: Mapped[str] = mapped_column(String(16), nullable=False)
    freshness_sla_seconds: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    secret_ref: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    access_mode: Mapped[str] = mapped_column(String(16), nullable=False, default="read_only")
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class AccessPolicy(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_access_policies"
    _enum_fields = {"effect": POLICY_EFFECTS, "status": POLICY_STATUSES}
    __table_args__ = (
        ForeignKeyConstraint(
            ["application_id", "tenant_id", "env"],
            ["agent_control_applications.application_id",
             "agent_control_applications.tenant_id",
             "agent_control_applications.env"], ondelete="CASCADE"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_policies_id_scope"),
        UniqueConstraint("policy_id", "tenant_id", "env",
                         name="uq_ac_policies_identity_scope"),
        _nonempty("tenant_id", "ck_ac_policies_tenant_required"),
        _nonempty("policy_id", "ck_ac_policies_id_required"),
        _nonempty("application_id", "ck_ac_policies_app_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_policies_env"),
        _nonempty("version", "ck_ac_policies_version"),
        CheckConstraint("effect IN ('allow','deny')", name="ck_ac_policies_effect"),
        CheckConstraint("status IN ('active','inactive','retired')",
                        name="ck_ac_policies_status"),
        CheckConstraint(
            "approval_required IS FALSE OR length(trim(approval_role)) > 0",
            name="ck_ac_policies_approval_role"),
        Index("ix_ac_policies_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    policy_id: Mapped[str] = mapped_column(String(128), nullable=False)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    effect: Mapped[str] = mapped_column(String(8), nullable=False, default="deny")
    operation_scope: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    resource_scope: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    approval_required: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    approval_role: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    policy_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class AgentBinding(_ControlPlaneEntity, Base):
    __tablename__ = "agent_control_bindings"
    _enum_fields = {"status": BINDING_STATUSES}
    __table_args__ = (
        ForeignKeyConstraint(
            ["application_id", "tenant_id", "env"],
            ["agent_control_applications.application_id",
             "agent_control_applications.tenant_id",
             "agent_control_applications.env"], ondelete="CASCADE"),
        ForeignKeyConstraint(
            ["application_id", "capability_name", "capability_version",
             "tenant_id", "env"],
            ["agent_control_capabilities.application_id",
             "agent_control_capabilities.name",
             "agent_control_capabilities.version",
             "agent_control_capabilities.tenant_id",
             "agent_control_capabilities.env"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["data_source_id", "tenant_id", "env"],
            ["agent_control_data_sources.source_id",
             "agent_control_data_sources.tenant_id",
             "agent_control_data_sources.env"], ondelete="RESTRICT"),
        ForeignKeyConstraint(
            ["policy_id", "tenant_id", "env"],
            ["agent_control_access_policies.policy_id",
             "agent_control_access_policies.tenant_id",
             "agent_control_access_policies.env"], ondelete="RESTRICT"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_bindings_id_scope"),
        UniqueConstraint("binding_id", "tenant_id", "env",
                         name="uq_ac_bindings_identity_scope"),
        _nonempty("tenant_id", "ck_ac_bindings_tenant_required"),
        _nonempty("binding_id", "ck_ac_bindings_id_required"),
        _nonempty("application_id", "ck_ac_bindings_app_required"),
        _nonempty("capability_name", "ck_ac_bindings_capability_required"),
        _nonempty("data_source_id", "ck_ac_bindings_source_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_bindings_env"),
        _nonempty("version", "ck_ac_bindings_version"),
        _nonempty("capability_version", "ck_ac_bindings_capability_version"),
        CheckConstraint("status IN ('active','revoked','expired')",
                        name="ck_ac_bindings_status"),
        CheckConstraint("expires_at IS NOT NULL", name="ck_ac_bindings_expiry"),
        CheckConstraint(
            "revoked IS FALSE OR status = 'revoked'",
            name="ck_ac_bindings_revoked_status"),
        Index("ix_ac_bindings_tenant_env_status", "tenant_id", "env", "status"),
        Index("ix_ac_bindings_expiry", "tenant_id", "env", "expires_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    binding_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    application_id: Mapped[str] = mapped_column(String(128), nullable=False)
    capability_name: Mapped[str] = mapped_column(String(128), nullable=False)
    capability_version: Mapped[str] = mapped_column(String(64), nullable=False)
    data_source_id: Mapped[str] = mapped_column(String(128), nullable=False)
    policy_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    operation_scope: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    expires_at: Mapped[datetime] = mapped_column(_UTCInstant(), nullable=False)
    approval_ref: Mapped[str] = mapped_column(String(256), nullable=False, default="")
    revoked: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, default="active")
    lineage: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ControlPlaneAuditEvent(_ControlPlaneEntity, Base):
    """Append-only, tenant/environment-scoped control-plane audit receipt.

    The registry writes one row in the same transaction as each connector,
    data-source, or binding lifecycle mutation.  The row intentionally keeps
    metadata only: ``secret_ref_present`` records that a reference was used,
    while ``details`` is guarded against credential-shaped keys.  There is no
    foreign key to the mutable entity because revocation/deletion history must
    remain queryable after the entity is retired or removed.
    """

    __tablename__ = "agent_control_audit_events"
    _enum_fields = {}
    __table_args__ = (
        _nonempty("tenant_id", "ck_ac_audit_tenant_required"),
        _nonempty("action", "ck_ac_audit_action_required"),
        _nonempty("entity_type", "ck_ac_audit_entity_type_required"),
        _nonempty("entity_id", "ck_ac_audit_entity_id_required"),
        CheckConstraint("env IN ('sim','prod')", name="ck_ac_audit_env"),
        _nonempty("version", "ck_ac_audit_version_required"),
        UniqueConstraint("id", "tenant_id", "env",
                         name="uq_ac_audit_id_scope"),
        Index("ix_ac_audit_tenant_env_created", "tenant_id", "env", "created_at"),
        Index("ix_ac_audit_entity_scope", "tenant_id", "env", "entity_type", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    action: Mapped[str] = mapped_column(String(128), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(64), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(128), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[str] = mapped_column(String(64), nullable=False)
    actor_id: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False, default="")
    secret_ref_present: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    details: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


@event.listens_for(AgentBinding, "before_insert")
@event.listens_for(AgentBinding, "before_update")
def _binding_expiry_and_revocation_guard(_mapper: Any, _connection: Any,
                                         target: AgentBinding) -> None:
    if target.expires_at is None:
        raise ValueError("binding expires_at is required")
    if target.expires_at.tzinfo is None or target.expires_at.utcoffset() is None:
        raise ValueError("binding expires_at must include an explicit timezone")
    if target.revoked and target.status != "revoked":
        raise ValueError("revoked binding must have revoked status")


__all__ = [
    "ACCESS_MODES", "AccessPolicy", "AgentBinding", "Application",
    "BINDING_STATUSES", "CONTROL_ENVS", "CONTROL_STATUSES", "Capability",
    "Connector", "ControlPlaneAuditEvent", "DATA_ACCESS_MODES",
    "DATA_CLASSIFICATIONS", "DataSource",
    "POLICY_EFFECTS", "POLICY_STATUSES", "PROTOCOLS", "RISK_LEVELS",
]
