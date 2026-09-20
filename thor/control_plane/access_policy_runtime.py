"""Persistent AccessPolicy -> ConnectorRuntime authorization adapter (3J4).

``ControlPlaneRegistry`` remains the persistence authority and
``ConnectorRuntime`` remains the execution authority.  This module is only
the narrow, injectable port between them: it loads secret-free policy views,
turns them into validated receipts, and evaluates one
``RuntimeAuthorizationRequest``.  It deliberately owns no ORM session and
keeps no cache, so a revoke is observed on the next call.

The resource vocabulary is intentionally frozen.  Every receipt must carry
one selector for each of these dimensions, written as ``name:pattern``:

* ``connector_id:<fnmatch pattern>``
* ``data_source_id:<fnmatch pattern>``
* ``endpoint:<fnmatch pattern>``
* ``operation:<fnmatch pattern>``

Selectors are conjunctive; exact values are represented by patterns without
wildcards.  Unknown, duplicate, missing, or empty selectors fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from fnmatch import fnmatchcase
import inspect
from typing import Any, Awaitable, Callable, Sequence, TYPE_CHECKING

from .contracts import (
    ACCESS_POLICY_RESOURCE_FIELDS,
    validate_access_policy_resource_scope,
)

if TYPE_CHECKING:  # pragma: no cover - only for static tooling
    from .registry import AccessPolicyView
    from .runtime import RuntimeAuthorizationRequest


class AccessPolicyRuntimeError(ValueError):
    """Configuration/receipt error; public decisions never expose this text."""


POLICY_EFFECTS = frozenset({"allow", "deny"})
POLICY_STATUSES = frozenset({"active", "inactive", "retired"})
POLICY_REASONS = frozenset({
    "", "approved", "compliance", "emergency", "manual", "migration",
    "operator", "security", "system", "unspecified",
})
RESOURCE_FIELDS = ACCESS_POLICY_RESOURCE_FIELDS
def _nonempty(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise AccessPolicyRuntimeError(f"invalid {name}")
    return value.strip()


def _tuple_scope(value: Any, name: str) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or not value:
        raise AccessPolicyRuntimeError(f"invalid {name}")
    result = tuple(_nonempty(item, name) for item in value)
    if len(set(result)) != len(result):
        raise AccessPolicyRuntimeError(f"invalid {name}")
    return result


@dataclass(frozen=True)
class AccessPolicyReceipt:
    """Strict, secret-free runtime DTO derived from an ``AccessPolicyView``.

    The DTO prevents runtime code from accepting ORM rows or arbitrary
    dictionaries.  ``from_view`` is the explicit registry boundary.
    """

    policy_id: str
    application_id: str
    tenant_id: str
    env: str
    version: str
    effect: str
    operation_scope: tuple[str, ...]
    resource_scope: tuple[str, ...]
    approval_required: bool = False
    approval_role: str | None = None
    status: str = "active"
    reason: str = ""

    def __post_init__(self) -> None:
        for name in (
            "policy_id", "application_id", "tenant_id", "env", "version",
        ):
            _nonempty(getattr(self, name), name)
        if self.effect not in POLICY_EFFECTS:
            raise AccessPolicyRuntimeError("invalid policy effect")
        if self.status not in POLICY_STATUSES:
            raise AccessPolicyRuntimeError("invalid policy status")
        if not isinstance(self.approval_required, bool):
            raise AccessPolicyRuntimeError("invalid approval_required")
        if self.approval_required:
            _nonempty(self.approval_role, "approval_role")
        elif self.approval_role not in (None, ""):
            raise AccessPolicyRuntimeError("invalid approval_role")
        if not isinstance(self.reason, str) or self.reason not in POLICY_REASONS:
            raise AccessPolicyRuntimeError("invalid policy reason")
        _tuple_scope(self.operation_scope, "operation_scope")
        _tuple_scope(self.resource_scope, "resource_scope")
        if _resource_selectors(self.resource_scope) is None:
            raise AccessPolicyRuntimeError("invalid resource_scope")

    @classmethod
    def from_view(cls, view: "AccessPolicyView") -> "AccessPolicyReceipt":
        """Convert exactly one secret-free registry view to a runtime receipt."""
        # Import lazily to keep this adapter free of an import cycle and to
        # make the boundary explicit (ORM rows and mappings are not accepted).
        from .registry import AccessPolicyView as RegistryAccessPolicyView

        if not isinstance(view, RegistryAccessPolicyView):
            raise AccessPolicyRuntimeError("loader returned non-view policy")
        role = view.approval_role or None
        return cls(
            policy_id=view.policy_id, application_id=view.application_id,
            tenant_id=view.tenant_id, env=view.env, version=view.version,
            effect=view.effect, operation_scope=tuple(view.operation_scope),
            resource_scope=tuple(view.resource_scope),
            approval_required=view.approval_required, approval_role=role,
            status=view.status,
        )


@dataclass(frozen=True)
class ApprovalVerificationRequest:
    """Complete scope supplied to the independent approval authority."""

    approval_ref: str
    role: str
    tenant_id: str
    env: str
    application_id: str
    application_version: str
    policy_id: str
    policy_version: str
    operation: str
    operation_scope: tuple[str, ...]
    resource_scope: tuple[str, ...]
    connector_id: str
    data_source_id: str
    endpoint: str

    def __post_init__(self) -> None:
        for name in (
            "approval_ref", "role", "tenant_id", "env", "application_id",
            "application_version", "policy_id", "policy_version", "operation",
            "connector_id", "data_source_id", "endpoint",
        ):
            _nonempty(getattr(self, name), name)
        _tuple_scope(self.operation_scope, "approval operation_scope")
        _tuple_scope(self.resource_scope, "approval resource_scope")


@dataclass(frozen=True)
class ApprovalReceipt:
    """Verifiable response from an approval authority, not caller evidence."""

    approval_ref: str
    role: str
    granted: bool
    approver_id: str
    approved_at: datetime
    verified_at: datetime
    tenant_id: str
    env: str
    application_id: str
    application_version: str
    policy_id: str
    policy_version: str
    operation: str
    operation_scope: tuple[str, ...]
    resource_scope: tuple[str, ...]
    connector_id: str
    data_source_id: str
    endpoint: str

    def __post_init__(self) -> None:
        _nonempty(self.approval_ref, "approval_ref")
        _nonempty(self.role, "approval role")
        _nonempty(self.approver_id, "approver_id")
        if not isinstance(self.granted, bool):
            raise AccessPolicyRuntimeError("invalid approval granted state")
        for name in ("approved_at", "verified_at"):
            timestamp = getattr(self, name)
            if (not isinstance(timestamp, datetime) or timestamp.tzinfo is None
                    or timestamp.utcoffset() is None):
                raise AccessPolicyRuntimeError(f"invalid {name}")
        if self.verified_at < self.approved_at:
            raise AccessPolicyRuntimeError("approval was verified before approval")
        for name in (
            "tenant_id", "env", "application_id", "application_version",
            "policy_id", "policy_version", "operation", "connector_id",
            "data_source_id", "endpoint",
        ):
            _nonempty(getattr(self, name), name)
        _tuple_scope(self.operation_scope, "approval operation_scope")
        _tuple_scope(self.resource_scope, "approval resource_scope")


PolicyLoader = Callable[[str, str, str], Awaitable[Any] | Any]
ApprovalAuthority = Callable[[ApprovalVerificationRequest], Awaitable[Any] | Any]


def _strict_signature(callable_value: Any, *, parameter_names: tuple[str, ...],
                      label: str) -> None:
    if not callable(callable_value):
        raise ValueError(f"{label} must be callable")
    try:
        signature = inspect.signature(callable_value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} signature is unavailable") from exc
    parameters = tuple(signature.parameters.values())
    if len(parameters) != len(parameter_names):
        raise ValueError(f"{label} signature is invalid")
    for parameter, expected in zip(parameters, parameter_names):
        if parameter.name != expected or parameter.kind not in {
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        } or parameter.default is not inspect.Parameter.empty:
            raise ValueError(f"{label} signature is invalid")
    if any(parameter.kind in {
            inspect.Parameter.VAR_POSITIONAL,
            inspect.Parameter.VAR_KEYWORD,
            inspect.Parameter.KEYWORD_ONLY,
    } for parameter in parameters):
        raise ValueError(f"{label} signature is invalid")


def _strict_keyword_signature(callable_value: Any, *,
                              parameter_names: tuple[str, ...], label: str) -> None:
    """Require the public Registry's exact keyword-only read signature."""
    if not callable(callable_value):
        raise ValueError(f"{label} must be callable")
    try:
        parameters = tuple(inspect.signature(callable_value).parameters.values())
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} signature is unavailable") from exc
    if len(parameters) != len(parameter_names):
        raise ValueError(f"{label} signature is invalid")
    for parameter, expected in zip(parameters, parameter_names):
        if (parameter.name != expected or parameter.kind is not inspect.Parameter.KEYWORD_ONLY
                or parameter.default is not inspect.Parameter.empty):
            raise ValueError(f"{label} signature is invalid")


