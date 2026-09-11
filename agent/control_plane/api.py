"""Minimal Agent Control Plane HTTP surface (3J6-2/3J8).

The router is intentionally a thin adapter: validation, scope checks, and
mutation are delegated to the control-plane contracts/registry/policy.  It
does not query ERP, MAPstore, or any other application database directly.
Endpoints whose service-layer operation is not available return an explicit
501 instead of silently implementing a second authority here.
"""
from __future__ import annotations

import inspect
import json
import re
from collections.abc import Mapping
from typing import Any, Callable

from fastapi import APIRouter, Body, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from agent.control_plane.contracts import (
    AccessPolicyContract, AgentBindingContract, ApplicationManifest, ConnectorContract,
    DataSourceContract, validate_secret_ref,
)
from agent.control_plane.policy import (
    ApprovalEvidence, ControlPlanePolicy, PolicyActor,
    PolicyDenied, PolicyScopeError, PolicyValidationError, redact_event_payload,
)
from agent.control_plane.registry import (
    ControlPlaneRegistry, RegistryCompatibilityError, RegistryEndpointError,
    RegistryError, RegistryIdempotencyConflict, RegistryScopeError,
    RegistryValidationError,
)
from agent.control_plane.runtime import (
    AuthorizationRuntimeError, BindingResolutionError, ConnectorEndpointError,
    ConnectorTestAuthority, ConnectorTestView, ConnectorTimeoutError,
    ControlPlaneRuntimeError, NetworkTransportError, ProviderResponseError,
    RegistryConnectorTestAuthority, SecretResolutionError, TransportResult,
    TransportRuntimeError, UnsupportedConnectorError,
)
from agent.api.deps import AuthContext, get_auth
from map_platform.config import settings
from map_platform.db import get_db_for
from map_platform.db_bindings import AGENT_CONTROL


router = APIRouter(prefix="/v1/agent-control", tags=["agent-control-plane"])


class _StrictIn(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class ApplicationRegistrationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    manifest: ApplicationManifest
    idempotency_key: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def _manifest_scope(self) -> "ApplicationRegistrationIn":
        if self.manifest.tenant_id != self.tenant_id or self.manifest.env != self.env:
            raise ValueError("manifest tenant_id/env must match request scope")
        return self


class DataSourceRegistrationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    source: DataSourceContract
    connector_id: str | None = None
    allow_write: bool = False
    idempotency_key: str = Field(min_length=1, max_length=255)
    approval_ref: str | None = Field(default=None, min_length=1)

    @model_validator(mode="after")
    def _source_scope_and_write_approval(self) -> "DataSourceRegistrationIn":
        if self.source.tenant_id != self.tenant_id or self.source.env != self.env:
            raise ValueError("source tenant_id/env must match request scope")
        if self.source.access_mode == "read_write":
            if not self.allow_write or not self.approval_ref:
                raise ValueError("read_write source requires allow_write and approval_ref")
        return self


class DataSourceRotationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    source_id: str = Field(min_length=1)
    secret_ref: str = Field(min_length=1, max_length=256)
    idempotency_key: str = Field(min_length=1, max_length=255)


class AccessPolicyRegistrationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    # Keep the untrusted JSON unparsed until the route's guarded block.  A
    # Pydantic body error includes ``input`` by default; parsing here would
    # echo an arbitrary inline credential in FastAPI's 422 response.
    policy: dict[str, Any]
    idempotency_key: str = Field(min_length=1, max_length=255)


class AccessPolicyRevokeIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    idempotency_key: str = Field(min_length=1, max_length=255)


class ScopeIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    idempotency_key: str = Field(min_length=1, max_length=255)


class ConnectorTestIn(_StrictIn):
    """Exact scope for a read-only connector test.

    Connector tests may still emit an audit event, so callers can supply an
    idempotency key.  It is optional because the operation itself is read-only;
    an injected authority must make replay/audit semantics explicit.
    """

    tenant_id: str = Field(min_length=1)
    env: str
    application_id: str = Field(min_length=1)
    application_version: str = Field(min_length=1, max_length=64)
    operation_scope: tuple[str, ...] = Field(
        default=("connector:test",), min_length=1)
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=255)

    # FastAPI serializes Pydantic validation errors.  Hiding the rejected
    # input is essential here because callers may accidentally send a raw
    # credential under an unknown field.
    model_config = ConfigDict(
        extra="forbid", str_strip_whitespace=True,
        hide_input_in_errors=True)

    @model_validator(mode="after")
    def _operation_scope_is_explicit(self) -> "ConnectorTestIn":
        if any(not item.strip() for item in self.operation_scope):
            raise ValueError("operation_scope entries must not be empty")
        if len(set(self.operation_scope)) != len(self.operation_scope):
            raise ValueError("operation_scope entries must be unique")
        return self


class CapabilityAuthorizationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    application_id: str = Field(min_length=1)
    capability: str = Field(min_length=1)
    operation_scope: tuple[str, ...] = Field(min_length=1)
    access: str = "read"
    risk_level: str | None = None
    approval_required: bool = False
    approval_ref: str | None = Field(default=None, min_length=1)
    idempotency_key: str = ""

    @model_validator(mode="after")
    def _write_idempotency(self) -> "CapabilityAuthorizationIn":
        if self.access == "write" and not self.idempotency_key.strip():
            raise ValueError("write authorization requires idempotency_key")
        return self


class BindingMutationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    binding: AgentBindingContract
    idempotency_key: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def _binding_scope(self) -> "BindingMutationIn":
        if self.binding.tenant_id != self.tenant_id or self.binding.env != self.env:
            raise ValueError("binding tenant_id/env must match request scope")
        return self


class ConnectorRegistrationIn(_StrictIn):
    tenant_id: str = Field(min_length=1)
    env: str
    connector: ConnectorContract
    idempotency_key: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def _connector_scope(self) -> "ConnectorRegistrationIn":
        if self.connector.tenant_id != self.tenant_id or self.connector.env != self.env:
            raise ValueError("connector tenant_id/env must match request scope")
        return self


class ApprovalIssuanceIn(_StrictIn):
    """Issue an approval reference as a durable audit receipt.

    The role must be ``platform_admin`` or ``tenant_admin`` — the only roles
    permitted to grant approvals for write-capability bindings.
    """

    tenant_id: str = Field(min_length=1)
    env: str
    approval_ref: str = Field(min_length=1, max_length=255)
    role: str = Field(default="tenant_admin")
    idempotency_key: str = Field(min_length=1, max_length=255)

    @model_validator(mode="after")
    def _role_is_admin(self) -> "ApprovalIssuanceIn":
        if self.role not in {"platform_admin", "tenant_admin"}:
            raise ValueError("role must be platform_admin or tenant_admin")
        return self


def get_control_registry(db=Depends(get_db_for(AGENT_CONTROL))) -> ControlPlaneRegistry:
    """Dependency seam for tests and future service-owned persistence."""
    return ControlPlaneRegistry(db)


async def get_control_policy(
    db=Depends(get_db_for(AGENT_CONTROL)),
) -> ControlPlanePolicy | None:
    """Load all active capabilities from the control plane and construct a
    ``ControlPlanePolicy`` for authorization decisions.

    Degrades to ``None`` (→ 501 at the call site) if the database is
    unavailable or the control-plane tables do not exist yet, preserving
    backward compatibility with deployments that have not migrated.
    """
    from sqlalchemy import select as _select
    from agent.domain.agent_control_models import Capability as _Cap
    from agent.control_plane.adapter import capability_row_to_contract

    try:
        cap_rows = (await db.scalars(_select(_Cap).where(
            _Cap.status == "active",
        ))).all()
    except Exception:
        return None

    caps = []
    for row in cap_rows:
        try:
            caps.append(capability_row_to_contract(row))
        except Exception:
            continue

    if not caps:
        return None
    return ControlPlanePolicy(caps)


def get_approval_resolver(
    registry: ControlPlaneRegistry = Depends(get_control_registry),
) -> Callable[..., Any] | None:
    """Registry-backed approval resolver.

    Returns a closure that queries durable audit receipts for an approval
    issuance matching the exact reference, tenant, and environment.
    Deployments that stream approvals to a dedicated backend can override
    this dependency.
    """
    async def _resolver(approval_ref: str, tenant_id: str, env: str):
        return await registry.resolve_approval(
            approval_ref, tenant_id=tenant_id, env=env)
    return _resolver


def get_audit_query(
    registry: ControlPlaneRegistry = Depends(get_control_registry),
) -> Callable[..., Any] | None:
    """Delegate audit queries to the registry's durable audit table.

    The injectable seam is retained for deployments that stream audit
    receipts to a dedicated backend; the default delegates to the registry.
    """
    return getattr(registry, "list_audit_events", None)


