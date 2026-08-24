"""Pure control-plane authorization, redaction, and audit policy (3J4).

The policy layer is deliberately independent of the registry persistence
service.  Callers provide the declared capabilities and resource allowlists;
this module makes a fail-closed decision and emits secret-free structured
events.  It does not call connectors, commit transactions, or resolve
credentials.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from fnmatch import fnmatchcase
import re
from typing import Any, Callable, Iterable, Mapping

from agent.control_plane.contracts import CapabilityContract, ContractEnvironment


class PolicyError(ValueError):
    """Base policy failure."""


class PolicyDenied(PolicyError):
    """A known request is not authorized."""


class PolicyScopeError(PolicyDenied):
    """The actor cannot operate in the requested tenant/environment."""


class PolicyValidationError(PolicyError):
    """The policy request contains an unknown or malformed value."""


ROLES = frozenset({"platform_admin", "tenant_admin", "agent", "service"})
ACCESS = frozenset({"read", "write"})
RISK_LEVELS = ("low", "medium", "high", "critical")
EVENT_TYPES = frozenset({
    "config_change", "authorization", "revocation", "connection_test",
    "secret_rotation", "invocation_failure",
})
OUTCOMES = frozenset({"allowed", "denied", "success", "failure"})


def _known(value: Any, allowed: Iterable[str], field_name: str) -> str:
    if not isinstance(value, str) or value not in allowed:
        raise PolicyValidationError(f"unknown {field_name}: {value!r}")
    return value


def _scope(tenant_id: Any, env: Any) -> tuple[str, ContractEnvironment]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise PolicyValidationError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise PolicyValidationError(f"unknown env: {env!r}")
    return tenant_id.strip(), env


@dataclass(frozen=True)
class PolicyActor:
    """Caller identity and its bounded administrative scope.

    A platform administrator may have no tenant/env scope and operate on an
    explicitly named target.  A tenant administrator, agent, or service must
    carry both values and can only act inside that exact scope.
    """

    actor_id: str
    role: str
    tenant_id: str | None = None
    env: ContractEnvironment | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.actor_id, str) or not self.actor_id.strip():
            raise PolicyValidationError("actor_id is required")
        _known(self.role, ROLES, "role")
        if self.role == "platform_admin":
            if self.tenant_id is not None:
                if self.env is None:
                    raise PolicyValidationError(
                        "scoped platform actors require tenant_id and env")
                _scope(self.tenant_id, self.env)
            elif self.env is not None:
                _known(self.env, {"sim", "prod"}, "env")
            return
        if self.tenant_id is None or self.env is None:
            raise PolicyValidationError(
                "non-platform actors require tenant_id and env")
        _scope(self.tenant_id, self.env)


@dataclass(frozen=True)
class ResourceAllowlist:
    """Exact or ``*``-pattern allowlists for an external data source."""

    endpoints: tuple[str, ...] = ()
    schemas: tuple[str, ...] = ()
    tables: tuple[str, ...] = ()
    fields: tuple[str, ...] = ()

    @classmethod
    def from_data_source(cls, source: Any) -> "ResourceAllowlist":
        """Build policy lists from a validated DataSourceContract/view."""
        endpoint = getattr(source, "endpoint", None)
        return cls(
            endpoints=(endpoint,) if endpoint else (),
            schemas=tuple(getattr(source, "schema_allowlist", ()) or ()),
            tables=tuple(getattr(source, "table_allowlist", ()) or ()),
            fields=tuple(getattr(source, "field_allowlist", ()) or ()),
        )

    def __post_init__(self) -> None:
        for field_name in ("endpoints", "schemas", "tables", "fields"):
            values = getattr(self, field_name)
            if any(not isinstance(item, str) or not item.strip() for item in values):
                raise PolicyValidationError(f"{field_name} allowlist has an empty entry")
            if len(set(values)) != len(values):
                raise PolicyValidationError(f"{field_name} allowlist has duplicates")


@dataclass(frozen=True)
class ApprovalEvidence:
    """Verifiable approval metadata supplied by an approval authority.

    The policy never treats a caller-provided role string or boolean as an
    approval.  The reference, approver identity, scope, and granted state
    travel together and are checked against the capability declaration.
    """

    approval_ref: str
    approver_id: str
    role: str
    tenant_id: str
    env: ContractEnvironment
    granted: bool

    def __post_init__(self) -> None:
        for field_name in ("approval_ref", "approver_id"):
            value = getattr(self, field_name)
            if not isinstance(value, str) or not value.strip() or any(
                    char.isspace() for char in value):
                raise PolicyValidationError(f"{field_name} is required")
        _known(self.role, {"platform_admin", "tenant_admin"}, "approval role")
        _scope(self.tenant_id, self.env)
        if not isinstance(self.granted, bool):
            raise PolicyValidationError("approval granted must be boolean")


@dataclass(frozen=True)
class AuthorizationDecision:
    access: str
    allowed: bool
    reason: str
    tenant_id: str
    env: ContractEnvironment
    capability: str
    operation_scope: tuple[str, ...]
    audit_event: "PolicyEvent"


@dataclass(frozen=True)
class PolicyEvent:
    """Structured, recursively redacted audit/lineage event."""

    event_type: str
    action: str
    outcome: str
    actor_id: str
    tenant_id: str
    env: ContractEnvironment
    payload: Mapping[str, Any] = field(default_factory=dict)
    lineage: Mapping[str, Any] = field(default_factory=dict)


_SECRET_KEYS = frozenset({
    "secret_ref", "secret", "token", "password", "passwd", "api_key",
    "apikey", "access_key", "private_key", "client_secret", "credential",
    "credentials", "authorization", "bearer",
})


def _is_secret_key(key: Any) -> bool:
    normalized = str(key).strip().lower().replace("-", "_")
    compact = normalized.replace("_", "")
    if normalized in _SECRET_KEYS or compact in {
        item.replace("_", "") for item in _SECRET_KEYS
    }:
        return True
    return any(marker in compact for marker in (
        "secret", "token", "password", "credential", "authorization",
        "cookie", "apikey", "privatekey", "accesskey"))


_USERINFO = re.compile(r"([a-z][a-z0-9+.-]*://)([^\s/@]+)@", re.IGNORECASE)
_LABELLED_SECRET = re.compile(
    r"((?:token|password|secret|credential|authorization|cookie|"
    r"api[\s_-]*key|private[\s_-]*key|access[\s_-]*key)\s*[:=]\s*)"
    r"(\"[^\"]*\"|'[^']*'|[^\s,;}]+)", re.IGNORECASE)
_BEARER = re.compile(r"(bearer\s+)[^\s,;}]+", re.IGNORECASE)


def _redact_string(value: str) -> str:
    safe = _USERINFO.sub(r"\1[redacted]@", value)
    safe = _BEARER.sub(r"\1[redacted]", safe)
    return _LABELLED_SECRET.sub(r"\1[redacted]", safe)


def redact_event_payload(value: Any) -> Any:
    """Remove secret-bearing keys before trajectory/event persistence."""
    if isinstance(value, Mapping):
        return {
            str(key): redact_event_payload(nested)
            for key, nested in value.items()
            if not _is_secret_key(key)
        }
    if isinstance(value, (list, tuple, set)):
        return [redact_event_payload(item) for item in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


def _matches(value: str, allowlist: tuple[str, ...], field_name: str) -> None:
    if not allowlist:
        raise PolicyDenied(f"{field_name} is not allowlisted")
    if not any(fnmatchcase(value, pattern) for pattern in allowlist):
        raise PolicyDenied(f"{field_name} is not allowlisted")


class ControlPlanePolicy:
    """Fail-closed, tenant-scoped authorization and audit policy."""

    def __init__(
        self,
        capabilities: Iterable[CapabilityContract | Mapping[str, Any]] = (),
        *,
        audit_sink: Callable[[PolicyEvent], Any] | None = None,
    ) -> None:
        self._capabilities: dict[tuple[str, str, str, str], CapabilityContract] = {}
        self.events: list[PolicyEvent] = []
        self.audit_sink = audit_sink
        for capability in capabilities:
            self.declare_capability(capability)

    @staticmethod
    def _capability_key(capability: CapabilityContract) -> tuple[str, str, str, str]:
        return (capability.tenant_id, capability.env,
                capability.application_id, capability.name)

    def declare_capability(
        self, capability: CapabilityContract | Mapping[str, Any],
    ) -> CapabilityContract:
        try:
            parsed = capability if isinstance(capability, CapabilityContract) else CapabilityContract.model_validate(capability)
        except Exception as exc:
            raise PolicyValidationError("invalid capability declaration") from exc
        self._capabilities[self._capability_key(parsed)] = parsed
        return parsed

    @staticmethod
    def assert_scope(actor: PolicyActor, tenant_id: str, env: str) -> tuple[str, ContractEnvironment]:
        tenant_id, env = _scope(tenant_id, env)
        if actor.role == "platform_admin":
            if actor.tenant_id is not None and actor.tenant_id != tenant_id:
                raise PolicyScopeError("platform actor tenant scope mismatch")
            if actor.env is not None and actor.env != env:
                raise PolicyScopeError("platform actor environment mismatch")
            return tenant_id, env
        if actor.tenant_id != tenant_id or actor.env != env:
            raise PolicyScopeError("cross-tenant or cross-environment access denied")
        return tenant_id, env

    @staticmethod
    def assert_environment_transition(source_env: str, target_env: str) -> None:
        _scope("transition", source_env)
        _scope("transition", target_env)
        if source_env == "sim" and target_env == "prod":
            raise PolicyDenied("sim environment cannot be promoted to prod")

    def _event(
        self, event_type: str, action: str, outcome: str, actor: PolicyActor,
        tenant_id: str, env: ContractEnvironment, *,
        payload: Mapping[str, Any] | None = None,
        lineage: Mapping[str, Any] | None = None,
    ) -> PolicyEvent:
        _known(event_type, EVENT_TYPES, "event_type")
        _known(outcome, OUTCOMES, "outcome")
        self.assert_scope(actor, tenant_id, env)
        event = PolicyEvent(
            event_type=event_type, action=action, outcome=outcome,
            actor_id=actor.actor_id, tenant_id=tenant_id, env=env,
            payload=redact_event_payload(payload or {}),
            lineage=redact_event_payload(lineage or {}),
        )
        self.events.append(event)
        if self.audit_sink is not None:
            self.audit_sink(event)
        return event

    def authorize_capability(
        self, actor: PolicyActor, *, tenant_id: str, env: str,
        application_id: str, capability: str, operation_scope: Iterable[str],
        access: str = "read", risk_level: str | None = None,
        approval_required: bool = False,
        approval_evidence: ApprovalEvidence | None = None,
    ) -> AuthorizationDecision:
        tenant_id, env = self.assert_scope(actor, tenant_id, env)
        access = _known(access, ACCESS, "access")
        if isinstance(operation_scope, str):
            raise PolicyValidationError("operation_scope must be an iterable of scopes")
        requested_scope = tuple(operation_scope)
        if not requested_scope or any(not item.strip() for item in requested_scope):
            raise PolicyValidationError("operation_scope is required")
        if risk_level is not None:
            _known(risk_level, RISK_LEVELS, "risk_level")
        row = self._capabilities.get((tenant_id, env, application_id, capability))
        if row is None:
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "capability is not declared", access=access)
        if not set(requested_scope).issubset(set(row.operation_scope)):
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "requested operation scope is not allowlisted", access=access)
        if access == "write" and risk_level is None:
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "write risk level is required", access=access)
        if risk_level is not None and risk_level != row.risk_level:
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "requested risk level does not match declaration", access=access)
        if access == "write" and row.access != "write":
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "write access is not declared", access=access)
        if access == "read" and approval_required:
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "read access cannot carry write approval", access=access)
        if access == "write":
            if not row.approval_required:
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "write declaration is missing approval policy", access=access)
            if not approval_required or approval_evidence is None:
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "write approval evidence is required", access=access)
            if not approval_evidence.granted:
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "approval evidence is not granted", access=access)
            if (approval_evidence.tenant_id != tenant_id
                    or approval_evidence.env != env):
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "approval evidence scope does not match", access=access)
            required_role = row.approval_role
            if row.risk_level in {"high", "critical"} and not required_role:
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "high/critical write requires an approval role", access=access)
            if required_role and approval_evidence.role != required_role:
                return self._denied_decision(
                    actor, tenant_id, env, capability, requested_scope,
                    "approval role does not match capability policy", access=access)
        elif approval_evidence is not None:
            return self._denied_decision(
                actor, tenant_id, env, capability, requested_scope,
                "approval evidence is only valid for write access", access=access)
        event = self._event(
            "authorization", "capability.authorize", "allowed", actor,
            tenant_id, env,
            payload={"capability": capability, "access": access,
                     "operation_scope": requested_scope},
            lineage={"application_id": application_id, "version": row.version},
        )
        return AuthorizationDecision(
            access=access, allowed=True, reason="authorized", tenant_id=tenant_id, env=env,
            capability=capability, operation_scope=requested_scope,
            audit_event=event)

    def _denied_decision(
        self, actor: PolicyActor, tenant_id: str, env: ContractEnvironment,
        capability: str, operation_scope: tuple[str, ...], reason: str, *,
        access: str = "read",
    ) -> AuthorizationDecision:
        event = self._event(
            "authorization", "capability.authorize", "denied", actor,
            tenant_id, env,
            payload={"capability": capability, "reason": reason,
                     "operation_scope": operation_scope},
        )
        return AuthorizationDecision(
            access=access, allowed=False, reason=reason, tenant_id=tenant_id, env=env,
            capability=capability, operation_scope=operation_scope,
            audit_event=event)

    def authorize_data_source(
        self, actor: PolicyActor, *, tenant_id: str, env: str,
        endpoint: str, schema: str, table: str, field: str,
        allowlist: ResourceAllowlist, access_mode: str = "read_only",
        write_decision: AuthorizationDecision | None = None,
    ) -> PolicyEvent:
        tenant_id, env = self.assert_scope(actor, tenant_id, env)
        _known(access_mode, {"read_only", "read_write"}, "access_mode")
        _matches(endpoint, allowlist.endpoints, "endpoint")
        _matches(schema, allowlist.schemas, "schema")
        _matches(table, allowlist.tables, "table")
        _matches(field, allowlist.fields, "field")
        if access_mode == "read_write":
            if write_decision is None or not isinstance(write_decision, AuthorizationDecision):
                raise PolicyDenied("read_write requires an allowed write decision")
            if not write_decision.allowed or write_decision.access != "write":
                raise PolicyDenied("read_write requires an allowed write decision")
            if (write_decision.tenant_id != tenant_id
                    or write_decision.env != env):
                raise PolicyScopeError("write decision scope does not match data source")
        return self._event(
            "authorization", "datasource.access", "allowed", actor,
            tenant_id, env,
            payload={"endpoint": endpoint, "schema": schema,
                     "table": table, "field": field, "access_mode": access_mode},
        )

    def record_config_change(self, actor: PolicyActor, *, tenant_id: str, env: str, payload: Mapping[str, Any], lineage: Mapping[str, Any] | None = None) -> PolicyEvent:
        self._assert_governance_actor(actor)
        return self._event("config_change", "config.changed", "success", actor, tenant_id, env, payload=payload, lineage=lineage)

    def record_revocation(self, actor: PolicyActor, *, tenant_id: str, env: str, entity_id: str, reason: str = "") -> PolicyEvent:
        self._assert_governance_actor(actor)
        return self._event("revocation", "entity.revoked", "success", actor, tenant_id, env, payload={"entity_id": entity_id, "reason": reason})

    def record_connection_test(self, actor: PolicyActor, *, tenant_id: str, env: str, connector_id: str, success: bool) -> PolicyEvent:
        if actor.role == "agent":
            raise PolicyDenied("agents cannot test connections")
        return self._event("connection_test", "connector.test", "success" if success else "failure", actor, tenant_id, env, payload={"connector_id": connector_id})

    def record_secret_rotation(self, actor: PolicyActor, *, tenant_id: str, env: str, entity_id: str, version: str) -> PolicyEvent:
        self._assert_governance_actor(actor)
        return self._event("secret_rotation", "secret.rotated", "success", actor, tenant_id, env, payload={"entity_id": entity_id, "version": version})

    def record_invocation_failure(self, actor: PolicyActor, *, tenant_id: str, env: str, capability: str, error_code: str) -> PolicyEvent:
        return self._event("invocation_failure", "capability.failed", "failure", actor, tenant_id, env, payload={"capability": capability, "error_code": error_code})

    @staticmethod
    def _assert_governance_actor(actor: PolicyActor) -> None:
        if actor.role not in {"platform_admin", "tenant_admin"}:
            raise PolicyDenied("governance action requires an administrator")


__all__ = [
    "ApprovalEvidence", "AuthorizationDecision", "ControlPlanePolicy", "OUTCOMES", "PolicyActor",
    "PolicyDenied", "PolicyError", "PolicyEvent", "PolicyScopeError",
    "PolicyValidationError", "ResourceAllowlist", "redact_event_payload",
]