class RegistryAccessPolicyLoader:
    """Scoped runtime loader backed only by the Registry public read API.

    It has no session/ORM access and intentionally performs no caching.  The
    registry list can include policies for multiple applications, so the
    adapter validates every public view then exact-filters application scope.
    """

    def __init__(self, registry: Any) -> None:
        method = getattr(registry, "list_access_policies", None)
        _strict_keyword_signature(
            method, parameter_names=("tenant_id", "env"),
            label="registry.list_access_policies",
        )
        self._list_access_policies = method

    async def __call__(self, tenant_id: str, env: str,
                       application_id: str) -> tuple["AccessPolicyView", ...]:
        _nonempty(tenant_id, "tenant_id")
        _nonempty(env, "env")
        _nonempty(application_id, "application_id")
        values = await _maybe_await(self._list_access_policies(
            tenant_id=tenant_id, env=env))
        if type(values) is not tuple:
            raise AccessPolicyRuntimeError("registry returned invalid policy collection")
        # Import here so the adapter has no ORM dependency or import cycle.
        from .registry import AccessPolicyView as RegistryAccessPolicyView

        if any(not isinstance(value, RegistryAccessPolicyView) for value in values):
            raise AccessPolicyRuntimeError("registry returned invalid policy view")
        return tuple(value for value in values
                     if value.application_id == application_id)


