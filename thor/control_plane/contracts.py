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
import re
from typing import Any, Literal
from urllib.parse import parse_qsl, urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator


class ContractValidationError(ValueError):
    """Raised when a cross-contract control-plane invariant is violated."""


ContractEnvironment = Literal["sim", "prod"]
AccessMode = Literal["read", "write"]
Protocol = Literal["http_api", "data_api", "kafka", "s3", "mcp"]
RiskLevel = Literal["low", "medium", "high", "critical"]

# This vocabulary is shared by the registration and runtime boundaries.  It
# deliberately describes the complete connector request identity; a policy
# with a partial selector set cannot be persisted and then silently fail at
# runtime.
ACCESS_POLICY_RESOURCE_FIELDS = (
    "connector_id", "data_source_id", "endpoint", "operation",
)
_ACCESS_POLICY_RESOURCE_FIELD_SET = frozenset(ACCESS_POLICY_RESOURCE_FIELDS)


def validate_access_policy_resource_scope(value: Any) -> tuple[str, ...]:
    """Validate the frozen ``field:fnmatch-pattern`` policy grammar.

    The function is intentionally pure so the registry contract and runtime
    receipt adapter cannot drift.  Patterns are evaluated with ``fnmatch`` at
    runtime; this boundary only defines their four required dimensions.
    """
    if not isinstance(value, (tuple, list)) or not value:
        raise ValueError("resource_scope must contain every resource selector")
    selectors: dict[str, str] = {}
    normalized: list[str] = []
    for entry in value:
        if not isinstance(entry, str) or not entry or entry != entry.strip():
            raise ValueError("resource_scope selector is invalid")
        field, separator, pattern = entry.partition(":")
        if (not separator or field not in _ACCESS_POLICY_RESOURCE_FIELD_SET
                or not pattern or pattern != pattern.strip() or field in selectors):
            raise ValueError("resource_scope selector is invalid")
        selectors[field] = pattern
        normalized.append(entry)
    if set(selectors) != _ACCESS_POLICY_RESOURCE_FIELD_SET:
        raise ValueError("resource_scope must contain every resource selector")
    return tuple(normalized)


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


_SENSITIVE_SECRET_KEY_MARKERS = (
    "token", "password", "passwd", "secret", "signature", "apikey",
    "accesskey", "privatekey", "clientsecret", "credential", "authorization",
    "bearer", "auth",
)
_TAGGED_SECRET_VALUE = re.compile(
    r"^(?:bearer|token|password|passwd|secret|api[_-]?key|credential|"
    r"authorization)\s*[:=]\s*.+$",
    re.IGNORECASE,
)
_LABELLED_SECRET_VALUE = re.compile(
    r"\b(?:bearer|token|password|passwd|secret|api[_-]?key|credential|"
    r"authorization)\s*[:=]\s*\S+",
    re.IGNORECASE,
)
_BEARER_VALUE = re.compile(r"\bbearer\s+\S+", re.IGNORECASE)


def _contains_inline_credential(value: str) -> bool:
    return bool(
        _LABELLED_SECRET_VALUE.search(value)
        or _BEARER_VALUE.search(value)
    )


_POLICY_SECRET_MARKERS = (
    "token", "password", "passwd", "secret", "credential", "authorization",
    "cookie", "apikey", "accesskey", "privatekey", "clientsecret", "bearer",
)
_POLICY_SENSITIVE_QUERY = frozenset({
    "token", "access_token", "refresh_token", "signature", "authorization",
    "password", "secret", "credential", "api_key", "apikey",
})


def _reject_policy_credentials(value: Any) -> Any:
    """Policy metadata is not a credential transport.

    Reject rather than redact: silently persisting a transformed policy would
    make its approval fingerprint ambiguous and could hide an operator error.
    Error text is stable and never includes the supplied value.
    """
    if isinstance(value, Mapping):
        for key, nested in value.items():
            compact = re.sub(r"[^a-z0-9]", "", str(key).lower())
            # ``secret_ref`` is an opaque locator and is intentionally allowed
            # in policy metadata; the registry never returns it in a view.
            if compact == "secretref":
                try:
                    validate_secret_ref(nested, required=True)
                except (TypeError, ValueError) as exc:
                    # Do not include the supplied locator in validation text.
                    raise ValueError("policy_json secret_ref must be a safe reference") from exc
            elif any(
                    marker in compact for marker in _POLICY_SECRET_MARKERS):
                raise ValueError("policy_json contains an inline credential field")
            else:
                _reject_policy_credentials(nested)
        return value
    if isinstance(value, (list, tuple)):
        for nested in value:
            _reject_policy_credentials(nested)
        return value
    if isinstance(value, str):
        if _contains_inline_credential(value):
            raise ValueError("policy_json contains an inline credential value")
        try:
            parsed = urlsplit(value)
            if parsed.username or parsed.password:
                raise ValueError("policy_json URL must not contain userinfo")
            def _sensitive_query_key(key: str) -> bool:
                compact_key = re.sub(r"[^a-z0-9]", "", key.lower())
                return any(marker in compact_key for marker in (
                    "token", "password", "secret", "credential", "authorization",
                    "bearer", "signature", "apikey", "accesskey", "privatekey",
                    "clientsecret", "cookie", "auth"))
            def _sensitive_query_pair(key: str, item: str) -> bool:
                return _sensitive_query_key(key) or _contains_inline_credential(item)
            if (any(_sensitive_query_pair(key, item)
                    for key, item in parse_qsl(parsed.query, keep_blank_values=True))
                    or any(_sensitive_query_pair(key, item)
                           for key, item in parse_qsl(
                               parsed.fragment, keep_blank_values=True))
                    or (_contains_inline_credential(parsed.fragment)
                        if parsed.fragment else False)):
                raise ValueError("policy_json URL contains credential query")
        except ValueError as exc:
            if str(exc).startswith("policy_json"):
                raise
        return value
    return value


