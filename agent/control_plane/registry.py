"""Application and DataSource registry services (3J1/3J2).

This module is the persistence-facing service layer for the control-plane
contracts.  It deliberately does not expose FastAPI routes or execute a
connector.  Callers own the transaction: methods only flush the supplied
session and return secret-free views plus in-memory audit events.
"""
from __future__ import annotations

import hashlib
import ipaddress
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable, Mapping, Sequence
from urllib.parse import parse_qsl, urlsplit

from sqlalchemy import select

from agent.control_plane.contracts import (
    AgentBindingContract, ApplicationManifest, CapabilityContract,
    AccessPolicyContract, ConnectorContract, DataSourceContract,
    validate_secret_ref,
)
from agent.control_plane.policy import redact_event_payload
from agent.domain.agent_control_models import (
    AccessPolicy, AgentBinding, Application, Capability, Connector,
    ControlPlaneAuditEvent, DataSource,
)


class RegistryError(ValueError):
    """Base control-plane registry error."""


class RegistryScopeError(RegistryError):
    """A request or referenced entity crosses tenant/environment scope."""


class RegistryValidationError(RegistryError):
    """Registry input is valid wire data but not admissible for persistence."""


class RegistryIdempotencyConflict(RegistryValidationError):
    """A persisted idempotency slot was reused for a different mutation."""


class RegistryCompatibilityError(RegistryValidationError):
    """A version or identity compatibility transition is not permitted."""


class RegistryEndpointError(RegistryValidationError):
    """An endpoint is unsafe, non-allowlisted, or points at a private target."""


@dataclass(frozen=True)
class RegistryAuditEvent:
    action: str
    entity_type: str
    entity_id: str
    tenant_id: str
    env: str
    version: str
    actor_id: str = ""
    idempotency_key: str = ""
    secret_ref_present: bool = False
    details: Mapping[str, Any] = field(default_factory=dict)
    occurred_at: datetime | None = None


@dataclass(frozen=True)
class CapabilityView:
    id: str
    application_id: str
    name: str
    version: str
    tenant_id: str
    env: str
    access: str
    operation_scope: tuple[str, ...]
    risk_level: str
    approval_required: bool
    status: str


@dataclass(frozen=True)
class ConnectorView:
    id: str
    connector_id: str
    version: str
    tenant_id: str
    env: str
    protocol: str
    endpoint: str
    status: str


@dataclass(frozen=True)
class ApplicationView:
    id: str
    application_id: str
    name: str
    version: str
    contract_version: str
    tenant_id: str
    env: str
    status: str
    health_status: str
    capabilities: tuple[CapabilityView, ...]
    connectors: tuple[ConnectorView, ...]


@dataclass(frozen=True)
class DataSourceView:
    id: str
    source_id: str
    version: str
    tenant_id: str
    env: str
    protocol: str
    endpoint: str
    schema_allowlist: tuple[str, ...]
    table_allowlist: tuple[str, ...]
    field_allowlist: tuple[str, ...]
    data_classification: str
    access_mode: str
    status: str


@dataclass(frozen=True)
class BindingView:
    id: str
    binding_id: str
    version: str
    tenant_id: str
    env: str
    application_id: str
    capability_name: str
    capability_version: str
    data_source_id: str
    operation_scope: tuple[str, ...]
    expires_at: datetime
    approval_ref_present: bool
    revoked: bool
    status: str


@dataclass(frozen=True)
class AccessPolicyView:
    id: str
    policy_id: str
    application_id: str
    tenant_id: str
    env: str
    version: str
    effect: str
    operation_scope: tuple[str, ...]
    resource_scope: tuple[str, ...]
    approval_required: bool
    approval_role: str
    status: str


_SQL_TEXT = re.compile(
    r"(?:\bselect\b|\binsert\b|\bupdate\b|\bdelete\b|\bdrop\b|"
    r"\btruncate\b|\balter\b|\bunion\b|;|--)", re.IGNORECASE)
_PRIVATE_HOSTNAMES = frozenset({
    "localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback",
})
_PRIVATE_SUFFIXES = (".local", ".internal", ".intranet", ".lan", ".corp")
_SCHEME_ALLOWLIST = {
    "http_api": frozenset({"http", "https"}),
    "data_api": frozenset({"https"}),
    "mcp": frozenset({"https"}),
    "kafka": frozenset({"kafka", "kafka+ssl"}),
    "s3": frozenset({"s3"}),
}


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise RegistryScopeError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise RegistryScopeError(f"unsupported env: {env!r}")
    return tenant_id.strip(), env


def _assert_entity_scope(entity: Any, tenant_id: str, env: str) -> None:
    if getattr(entity, "tenant_id", None) != tenant_id or getattr(entity, "env", None) != env:
        raise RegistryScopeError("entity tenant_id/env does not match request")


def _version_key(version: str) -> tuple[Any, ...]:
    """Compare semantic-ish versions without adding a packaging dependency."""
    pieces = re.findall(r"\d+|\D+", version)
    return tuple(int(item) if item.isdigit() else item for item in pieces)


def _bump_version(version: str) -> str:
    """Rotation is a semver patch transition, never an ad-hoc suffix."""
    match = re.fullmatch(r"(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", version)
    if match is None:
        raise RegistryCompatibilityError(
            "data source secret rotation requires a semantic version")
    major, minor, patch = (int(item) for item in match.groups())
    return f"{major}.{minor}.{patch + 1}"


def _fingerprint(value: Any) -> str:
    if hasattr(value, "model_dump"):
        value = value.model_dump(mode="json")
    body = json.dumps(value, sort_keys=True, ensure_ascii=False,
                      separators=(",", ":"), default=str)
    return hashlib.sha256(body.encode()).hexdigest()


def _redact(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _redact(nested)
            for key, nested in value.items()
            if str(key).strip().lower().replace("-", "_") != "secret_ref"
        }
    if isinstance(value, (list, tuple)):
        return [_redact(item) for item in value]
    return value