def _resource_selectors(scope: Sequence[str]) -> dict[str, str] | None:
    try:
        validated = validate_access_policy_resource_scope(scope)
    except (TypeError, ValueError):
        return None
    selectors = {raw.partition(":")[0]: raw.partition(":")[2] for raw in validated}
    return selectors


def _request_context(request: "RuntimeAuthorizationRequest") -> dict[str, str] | None:
    context = request.context
    values = {
        "connector_id": context.resolved_connector_id,
        "data_source_id": context.resolved_data_source_id,
        "endpoint": context.connector.endpoint or "",
        "operation": request.operation,
    }
    if any(not isinstance(value, str) or not value.strip()
           for value in values.values()):
        return None
    return values


def _resource_matches(policy: AccessPolicyReceipt,
                      request: "RuntimeAuthorizationRequest") -> bool:
    selectors = _resource_selectors(policy.resource_scope)
    context = _request_context(request)
    if selectors is None or context is None:
        return False
    return all(fnmatchcase(context[field], pattern)
               for field, pattern in selectors.items())


def _operation_matches(policy: AccessPolicyReceipt,
                       request: "RuntimeAuthorizationRequest") -> bool:
    requested = tuple(request.operation_scope)
    return bool(requested) and all(item in policy.operation_scope for item in requested)


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