def validate_secret_ref(value: str | None, *, required: bool = False) -> str | None:
    """Validate a secret *reference* without resolving or inspecting its secret.

    A reference is an opaque URI handle.  URL userinfo and sensitive query
    parameters are rejected because they turn otherwise reference-shaped
    strings into inline credentials (for example ``vault://x/y?token=...``).
    """
    if value is None:
        if required:
            raise ValueError("secret_ref is required")
        return None
    value = _non_empty(value, "secret_ref")
    if (len(value) > 256 or any(ch.isspace() for ch in value)
            or "://" not in value):
        raise ValueError("secret_ref must be an opaque URI reference")
    lowered = value.lower()
    if (lowered.startswith(("sk-", "pk-", "token_"))
            or ("://" not in value and _TAGGED_SECRET_VALUE.match(value))):
        raise ValueError("secret_ref looks like a credential value, not a reference")
    try:
        parsed = urlsplit(value)
    except ValueError as exc:
        raise ValueError("secret_ref must be a valid opaque URI reference") from exc
    if parsed.username is not None or parsed.password is not None:
        raise ValueError("secret_ref must not contain URL userinfo")
    def _sensitive_key(key: str) -> bool:
        normalized = key.strip().lower().replace("-", "").replace("_", "")
        return any(marker in normalized for marker in _SENSITIVE_SECRET_KEY_MARKERS)

    for key, item in parse_qsl(parsed.query, keep_blank_values=True):
        if _sensitive_key(key) or _contains_inline_credential(item):
            raise ValueError("secret_ref query contains an inline credential")
    if parsed.fragment and (
            _contains_inline_credential(parsed.fragment)
            or any(_sensitive_key(key) or _contains_inline_credential(item)
                   for key, item in parse_qsl(
                       parsed.fragment, keep_blank_values=True))):
        raise ValueError("secret_ref fragment contains an inline credential")
    return value


def _validate_secret_ref(value: str | None) -> str | None:
    return validate_secret_ref(value)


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


class AccessPolicyContract(_StrictContract):
    """Versioned, tenant/application-scoped access-policy metadata.

    This is registry authority only: persisting a policy does not implicitly
    wire it into the runtime authorization decision path.
    """

    policy_id: str = Field(min_length=1, max_length=128)
    application_id: str = Field(min_length=1, max_length=128)
    tenant_id: str
    env: ContractEnvironment
    version: str
    effect: Literal["allow", "deny"]
    operation_scope: tuple[str, ...] = Field(min_length=1)
    resource_scope: tuple[str, ...] = Field(min_length=1)
    approval_required: bool = False
    approval_role: str | None = Field(default=None, min_length=1, max_length=64)
    policy_json: dict[str, Any] = Field(default_factory=dict)

    _version = field_validator("version")(_validate_version)
    _tenant = field_validator("tenant_id")(_validate_tenant)

    _policy_json_safe = field_validator("policy_json", mode="before")(
        _reject_policy_credentials)

    @field_validator("operation_scope")
    @classmethod
    def _scope_entries_non_empty(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if any(not item.strip() for item in value):
            raise ValueError("policy scope entries must not be empty")
        if len(set(value)) != len(value):
            raise ValueError("policy scope entries must be unique")
        return value

    @field_validator("resource_scope")
    @classmethod
    def _resource_scope_uses_runtime_vocabulary(
            cls, value: tuple[str, ...]) -> tuple[str, ...]:
        return validate_access_policy_resource_scope(value)

    @model_validator(mode="after")
    def _approval_role_is_explicit(self) -> "AccessPolicyContract":
        if self.approval_required and not self.approval_role:
            raise ContractValidationError(
                "approval_role is required when approval_required is true")
        if not self.approval_required and self.approval_role is not None:
            raise ContractValidationError(
                "approval_role must be omitted when approval is not required")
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