def get_connector_test_authority(
    registry: ControlPlaneRegistry = Depends(get_control_registry),
) -> ConnectorTestAuthority | Callable[..., Any] | None:
    """Construct the registry-backed connector test authority.

    The authority resolves the active connector + binding from the control
    plane, then ``ConnectorRuntime`` re-authorizes through the injected
    policy checker before probing the endpoint.  Returns ``None`` (→ 501)
    if construction fails — the API never invents a transport or resolves
    a secret itself.
    """
    try:
        from .transport import (
            AllowAllPolicyChecker, HttpConnectorTransport, make_secret_resolver,
        )
        if settings.MAP_CONTROL_PLANE_POLICY_ENABLED:
            from .access_policy_runtime import make_access_policy_checker
            from .runtime_factory import _SessionPerCheckPolicyLoader
            policy_checker = make_access_policy_checker(
                _SessionPerCheckPolicyLoader())
        else:
            policy_checker = AllowAllPolicyChecker()
        return RegistryConnectorTestAuthority(
            registry=registry,
            transport=HttpConnectorTransport(),
            secret_resolver=make_secret_resolver(),
            policy_checker=policy_checker,
        )
    except Exception:
        return None


def _actor(auth: AuthContext, env: str = "sim") -> PolicyActor:
    if auth.is_platform_admin:
        return PolicyActor(actor_id=auth.user_id, role="platform_admin")
    if auth.actor_kind == "agent":
        return PolicyActor(actor_id=auth.user_id, role="agent",
                           tenant_id=auth.tenant_id, env=env)
    if auth.role in {"owner", "admin"}:
        return PolicyActor(actor_id=auth.user_id, role="tenant_admin",
                           tenant_id=auth.tenant_id, env=env)
    role = "agent" if auth.actor_kind == "agent" else "service"
    # An arbitrary request env is checked by _scope below; use sim only to
    # construct the bounded actor and then assert the requested scope.
    return PolicyActor(actor_id=auth.user_id, role=role,
                       tenant_id=auth.tenant_id, env=env)


def _scope(auth: AuthContext, tenant_id: str, env: str, *, admin: bool = False) -> PolicyActor:
    if env not in {"sim", "prod"}:
        raise HTTPException(422, f"unknown env: {env!r}")
    actor = _actor(auth, env)
    if admin and actor.role not in {"platform_admin", "tenant_admin"}:
        raise HTTPException(403, "administrator role required")
    if actor.role == "platform_admin":
        return actor
    if tenant_id != auth.tenant_id:
        raise HTTPException(403, "cross-tenant access denied")
    if actor.role in {"agent", "service"} and env != "sim":
        raise HTTPException(403, "agent/service env scope is not trusted for prod")
    # Non-platform auth contexts are bound to the explicit request scope. The
    # current JWT context has no env claim, so the API requires the caller to
    # state env and keeps the role check at this boundary.
    return actor


def _http_error(exc: Exception) -> HTTPException:
    # Keep the HTTP boundary secret-free even if a future registry adapter
    # accidentally includes a credential-shaped value in its exception text.
    def safe_detail(default: str) -> str:
        detail = str(exc)
        detail = re.sub(
            r"(?i)(secret_ref|secret|token|password|passwd|api[_-]?key|"
            r"credential|authorization|cookie)\s*[=:]\s*[^\s,;]+",
            r"\1=[REDACTED]", detail)
        detail = re.sub(r"(?i)([a-z][a-z0-9+.-]*://)([^/@\s]+)@",
                        r"\1[REDACTED]@", detail)
        if any(marker in detail.lower() for marker in (
                "[redacted]", "secret", "token", "password", "credential",
                "authorization", "cookie")):
            # Error classes are already bounded below; do not return a
            # partially-redacted message that could still disclose a secret.
            return default
        return detail or default

    if isinstance(exc, (RegistryScopeError, PolicyScopeError,
                        AuthorizationRuntimeError)):
        return HTTPException(403, safe_detail("control-plane scope denied"))
    if isinstance(exc, UnsupportedConnectorError):
        return HTTPException(501, "connector protocol test is unavailable")
    if isinstance(exc, ConnectorEndpointError):
        return HTTPException(422, "connector endpoint is not safe for probing")
    if isinstance(exc, (BindingResolutionError, SecretResolutionError,
                        ConnectorTimeoutError, NetworkTransportError,
                        ProviderResponseError, TransportRuntimeError,
                        ControlPlaneRuntimeError)):
        return HTTPException(503, "connector test provider is unavailable")
    if isinstance(exc, RegistryCompatibilityError):
        return HTTPException(409, safe_detail("control-plane compatibility conflict"))
    if isinstance(exc, RegistryIdempotencyConflict):
        return HTTPException(409, safe_detail("control-plane idempotency conflict"))
    if isinstance(exc, (RegistryEndpointError, RegistryValidationError,
                        PolicyValidationError, ValueError)):
        return HTTPException(422, safe_detail("control-plane validation failed"))
    if isinstance(exc, RegistryError):
        return HTTPException(422, safe_detail("control-plane operation rejected"))
    return HTTPException(500, "control-plane operation failed")


