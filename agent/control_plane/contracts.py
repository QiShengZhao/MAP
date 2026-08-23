"""Versioned contracts for Agent application integration (phase 3J0).

These are the wire-level contracts, not database models.  The control plane
must be the sole authority for application/capability/connector/binding
metadata, so the contracts are intentionally strict:

* unknown fields fail at construction time (no silently ignored policy knobs);
* every top-level contract carries a version, tenant and environment;
* credentials are represented only by ``secret_ref``;
* write capabilities cannot omit risk, idempotency or approval semantics.

The models use Pydantic because they are also suitable for FastAPI request
and response DTOs.  Persistence models should live in a future
``agent_control`` database context and must not be imported by ERP/Admin.
"""
from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ContractValidationError(ValueError):
    """Raised when a cross-contract control-plane invariant is violated."""


ContractEnvironment = Literal["sim", "prod"]
AccessMode = Literal["read", "write"]
Protocol = Literal["http_api", "data_api", "kafka", "s3", "mcp"]
RiskLevel = Literal["low", "medium", "high", "critical"]


class _StrictContract(BaseModel):
    """Common wire-model policy.

    ``extra='forbid'`` is a security property here.  If a newer client sends
    an unknown policy field to an older Agent service, silently dropping it
    could turn a restricted binding into a broader one.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        validate_assignment=True,
    )


def _non_empty(value: str, field_name: str) -> str:
    if not value.strip():
        raise ValueError(f"{field_name} must not be empty")
    return value


def _validate_version(value: str) -> str:
    value = _non_empty(value, "version")
    if len(value) > 64 or any(ch.isspace() for ch in value):
        raise ValueError("version must be 1..64 non-whitespace characters")
    return value


def _validate_tenant(value: str) -> str:
    return _non_empty(value, "tenant_id")


def _reject_inline_credentials(values: Any) -> Any:
    """Reject credential-shaped fields before nested models are parsed.

    The allowlist deliberately does *not* reject schema property names such as
    ``password``: input/output schemas describe business payloads.  It only
    applies to connection/configuration objects, where a secret value must
    never be accepted under an alternative spelling.
    """

    if not isinstance(values, Mapping):
        return values
    forbidden = {
        "secret", "token", "password", "passwd", "api_key", "apikey",
        "access_key", "private_key", "client_secret", "credential",
        "credentials", "authorization", "bearer",
    }
    for key in values:
        normalized = str(key).strip().lower().replace("-", "_")
        if normalized in forbidden:
            raise ValueError(
                f"inline credential field {key!r} is forbidden; use secret_ref"
            )
    return values


def _validate_endpoint(value: str | None) -> str | None:
    if value is None:
        return None
    value = _non_empty(value, "endpoint")
    parsed = urlsplit(value)
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("endpoint must not embed a username or password")
    return value


def _validate_secret_ref(value: str | None) -> str | None:
    if value is None:
        return None
    value = _non_empty(value, "secret_ref")
    if len(value) > 256 or any(ch.isspace() for ch in value):
        raise ValueError("secret_ref must be an opaque non-whitespace reference")
    # A reference is metadata, not a secret payload.  Reject common raw token
    # forms while permitting vault://, aws-secrets://, secret://, etc.
    lowered = value.lower()
    if lowered.startswith(("bearer ", "sk-", "pk-", "token_", "password=")):
        raise ValueError("secret_ref looks like a credential value, not a reference")
    return value


class HealthSummary(_StrictContract):
    status: Literal["unknown", "healthy", "degraded", "unhealthy"] = "unknown"
    last_heartbeat_at: datetime | None = None
    message: str | None = Field(default=None, max_length=512)


class RetryPolicy(_StrictContract):
    max_attempts: int = Field(default=3, ge=1, le=10)
    backoff_ms: int = Field(default=100, ge=0, le=300_000)
    retryable_errors: tuple[str, ...] = ()

    @field_validator("retryable_errors")
    @classmethod
    def _error_names_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("retryable_errors entries must not be empty")
        return value


class CapabilityContract(_StrictContract):
    """One versioned capability an application exposes to Agent."""

    application_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    version: str
    tenant_id: str
    env: ContractEnvironment
    input_schema: dict[str, Any] = Field(default_factory=dict)
    output_schema: dict[str, Any] = Field(default_factory=dict)
    access: AccessMode
    operation_scope: tuple[str, ...] = Field(min_length=1)
    risk_level: RiskLevel
    approval_required: bool
    approval_role: str | None = Field(default=None, min_length=1, max_length=64)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)
    timeout_ms: int = Field(default=30_000, gt=0, le=3_600_000)
    metric_names: tuple[str, ...] = ()
    outcome_name: str | None = Field(default=None, min_length=1, max_length=128)

    _version = field_validator("version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)

    @field_validator("operation_scope")
    @classmethod
    def _scope_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("operation_scope entries must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("operation_scope entries must be unique")
        return value

    @model_validator(mode="after")
    def _write_semantics_are_explicit(self) -> "CapabilityContract":
        if self.access == "write" and not self.idempotency_key:
            raise ContractValidationError(
                "write capability requires an idempotency_key"
            )
        if self.approval_required and not self.approval_role:
            raise ContractValidationError(
                "approval_role is required when approval_required is true"
            )
        if not self.approval_required and self.approval_role is not None:
            raise ContractValidationError(
                "approval_role must be omitted when approval is not required"
            )
        if self.access == "write" and self.risk_level in {"high", "critical"}:
            if not self.approval_required:
                raise ContractValidationError(
                    "high/critical write capability requires approval_required=true"
                )
        return self


class ConnectorContract(_StrictContract):
    """A versioned protocol adapter; it contains no inline credential field."""

    connector_id: str = Field(min_length=1, max_length=128)
    version: str
    tenant_id: str
    env: ContractEnvironment
    protocol: Protocol
    endpoint: str | None = None
    secret_ref: str | None = None
    timeout_ms: int = Field(default=30_000, gt=0, le=3_600_000)
    retry: RetryPolicy = Field(default_factory=RetryPolicy)
    idempotency_supported: bool = True

    _version = field_validator("version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)
    _endpoint = field_validator("endpoint")(_validate_endpoint)
    _secret = field_validator("secret_ref")(_validate_secret_ref)

    @model_validator(mode="before")
    @classmethod
    def _credentials_are_never_accepted(cls, values: Any) -> Any:
        return _reject_inline_credentials(values)

    @model_validator(mode="after")
    def _protocol_requires_endpoint(self) -> "ConnectorContract":
        if self.protocol in {"http_api", "data_api", "kafka", "s3", "mcp"}:
            if not self.endpoint:
                raise ContractValidationError(
                    f"{self.protocol} connector requires endpoint"
                )
        return self


class DataSourceContract(_StrictContract):
    """Allowlisted data source metadata, never a database credential."""

    source_id: str = Field(min_length=1, max_length=128)
    version: str
    tenant_id: str
    env: ContractEnvironment
    protocol: Protocol
    endpoint: str | None = None
    schema_allowlist: tuple[str, ...] = ()
    table_allowlist: tuple[str, ...] = ()
    field_allowlist: tuple[str, ...] = ()
    data_classification: Literal["public", "internal", "confidential", "restricted"]
    freshness_sla_seconds: int = Field(default=0, ge=0)
    secret_ref: str | None = None
    access_mode: Literal["read_only", "read_write"] = "read_only"

    _version = field_validator("version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)
    _endpoint = field_validator("endpoint")(_validate_endpoint)
    _secret = field_validator("secret_ref")(_validate_secret_ref)

    @model_validator(mode="before")
    @classmethod
    def _credentials_are_never_accepted(cls, values: Any) -> Any:
        return _reject_inline_credentials(values)

    @field_validator("schema_allowlist", "table_allowlist", "field_allowlist")
    @classmethod
    def _allowlist_entries_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("allowlist entries must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("allowlist entries must be unique")
        return value

    @model_validator(mode="after")
    def _protocol_requires_endpoint(self) -> "DataSourceContract":
        if self.protocol in {"http_api", "data_api", "kafka", "s3", "mcp"}:
            if not self.endpoint:
                raise ContractValidationError(
                    f"{self.protocol} data source requires endpoint"
                )
        return self


class ApplicationManifest(_StrictContract):
    """Application registration payload owned by Agent Control Plane."""

    application_id: str = Field(min_length=1, max_length=128)
    name: str = Field(min_length=1, max_length=128)
    version: str
    contract_version: str
    tenant_id: str
    env: ContractEnvironment
    capabilities: tuple[CapabilityContract, ...] = Field(min_length=1)
    connector_packs: tuple[ConnectorContract, ...] = ()
    health: HealthSummary = Field(default_factory=HealthSummary)
    compatible_agent_versions: tuple[str, ...] = ()

    _version = field_validator("version", "contract_version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)

    @model_validator(mode="after")
    def _nested_context_and_names_are_consistent(self) -> "ApplicationManifest":
        names = [cap.name for cap in self.capabilities]
        if len(set(names)) != len(names):
            raise ContractValidationError("manifest capability names must be unique")
        connector_ids = [connector.connector_id for connector in self.connector_packs]
        if len(set(connector_ids)) != len(connector_ids):
            raise ContractValidationError("manifest connector ids must be unique")
        for item in (*self.capabilities, *self.connector_packs):
            if item.tenant_id != self.tenant_id or item.env != self.env:
                raise ContractValidationError(
                    "manifest and nested contracts must share tenant_id and env"
                )
        for capability in self.capabilities:
            if capability.application_id != self.application_id:
                raise ContractValidationError(
                    "manifest and capability must share application_id"
                )
        return self


class AgentBindingContract(_StrictContract):
    """A scoped, expiring capability-to-data-source authorization."""

    binding_id: str = Field(min_length=1, max_length=128)
    version: str
    tenant_id: str
    env: ContractEnvironment
    application_id: str = Field(min_length=1, max_length=128)
    capability_name: str = Field(min_length=1, max_length=128)
    capability_version: str
    data_source_id: str = Field(min_length=1, max_length=128)
    operation_scope: tuple[str, ...] = Field(min_length=1)
    expires_at: datetime
    approval_ref: str | None = Field(default=None, min_length=1, max_length=256)
    revoked: bool = False

    _version = field_validator("version", "capability_version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)

    @field_validator("operation_scope")
    @classmethod
    def _scope_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("operation_scope entries must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("operation_scope entries must be unique")
        return value

    @field_validator("expires_at")
    @classmethod
    def _expiry_must_be_timezone_aware(cls, value: datetime) -> datetime:
        if value.tzinfo is None or value.utcoffset() is None:
            raise ValueError("expires_at must include an explicit timezone")
        return value

    @model_validator(mode="after")
    def _revocation_and_expiry_are_valid(self) -> "AgentBindingContract":
        if self.revoked and self.expires_at > datetime.now(timezone.utc):
            # A revoked binding can retain its original future expiry for audit;
            # no error is raised.  This branch intentionally documents that
            # revocation is an independent, immediate state transition.
            return self
        return self


def assert_binding_allowed(
    capability: CapabilityContract,
    binding: AgentBindingContract,
    *,
    now: datetime | None = None,
    approval_ref: str | None = None,
) -> None:
    """Enforce the cross-object checks required immediately before a call.

    This helper is intentionally pure and persistence-agnostic.  A future
    connector runtime can call it after loading the binding and capability;
    revocation/expiry are checked on every call, so a revoke takes effect
    without waiting for a cache refresh.
    """

    if capability.tenant_id != binding.tenant_id:
        raise ContractValidationError("binding tenant_id does not match capability")
    if capability.env != binding.env:
        raise ContractValidationError("binding env does not match capability")
    if capability.application_id != binding.application_id:
        raise ContractValidationError("binding application_id does not match capability")
    if capability.name != binding.capability_name:
        raise ContractValidationError("binding capability does not match")
    if capability.version != binding.capability_version:
        raise ContractValidationError("binding capability version does not match")
    if not set(binding.operation_scope).issubset(set(capability.operation_scope)):
        raise ContractValidationError("binding operation scope exceeds capability scope")
    if binding.revoked:
        raise ContractValidationError("binding is revoked")
    current = now or datetime.now(timezone.utc)
    if binding.expires_at <= current:
        raise ContractValidationError("binding is expired")
    if capability.access == "write" and capability.approval_required:
        if not (approval_ref or binding.approval_ref):
            raise ContractValidationError(
                "approved write capability requires approval_ref"
            )
