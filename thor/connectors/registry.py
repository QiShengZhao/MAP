"""Fresh registry resolution and mandatory AccessPolicy checks on every call."""
from __future__ import annotations

from dataclasses import dataclass
import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import urlsplit

from sqlalchemy import select

from thor.control_plane.access_policy_runtime import (
    make_access_policy_checker, make_registry_access_policy_loader)
from thor.control_plane.adapter import (
    binding_row_to_contract, capability_row_to_contract, connector_row_to_contract)
from thor.control_plane.contracts import assert_binding_allowed
from thor.control_plane.registry import ControlPlaneRegistry
from thor.control_plane.runtime import BindingContext, RuntimeAuthorizationRequest
from thor.domain.agent_control_models import Application, Capability, AgentBinding, Connector, DataSource
from .contracts import DELIVER, OBSERVE, SignalScope


class ConnectorUnavailable(Exception):
    """No authorized, complete owner observation is available. Never a zero."""


def validated_endpoint(endpoint: str, env: str) -> str:
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
        if (endpoint != endpoint.strip() or any(ord(c) <= 32 for c in endpoint)
                or parsed.scheme not in ({"https"} if env == "prod" else {"http", "https"})
                or not parsed.hostname or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or "?" in endpoint or "#" in endpoint
                or "\\" in endpoint or (port is not None and port < 1)
                or "%" in parsed.netloc or any(p in {".", ".."} for p in parsed.path.split("/"))):
            raise ValueError
    except (ValueError, TypeError):
        raise ConnectorUnavailable("registered connector endpoint is invalid") from None
    return endpoint.rstrip("/")


def validated_secret_ref(reference: str) -> str:
    parsed = urlsplit(reference)
    key = parsed.netloc
    if (parsed.scheme not in {"env", "file"} or parsed.path or parsed.query or parsed.fragment
            or not re.fullmatch(r"[A-Z][A-Z0-9_]{2,127}", key)
            or "INTERNAL_TOKEN" in key or "JWT" in key or key in {"ACCESS_TOKEN", "AUTH_TOKEN"}):
        raise ConnectorUnavailable("dedicated connector secret reference is required")
    return reference


@dataclass(frozen=True)
class RegisteredConnector:
    scope: SignalScope
    context: BindingContext
    endpoint: str
    owner_fingerprint: str

    @property
    def source_id(self):
        return self.context.resolved_data_source_id

    @property
    def connector_id(self):
        return self.context.resolved_connector_id


class RegistryConnectorLoader:
    def __init__(self, sessions):
        self.sessions = sessions

    async def scopes(self, *, env=None) -> tuple[SignalScope, ...]:
        async with self.sessions() as db:
            stmt = select(Application.tenant_id, Application.env, Application.application_id).join(
                AgentBinding, (AgentBinding.application_id == Application.application_id)
                & (AgentBinding.tenant_id == Application.tenant_id) & (AgentBinding.env == Application.env))
            stmt = stmt.where(Application.status == "active", AgentBinding.status == "active",
                AgentBinding.revoked.is_(False), AgentBinding.capability_name == OBSERVE,
                AgentBinding.expires_at > datetime.now(timezone.utc)).distinct()
            if env is not None:
                stmt = stmt.where(Application.env == env)
            rows = (await db.execute(stmt)).all()
            return tuple(SignalScope(tenant_id=t, env=e, application_id=a) for t, e, a in rows)

    async def resolve(self, scope: SignalScope, operation: str, *, payload: dict,
                      idempotency_key: str | None = None) -> RegisteredConnector:
        try:
            async with self.sessions() as db:
                app = await db.scalar(select(Application).where(
                    Application.application_id == scope.application_id,
                    Application.tenant_id == scope.tenant_id, Application.env == scope.env,
                    Application.status == "active"))
                if app is None:
                    raise ConnectorUnavailable("application is not registered in scope")
                bindings = (await db.scalars(select(AgentBinding).where(
                    AgentBinding.application_id == scope.application_id,
                    AgentBinding.tenant_id == scope.tenant_id, AgentBinding.env == scope.env,
                    AgentBinding.capability_name == operation, AgentBinding.status == "active",
                    AgentBinding.revoked.is_(False)))).all()
                candidates = []
                for binding in bindings:
                    capability = await db.scalar(select(Capability).where(
                        Capability.application_id == scope.application_id, Capability.tenant_id == scope.tenant_id,
                        Capability.env == scope.env, Capability.name == operation,
                        Capability.version == binding.capability_version, Capability.status == "active"))
                    source = await db.scalar(select(DataSource).where(
                        DataSource.source_id == binding.data_source_id, DataSource.tenant_id == scope.tenant_id,
                        DataSource.env == scope.env, DataSource.status == "active"))
                    if capability is None or source is None:
                        continue
                    connector = await db.scalar(select(Connector).where(
                        Connector.connector_id == source.connector_id, Connector.tenant_id == scope.tenant_id,
                        Connector.env == scope.env, Connector.status == "active"))
                    if connector is None:
                        continue
                    cap = capability_row_to_contract(capability)
                    bound = binding_row_to_contract(binding)
                    try:
                        assert_binding_allowed(cap, bound)
                    except ValueError:
                        continue
                    read = operation == OBSERVE
                    if (operation not in bound.operation_scope or operation not in cap.operation_scope
                            or cap.access != ("read" if read else "write")
                            or source.access_mode != ("read_only" if read else "read_write")
                            or source.protocol != "http_api" or connector.protocol != "http_api"
                            or ("signals.v1" if read else "outcomes.v1") not in (source.schema_allowlist or [])):
                        continue
                    endpoint = validated_endpoint(connector.endpoint, scope.env)
                    if validated_endpoint(source.endpoint, scope.env) != endpoint:
                        raise ConnectorUnavailable("data source endpoint differs from connector")
                    validated_secret_ref(connector.secret_ref)
                    context = BindingContext(capability=cap, binding=bound,
                        connector=connector_row_to_contract(connector), application_version=app.version,
                        resolved_data_source_id=source.source_id, resolved_connector_id=connector.connector_id,
                        policy_id=binding.policy_id or None)
                    fingerprint = hashlib.sha256(
                        f"{source.source_id}\n{source.version}\n{connector.connector_id}\n{endpoint}".encode()).hexdigest()
                    candidates.append(RegisteredConnector(scope, context, endpoint, fingerprint))
                if len(candidates) != 1:
                    raise ConnectorUnavailable("one active matching connector binding is required")
                selected = candidates[0]
                checker = make_access_policy_checker(make_registry_access_policy_loader(ControlPlaneRegistry(db)))
                request = RuntimeAuthorizationRequest(context=selected.context,
                    tenant_id=scope.tenant_id, env=scope.env, application_version=app.version,
                    operation=operation, operation_scope=(operation,), payload=payload,
                    approval_ref=selected.context.binding.approval_ref, idempotency_key=idempotency_key)
                if not await checker(request):
                    raise ConnectorUnavailable("connector access policy denied operation")
                return selected
        except ConnectorUnavailable:
            raise
        except Exception:
            raise ConnectorUnavailable("connector registry unavailable") from None