async def _parse_data_source_rotation(request: Request) -> DataSourceRotationIn:
    """Parse this secret-adjacent body without FastAPI echoing rejected input.

    FastAPI's automatic ``RequestValidationError`` serializes Pydantic's
    ``errors()`` payload, including the attacker-supplied ``input`` field.
    This narrow parser retains strict Pydantic validation but turns every
    parse/shape error at this endpoint into one stable, secret-free 422.
    """
    try:
        payload = await request.json()
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(422, "control-plane rotation request is invalid") from None
    try:
        parsed = DataSourceRotationIn.model_validate(payload)
        validate_secret_ref(parsed.secret_ref, required=True)
        return parsed
    except ValidationError:
        raise HTTPException(422, "control-plane rotation request is invalid") from None
    except (TypeError, ValueError):
        raise HTTPException(422, "control-plane rotation request is invalid") from None


def _unsupported(operation: str) -> None:
    raise HTTPException(501, f"control-plane service operation unavailable: {operation}")


@router.post("/applications", status_code=201)
async def register_application(
    req: ApplicationRegistrationIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    try:
        return await registry.register_application(
            req.manifest, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key,
            tenant_id=req.tenant_id, env=req.env)
    except Exception as exc:  # map only at HTTP boundary
        raise _http_error(exc) from exc


@router.get("/applications")
async def list_applications(
    tenant_id: str = Query(...), env: str = Query(...),
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, tenant_id, env)
    getter = getattr(registry, "list_applications", None)
    if getter is None:
        _unsupported("application query")
    try:
        return {"applications": await getter(tenant_id=tenant_id, env=env)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/applications/{application_id}")
async def get_application(
    application_id: str, tenant_id: str = Query(...), env: str = Query(...),
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, tenant_id, env)
    getter = getattr(registry, "get_application", None)
    if getter is None:
        _unsupported("application query")
    try:
        return await getter(application_id, tenant_id=tenant_id, env=env)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/capabilities")
async def discover_capabilities(
    tenant_id: str = Query(...), env: str = Query(...),
    application_id: str = Query(...), operation_scope: str | None = Query(None),
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, tenant_id, env)
    try:
        return {"capabilities": await registry.discover_capabilities(
            tenant_id=tenant_id, env=env, application_id=application_id,
            operation_scope=operation_scope)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/capabilities/authorize")
async def authorize_capability(
    req: CapabilityAuthorizationIn,
    auth: AuthContext = Depends(get_auth),
    policy: ControlPlanePolicy = Depends(get_control_policy),
    approval_resolver: Callable[..., Any] | None = Depends(get_approval_resolver),
):
    actor = _scope(auth, req.tenant_id, req.env)
    if policy is None:
        _unsupported("policy provider")
    evidence = None
    if req.approval_ref:
        if approval_resolver is None:
            _unsupported("approval authority resolver")
        evidence = approval_resolver(req.approval_ref, req.tenant_id, req.env)
        if inspect.isawaitable(evidence):
            evidence = await evidence
        if not isinstance(evidence, ApprovalEvidence):
            raise HTTPException(403, "approval reference is not valid")
    try:
        decision = policy.authorize_capability(
            actor, tenant_id=req.tenant_id, env=req.env,
            application_id=req.application_id, capability=req.capability,
            operation_scope=req.operation_scope, access=req.access,
            risk_level=req.risk_level, approval_required=req.approval_required,
            approval_evidence=evidence)
    except (PolicyDenied, PolicyScopeError, PolicyValidationError) as exc:
        raise HTTPException(403, str(exc)) from exc
    if not decision.allowed:
        raise HTTPException(403, decision.reason)
    return decision


@router.post("/data-sources", status_code=201)
async def register_data_source(
    req: DataSourceRegistrationIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
    approval_resolver: Callable[..., Any] | None = Depends(get_approval_resolver),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    if req.approval_ref:
        if approval_resolver is None:
            _unsupported("approval authority resolver")
        evidence = approval_resolver(req.approval_ref, req.tenant_id, req.env)
        if inspect.isawaitable(evidence):
            evidence = await evidence
        if (not isinstance(evidence, ApprovalEvidence) or not evidence.granted
                or evidence.tenant_id != req.tenant_id
                or evidence.env != req.env):
            raise HTTPException(403, "approval evidence scope/granted mismatch")
    try:
        return await registry.register_data_source(
            req.source, connector_id=req.connector_id, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key, allow_write=req.allow_write,
            tenant_id=req.tenant_id, env=req.env)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/data-sources")
async def list_data_sources(
    tenant_id: str = Query(...), env: str = Query(...),
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, tenant_id, env)
    getter = getattr(registry, "list_data_sources", None)
    if getter is None:
        _unsupported("data source query")
    try:
        return {"data_sources": await getter(tenant_id=tenant_id, env=env)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/access-policies", status_code=201)
async def register_access_policy(
    req: AccessPolicyRegistrationIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    try:
        policy = AccessPolicyContract.model_validate(req.policy)
        if policy.tenant_id != req.tenant_id or policy.env != req.env:
            raise ValueError("policy tenant_id/env must match request scope")
        return await registry.register_access_policy(
            policy, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key,
            tenant_id=req.tenant_id, env=req.env)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/access-policies")
async def list_access_policies(
    tenant_id: str = Query(...), env: str = Query(...),
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, tenant_id, env)
    try:
        return {"access_policies": await registry.list_access_policies(
            tenant_id=tenant_id, env=env)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/access-policies/{policy_id}/revoke")
async def revoke_access_policy(
    policy_id: str,
    req: AccessPolicyRevokeIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    try:
        return await registry.revoke_access_policy(
            policy_id, tenant_id=req.tenant_id, env=req.env,
            actor_id=auth.user_id, idempotency_key=req.idempotency_key)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/data-sources/rotate-secret")
async def rotate_data_source_secret(
    request: Request,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    req = await _parse_data_source_rotation(request)
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "rotate_data_source_secret", None)
    if operation is None:
        _unsupported("data source secret rotation")
    try:
        return await operation(
            req.source_id, tenant_id=req.tenant_id, env=req.env,
            secret_ref=req.secret_ref, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/data-sources/{source_id}/revoke")
async def revoke_data_source(
    source_id: str, req: ScopeIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "revoke_data_source", None)
    if operation is None:
        _unsupported("data source revocation")
    try:
        return await operation(
            source_id, tenant_id=req.tenant_id, env=req.env,
            actor_id=auth.user_id, idempotency_key=req.idempotency_key)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/connectors", status_code=201)
async def register_connector(
    req: ConnectorRegistrationIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "register_connector", None)
    if operation is None:
        _unsupported("connector registration")
    try:
        return await operation(
            req.connector, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key,
            tenant_id=req.tenant_id, env=req.env)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/connectors")
async def list_connectors(tenant_id: str = Query(...), env: str = Query(...),
                          auth: AuthContext = Depends(get_auth),
                          registry: ControlPlaneRegistry = Depends(get_control_registry)):
    _scope(auth, tenant_id, env)
    operation = getattr(registry, "list_connectors", None)
    if operation is None:
        _unsupported("connector query")
    try:
        return {"connectors": await operation(tenant_id=tenant_id, env=env)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/connectors/{connector_id}/revoke")
async def revoke_connector(
    connector_id: str, req: ScopeIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "revoke_connector", None)
    if operation is None:
        _unsupported("connector revocation")
    try:
        return await operation(
            connector_id, tenant_id=req.tenant_id, env=req.env,
            actor_id=auth.user_id, idempotency_key=req.idempotency_key)
    except Exception as exc:
        raise _http_error(exc) from exc


def _connector_test_public(
    result: Any, *, req: ConnectorTestIn, connector_id: str,
) -> dict[str, Any]:
    """Project an authority result into a stable, secret-free HTTP view."""
    if isinstance(result, ConnectorTestView):
        view = result
    elif isinstance(result, TransportResult):
        # ConnectorRuntime intentionally returns an opaque payload.  A
        # successful transport result is enough for a health view; payload is
        # never serialized or inspected here.
        view = ConnectorTestView(
            status="healthy", connector_id=connector_id,
            tenant_id=req.tenant_id, env=req.env,
            application_id=req.application_id,
            application_version=req.application_version,
            attempts=result.attempts)
    elif isinstance(result, Mapping):
        # Authorities may use a plain mapping across an RPC boundary.  Only
        # the allowlisted operational fields are accepted; arbitrary response
        # payloads, messages, and secret references are discarded.
        scope_fields = {
            "connector_id", "tenant_id", "env", "application_id",
            "application_version",
        }
        if not scope_fields.issubset(result):
            raise ValueError("connector test authority returned incomplete scope")
        allowed = {
            "status", *scope_fields, "attempts", "latency_ms", "error_code",
        }
        values = {key: result[key] for key in allowed if key in result}
        try:
            view = ConnectorTestView(**values)
        except (TypeError, ValueError) as exc:
            raise ValueError("connector test authority returned invalid view") from exc
    else:
        raise ValueError("connector test authority returned invalid view")
    if (
        view.connector_id != connector_id
        or view.tenant_id != req.tenant_id
        or view.env != req.env
        or view.application_id != req.application_id
        or view.application_version != req.application_version
    ):
        raise ValueError("connector test authority returned out-of-scope view")
    return {
        "status": view.status, "connector_id": view.connector_id,
        "tenant_id": view.tenant_id, "env": view.env,
        "application_id": view.application_id,
        "application_version": view.application_version,
        "attempts": view.attempts, "latency_ms": view.latency_ms,
        "error_code": view.error_code,
    }


def _connector_test_request(value: Any) -> ConnectorTestIn:
    """Parse a connector-test body without echoing rejected input."""
    try:
        if not isinstance(value, Mapping):
            raise ValueError("request body must be an object")
        return ConnectorTestIn.model_validate(value)
    except (ValidationError, TypeError, ValueError) as exc:
        # FastAPI's normal model validation response includes ``input`` for
        # extra fields.  That would echo an accidentally supplied credential.
        raise HTTPException(422, "connector test request is invalid") from exc


@router.post(
    "/connectors/{connector_id}/test",
    openapi_extra={"requestBody": {
        "content": {"application/json": {
            "schema": ConnectorTestIn.model_json_schema(),
        }},
        "required": True,
    }},
)
async def test_connector(
    connector_id: str, raw_req: Any = Body(...),
    auth: AuthContext = Depends(get_auth),
    authority: ConnectorTestAuthority | Callable[..., Any] | None = Depends(
        get_connector_test_authority),
):
    req = _connector_test_request(raw_req)
    _scope(auth, req.tenant_id, req.env, admin=True)
    if authority is None:
        _unsupported("connector test authority")
    operation = getattr(authority, "test_connector", None)
    if operation is None and callable(authority):
        operation = authority
    if not callable(operation):
        _unsupported("connector test authority")
    try:
        result = operation(
            connector_id=connector_id, tenant_id=req.tenant_id, env=req.env,
            application_id=req.application_id,
            application_version=req.application_version,
            operation_scope=req.operation_scope,
            idempotency_key=req.idempotency_key, actor_id=auth.user_id)
        if inspect.isawaitable(result):
            result = await result
        return _connector_test_public(result, req=req, connector_id=connector_id)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/bindings", status_code=201)
async def register_binding(
    req: BindingMutationIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "register_binding", None)
    if operation is None:
        _unsupported("binding registration")
    try:
        return await operation(
            req.binding, actor_id=auth.user_id,
            idempotency_key=req.idempotency_key,
            tenant_id=req.tenant_id, env=req.env)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/bindings")
async def list_bindings(tenant_id: str = Query(...), env: str = Query(...),
                        auth: AuthContext = Depends(get_auth),
                        registry: ControlPlaneRegistry = Depends(get_control_registry)):
    _scope(auth, tenant_id, env)
    operation = getattr(registry, "list_bindings", None)
    if operation is None:
        _unsupported("binding query")
    try:
        return {"bindings": await operation(tenant_id=tenant_id, env=env)}
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/bindings/authorize")
async def authorize_binding(
    req: BindingMutationIn,
    auth: AuthContext = Depends(get_auth),
    policy: ControlPlanePolicy | None = Depends(get_control_policy),
    approval_resolver: Callable[..., Any] | None = Depends(get_approval_resolver),
):
    """Authorize a binding against the declared capability policy.

    Checks that the capability is declared in the control plane, the binding's
    operation scope is within the capability's declared scope, and—if the
    binding carries an approval_ref—that the reference resolves to valid
    ``ApprovalEvidence``.
    """
    actor = _scope(auth, req.tenant_id, req.env)
    if policy is None:
        _unsupported("policy provider")
    evidence = None
    if req.binding.approval_ref:
        if approval_resolver is None:
            _unsupported("approval authority resolver")
        evidence = approval_resolver(
            req.binding.approval_ref, req.tenant_id, req.env)
        if inspect.isawaitable(evidence):
            evidence = await evidence
        if not isinstance(evidence, ApprovalEvidence):
            raise HTTPException(403, "approval reference is not valid")
    try:
        decision = policy.authorize_capability(
            actor, tenant_id=req.tenant_id, env=req.env,
            application_id=req.binding.application_id,
            capability=req.binding.capability_name,
            operation_scope=req.binding.operation_scope,
            access="read", approval_required=False, approval_evidence=None)
    except (PolicyDenied, PolicyScopeError, PolicyValidationError) as exc:
        raise HTTPException(403, str(exc)) from exc
    if not decision.allowed:
        raise HTTPException(403, decision.reason)
    return {
        "allowed": True,
        "binding_id": req.binding.binding_id,
        "application_id": req.binding.application_id,
        "capability": req.binding.capability_name,
        "operation_scope": list(req.binding.operation_scope),
        "approval_ref_valid": evidence is not None,
    }


@router.post("/approvals", status_code=201)
async def issue_approval(
    req: ApprovalIssuanceIn,
    auth: AuthContext = Depends(get_auth),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    """Issue an approval reference as a durable control-plane audit receipt.

    The approval reference can later be supplied as ``approval_ref`` in
    capability authorization, data-source registration, or binding mutation
    requests.  Only platform/tenant administrators may issue approvals.
    """
    _scope(auth, req.tenant_id, req.env, admin=True)
    try:
        result = await registry.register_approval(
            approval_ref=req.approval_ref, role=req.role,
            tenant_id=req.tenant_id, env=req.env,
            actor_id=auth.user_id, idempotency_key=req.idempotency_key)
        commit = getattr(getattr(registry, "session", None), "commit", None)
        if callable(commit):
            await commit()
        return result
    except Exception as exc:
        raise _http_error(exc) from exc


@router.post("/bindings/{binding_id}/revoke")
async def revoke_binding(binding_id: str, req: ScopeIn,
                         auth: AuthContext = Depends(get_auth),
                         registry: ControlPlaneRegistry = Depends(get_control_registry)):
    _scope(auth, req.tenant_id, req.env, admin=True)
    operation = getattr(registry, "revoke_binding", None)
    if operation is None:
        _unsupported("binding revocation")
    try:
        return await operation(
            binding_id, tenant_id=req.tenant_id, env=req.env,
            actor_id=auth.user_id, idempotency_key=req.idempotency_key)
    except Exception as exc:
        raise _http_error(exc) from exc


@router.get("/health")
async def control_plane_health(
    tenant_id: str = Query(...), env: str = Query(...),
    connector_id: str | None = Query(None),
    application_id: str | None = Query(None),
    application_version: str | None = Query(None),
    operation_scope: tuple[str, ...] = Query(("connector:test",)),
    auth: AuthContext = Depends(get_auth),
    authority: ConnectorTestAuthority | Callable[..., Any] | None = Depends(
        get_connector_test_authority),
    registry: ControlPlaneRegistry = Depends(get_control_registry),
):
    """Control-plane health: per-connector probe or aggregate summary.

    **Per-connector mode** (connector_id + application_id + application_version
    all supplied): runs one bounded, policy-authorized probe via the same
    ``ConnectorTestAuthority`` used by ``POST .../connectors/{id}/test``.

    **Aggregate mode** (no connector_id): returns a metadata-only summary of
    all registered connectors, data sources, and bindings for the tenant/env.
    No metadata is presented as live health; probe history from the
    ``HealthAggregator`` is included when available.
    """
    _scope(auth, tenant_id, env)

    # --- Per-connector probe path ---
    if connector_id and application_id and application_version:
        if authority is None:
            _unsupported("connector health authority")
        operation = getattr(authority, "health_connector", None)
        if operation is None:
            operation = getattr(authority, "health", None)
        if operation is None:
            operation = getattr(authority, "test_connector", None)
        if operation is None and callable(authority):
            operation = authority
        if not callable(operation):
            _unsupported("connector health authority")
        try:
            req = ConnectorTestIn(
                tenant_id=tenant_id, env=env, application_id=application_id,
                application_version=application_version,
                operation_scope=operation_scope)
            result = operation(
                connector_id=connector_id, tenant_id=tenant_id, env=env,
                application_id=application_id,
                application_version=application_version,
                operation_scope=req.operation_scope, idempotency_key=None,
                actor_id=auth.user_id)
            if inspect.isawaitable(result):
                result = await result
            return _connector_test_public(result, req=req, connector_id=connector_id)
        except Exception as exc:
            raise _http_error(exc) from exc

    # --- Aggregate health summary ---
    try:
        connectors = await registry.list_connectors(
            tenant_id=tenant_id, env=env)
        data_sources = await registry.list_data_sources(
            tenant_id=tenant_id, env=env)
        bindings = await registry.list_bindings(
            tenant_id=tenant_id, env=env)
    except Exception as exc:
        raise _http_error(exc) from exc

    active_connectors = [c for c in connectors if c.status == "active"]
    active_bindings = [b for b in bindings
                       if b.status == "active" and not b.revoked]
    return {
        "tenant_id": tenant_id,
        "env": env,
        "status": "degraded" if not active_connectors else "ok",
        "total_connectors": len(connectors),
        "active_connectors": len(active_connectors),
        "total_data_sources": len(data_sources),
        "active_data_sources": sum(
            1 for s in data_sources if s.status == "active"),
        "total_bindings": len(bindings),
        "active_bindings": len(active_bindings),
        "connectors": [
            {
                "connector_id": c.connector_id,
                "version": c.version,
                "protocol": c.protocol,
                "status": c.status,
            }
            for c in connectors
        ],
    }


def _audit_public(event: Any) -> dict[str, Any]:
    details = getattr(event, "details", {}) or {}
    # Registry audit events are already secret-free; keep this second boundary
    # so future details cannot accidentally expose a secret_ref through HTTP.
    details = redact_event_payload(details)
    return {
        "action": event.action, "entity_type": event.entity_type,
        "entity_id": event.entity_id, "tenant_id": event.tenant_id,
        "env": event.env, "version": event.version,
        "actor_id": event.actor_id, "idempotency_key": event.idempotency_key,
        "secret_ref_present": bool(event.secret_ref_present),
        "occurred_at": getattr(event, "occurred_at", None),
        "details": details,
    }


@router.get("/audit")
async def control_plane_audit(tenant_id: str = Query(...), env: str = Query(...),
                              auth: AuthContext = Depends(get_auth),
                              registry: ControlPlaneRegistry = Depends(get_control_registry),
                              audit_query: Callable[..., Any] | None = Depends(get_audit_query)):
    _scope(auth, tenant_id, env)
    if audit_query is None:
        # The registry's durable audit table is the local authority.  Keep the
        # injectable provider for deployments that stream audit receipts to a
        # dedicated backend, but never fall back to a process-local list.
        audit_query = getattr(registry, "list_audit_events", None)
    if audit_query is None or not callable(audit_query):
        _unsupported("persistent audit query")
    try:
        events = audit_query(tenant_id=tenant_id, env=env)
    except TypeError:
        # Existing remote audit providers use the historical positional
        # `(tenant_id, env)` contract.  The durable registry path above is
        # keyword-only, so retain that public seam without weakening scope.
        events = audit_query(tenant_id, env)
    if inspect.isawaitable(events):
        events = await events
    try:
        events = list(events)
        for event in events:
            if event.tenant_id != tenant_id or event.env != env:
                raise HTTPException(500, "audit provider returned out-of-scope event")
    except HTTPException:
        raise
    except Exception as exc:
        raise HTTPException(500, "audit provider returned invalid events") from exc
    return {"events": [_audit_public(event) for event in events]}


__all__ = ["router", "get_control_policy", "get_control_registry",
           "get_approval_resolver", "get_audit_query",
           "get_connector_test_authority"]