class AccessPolicyRuntimeChecker:
    """Callable policy checker suitable for ``ConnectorRuntime`` injection."""

    def __init__(self, *, policy_loader: PolicyLoader,
                 approval_authority: ApprovalAuthority | None = None) -> None:
        _strict_signature(
            policy_loader,
            parameter_names=("tenant_id", "env", "application_id"),
            label="policy_loader",
        )
        if approval_authority is not None:
            _strict_signature(
                approval_authority, parameter_names=("request",),
                label="approval_authority",
            )
        self.policy_loader = policy_loader
        self.approval_authority = approval_authority

    async def _load(self, request: "RuntimeAuthorizationRequest") -> tuple[AccessPolicyReceipt, ...] | None:
        try:
            application_id = request.context.capability.application_id
            loaded = await _maybe_await(
                self.policy_loader(request.tenant_id, request.env, application_id))
            # The registry public read boundary returns a tuple.  Accepting a
            # mutable collection here would permit it to change while the
            # checker is deriving a decision.
            if type(loaded) is not tuple or not loaded:
                return None
            receipts = tuple(AccessPolicyReceipt.from_view(item) for item in loaded)
            if len({receipt.policy_id for receipt in receipts}) != len(receipts):
                return None
            # A persisted binding may pin one policy identity.  Do not allow
            # an unrelated allow policy for the same application to authorize
            # a connector test after that binding's policy is revoked.
            binding_policy_id = getattr(request.context, "policy_id", None)
            if binding_policy_id is not None:
                receipts = tuple(receipt for receipt in receipts
                                 if receipt.policy_id == binding_policy_id)
                if not receipts:
                    return None
            return receipts if receipts else None
        except Exception:
            # Deliberately do not expose loader/receipt text: runtime maps this
            # to its stable authorization_denied error.
            return None

    async def _approval_granted(self, policy: AccessPolicyReceipt,
                                request: "RuntimeAuthorizationRequest") -> bool:
        if not policy.approval_required:
            # An extra reference is not evidence by itself, but neither is it
            # a reason to reject a policy that requires no approval.
            return True
        if self.approval_authority is None or not request.approval_ref:
            return False
        context = _request_context(request)
        if context is None or not policy.approval_role:
            return False
        approval_request = ApprovalVerificationRequest(
            approval_ref=request.approval_ref,
            role=policy.approval_role,
            tenant_id=request.tenant_id,
            env=request.env,
            application_id=request.context.capability.application_id,
            application_version=request.application_version,
            policy_id=policy.policy_id,
            policy_version=policy.version,
            operation=request.operation,
            operation_scope=tuple(request.operation_scope),
            resource_scope=tuple(policy.resource_scope),
            connector_id=context["connector_id"],
            data_source_id=context["data_source_id"],
            endpoint=context["endpoint"],
        )
        try:
            raw = await _maybe_await(self.approval_authority(approval_request))
            if not isinstance(raw, ApprovalReceipt):
                return False
            return (
                raw.approval_ref == approval_request.approval_ref
                and raw.role == approval_request.role
                and raw.granted
                and raw.tenant_id == approval_request.tenant_id
                and raw.env == approval_request.env
                and raw.application_id == approval_request.application_id
                and raw.application_version == approval_request.application_version
                and raw.policy_id == approval_request.policy_id
                and raw.policy_version == approval_request.policy_version
                and raw.operation == approval_request.operation
                and tuple(raw.operation_scope) == tuple(approval_request.operation_scope)
                and tuple(raw.resource_scope) == tuple(approval_request.resource_scope)
                and raw.connector_id == approval_request.connector_id
                and raw.data_source_id == approval_request.data_source_id
                and raw.endpoint == approval_request.endpoint
            )
        except Exception:
            return False

    async def check(self, request: "RuntimeAuthorizationRequest") -> bool:
        """Return only a boolean; every malformed/failed dependency denies."""
        try:
            from .runtime import RuntimeAuthorizationRequest as RuntimeRequest
            if not isinstance(request, RuntimeRequest):
                return False
            if (request.tenant_id != request.context.binding.tenant_id
                    or request.env != request.context.binding.env):
                return False
            capability = request.context.capability
            if (capability.application_id != request.context.binding.application_id
                    or capability.tenant_id != request.tenant_id
                    or capability.env != request.env):
                return False
            policies = await self._load(request)
            if not policies:
                return False
            # An invalid/cross-scope receipt is not ignored.  Ignoring one
            # could turn a malformed persistence response into an allow.
            app_id = request.context.capability.application_id
            for policy in policies:
                if (policy.tenant_id != request.tenant_id
                        or policy.env != request.env
                        or policy.application_id != app_id):
                    return False
            matching = [
                policy for policy in policies
                if _operation_matches(policy, request)
                and _resource_matches(policy, request)
            ]
            # A revoked receipt blocks only the scope it previously governed;
            # an unrelated retired connector policy must not disable another
            # active connector in the same application.
            if any(policy.status != "active" for policy in matching):
                return False
            if any(policy.effect == "deny" for policy in matching):
                return False
            allows = [policy for policy in matching if policy.effect == "allow"]
            if not allows:
                return False
            # Overlapping allows cannot be used to bypass a more specific
            # approval-required receipt.  Each matching approval-required
            # policy is independently bound to this exact request.
            for policy in allows:
                if policy.approval_required and not await self._approval_granted(
                        policy, request):
                    return False
            return True
        except Exception:
            return False

    async def __call__(self, request: "RuntimeAuthorizationRequest") -> bool:
        return await self.check(request)


def make_access_policy_checker(
    policy_loader: PolicyLoader, *,
    approval_authority: ApprovalAuthority | None = None,
) -> AccessPolicyRuntimeChecker:
    """Build the runtime policy port without introducing a second authority."""
    return AccessPolicyRuntimeChecker(
        policy_loader=policy_loader, approval_authority=approval_authority,
    )


def make_registry_access_policy_loader(registry: Any) -> RegistryAccessPolicyLoader:
    """Build the strict public-Registry loader used by the runtime checker."""
    return RegistryAccessPolicyLoader(registry)


__all__ = [
    "AccessPolicyReceipt", "AccessPolicyRuntimeChecker",
    "AccessPolicyRuntimeError", "ApprovalAuthority", "ApprovalReceipt",
    "ApprovalVerificationRequest", "POLICY_EFFECTS", "POLICY_REASONS",
    "POLICY_STATUSES", "PolicyLoader", "RESOURCE_FIELDS",
    "RegistryAccessPolicyLoader", "make_access_policy_checker",
    "make_registry_access_policy_loader",
]