def _audit_details(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Return recursively secret-free details for memory and durable audit."""
    if value is None:
        return {}
    redacted = redact_event_payload(value)
    return dict(redacted) if isinstance(redacted, Mapping) else {}


def _endpoint_policy(protocol: str, endpoint: str) -> str:
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise RegistryEndpointError("endpoint is required")
    if _SQL_TEXT.search(endpoint):
        raise RegistryEndpointError("endpoint contains SQL or command text")
    try:
        parsed = urlsplit(endpoint.strip())
    except ValueError as exc:
        raise RegistryEndpointError("endpoint is malformed") from exc
    if parsed.scheme not in _SCHEME_ALLOWLIST.get(protocol, frozenset()):
        raise RegistryEndpointError(
            f"endpoint scheme is not allowed for protocol {protocol!r}")
    if parsed.username or parsed.password:
        raise RegistryEndpointError("endpoint must not contain URL userinfo")
    if parsed.fragment:
        raise RegistryEndpointError("endpoint fragments are not allowed")
    sensitive_query_markers = (
        "token", "password", "secret", "credential", "authorization",
        "bearer", "signature", "apikey", "accesskey", "privatekey",
        "clientsecret", "cookie", "auth",
    )
    if any(
            any(marker in re.sub(r"[^a-z0-9]", "", key.lower())
                for marker in sensitive_query_markers)
            or re.search(
                r"(?i)\b(?:bearer|token|password|secret|api[_-]?key|"
                r"credential|authorization)\s*[:= ]\s*\S+", value)
            for key, value in parse_qsl(parsed.query, keep_blank_values=True)):
        raise RegistryEndpointError("endpoint query must not contain credentials")
    try:
        hostname = (parsed.hostname or "").lower().rstrip(".")
    except ValueError as exc:
        raise RegistryEndpointError("endpoint hostname is malformed") from exc
    if not hostname:
        raise RegistryEndpointError("endpoint hostname is required")
    if hostname in _PRIVATE_HOSTNAMES or hostname.endswith(_PRIVATE_SUFFIXES):
        raise RegistryEndpointError("private or loopback endpoint is forbidden")
    try:
        address = ipaddress.ip_address(hostname)
    except ValueError:
        address = None
    if address is not None and (
            address.is_private or address.is_loopback or address.is_link_local
            or address.is_reserved or address.is_multicast or address.is_unspecified):
        raise RegistryEndpointError("private or loopback endpoint is forbidden")
    if protocol in {"http_api", "data_api", "mcp"} and "." not in hostname:
        raise RegistryEndpointError("endpoint hostname must be an explicit public host")
    return endpoint.strip()


def _allowlist(values: Iterable[str], field_name: str) -> tuple[str, ...]:
    result = tuple(values)
    if any(not isinstance(item, str) or not item.strip() for item in result):
        raise RegistryValidationError(f"{field_name} allowlist entries must not be empty")
    if len(set(result)) != len(result):
        raise RegistryValidationError(f"{field_name} allowlist entries must be unique")
    return result


def _safe_secret_ref(secret_ref: Any) -> str:
    """Accept only opaque, reference-shaped secret handles.

    The service never resolves a secret.  The extra checks here protect the
    rotation path, which does not otherwise pass through the Pydantic
    ``ConnectorContract``/``DataSourceContract`` validators.
    """
    try:
        value = validate_secret_ref(secret_ref, required=True)
    except (TypeError, ValueError) as exc:
        # Do not include the rejected value in a registry error or audit event.
        raise RegistryValidationError(str(exc)) from exc
    assert value is not None
    return value


def _capability_view(row: Capability) -> CapabilityView:
    return CapabilityView(
        id=row.id, application_id=row.application_id, name=row.name,
        version=row.version, tenant_id=row.tenant_id, env=row.env,
        access=row.access, operation_scope=tuple(row.operation_scope or ()),
        risk_level=row.risk_level, approval_required=row.approval_required,
        status=row.status)


def _connector_view(row: Connector) -> ConnectorView:
    return ConnectorView(
        id=row.id, connector_id=row.connector_id, version=row.version,
        tenant_id=row.tenant_id, env=row.env, protocol=row.protocol,
        endpoint=row.endpoint, status=row.status)


def _source_view(row: DataSource) -> DataSourceView:
    return DataSourceView(
        id=row.id, source_id=row.source_id, version=row.version,
        tenant_id=row.tenant_id, env=row.env, protocol=row.protocol,
        endpoint=row.endpoint, schema_allowlist=tuple(row.schema_allowlist or ()),
        table_allowlist=tuple(row.table_allowlist or ()),
        field_allowlist=tuple(row.field_allowlist or ()),
        data_classification=row.data_classification,
        access_mode=row.access_mode, status=row.status)


def _binding_view(row: AgentBinding) -> BindingView:
    return BindingView(
        id=row.id, binding_id=row.binding_id, version=row.version,
        tenant_id=row.tenant_id, env=row.env, application_id=row.application_id,
        capability_name=row.capability_name,
        capability_version=row.capability_version,
        data_source_id=row.data_source_id,
        operation_scope=tuple(row.operation_scope or ()),
        expires_at=(row.expires_at if row.expires_at.tzinfo is not None
                    else row.expires_at.replace(tzinfo=timezone.utc)),
        approval_ref_present=bool(row.approval_ref), revoked=bool(row.revoked),
        status=row.status)


def _access_policy_view(row: AccessPolicy) -> AccessPolicyView:
    return AccessPolicyView(
        id=row.id, policy_id=row.policy_id, application_id=row.application_id,
        tenant_id=row.tenant_id, env=row.env, version=row.version,
        effect=row.effect, operation_scope=tuple(row.operation_scope or ()),
        resource_scope=tuple(row.resource_scope or ()),
        approval_required=bool(row.approval_required),
        approval_role=row.approval_role or "", status=row.status)


def _audit_event_view(row: ControlPlaneAuditEvent) -> RegistryAuditEvent:
    occurred_at = row.created_at
    if occurred_at is not None and (
            occurred_at.tzinfo is None or occurred_at.utcoffset() is None):
        occurred_at = occurred_at.replace(tzinfo=timezone.utc)
    return RegistryAuditEvent(
        action=row.action, entity_type=row.entity_type, entity_id=row.entity_id,
        tenant_id=row.tenant_id, env=row.env, version=row.version,
        actor_id=row.actor_id or "", idempotency_key=row.idempotency_key or "",
        secret_ref_present=bool(row.secret_ref_present),
        details=_audit_details(row.details), occurred_at=occurred_at)


def _idempotency_fingerprints(row: Any) -> dict[str, str]:
    lineage = row.lineage if isinstance(row.lineage, Mapping) else {}
    values = lineage.get("idempotency_fingerprints", {})
    return dict(values) if isinstance(values, Mapping) else {}


def _with_idempotency(row: Any, *, fingerprint: str, idempotency_key: str) -> bool:
    """Bind a key to a fingerprint; return True for an exact replay."""
    if not idempotency_key:
        return False
    values = _idempotency_fingerprints(row)
    prior = values.get(idempotency_key)
    if prior is not None and prior != fingerprint:
        raise RegistryIdempotencyConflict("idempotency key conflicts with entity payload")
    if prior == fingerprint:
        return True
    values[idempotency_key] = fingerprint
    lineage = dict(row.lineage or {})
    lineage["idempotency_fingerprints"] = values
    row.lineage = lineage
    return False


def _check_idempotency(row: Any, *, fingerprint: str, idempotency_key: str) -> None:
    """Validate a key before any entity field is mutated."""
    if not idempotency_key:
        return
    prior = _idempotency_fingerprints(row).get(idempotency_key)
    if prior is not None and prior != fingerprint:
        raise RegistryIdempotencyConflict("idempotency key conflicts with entity payload")


def _is_expired(value: datetime) -> bool:
    if value.tzinfo is None or value.utcoffset() is None:
        value = value.replace(tzinfo=timezone.utc)
    return value <= datetime.now(timezone.utc)


def _ensure_expiry_timezone(row: AgentBinding) -> None:
    if row.expires_at.tzinfo is None or row.expires_at.utcoffset() is None:
        row.expires_at = row.expires_at.replace(tzinfo=timezone.utc)


class ControlPlaneRegistry:
    """Tenant-scoped application/capability/data-source registry."""

    def __init__(self, session: Any, *, audit_sink: Callable[[RegistryAuditEvent], Any] | None = None):
        if session is None or not callable(getattr(session, "flush", None)):
            raise RegistryValidationError("an ORM session is required")
        self.session = session
        self.audit_sink = audit_sink
        self.audit_events: list[RegistryAuditEvent] = []

    async def list_audit_events(
        self, *, tenant_id: str, env: str, entity_type: str | None = None,
        entity_id: str | None = None, action: str | None = None,
        limit: int = 500,
    ) -> tuple[RegistryAuditEvent, ...]:
        """Read durable audit receipts in exactly one tenant/environment.

        The scope predicates are mandatory and applied before optional
        filters.  This is a read-only query of the control-plane authority;
        it never falls back to the process-local ``audit_events`` list.
        """
        tenant_id, env = _scope(tenant_id, env)
        if (isinstance(limit, bool) or not isinstance(limit, int)
                or not 1 <= limit <= 1_000):
            raise RegistryValidationError("audit limit must be between 1 and 1000")
        statement = select(ControlPlaneAuditEvent).where(
            ControlPlaneAuditEvent.tenant_id == tenant_id,
            ControlPlaneAuditEvent.env == env,
        )
        if entity_type is not None:
            if not isinstance(entity_type, str) or not entity_type.strip():
                raise RegistryValidationError("audit entity_type is invalid")
            statement = statement.where(
                ControlPlaneAuditEvent.entity_type == entity_type.strip())
        if entity_id is not None:
            if not isinstance(entity_id, str) or not entity_id.strip():
                raise RegistryValidationError("audit entity_id is invalid")
            statement = statement.where(
                ControlPlaneAuditEvent.entity_id == entity_id.strip())
        if action is not None:
            if not isinstance(action, str) or not action.strip():
                raise RegistryValidationError("audit action is invalid")
            statement = statement.where(ControlPlaneAuditEvent.action == action.strip())
        statement = statement.order_by(
            ControlPlaneAuditEvent.created_at.desc(),
            ControlPlaneAuditEvent.id.desc()).limit(limit)
        rows = (await self.session.scalars(statement)).all()
        return tuple(_audit_event_view(row) for row in rows)

    async def query_audit_events(self, **kwargs: Any) -> tuple[RegistryAuditEvent, ...]:
        """Compatibility alias for callers naming this operation a query."""
        return await self.list_audit_events(**kwargs)

    def _emit(self, *, action: str, entity_type: str, entity_id: str,
              tenant_id: str, env: str, version: str, actor_id: str = "",
              idempotency_key: str = "", secret_ref_present: bool = False,
              details: Mapping[str, Any] | None = None) -> RegistryAuditEvent:
        safe_details = _audit_details(details)
        occurred_at = datetime.now(timezone.utc)
        event = RegistryAuditEvent(
            action=action, entity_type=entity_type, entity_id=entity_id,
            tenant_id=tenant_id, env=env, version=version,
            actor_id=actor_id, idempotency_key=idempotency_key,
            secret_ref_present=secret_ref_present,
            details=safe_details, occurred_at=occurred_at)
        self.audit_events.append(event)
        # The audit receipt is part of the caller-owned transaction.  A
        # commit therefore makes the lifecycle mutation and its receipt
        # durable together, while rollback removes both.  Only the presence
        # of a secret_ref is recorded; no secret material or reference value
        # is persisted in the receipt details.
        self.session.add(ControlPlaneAuditEvent(
            action=action, entity_type=entity_type, entity_id=entity_id,
            tenant_id=tenant_id, env=env, version=version,
            actor_id=actor_id, idempotency_key=idempotency_key,
            secret_ref_present=secret_ref_present, details=safe_details,
            created_at=occurred_at))
        if self.audit_sink is not None:
            self.audit_sink(event)
        return event

    async def _application(self, application_id: str, tenant_id: str, env: str) -> Application | None:
        return await self.session.scalar(select(Application).where(
            Application.application_id == application_id,
            Application.tenant_id == tenant_id, Application.env == env))

    async def register_application(
        self, manifest: ApplicationManifest | Mapping[str, Any], *,
        actor_id: str = "", idempotency_key: str = "",
        agent_version: str | None = None,
        tenant_id: str | None = None, env: str | None = None,
    ) -> ApplicationView:
        if not isinstance(manifest, ApplicationManifest):
            try:
                manifest = ApplicationManifest.model_validate(manifest)
            except Exception as exc:
                raise RegistryValidationError("invalid application manifest") from exc
        requested_tenant = manifest.tenant_id if tenant_id is None else tenant_id
        requested_env = manifest.env if env is None else env
        tenant_id, env = _scope(requested_tenant, requested_env)
        _assert_entity_scope(manifest, tenant_id, env)
        if agent_version and manifest.compatible_agent_versions and agent_version not in manifest.compatible_agent_versions:
            raise RegistryCompatibilityError("agent version is not compatible with manifest")
        # Validate every connector before creating/updating the application
        # row.  A malformed manifest must not leave a partially flushed
        # application that only becomes invalid when its connector pack is
        # upserted later in this method.
        for connector in manifest.connector_packs:
            _endpoint_policy(connector.protocol, connector.endpoint or "")
            _safe_secret_ref(connector.secret_ref)
        fingerprint = _fingerprint(manifest)
        row = await self._application(manifest.application_id, tenant_id, env)
        if row is not None:
            _check_idempotency(row, fingerprint=fingerprint,
                               idempotency_key=idempotency_key)
            if (idempotency_key and
                    _idempotency_fingerprints(row).get(idempotency_key) == fingerprint):
                return await self._application_view(row)
        action = "application.registered"
        if row is None:
            row = Application(
                application_id=manifest.application_id, name=manifest.name,
                version=manifest.version, contract_version=manifest.contract_version,
                tenant_id=tenant_id, env=env, status="active",
                manifest_json=_redact(manifest.model_dump(mode="json")),
                lineage={"manifest_fingerprint": fingerprint,
                         "idempotency_fingerprints": {}})
            self.session.add(row)
            await self.session.flush()
        else:
            prior_fingerprint = (row.lineage or {}).get("manifest_fingerprint")
            if _version_key(manifest.version) < _version_key(row.version):
                raise RegistryCompatibilityError("application version is older than registered version")
            if manifest.version == row.version:
                if prior_fingerprint != fingerprint:
                    raise RegistryValidationError("same application version has different manifest")
                action = "application.registration_replay"
            else:
                row.name = manifest.name
                row.version = manifest.version
                row.contract_version = manifest.contract_version
                row.status = "active"
                row.manifest_json = _redact(manifest.model_dump(mode="json"))
                row.lineage = {
                    **dict(row.lineage or {}),
                    "manifest_fingerprint": fingerprint,
                }
                await self.session.flush()
                action = "application.updated"

        for capability in manifest.capabilities:
            await self._upsert_capability(capability, tenant_id, env, actor_id)
        for connector in manifest.connector_packs:
            await self._upsert_connector(connector, tenant_id, env, actor_id)
        _with_idempotency(row, fingerprint=fingerprint,
                          idempotency_key=idempotency_key)
        await self.session.flush()
        self._emit(action=action, entity_type="Application", entity_id=row.application_id,
                   tenant_id=tenant_id, env=env, version=row.version,
                   actor_id=actor_id, idempotency_key=idempotency_key,
                   details={"capability_count": len(manifest.capabilities),
                            "connector_count": len(manifest.connector_packs)})
        return await self._application_view(row)

    async def _upsert_capability(self, contract: CapabilityContract,
                                 tenant_id: str, env: str, actor_id: str) -> Capability:
        _assert_entity_scope(contract, tenant_id, env)
        row = await self.session.scalar(select(Capability).where(
            Capability.application_id == contract.application_id,
            Capability.name == contract.name, Capability.tenant_id == tenant_id,
            Capability.env == env))
        payload = {
            "version": contract.version, "access": contract.access,
            "operation_scope": list(contract.operation_scope),
            "risk_level": contract.risk_level,
            "approval_required": contract.approval_required,
            "approval_role": contract.approval_role or "",
            "idempotency_key": contract.idempotency_key or "",
            "input_schema": _redact(contract.input_schema),
            "output_schema": _redact(contract.output_schema),
            "timeout_ms": contract.timeout_ms, "status": "active",
        }
        if row is None:
            row = Capability(application_id=contract.application_id,
                             name=contract.name, tenant_id=tenant_id, env=env,
                             lineage={"registered_by": actor_id}, **payload)
            self.session.add(row)
        elif _version_key(contract.version) < _version_key(row.version):
            raise RegistryCompatibilityError("capability version is older than registered version")
        else:
            for key, value in payload.items():
                setattr(row, key, value)
        return row

    async def _upsert_connector(self, contract: ConnectorContract,
                                tenant_id: str, env: str, actor_id: str) -> Connector:
        _assert_entity_scope(contract, tenant_id, env)
        endpoint = _endpoint_policy(contract.protocol, contract.endpoint or "")
        # Application manifests use the same connector authority as direct
        # connector registration.  Never let a manifest silently create an
        # executable connector with an empty or inline credential reference.
        secret_ref = _safe_secret_ref(contract.secret_ref)
        fingerprint = _fingerprint(contract)
        row = await self.session.scalar(select(Connector).where(
            Connector.connector_id == contract.connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env))
        payload = {
            "version": contract.version, "protocol": contract.protocol,
            "endpoint": endpoint, "secret_ref": secret_ref,
            "retry_policy": contract.retry.model_dump(mode="json"),
            "status": "active",
        }
        if row is None:
            row = Connector(connector_id=contract.connector_id,
                            tenant_id=tenant_id, env=env,
                            config={}, lineage={"connector_fingerprint": fingerprint,
                                                "registered_by": actor_id}, **payload)
            self.session.add(row)
        elif _version_key(contract.version) < _version_key(row.version):
            raise RegistryCompatibilityError("connector version is older than registered version")
        elif row.status != "active":
            raise RegistryValidationError("revoked connector cannot be reactivated")
        elif contract.version == row.version:
            prior = (row.lineage or {}).get("connector_fingerprint")
            if prior is not None and prior != fingerprint:
                raise RegistryValidationError("same connector version has different contract")
            if prior is None:
                row.lineage = {**dict(row.lineage or {}),
                               "connector_fingerprint": fingerprint}
        else:
            for key, value in payload.items():
                setattr(row, key, value)
            row.lineage = {"connector_fingerprint": fingerprint,
                           "registered_by": actor_id}
        return row

    async def _application_view(self, row: Application) -> ApplicationView:
        capabilities = (await self.session.scalars(select(Capability).where(
            Capability.application_id == row.application_id,
            Capability.tenant_id == row.tenant_id, Capability.env == row.env,
            Capability.status == "active").order_by(Capability.name))).all()
        connectors = (await self.session.scalars(select(Connector).where(
            Connector.tenant_id == row.tenant_id, Connector.env == row.env,
            Connector.status == "active").order_by(Connector.connector_id))).all()
        manifest_connectors = {
            item.get("connector_id") for item in (row.manifest_json or {}).get(
                "connector_packs", ()) if isinstance(item, Mapping)
        }
        health = (row.manifest_json or {}).get("health") or {}
        return ApplicationView(
            id=row.id, application_id=row.application_id, name=row.name,
            version=row.version, contract_version=row.contract_version,
            tenant_id=row.tenant_id, env=row.env, status=row.status,
            health_status=str(health.get("status", "unknown")),
            capabilities=tuple(_capability_view(item) for item in capabilities),
            connectors=tuple(_connector_view(item) for item in connectors
                             if item.connector_id in manifest_connectors))

    async def get_application(self, application_id: str, *, tenant_id: str,
                              env: str) -> ApplicationView:
        """Return one application view within the exact tenant/environment."""
        tenant_id, env = _scope(tenant_id, env)
        row = await self._application(application_id, tenant_id, env)
        if row is None:
            raise RegistryValidationError("application is not registered in tenant/env")
        return await self._application_view(row)

    async def list_applications(self, *, tenant_id: str,
                                env: str) -> tuple[ApplicationView, ...]:
        """List applications without crossing tenant or environment scope."""
        tenant_id, env = _scope(tenant_id, env)
        rows = (await self.session.scalars(select(Application).where(
            Application.tenant_id == tenant_id,
            Application.env == env,
        ).order_by(Application.application_id))).all()
        views = []
        for row in rows:
            views.append(await self._application_view(row))
        return tuple(views)

    async def retire_application(self, application_id: str, *, tenant_id: str,
                                 env: str, actor_id: str = "") -> ApplicationView:
        tenant_id, env = _scope(tenant_id, env)
        row = await self._application(application_id, tenant_id, env)
        if row is None:
            raise RegistryValidationError("application is not registered")
        row.status = "retired"
        await self.session.flush()
        self._emit(action="application.retired", entity_type="Application",
                   entity_id=application_id, tenant_id=tenant_id, env=env,
                   version=row.version, actor_id=actor_id)
        return await self._application_view(row)

    async def discover_capabilities(
        self, *, tenant_id: str, env: str, application_id: str,
        operation_scope: str | None = None,
    ) -> tuple[CapabilityView, ...]:
        tenant_id, env = _scope(tenant_id, env)
        app = await self._application(application_id, tenant_id, env)
        if app is None or app.status != "active":
            raise RegistryValidationError("application is not active")
        health = (app.manifest_json or {}).get("health") or {}
        if health.get("status") == "unhealthy":
            raise RegistryValidationError("application health is unhealthy")
        rows = (await self.session.scalars(select(Capability).where(
            Capability.application_id == application_id,
            Capability.tenant_id == tenant_id, Capability.env == env,
            Capability.status == "active").order_by(Capability.name))).all()
        if operation_scope:
            rows = [row for row in rows if operation_scope in (row.operation_scope or [])]
        return tuple(_capability_view(row) for row in rows)

    async def validate_capability_dependencies(
        self, manifest: ApplicationManifest,
        *, available_capabilities: Iterable[Any],
    ) -> None:
        available = {
            (getattr(item, "name", None), getattr(item, "version", None))
            for item in available_capabilities
        }
        declared = {(item.name, item.version) for item in manifest.capabilities}
        available |= declared
        for capability in manifest.capabilities:
            dependencies = capability.input_schema.get("depends_on", ())
            if isinstance(dependencies, str):
                dependencies = (dependencies,)
            for dependency in dependencies:
                if not isinstance(dependency, str) or not any(
                        name == dependency for name, _version in available):
                    raise RegistryValidationError(
                        f"capability dependency is unavailable: {dependency!r}")

    async def register_connector(
        self, connector: ConnectorContract | Mapping[str, Any], *,
        actor_id: str = "", idempotency_key: str = "",
        tenant_id: str | None = None, env: str | None = None,
    ) -> ConnectorView:
        """Register one connector with strict scoped fingerprint idempotency."""
        if not isinstance(connector, ConnectorContract):
            try:
                connector = ConnectorContract.model_validate(connector)
            except Exception as exc:
                raise RegistryValidationError("invalid connector contract") from exc
        requested_tenant = connector.tenant_id if tenant_id is None else tenant_id
        requested_env = connector.env if env is None else env
        tenant_id, env = _scope(requested_tenant, requested_env)
        _assert_entity_scope(connector, tenant_id, env)
        if not connector.secret_ref:
            raise RegistryValidationError("connector secret_ref is required")
        endpoint = _endpoint_policy(connector.protocol, connector.endpoint or "")
        secret_ref = _safe_secret_ref(connector.secret_ref)
        fingerprint = _fingerprint(connector)
        row = await self.session.scalar(select(Connector).where(
            Connector.connector_id == connector.connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env))
        if row is not None:
            _check_idempotency(row, fingerprint=fingerprint,
                               idempotency_key=idempotency_key)
        action = "connector.registered"
        replay = False
        if row is None:
            row = Connector(
                connector_id=connector.connector_id, tenant_id=tenant_id, env=env,
                version=connector.version, protocol=connector.protocol,
                endpoint=endpoint, secret_ref=secret_ref,
                config={}, retry_policy=connector.retry.model_dump(mode="json"),
                status="active", lineage={"connector_fingerprint": fingerprint,
                                          "registered_by": actor_id})
            self.session.add(row)
        elif _version_key(connector.version) < _version_key(row.version):
            raise RegistryCompatibilityError("connector version is older than registered version")
        elif row.status != "active":
            raise RegistryValidationError("revoked connector cannot be reactivated")
        elif connector.version == row.version:
            if (row.lineage or {}).get("connector_fingerprint") != fingerprint:
                raise RegistryValidationError("same connector version has different contract")
            replay = _with_idempotency(row, fingerprint=fingerprint,
                                       idempotency_key=idempotency_key)
            action = "connector.registration_replay"
        else:
            prior_keys = _idempotency_fingerprints(row)
            row.version = connector.version
            row.protocol = connector.protocol
            row.endpoint = endpoint
            row.secret_ref = secret_ref
            row.retry_policy = connector.retry.model_dump(mode="json")
            row.status = "active"
            row.lineage = {"connector_fingerprint": fingerprint,
                           "registered_by": actor_id,
                           "idempotency_fingerprints": prior_keys}
            action = "connector.updated"
        _with_idempotency(row, fingerprint=fingerprint, idempotency_key=idempotency_key)
        await self.session.flush()
        if replay:
            return _connector_view(row)
        self._emit(action=action, entity_type="Connector", entity_id=row.connector_id,
                   tenant_id=tenant_id, env=env, version=row.version,
                   actor_id=actor_id, idempotency_key=idempotency_key,
                   secret_ref_present=True,
                   details={"replay": replay, "protocol": row.protocol})
        return _connector_view(row)

    async def get_connector(self, connector_id: str, *, tenant_id: str,
                            env: str) -> ConnectorView:
        tenant_id, env = _scope(tenant_id, env)
        row = await self.session.scalar(select(Connector).where(
            Connector.connector_id == connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env))
        if row is None:
            raise RegistryValidationError("connector is not registered in tenant/env")
        return _connector_view(row)

    async def resolve_connector_test_binding(
        self, connector_id: str, *, tenant_id: str, env: str,
        application_id: str, application_version: str,
        operation_scope: Sequence[str],
    ) -> Any:
        """Resolve one executable binding for the connector-test authority.

        The public registry views intentionally omit ``secret_ref``.  This is
        the narrow internal seam for runtime execution: it returns a
        ``BindingContext`` containing a validated contract for the injected
        runtime, but it never serializes that context or puts it in an audit
        event.  Every lookup is exact tenant/environment scoped and requires
        one active binding; ambiguity is fail-closed.
        """
        tenant_id, env = _scope(tenant_id, env)
        if not isinstance(connector_id, str) or not connector_id.strip():
            raise RegistryValidationError("connector_id is required")
        if not isinstance(application_id, str) or not application_id.strip():
            raise RegistryValidationError("application_id is required")
        if not isinstance(application_version, str) or not application_version.strip():
            raise RegistryValidationError("application_version is required")
        if (not isinstance(operation_scope, (tuple, list)) or not operation_scope
                or any(not isinstance(item, str) or not item.strip()
                       for item in operation_scope)
                or len(set(operation_scope)) != len(operation_scope)):
            raise RegistryValidationError("operation_scope is required")

        connector_row = await self.session.scalar(select(Connector).where(
            Connector.connector_id == connector_id.strip(),
            Connector.tenant_id == tenant_id, Connector.env == env,
            Connector.status == "active"))
        if connector_row is None:
            raise RegistryValidationError("connector is not active in tenant/env")
        # Re-run the endpoint gate for rows created before the current policy
        # was installed; runtime must not inherit unsafe persisted metadata.
        endpoint = _endpoint_policy(connector_row.protocol,
                                    connector_row.endpoint or "")
        secret_ref = _safe_secret_ref(connector_row.secret_ref)

        application = await self.session.scalar(select(Application).where(
            Application.application_id == application_id.strip(),
            Application.tenant_id == tenant_id, Application.env == env,
            Application.status == "active"))
        if application is None or application.version != application_version.strip():
            raise RegistryValidationError(
                "application is not active at the requested version")

        rows = (await self.session.scalars(select(AgentBinding).where(
            AgentBinding.application_id == application.application_id,
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env,
            AgentBinding.status == "active", AgentBinding.revoked.is_(False),
        ).order_by(AgentBinding.binding_id))).all()
        candidates: list[tuple[AgentBinding, Capability, DataSource]] = []
        requested = set(operation_scope)
        for row in rows:
            try:
                _ensure_expiry_timezone(row)
                if _is_expired(row.expires_at):
                    row.status = "expired"
                    continue
                capability = await self.session.scalar(select(Capability).where(
                    Capability.application_id == row.application_id,
                    Capability.name == row.capability_name,
                    Capability.version == row.capability_version,
                    Capability.tenant_id == tenant_id, Capability.env == env,
                    Capability.status == "active"))
                source = await self.session.scalar(select(DataSource).where(
                    DataSource.source_id == row.data_source_id,
                    DataSource.tenant_id == tenant_id, DataSource.env == env,
                    DataSource.status == "active"))
                if capability is None or source is None:
                    continue
                if source.connector_id != connector_id.strip():
                    continue
                if not requested.issubset(set(row.operation_scope or ())):
                    continue
                if not requested.issubset(set(capability.operation_scope or ())):
                    continue
                # A probe is a read-only liveness check.  Never select a
                # write capability merely because its binding happens to
                # mention the requested scope.
                if capability.access != "read":
                    continue
                if source.protocol != connector_row.protocol:
                    continue
                expected_access = "read_only" if capability.access == "read" else "read_write"
                if source.access_mode != expected_access:
                    continue
                candidates.append((row, capability, source))
            except (TypeError, ValueError):
                # Corrupt legacy rows are not executable.  Do not expose the
                # underlying values in a runtime or HTTP error.
                continue
        if len(candidates) != 1:
            raise RegistryValidationError(
                "connector test requires one active matching binding")

        row, capability_row, source_row = candidates[0]
        try:
            capability = CapabilityContract(
                application_id=capability_row.application_id,
                name=capability_row.name, version=capability_row.version,
                tenant_id=capability_row.tenant_id, env=capability_row.env,
                input_schema=dict(capability_row.input_schema or {}),
                output_schema=dict(capability_row.output_schema or {}),
                access=capability_row.access,
                operation_scope=tuple(capability_row.operation_scope or ()),
                risk_level=capability_row.risk_level,
                approval_required=bool(capability_row.approval_required),
                approval_role=capability_row.approval_role or None,
                idempotency_key=capability_row.idempotency_key or None,
                timeout_ms=capability_row.timeout_ms,
            )
            binding = AgentBindingContract(
                binding_id=row.binding_id, version=row.version,
                tenant_id=row.tenant_id, env=row.env,
                application_id=row.application_id,
                capability_name=row.capability_name,
                capability_version=row.capability_version,
                data_source_id=row.data_source_id,
                operation_scope=tuple(row.operation_scope or ()),
                expires_at=row.expires_at,
                approval_ref=row.approval_ref or None,
                revoked=bool(row.revoked),
            )
            connector = ConnectorContract(
                connector_id=connector_row.connector_id,
                version=connector_row.version, tenant_id=connector_row.tenant_id,
                env=connector_row.env, protocol=connector_row.protocol,
                endpoint=endpoint, secret_ref=secret_ref,
                timeout_ms=max(1, int(getattr(capability_row, "timeout_ms", 30_000))),
                retry=connector_row.retry_policy or {},
            )
        except (TypeError, ValueError) as exc:
            raise RegistryValidationError("registered runtime contract is invalid") from exc
        from .runtime import BindingContext
        await self.session.flush()
        return BindingContext(
            capability=capability, binding=binding, connector=connector,
            application_version=application.version,
            resolved_data_source_id=source_row.source_id,
            resolved_connector_id=connector_row.connector_id,
            policy_id=getattr(row, "policy_id", None) or None,
        )

    # Explicitly named alias for callers that use the runtime terminology.
    async def resolve_runtime_binding(self, *args: Any, **kwargs: Any) -> Any:
        return await self.resolve_connector_test_binding(*args, **kwargs)

    async def record_connector_test(
        self, *, connector_id: str, tenant_id: str, env: str,
        application_id: str, application_version: str, binding_id: str,
        operation_scope: Sequence[str], status: str, attempts: int = 1,
        latency_ms: float | None = None, error_code: str | None = None,
        actor_id: str = "", idempotency_key: str = "",
    ) -> RegistryAuditEvent:
        """Persist a secret-free connector execution receipt."""
        tenant_id, env = _scope(tenant_id, env)
        values = (connector_id, application_id, application_version, binding_id)
        if any(not isinstance(item, str) or not item.strip() for item in values):
            raise RegistryValidationError("connector test receipt scope is required")
        if (not isinstance(operation_scope, (tuple, list)) or not operation_scope
                or any(not isinstance(item, str) or not item.strip()
                       for item in operation_scope)):
            raise RegistryValidationError("connector test receipt scope is invalid")
        if status not in {"healthy", "degraded", "unhealthy"}:
            raise RegistryValidationError("connector test receipt status is invalid")
        if isinstance(attempts, bool) or not isinstance(attempts, int) or attempts < 1:
            raise RegistryValidationError("connector test receipt attempts is invalid")
        if latency_ms is not None and (
                isinstance(latency_ms, bool) or not isinstance(latency_ms, (int, float))
                or latency_ms < 0):
            raise RegistryValidationError("connector test receipt latency is invalid")
        connector = await self.session.scalar(select(Connector).where(
            Connector.connector_id == connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env))
        if connector is None:
            raise RegistryValidationError("connector is not registered in tenant/env")
        event = self._emit(
            action="connector.test", entity_type="Connector", entity_id=connector_id,
            tenant_id=tenant_id, env=env, version=connector.version,
            actor_id=actor_id, idempotency_key=idempotency_key,
            secret_ref_present=bool(connector.secret_ref),
            details={
                "application_id": application_id,
                "application_version": application_version,
                "binding_id": binding_id,
                "operation_scope": tuple(operation_scope),
                "status": status, "attempts": attempts,
                "latency_ms": latency_ms, "error_code": error_code or "",
            })
        await self.session.flush()
        return event

    async def list_connectors(self, *, tenant_id: str, env: str) -> tuple[ConnectorView, ...]:
        tenant_id, env = _scope(tenant_id, env)
        rows = (await self.session.scalars(select(Connector).where(
            Connector.tenant_id == tenant_id, Connector.env == env
        ).order_by(Connector.connector_id))).all()
        return tuple(_connector_view(row) for row in rows)

    async def _revoke_active_bindings_for_source(
        self, source_id: str, *, tenant_id: str, env: str, actor_id: str,
        idempotency_key: str, reason: str,
    ) -> int:
        """A retired source may not leave an executable active binding behind."""
        rows = (await self.session.scalars(select(AgentBinding).where(
            AgentBinding.data_source_id == source_id,
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env,
            AgentBinding.status == "active",
        ))).all()
        for binding in rows:
            _ensure_expiry_timezone(binding)
            binding.revoked = True
            binding.status = "revoked"
            self._emit(
                action="binding.revoked", entity_type="AgentBinding",
                entity_id=binding.binding_id, tenant_id=tenant_id, env=env,
                version=binding.version, actor_id=actor_id,
                idempotency_key=idempotency_key,
                details={"reason": reason, "data_source_id": source_id},
            )
        return len(rows)

    async def _retire_active_sources_for_connector(
        self, connector_id: str, *, tenant_id: str, env: str, actor_id: str,
        idempotency_key: str,
    ) -> int:
        """Connector retirement cascades to source/binding availability facts."""
        rows = (await self.session.scalars(select(DataSource).where(
            DataSource.connector_id == connector_id,
            DataSource.tenant_id == tenant_id, DataSource.env == env,
            DataSource.status == "active",
        ))).all()
        for source in rows:
            source.status = "retired"
            await self._revoke_active_bindings_for_source(
                source.source_id, tenant_id=tenant_id, env=env, actor_id=actor_id,
                idempotency_key=idempotency_key,
                reason="connector_revoked")
            self._emit(
                action="datasource.retired", entity_type="DataSource",
                entity_id=source.source_id, tenant_id=tenant_id, env=env,
                version=source.version, actor_id=actor_id,
                idempotency_key=idempotency_key,
                details={"reason": "connector_revoked", "connector_id": connector_id},
            )
        return len(rows)

    async def revoke_connector(self, connector_id: str, *, tenant_id: str,
                               env: str, actor_id: str = "",
                               idempotency_key: str = "") -> ConnectorView:
        """Immediately retire a scoped connector; this is not a rollback."""
        tenant_id, env = _scope(tenant_id, env)
        row = await self.session.scalar(select(Connector).where(
            Connector.connector_id == connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env))
        if row is None:
            raise RegistryValidationError("connector is not registered in tenant/env")
        fingerprint = _fingerprint({
            "operation": "connector.revoke", "connector_id": connector_id,
            "tenant_id": tenant_id, "env": env, "actor_id": actor_id,
        })
        _check_idempotency(row, fingerprint=fingerprint,
                           idempotency_key=idempotency_key)
        if row.status != "active":
            _with_idempotency(row, fingerprint=fingerprint,
                              idempotency_key=idempotency_key)
            if idempotency_key:
                await self.session.flush()
            return _connector_view(row)
        row.status = "retired"
        _with_idempotency(row, fingerprint=fingerprint,
                          idempotency_key=idempotency_key)
        await self._retire_active_sources_for_connector(
            connector_id, tenant_id=tenant_id, env=env, actor_id=actor_id,
            idempotency_key=idempotency_key)
        await self.session.flush()
        self._emit(action="connector.revoked", entity_type="Connector",
                   entity_id=row.connector_id, tenant_id=tenant_id, env=env,
                   version=row.version, actor_id=actor_id,
                   idempotency_key=idempotency_key)
        return _connector_view(row)

    async def _binding_dependencies(
        self, binding: AgentBindingContract, *, tenant_id: str, env: str,
    ) -> tuple[Application, Capability, DataSource, Connector]:
        application = await self.session.scalar(select(Application).where(
            Application.application_id == binding.application_id,
            Application.tenant_id == tenant_id, Application.env == env,
            Application.status == "active"))
        capability = await self.session.scalar(select(Capability).where(
            Capability.application_id == binding.application_id,
            Capability.name == binding.capability_name,
            Capability.version == binding.capability_version,
            Capability.tenant_id == tenant_id, Capability.env == env,
            Capability.status == "active"))
        source = await self.session.scalar(select(DataSource).where(
            DataSource.source_id == binding.data_source_id,
            DataSource.tenant_id == tenant_id, DataSource.env == env,
            DataSource.status == "active"))
        if application is None or capability is None or source is None:
            raise RegistryValidationError("binding dependency is not active in tenant/env")
        if source.connector_id is None:
            raise RegistryValidationError("data source has no active connector")
        connector = await self.session.scalar(select(Connector).where(
            Connector.connector_id == source.connector_id,
            Connector.tenant_id == tenant_id, Connector.env == env,
            Connector.status == "active"))
        if connector is None:
            raise RegistryValidationError("data source connector is not active")
        if connector.protocol != source.protocol:
            raise RegistryValidationError("data source connector protocol mismatch")
        if binding.operation_scope and not set(binding.operation_scope).issubset(
                set(capability.operation_scope or ())):
            raise RegistryValidationError("binding scope exceeds capability scope")
        expected_access = "read_only" if capability.access == "read" else "read_write"
        if source.access_mode != expected_access:
            raise RegistryValidationError("data source access mode does not match capability")
        if capability.access == "write" and source.protocol == "data_api":
            raise RegistryValidationError("write capability cannot use data_api source")
        if capability.access == "write" and (
                capability.approval_required or capability.risk_level in {"high", "critical"}
        ) and not binding.approval_ref:
            raise RegistryValidationError("write binding requires approval_ref")
        expiry = binding.expires_at
        if _is_expired(expiry):
            raise RegistryValidationError("binding expires_at must be in the future")
        return application, capability, source, connector

    async def register_binding(
        self, binding: AgentBindingContract | Mapping[str, Any], *,
        actor_id: str = "", idempotency_key: str = "",
        tenant_id: str | None = None, env: str | None = None,
    ) -> BindingView:
        if not isinstance(binding, AgentBindingContract):
            try:
                binding = AgentBindingContract.model_validate(binding)
            except Exception as exc:
                raise RegistryValidationError("invalid binding contract") from exc
        requested_tenant = binding.tenant_id if tenant_id is None else tenant_id
        requested_env = binding.env if env is None else env
        tenant_id, env = _scope(requested_tenant, requested_env)
        _assert_entity_scope(binding, tenant_id, env)
        if binding.revoked:
            raise RegistryValidationError("revoked binding cannot be registered")
        await self._binding_dependencies(binding, tenant_id=tenant_id, env=env)
        fingerprint = _fingerprint(binding)
        row = await self.session.scalar(select(AgentBinding).where(
            AgentBinding.binding_id == binding.binding_id,
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env))
        if row is not None:
            if row.revoked or row.status == "revoked":
                raise RegistryValidationError("revoked binding cannot be reactivated")
            _check_idempotency(row, fingerprint=fingerprint,
                               idempotency_key=idempotency_key)
        action = "binding.registered"
        replay = False
        payload = {
            "version": binding.version, "application_id": binding.application_id,
            "capability_name": binding.capability_name,
            "capability_version": binding.capability_version,
            "data_source_id": binding.data_source_id,
            "operation_scope": list(binding.operation_scope),
            "expires_at": binding.expires_at, "approval_ref": binding.approval_ref or "",
            "revoked": False, "status": "active",
        }
        if row is None:
            row = AgentBinding(
                binding_id=binding.binding_id, tenant_id=tenant_id, env=env,
                lineage={"binding_fingerprint": fingerprint,
                         "registered_by": actor_id}, **payload)
            self.session.add(row)
        elif _version_key(binding.version) < _version_key(row.version):
            raise RegistryCompatibilityError("binding version is older than registered version")
        elif binding.version == row.version:
            if (row.lineage or {}).get("binding_fingerprint") != fingerprint:
                raise RegistryValidationError("same binding version has different contract")
            replay = _with_idempotency(row, fingerprint=fingerprint,
                                       idempotency_key=idempotency_key)
            action = "binding.registration_replay"
        else:
            prior_keys = _idempotency_fingerprints(row)
            for key, value in payload.items():
                setattr(row, key, value)
            row.lineage = {"binding_fingerprint": fingerprint,
                           "registered_by": actor_id,
                           "idempotency_fingerprints": prior_keys}
            action = "binding.updated"
        _with_idempotency(row, fingerprint=fingerprint, idempotency_key=idempotency_key)
        await self.session.flush()
        if replay:
            return _binding_view(row)
        self._emit(action=action, entity_type="AgentBinding", entity_id=row.binding_id,
                   tenant_id=tenant_id, env=env, version=row.version,
                   actor_id=actor_id, idempotency_key=idempotency_key,
                   details={"replay": replay, "approval_ref_present": bool(row.approval_ref)})
        return _binding_view(row)

    async def get_binding(self, binding_id: str, *, tenant_id: str,
                          env: str) -> BindingView:
        tenant_id, env = _scope(tenant_id, env)
        row = await self.session.scalar(select(AgentBinding).where(
            AgentBinding.binding_id == binding_id,
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env))
        if row is None:
            raise RegistryValidationError("binding is not registered in tenant/env")
        if row.status == "active" and _is_expired(row.expires_at):
            _ensure_expiry_timezone(row)
            row.status = "expired"
            await self.session.flush()
        return _binding_view(row)

    async def list_bindings(self, *, tenant_id: str, env: str) -> tuple[BindingView, ...]:
        tenant_id, env = _scope(tenant_id, env)
        rows = (await self.session.scalars(select(AgentBinding).where(
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env
        ).order_by(AgentBinding.binding_id))).all()
        changed = False
        now = datetime.now(timezone.utc)
        for row in rows:
            if row.status == "active" and _is_expired(row.expires_at):
                _ensure_expiry_timezone(row)
                row.status = "expired"
                changed = True
        if changed:
            await self.session.flush()
        return tuple(_binding_view(row) for row in rows)

    async def revoke_binding(self, binding_id: str, *, tenant_id: str,
                             env: str, actor_id: str = "",
                             idempotency_key: str = "") -> BindingView:
        tenant_id, env = _scope(tenant_id, env)
        row = await self.session.scalar(select(AgentBinding).where(
            AgentBinding.binding_id == binding_id,
            AgentBinding.tenant_id == tenant_id, AgentBinding.env == env))
        if row is None:
            raise RegistryValidationError("binding is not registered in tenant/env")
        fingerprint = _fingerprint({
            "operation": "binding.revoke", "binding_id": binding_id,
            "tenant_id": tenant_id, "env": env,
        })
        _check_idempotency(row, fingerprint=fingerprint,
                           idempotency_key=idempotency_key)
        if not row.revoked:
            _ensure_expiry_timezone(row)
            row.revoked = True
            row.status = "revoked"
            _with_idempotency(row, fingerprint=fingerprint,
                              idempotency_key=idempotency_key)
            await self.session.flush()
            self._emit(action="binding.revoked", entity_type="AgentBinding",
                       entity_id=row.binding_id, tenant_id=tenant_id, env=env,
                       version=row.version, actor_id=actor_id,
                       idempotency_key=idempotency_key)
        else:
            _with_idempotency(row, fingerprint=fingerprint,
                              idempotency_key=idempotency_key)
            if idempotency_key:
                await self.session.flush()
        return _binding_view(row)

    async def register_data_source(
        self, source: DataSourceContract | Mapping[str, Any], *,
        connector_id: str | None = None, actor_id: str = "",
        idempotency_key: str = "", allow_write: bool = False,
        tenant_id: str | None = None, env: str | None = None,
    ) -> DataSourceView:
        if not isinstance(source, DataSourceContract):
            try:
                source = DataSourceContract.model_validate(source)
            except Exception as exc:
                raise RegistryValidationError("invalid data source contract") from exc
        requested_tenant = source.tenant_id if tenant_id is None else tenant_id
        requested_env = source.env if env is None else env
        tenant_id, env = _scope(requested_tenant, requested_env)
        _assert_entity_scope(source, tenant_id, env)
        if source.protocol == "data_api" and source.access_mode == "read_write":
            raise RegistryValidationError("data_api sources are read_only")
        if source.access_mode != "read_only" and not allow_write:
            raise RegistryValidationError("data source registration is read_only by default")
        endpoint = _endpoint_policy(source.protocol, source.endpoint or "")
        schema_allowlist = _allowlist(source.schema_allowlist, "schema")
        table_allowlist = _allowlist(source.table_allowlist, "table")
        field_allowlist = _allowlist(source.field_allowlist, "field")
        connector = connector_id
        if connector:
            connector_row = await self.session.scalar(select(Connector).where(
                Connector.connector_id == connector,
                Connector.tenant_id == tenant_id, Connector.env == env,
                Connector.status == "active"))
            if connector_row is None:
                raise RegistryScopeError("connector is not registered in tenant/env")
            if connector_row.protocol != source.protocol:
                raise RegistryValidationError("data source connector protocol mismatch")
        row = await self.session.scalar(select(DataSource).where(
            DataSource.source_id == source.source_id,
            DataSource.tenant_id == tenant_id, DataSource.env == env))
        # A data-source write is identified by the complete persistence
        # request, not merely the wire contract.  Connector attachment,
        # write override and actor are security-relevant audit facts.
        fingerprint = _fingerprint({
            "operation": "datasource.register", "source": source.model_dump(mode="json"),
            "connector_id": connector, "allow_write": allow_write,
            "actor_id": actor_id,
        })
        if row is not None:
            _check_idempotency(row, fingerprint=fingerprint,
                               idempotency_key=idempotency_key)
            if (idempotency_key and
                    _idempotency_fingerprints(row).get(idempotency_key) == fingerprint):
                return _source_view(row)
            if row.status != "active":
                raise RegistryValidationError(
                    "retired data source cannot be reactivated")
        payload = {
            "connector_id": connector, "version": source.version,
            "protocol": source.protocol, "endpoint": endpoint,
            "schema_allowlist": list(schema_allowlist),
            "table_allowlist": list(table_allowlist),
            "field_allowlist": list(field_allowlist),
            "data_classification": source.data_classification,
            "freshness_sla_seconds": source.freshness_sla_seconds,
            "secret_ref": source.secret_ref or "", "access_mode": source.access_mode,
            "status": "active",
        }
        action = "datasource.registered"
        if row is None:
            row = DataSource(source_id=source.source_id, tenant_id=tenant_id,
                             env=env, lineage={
                                 "source_fingerprint": fingerprint,
                                 "registered_by": actor_id,
                                 "idempotency_fingerprints": {},
                             }, **payload)
            self.session.add(row)
        elif _version_key(source.version) < _version_key(row.version):
            raise RegistryCompatibilityError("data source version is older than registered version")
        elif source.version == row.version and (row.lineage or {}).get("source_fingerprint") != fingerprint:
            raise RegistryValidationError("same data source version has different contract")
        elif source.version == row.version:
            action = "datasource.registration_replay"
        else:
            for key, value in payload.items():
                setattr(row, key, value)
            row.lineage = {
                **dict(row.lineage or {}),
                "source_fingerprint": fingerprint,
                "registered_by": actor_id,
            }
            action = "datasource.updated"
        _with_idempotency(row, fingerprint=fingerprint,
                          idempotency_key=idempotency_key)
        await self.session.flush()
        self._emit(action=action, entity_type="DataSource", entity_id=row.source_id,
                   tenant_id=tenant_id, env=env, version=row.version,
                   actor_id=actor_id, idempotency_key=idempotency_key,
                   secret_ref_present=bool(source.secret_ref),
                   details={"access_mode": row.access_mode,
                            "allowlist_fields": len(field_allowlist)})
        return _source_view(row)

    async def rotate_data_source_secret(
        self, source_id: str, *, tenant_id: str, env: str, secret_ref: str,
        actor_id: str = "", idempotency_key: str = "",
    ) -> DataSourceView:
        tenant_id, env = _scope(tenant_id, env)
        if not idempotency_key.strip():
            raise RegistryValidationError("idempotency_key is required")
        secret_ref = _safe_secret_ref(secret_ref)
        row = await self.session.scalar(select(DataSource).where(
            DataSource.source_id == source_id, DataSource.tenant_id == tenant_id,
            DataSource.env == env))
        if row is None:
            raise RegistryValidationError("data source is not registered")
        fingerprint = _fingerprint({
            "operation": "datasource.secret_rotated", "source_id": source_id,
            "tenant_id": tenant_id, "env": env, "secret_ref": secret_ref,
            "actor_id": actor_id,
        })
        _check_idempotency(row, fingerprint=fingerprint,
                           idempotency_key=idempotency_key)
        if _idempotency_fingerprints(row).get(idempotency_key) == fingerprint:
            return _source_view(row)
        if row.status != "active":
            raise RegistryValidationError(
                "retired data source cannot be reactivated")
        row.version = _bump_version(row.version)
        row.secret_ref = secret_ref
        _with_idempotency(row, fingerprint=fingerprint,
                          idempotency_key=idempotency_key)
        await self.session.flush()
        self._emit(action="datasource.secret_rotated", entity_type="DataSource",
                   entity_id=source_id, tenant_id=tenant_id, env=env,
                   version=row.version, actor_id=actor_id,
                   idempotency_key=idempotency_key, secret_ref_present=True)
        return _source_view(row)

    async def revoke_data_source(self, source_id: str, *, tenant_id: str,
                                 env: str, actor_id: str = "",
                                 idempotency_key: str = "") -> DataSourceView:
        tenant_id, env = _scope(tenant_id, env)
        if not idempotency_key.strip():
            raise RegistryValidationError("idempotency_key is required")
        row = await self.session.scalar(select(DataSource).where(
            DataSource.source_id == source_id, DataSource.tenant_id == tenant_id,
            DataSource.env == env))
        if row is None:
            raise RegistryValidationError("data source is not registered")
        fingerprint = _fingerprint({
            "operation": "datasource.revoked", "source_id": source_id,
            "tenant_id": tenant_id, "env": env, "actor_id": actor_id,
        })
        _check_idempotency(row, fingerprint=fingerprint,
                           idempotency_key=idempotency_key)
        if _idempotency_fingerprints(row).get(idempotency_key) == fingerprint:
            return _source_view(row)
        _with_idempotency(row, fingerprint=fingerprint,
                          idempotency_key=idempotency_key)
        if row.status != "active":
            await self.session.flush()
            return _source_view(row)
        row.status = "retired"
        revoked_bindings = await self._revoke_active_bindings_for_source(
            source_id, tenant_id=tenant_id, env=env, actor_id=actor_id,
            idempotency_key=idempotency_key, reason="data_source_revoked")
        await self.session.flush()
        self._emit(action="datasource.revoked", entity_type="DataSource",
                   entity_id=source_id, tenant_id=tenant_id, env=env,
                   version=row.version, actor_id=actor_id,
                   idempotency_key=idempotency_key,
                   details={"revoked_binding_count": revoked_bindings})
        return _source_view(row)

    async def list_data_sources(self, *, tenant_id: str,
                                env: str) -> tuple[DataSourceView, ...]:
        """List secret-free data-source views in one tenant/environment."""
        tenant_id, env = _scope(tenant_id, env)
        rows = (await self.session.scalars(select(DataSource).where(
            DataSource.tenant_id == tenant_id,
            DataSource.env == env,
        ).order_by(DataSource.source_id))).all()
        return tuple(_source_view(row) for row in rows)

    async def register_access_policy(
        self, policy: AccessPolicyContract | Mapping[str, Any], *,
        actor_id: str = "", idempotency_key: str = "",
        tenant_id: str | None = None, env: str | None = None,
    ) -> AccessPolicyView:
        """Register a versioned policy consumed by the runtime read authority."""
        if not idempotency_key.strip():
            raise RegistryValidationError("idempotency_key is required")
        if not isinstance(policy, AccessPolicyContract):
            try:
                policy = AccessPolicyContract.model_validate(policy)
            except Exception as exc:
                raise RegistryValidationError("invalid access policy contract") from exc
        requested_tenant = policy.tenant_id if tenant_id is None else tenant_id
        requested_env = policy.env if env is None else env
        tenant_id, env = _scope(requested_tenant, requested_env)
        _assert_entity_scope(policy, tenant_id, env)
        fingerprint = _fingerprint(policy)
        row = await self.session.scalar(select(AccessPolicy).where(
            AccessPolicy.policy_id == policy.policy_id,
            AccessPolicy.tenant_id == tenant_id, AccessPolicy.env == env))
        # Idempotency conflicts are checked before dependency lookups.  This
        # keeps a replay/conflict deterministic and guarantees no mutation
        # occurs while still allowing the normal dependency gate below.
        if row is not None:
            _check_idempotency(row, fingerprint=fingerprint,
                               idempotency_key=idempotency_key)
            if _idempotency_fingerprints(row).get(idempotency_key) == fingerprint:
                return _access_policy_view(row)
            if row.application_id != policy.application_id:
                raise RegistryCompatibilityError(
                    "existing policy_id cannot be rebound to another application")
        application = await self.session.scalar(select(Application).where(
            Application.application_id == policy.application_id,
            Application.tenant_id == tenant_id, Application.env == env,
            Application.status == "active"))
        if application is None:
            raise RegistryScopeError("application is not active in tenant/env")
        capabilities = (await self.session.scalars(select(Capability).where(
            Capability.application_id == policy.application_id,
            Capability.tenant_id == tenant_id, Capability.env == env,
            Capability.status == "active"))).all()
        declared_scopes = {
            scope
            for capability in capabilities
            for scope in (capability.operation_scope or ())
        }
        missing_scopes = set(policy.operation_scope) - declared_scopes
        if missing_scopes:
            raise RegistryScopeError(
                "policy operation_scope is not declared by an active capability")
        if row is not None:
            if row.status != "active":
                raise RegistryValidationError("revoked access policy cannot be reactivated")
            if _version_key(policy.version) < _version_key(row.version):
                raise RegistryCompatibilityError("access policy version is older than registered version")
            if policy.version == row.version and (row.lineage or {}).get("policy_fingerprint") != fingerprint:
                raise RegistryValidationError("same policy version has different contract")
        payload = {
            "application_id": policy.application_id, "tenant_id": tenant_id,
            "env": env, "version": policy.version, "effect": policy.effect,
            "operation_scope": list(policy.operation_scope),
            "resource_scope": list(policy.resource_scope),
            "approval_required": policy.approval_required,
            "approval_role": policy.approval_role or "",
            "policy_json": _redact(policy.policy_json), "status": "active",
        }
        action = "access_policy.registered"
        if row is None:
            row = AccessPolicy(
                policy_id=policy.policy_id,
                lineage={"policy_fingerprint": fingerprint,
                         "registered_by": actor_id,
                         "idempotency_fingerprints": {}}, **payload)
            self.session.add(row)
        elif policy.version != row.version:
            prior_keys = _idempotency_fingerprints(row)
            for key, value in payload.items():
                setattr(row, key, value)
            row.lineage = {"policy_fingerprint": fingerprint,
                           "registered_by": actor_id,
                           "idempotency_fingerprints": prior_keys}
            action = "access_policy.updated"
        else:
            action = "access_policy.registration_replay"
        _with_idempotency(row, fingerprint=fingerprint, idempotency_key=idempotency_key)
        await self.session.flush()
        if action != "access_policy.registration_replay":
            self._emit(action=action, entity_type="AccessPolicy", entity_id=row.policy_id,
                       tenant_id=tenant_id, env=env, version=row.version,
                       actor_id=actor_id, idempotency_key=idempotency_key,
                       details={"effect": row.effect,
                                "approval_required": bool(row.approval_required)})
        return _access_policy_view(row)

    async def list_access_policies(self, *, tenant_id: str,
                                   env: str) -> tuple[AccessPolicyView, ...]:
        """Read current secret-free policy receipts for one tenant/environment.

        Runtime authorization may keep its injected registry session alive
        across calls.  ``populate_existing`` makes this public authority read
        refresh rows rather than accidentally reuse a stale ORM identity-map
        instance after another committed registry session revokes a policy.
        """
        tenant_id, env = _scope(tenant_id, env)
        statement = select(AccessPolicy).where(
            AccessPolicy.tenant_id == tenant_id,
            AccessPolicy.env == env,
        ).order_by(AccessPolicy.application_id, AccessPolicy.policy_id).execution_options(
            populate_existing=True)
        rows = (await self.session.scalars(statement)).all()
        return tuple(_access_policy_view(row) for row in rows)

    async def register_approval(
        self, *, approval_ref: str, role: str, tenant_id: str, env: str,
        actor_id: str = "", idempotency_key: str = "",
    ) -> dict[str, Any]:
        """Record an approval issuance as a durable, secret-free audit event.

        The approval reference is an opaque string the caller supplies.  The
        registry stores only the reference, role, and granted state in a
        control-plane audit receipt — no secret material is persisted.
        """
        tenant_id, env = _scope(tenant_id, env)
        if not approval_ref.strip():
            raise RegistryValidationError("approval_ref is required")
        if role not in {"platform_admin", "tenant_admin"}:
            raise RegistryValidationError(
                "approval role must be platform_admin or tenant_admin")
        if not idempotency_key.strip():
            raise RegistryValidationError("idempotency_key is required")
        self._emit(
            action="authorization", entity_type="approval",
            entity_id=approval_ref, tenant_id=tenant_id, env=env,
            version="1", actor_id=actor_id,
            idempotency_key=idempotency_key,
            details={"role": role, "granted": True, "outcome": "allowed"})
        await self.session.flush()
        return {"approval_ref": approval_ref, "role": role, "granted": True,
                "tenant_id": tenant_id, "env": env}

    async def resolve_approval(
        self, approval_ref: str, *, tenant_id: str, env: str,
    ) -> Any:
        """Resolve an approval reference to verifiable ``ApprovalEvidence``.

        Queries durable audit receipts for an approval issuance matching the
        exact reference, tenant, and environment.  Returns ``None`` if no
        matching receipt exists.
        """
        from .policy import ApprovalEvidence
        tenant_id, env = _scope(tenant_id, env)
        events = await self.list_audit_events(
            tenant_id=tenant_id, env=env, entity_type="approval",
            entity_id=approval_ref, limit=1)
        if not events:
            return None
        event = events[0]
        details = event.details or {}
        return ApprovalEvidence(
            approval_ref=approval_ref,
            approver_id=event.actor_id,
            role=details.get("role", "tenant_admin"),
            tenant_id=tenant_id, env=env,
            granted=details.get("granted", True))

    async def revoke_access_policy(self, policy_id: str, *, tenant_id: str,
                                   env: str, actor_id: str = "",
                                   idempotency_key: str = "") -> AccessPolicyView:
        tenant_id, env = _scope(tenant_id, env)
        if not idempotency_key.strip():
            raise RegistryValidationError("idempotency_key is required")
        row = await self.session.scalar(select(AccessPolicy).where(
            AccessPolicy.policy_id == policy_id,
            AccessPolicy.tenant_id == tenant_id, AccessPolicy.env == env))
        if row is None:
            elsewhere = await self.session.scalar(select(AccessPolicy).where(
                AccessPolicy.policy_id == policy_id))
            if elsewhere is not None:
                raise RegistryScopeError("access policy is outside tenant/env scope")
            raise RegistryValidationError("access policy is not registered in tenant/env")
        fingerprint = _fingerprint({"operation": "access_policy.revoke",
                                    "policy_id": policy_id,
                                    "tenant_id": tenant_id, "env": env})
        _check_idempotency(row, fingerprint=fingerprint,
                           idempotency_key=idempotency_key)
        if _idempotency_fingerprints(row).get(idempotency_key) == fingerprint:
            return _access_policy_view(row)
        _with_idempotency(row, fingerprint=fingerprint, idempotency_key=idempotency_key)
        if row.status == "active":
            row.status = "retired"
            await self.session.flush()
            self._emit(action="access_policy.revoked", entity_type="AccessPolicy",
                       entity_id=row.policy_id, tenant_id=tenant_id, env=env,
                       version=row.version, actor_id=actor_id,
                       idempotency_key=idempotency_key)
        else:
            await self.session.flush()
        return _access_policy_view(row)


__all__ = [
    "AccessPolicyView", "ApplicationView", "BindingView", "CapabilityView", "ConnectorView", "ControlPlaneRegistry",
    "DataSourceView", "RegistryAuditEvent", "RegistryCompatibilityError",
    "RegistryEndpointError", "RegistryError", "RegistryIdempotencyConflict",
    "RegistryScopeError",
    "RegistryValidationError",
]
