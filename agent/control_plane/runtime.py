"""Fail-closed Connector/Binding runtime for the Agent control plane (3J3).

The runtime is deliberately an adapter boundary.  It owns no registry ORM,
database connection, HTTP client, or secret store.  Every call resolves its
binding and re-runs the pure contract authorization checks before resolving a
secret or touching the injected transport.
"""
from __future__ import annotations

import asyncio
import hashlib
import inspect
import json
import math
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence

from .contracts import (
    AgentBindingContract,
    CapabilityContract,
    ConnectorContract,
    ContractValidationError,
    assert_binding_allowed,
)


class ControlPlaneRuntimeError(Exception):
    """Stable, classified runtime failure; secret values are never included."""

    code = "runtime_error"
    retryable = False

    def __init__(self, message: str = "control-plane runtime error", *,
                 cause: Exception | None = None, attempts: int = 0):
        super().__init__(message)
        self.cause = cause
        self.attempts = attempts


class BindingResolutionError(ControlPlaneRuntimeError):
    code = "binding_resolution_failed"


class AuthorizationRuntimeError(ControlPlaneRuntimeError):
    code = "authorization_denied"


class SecretResolutionError(ControlPlaneRuntimeError):
    code = "secret_resolution_failed"


class TransportRuntimeError(ControlPlaneRuntimeError):
    code = "transport_failed"
    retryable = False


class NetworkTransportError(TransportRuntimeError):
    code = "network_unavailable"
    retryable = True


class ConnectorTimeoutError(TransportRuntimeError):
    code = "timeout"


class RetryExhaustedError(TransportRuntimeError):
    code = "retry_exhausted"


class CircuitOpenError(ControlPlaneRuntimeError):
    code = "circuit_open"


class IdempotencyError(ControlPlaneRuntimeError):
    code = "idempotency_required"


class DeadLetterNotFoundError(ControlPlaneRuntimeError):
    code = "dead_letter_not_found"


class ReplayError(ControlPlaneRuntimeError):
    code = "replay_failed"


class SecretResolver(Protocol):
    def resolve(self, secret_ref: str) -> str | Awaitable[str]: ...


class ConnectorTransport(Protocol):
    def request(self, *, connector: ConnectorContract, secret: str,
                operation: str, payload: Mapping[str, Any], timeout_ms: int,
                idempotency_key: str | None = None) -> Any: ...

    def connection_test(self, *, connector: ConnectorContract, secret: str,
                        timeout_ms: int) -> Any: ...


_CONNECTOR_TEST_ERROR_CODES = frozenset({
    "runtime_error", "binding_resolution_failed", "authorization_denied",
    "secret_resolution_failed", "transport_failed", "network_unavailable",
    "timeout", "retry_exhausted", "circuit_open", "idempotency_required",
    "dead_letter_not_found", "replay_failed",
})


@dataclass(frozen=True)
class ConnectorTestView:
    """Secret-free result returned by a ConnectorTest authority.

    The authority owns connector/binding lookup, secret resolution, transport
    execution, and audit emission.  This DTO deliberately has no transport
    payload or error message field: callers get stable operational metadata,
    never a third-party response or a resolver value.
    """

    status: str
    connector_id: str
    tenant_id: str
    env: str
    application_id: str
    application_version: str
    attempts: int = 1
    latency_ms: float | None = None
    error_code: str | None = None

    def __post_init__(self) -> None:
        if self.status not in {"healthy", "degraded", "unhealthy"}:
            raise ValueError("connector test status is invalid")
        for name in (
            "connector_id", "tenant_id", "env", "application_id",
            "application_version",
        ):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if (isinstance(self.attempts, bool) or not isinstance(self.attempts, int)
                or self.attempts < 1):
            raise ValueError("attempts must be positive")
        if self.latency_ms is not None and (
                isinstance(self.latency_ms, bool)
                or not isinstance(self.latency_ms, (int, float))
                or not math.isfinite(float(self.latency_ms))
                or self.latency_ms < 0):
            raise ValueError("latency_ms must be non-negative")
        if self.status == "healthy" and self.error_code is not None:
            raise ValueError("healthy connector test cannot have error_code")
        if (self.status != "healthy"
                and self.error_code not in _CONNECTOR_TEST_ERROR_CODES):
            raise ValueError("error_code is invalid")


class ConnectorTestAuthority(Protocol):
    """Injected authority for scoped connector tests.

    Implementations must resolve only the supplied tenant/env/application /
    application-version/connector scope, use ``secret_ref`` through an
    injected secret resolver, and emit a scoped audit event.  The API does not
    provide a fallback transport or secret store; an absent implementation is
    an explicit 501.
    """

    def test_connector(
        self, *, connector_id: str, tenant_id: str, env: str,
        application_id: str, application_version: str,
        operation_scope: Sequence[str], idempotency_key: str | None,
        actor_id: str,
    ) -> ConnectorTestView | Mapping[str, Any] | TransportResult: ...


@dataclass(frozen=True)
class BindingContext:
    """Resolved, secret-free objects needed for one connector invocation."""

    capability: CapabilityContract
    binding: AgentBindingContract
    connector: ConnectorContract
    application_version: str
    resolved_data_source_id: str
    resolved_connector_id: str
    policy_allowed: bool = True

    def __post_init__(self) -> None:
        for name in ("application_version", "resolved_data_source_id", "resolved_connector_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")


@dataclass(frozen=True)
class RuntimeAuthorizationRequest:
    """Complete immutable authorization input passed to the policy port.

    A policy decision needs more than capability/scope: endpoint identity,
    application version, operation, approval evidence reference and the
    idempotency identity all affect whether a connector call is safe.  Keeping
    these values together prevents adapters from accidentally authorizing a
    request against a different connector or replay context.
    """

    context: BindingContext
    tenant_id: str
    env: str
    application_version: str
    operation: str
    operation_scope: tuple[str, ...]
    payload: Mapping[str, Any]
    approval_ref: str | None
    idempotency_key: str | None

    def __post_init__(self) -> None:
        for name in ("tenant_id", "env", "application_version", "operation"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if not self.operation_scope or any(
                not isinstance(scope, str) or not scope.strip()
                for scope in self.operation_scope):
            raise ValueError("operation_scope is required")
        if not isinstance(self.payload, Mapping):
            raise ValueError("payload must be an object")


@dataclass(frozen=True)
class TransportResult:
    payload: Any
    attempts: int
    operation: str
    idempotency_key: str | None = None


@dataclass
class DeadLetterRecord:
    dead_letter_id: str
    binding_id: str
    tenant_id: str
    env: str
    application_id: str
    capability_name: str
    operation: str
    operation_scope: tuple[str, ...]
    payload: Mapping[str, Any]
    idempotency_key: str | None
    approval_ref: str | None
    error_code: str
    attempts: int
    evidence: Mapping[str, Any]
    application_version: str
    requires_replay_approval: bool
    created_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    replay_count: int = 0
    replayed: bool = False


@dataclass
class _Circuit:
    failures: int = 0
    opened_at: float | None = None


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), default=str).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _reject_sensitive_payload(value: Any) -> None:
    """Reject credential-shaped payload fields before DLQ/transport handling.

    DLQ records are intentionally replayable, so retaining a token and merely
    redacting its repr would still leave a secret at rest.  Payloads therefore
    fail closed for both exact sensitive names and common credential suffixes.
    """
    sensitive = {
        "token", "access_token", "refresh_token", "password", "passwd",
        "secret", "secret_ref", "api_key", "apikey", "authorization",
        "bearer", "credential", "credentials", "private_key", "client_secret",
        "cookie", "session_cookie",
    }
    if isinstance(value, Mapping):
        for key, child in value.items():
            normalized = str(key).strip().lower().replace("-", "_")
            if normalized in sensitive or any(
                marker in normalized for marker in ("token", "password", "secret", "credential", "api_key")
            ):
                raise AuthorizationRuntimeError("sensitive payload fields are forbidden")
            _reject_sensitive_payload(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            _reject_sensitive_payload(child)


async def _maybe_await(value: Any) -> Any:
    return await value if inspect.isawaitable(value) else value


def _as_contract(value: Any, model: Any, label: str) -> Any:
    if isinstance(value, model):
        return value
    try:
        return model.model_validate(value)
    except Exception as exc:
        raise BindingResolutionError(f"invalid {label} contract") from exc


class ConnectorRuntime:
    """Resolve, authorize and execute connector calls through injected ports."""

    def __init__(
        self,
        *,
        transport: ConnectorTransport,
        secret_resolver: SecretResolver | Callable[[str], Any],
        binding_resolver: Callable[..., Any] | None = None,
        policy_checker: Callable[..., Any] | None = None,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], Any] = asyncio.sleep,
        circuit_failure_threshold: int = 3,
        circuit_reset_seconds: float = 30.0,
    ) -> None:
        if transport is None or not callable(getattr(transport, "request", None)):
            raise ValueError("transport.request is required")
        if not callable(getattr(secret_resolver, "resolve", None)) and not callable(secret_resolver):
            raise ValueError("secret_resolver.resolve is required")
        if binding_resolver is not None and not callable(binding_resolver):
            raise ValueError("binding_resolver must be callable")
        if not callable(policy_checker):
            raise ValueError("policy_checker is required and must be callable")
        if not isinstance(circuit_failure_threshold, int) or circuit_failure_threshold < 1:
            raise ValueError("circuit_failure_threshold must be positive")
        if circuit_reset_seconds < 0:
            raise ValueError("circuit_reset_seconds must be non-negative")
        self.transport = transport
        self.secret_resolver = secret_resolver
        self.binding_resolver = binding_resolver
        self.policy_checker = policy_checker
        self.clock = clock
        self.sleep = sleep
        self.circuit_failure_threshold = circuit_failure_threshold
        self.circuit_reset_seconds = float(circuit_reset_seconds)
        self._circuits: dict[tuple[str, str, str], _Circuit] = {}
        self._idempotency: dict[tuple[Any, ...], tuple[str, TransportResult]] = {}
        self._dead_letters: dict[str, DeadLetterRecord] = {}

    async def _resolve_binding(
        self, binding: AgentBindingContract | str | Mapping[str, Any], *,
        tenant_id: str, env: str,
        capability: CapabilityContract | None,
        connector: ConnectorContract | None,
    ) -> BindingContext:
        resolved: Any = binding
        if isinstance(binding, str):
            if self.binding_resolver is None:
                raise BindingResolutionError("binding resolver is required for binding_id")
            try:
                signature = inspect.signature(self.binding_resolver)
                positional = [p for p in signature.parameters.values()
                               if p.kind in {p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD}]
                if len(positional) >= 3 or any(
                        p.kind == p.VAR_POSITIONAL for p in signature.parameters.values()):
                    resolved = self.binding_resolver(binding, tenant_id, env)
                else:
                    resolved = self.binding_resolver(binding)
                resolved = await _maybe_await(resolved)
            except ControlPlaneRuntimeError:
                raise
            except Exception as exc:
                raise BindingResolutionError("binding resolver failed", cause=exc) from exc
        application_version = None
        resolved_data_source_id = None
        resolved_connector_id = None
        if isinstance(resolved, BindingContext):
            return resolved
        if isinstance(resolved, Mapping):
            capability = resolved.get("capability", capability)
            connector = resolved.get("connector", connector)
            application_version = resolved.get("application_version")
            resolved_data_source_id = resolved.get("resolved_data_source_id")
            resolved_connector_id = resolved.get("resolved_connector_id")
            resolved = resolved.get("binding", resolved)
        elif isinstance(resolved, Sequence) and not isinstance(resolved, (str, bytes)):
            if len(resolved) != 3:
                raise BindingResolutionError("binding resolver must return binding context")
            capability, resolved, connector = resolved
        binding_contract = _as_contract(resolved, AgentBindingContract, "binding")
        if capability is None or connector is None:
            raise BindingResolutionError(
                "resolved binding must include capability and connector")
        try:
            return BindingContext(
                capability=_as_contract(capability, CapabilityContract, "capability"),
                binding=binding_contract,
                connector=_as_contract(connector, ConnectorContract, "connector"),
                application_version=application_version,
                resolved_data_source_id=resolved_data_source_id,
                resolved_connector_id=resolved_connector_id,
            )
        except ValueError as exc:
            raise BindingResolutionError("resolved binding context is incomplete", cause=exc) from exc

    async def _authorize(
        self, context: BindingContext, *, tenant_id: str, env: str,
        operation: str, operation_scope: str | Sequence[str],
        approval_ref: str | None, idempotency_key: str | None,
        application_version: str | None, payload: Mapping[str, Any],
    ) -> tuple[CapabilityContract, AgentBindingContract, ConnectorContract]:
        capability, binding, connector = context.capability, context.binding, context.connector
        if tenant_id != binding.tenant_id or env != binding.env:
            raise AuthorizationRuntimeError("request tenant/env does not match binding")
        if connector.tenant_id != tenant_id or connector.env != env:
            raise AuthorizationRuntimeError("connector tenant/env does not match request")
        if application_version is None or not str(application_version).strip():
            raise AuthorizationRuntimeError("application version is required")
        if context.application_version != application_version:
            raise AuthorizationRuntimeError("application version does not match binding")
        if context.resolved_data_source_id != binding.data_source_id:
            raise AuthorizationRuntimeError("resolved data source does not match binding")
        if context.resolved_connector_id != connector.connector_id:
            raise AuthorizationRuntimeError("resolved connector does not match connector")
        requested = (operation_scope,) if isinstance(operation_scope, str) else tuple(operation_scope)
        if not requested or any(not isinstance(item, str) or not item.strip() for item in requested):
            raise AuthorizationRuntimeError("operation scope is required")
        if not set(requested).issubset(set(binding.operation_scope)):
            raise AuthorizationRuntimeError("requested operation scope exceeds binding")
        if not context.policy_allowed:
            raise AuthorizationRuntimeError("binding policy denied operation")
        try:
            authorization_request = RuntimeAuthorizationRequest(
                context=context, tenant_id=tenant_id, env=env,
                application_version=application_version, operation=operation,
                operation_scope=tuple(requested), payload=dict(payload),
                approval_ref=approval_ref, idempotency_key=idempotency_key)
        except ValueError as exc:
            raise AuthorizationRuntimeError("invalid authorization request", cause=exc) from exc
        try:
            checked = self.policy_checker(authorization_request)
            if await _maybe_await(checked) is not True:
                raise AuthorizationRuntimeError("binding policy denied operation")
        except AuthorizationRuntimeError:
            raise
        except Exception as exc:
            raise AuthorizationRuntimeError("binding policy check failed", cause=exc) from exc
        try:
            assert_binding_allowed(
                capability, binding, now=datetime.now(timezone.utc),
                approval_ref=approval_ref)
        except (ContractValidationError, ValueError) as exc:
            raise AuthorizationRuntimeError(str(exc), cause=exc) from exc
        if not connector.secret_ref:
            raise SecretResolutionError("connector secret_ref is required")
        if capability.access == "write" and not payload:
            # Empty writes are still allowed when an explicit idempotency key
            # exists; this branch intentionally does not reject empty payloads.
            pass
        return capability, binding, connector

    async def _resolve_secret(self, secret_ref: str) -> str:
        try:
            resolver = getattr(self.secret_resolver, "resolve", self.secret_resolver)
            value = await _maybe_await(resolver(secret_ref))
        except Exception as exc:
            raise SecretResolutionError("secret resolver failed", cause=exc) from exc
        if not isinstance(value, str) or not value.strip():
            raise SecretResolutionError("secret resolver returned no usable secret")
        return value

    def _circuit_key(self, capability: CapabilityContract, connector: ConnectorContract) -> tuple[str, str, str]:
        return capability.tenant_id, capability.env, connector.connector_id

    def _check_circuit(self, key: tuple[str, str, str]) -> None:
        state = self._circuits.get(key)
        if state is None or state.opened_at is None:
            return
        if self.clock() - state.opened_at >= self.circuit_reset_seconds:
            state.opened_at = None
            state.failures = 0
            return
        raise CircuitOpenError("connector circuit is open")

    def _record_success(self, key: tuple[str, str, str]) -> None:
        state = self._circuits.get(key)
        if state is not None:
            state.failures = 0
            state.opened_at = None

    def _record_failure(self, key: tuple[str, str, str]) -> None:
        state = self._circuits.setdefault(key, _Circuit())
        state.failures += 1
        if state.failures >= self.circuit_failure_threshold:
            state.opened_at = self.clock()

    @staticmethod
    def _retryable(error: Exception, connector: ConnectorContract) -> bool:
        names = set(connector.retry.retryable_errors)
        return bool(getattr(error, "retryable", False)) \
            or isinstance(error, (TimeoutError, ConnectionError, ConnectorTimeoutError)) \
            or type(error).__name__ in names \
            or getattr(error, "code", None) in names \
            or type(getattr(error, "cause", None)).__name__ in names \
            or getattr(getattr(error, "cause", None), "code", None) in names

    async def _request_once(
        self, connector: ConnectorContract, secret: str, *, operation: str,
        payload: Mapping[str, Any], idempotency_key: str | None,
    ) -> Any:
        try:
            result = self.transport.request(
                connector=connector, secret=secret, operation=operation,
                payload=dict(payload), timeout_ms=connector.timeout_ms,
                idempotency_key=idempotency_key)
            return await asyncio.wait_for(_maybe_await(result), connector.timeout_ms / 1000)
        except asyncio.TimeoutError as exc:
            raise ConnectorTimeoutError("connector request timed out", cause=exc) from exc
        except ConnectorTimeoutError:
            raise
        except (ConnectionError, TimeoutError) as exc:
            raise NetworkTransportError("connector transport unavailable", cause=exc) from exc
        except ControlPlaneRuntimeError:
            raise
        except Exception as exc:
            raise TransportRuntimeError("connector request failed", cause=exc) from exc

    async def _request_with_retry(
        self, connector: ConnectorContract, secret: str, *, operation: str,
        payload: Mapping[str, Any], idempotency_key: str | None,
    ) -> TransportResult:
        attempts = 0
        last_error: ControlPlaneRuntimeError | None = None
        for attempt in range(connector.retry.max_attempts):
            attempts = attempt + 1
            try:
                response = await self._request_once(
                    connector, secret, operation=operation, payload=payload,
                    idempotency_key=idempotency_key)
                return TransportResult(response, attempts, operation, idempotency_key)
            except ControlPlaneRuntimeError as exc:
                last_error = exc
                if not self._retryable(exc, connector) or attempts >= connector.retry.max_attempts:
                    break
                delay = connector.retry.backoff_ms * (2 ** attempt) / 1000
                if delay:
                    await _maybe_await(self.sleep(delay))
        assert last_error is not None
        if not self._retryable(last_error, connector):
            last_error.attempts = attempts
            raise last_error
        raise RetryExhaustedError(
            f"connector request failed after {attempts} attempt(s): {last_error.code}",
            cause=last_error, attempts=attempts) from last_error

    async def invoke(
        self, *, binding: AgentBindingContract | str | Mapping[str, Any],
        tenant_id: str, env: str, operation: str,
        operation_scope: str | Sequence[str], payload: Mapping[str, Any],
        capability: CapabilityContract | None = None,
        connector: ConnectorContract | None = None,
        application_version: str | None = None,
        app_version: str | None = None,
        approval_ref: str | None = None,
        idempotency_key: str | None = None,
    ) -> TransportResult:
        if not isinstance(payload, Mapping):
            raise ControlPlaneRuntimeError("payload must be an object")
        _reject_sensitive_payload(payload)
        if app_version is not None and application_version is not None and app_version != application_version:
            raise AuthorizationRuntimeError("conflicting application versions")
        application_version = application_version or app_version
        context = await self._resolve_binding(
            binding, tenant_id=tenant_id, env=env,
            capability=capability, connector=connector)
        capability, binding_contract, connector = await self._authorize(
            context, tenant_id=tenant_id, env=env,
            operation=operation, operation_scope=operation_scope,
            approval_ref=approval_ref, idempotency_key=idempotency_key,
            application_version=application_version, payload=payload)
        if capability.access == "write" and not idempotency_key:
            raise IdempotencyError("write operation requires idempotency_key")
        if capability.access == "write" and not connector.idempotency_supported:
            raise IdempotencyError("connector does not support idempotent writes")
        idem_key = None if idempotency_key is None else str(idempotency_key).strip()
        scopes = (operation_scope,) if isinstance(operation_scope, str) else tuple(operation_scope)
        identity = {
            "tenant_id": tenant_id,
            "env": env,
            "application_id": capability.application_id,
            "binding_id": binding_contract.binding_id,
            "capability_name": capability.name,
            "capability_version": capability.version,
            "application_version": application_version,
            "operation": operation,
            "operation_scope": scopes,
            "connector_id": connector.connector_id,
            "idempotency_key": idem_key or "",
        }
        cache_key = tuple(identity.values())
        payload_hash = _digest({"identity": identity, "payload": payload,
                                "approval_ref": approval_ref})
        if capability.access == "write" and idem_key in (None, ""):
            raise IdempotencyError("write operation requires idempotency_key")
        if capability.access == "write" and cache_key in self._idempotency:
            prior_hash, prior_result = self._idempotency[cache_key]
            if prior_hash != payload_hash:
                raise IdempotencyError("idempotency_key was reused with different payload")
            return prior_result
        circuit_key = self._circuit_key(capability, connector)
        self._check_circuit(circuit_key)
        secret = await self._resolve_secret(connector.secret_ref or "")
        try:
            result = await self._request_with_retry(
                connector, secret, operation=operation, payload=payload,
                idempotency_key=idem_key)
        except (RetryExhaustedError, TransportRuntimeError) as exc:
            self._record_failure(circuit_key)
            self._record_dead_letter(
                binding_contract, capability, operation, operation_scope,
                payload, idem_key, application_version,
                approval_ref, exc)
            raise
        else:
            self._record_success(circuit_key)
        if capability.access == "write":
            self._idempotency[cache_key] = (payload_hash, result)
        return result

    async def connection_test(
        self, *, binding: AgentBindingContract | str | Mapping[str, Any],
        tenant_id: str, env: str, operation_scope: str | Sequence[str],
        capability: CapabilityContract | None = None,
        connector: ConnectorContract | None = None,
        application_version: str | None = None,
        approval_ref: str | None = None,
    ) -> TransportResult:
        context = await self._resolve_binding(
            binding, tenant_id=tenant_id, env=env,
            capability=capability, connector=connector)
        capability, binding_contract, connector = await self._authorize(
            context, tenant_id=tenant_id, env=env, operation_scope=operation_scope,
            operation="__connection_test__", approval_ref=approval_ref,
            idempotency_key=None, application_version=application_version,
            payload={})
        del capability, binding_contract
        secret = await self._resolve_secret(connector.secret_ref or "")
        method = getattr(self.transport, "connection_test", None)
        if callable(method):
            try:
                result = method(connector=connector, secret=secret,
                                timeout_ms=connector.timeout_ms)
                result = await asyncio.wait_for(
                    _maybe_await(result), connector.timeout_ms / 1000)
            except asyncio.TimeoutError as exc:
                raise ConnectorTimeoutError("connection test timed out", cause=exc) from exc
            except ControlPlaneRuntimeError:
                raise
            except Exception as exc:
                raise TransportRuntimeError("connection test failed", cause=exc) from exc
        else:
            result = await self._request_once(
                connector, secret, operation="__connection_test__", payload={},
                idempotency_key=None)
        return TransportResult(result, 1, "__connection_test__")

    async def test_connection(self, **kwargs: Any) -> TransportResult:
        return await self.connection_test(**kwargs)

    def _record_dead_letter(
        self, binding: AgentBindingContract, capability: CapabilityContract,
        operation: str, operation_scope: str | Sequence[str],
        payload: Mapping[str, Any], idempotency_key: str | None,
        application_version: str, approval_ref: str | None,
        error: ControlPlaneRuntimeError,
    ) -> DeadLetterRecord:
        scopes = (operation_scope,) if isinstance(operation_scope, str) else tuple(operation_scope)
        identity = {
            "binding_id": binding.binding_id, "tenant_id": binding.tenant_id,
            "env": binding.env, "operation": operation,
            "operation_scope": scopes, "payload": payload,
            "idempotency_key": idempotency_key,
        }
        base_dead_letter_id = f"dlq-{_digest(identity)}"
        dead_letter_id = base_dead_letter_id
        collision = 1
        while dead_letter_id in self._dead_letters:
            collision += 1
            dead_letter_id = f"{base_dead_letter_id}-{collision}"
        record = DeadLetterRecord(
            dead_letter_id=dead_letter_id, binding_id=binding.binding_id,
            tenant_id=binding.tenant_id, env=binding.env,
            application_id=capability.application_id,
            capability_name=capability.name, operation=operation,
            operation_scope=scopes,
            payload=dict(payload), idempotency_key=idempotency_key,
            approval_ref=approval_ref, error_code=error.code,
            attempts=error.attempts,
            evidence={"error_code": error.code, "replay_requires_reauthorization": True},
            application_version=application_version,
            requires_replay_approval=capability.access == "write",
        )
        self._dead_letters[dead_letter_id] = record
        return record

    def dead_letters(self) -> tuple[DeadLetterRecord, ...]:
        return tuple(self._dead_letters.values())

    @property
    def dead_letter_records(self) -> tuple[DeadLetterRecord, ...]:
        return self.dead_letters()

    async def replay_dead_letter(
        self, dead_letter_id: str, *, approval_ref: str | None = None,
    ) -> TransportResult:
        record = self._dead_letters.get(dead_letter_id)
        if record is None:
            raise DeadLetterNotFoundError("dead letter does not exist")
        record.replay_count += 1
        if record.requires_replay_approval and not approval_ref:
            raise ReplayError("write dead-letter replay requires a new approval_ref")
        if record.requires_replay_approval and approval_ref == record.approval_ref:
            raise ReplayError("write dead-letter replay requires a fresh approval_ref")
        # The binding is resolved afresh; a revoked/expired binding therefore
        # fails before secret resolution or transport, even for a DLQ replay.
        try:
            result = await self.invoke(
                binding=record.binding_id, tenant_id=record.tenant_id,
                env=record.env, operation=record.operation,
                operation_scope=record.operation_scope, payload=record.payload,
                application_version=record.application_version,
                approval_ref=approval_ref if record.requires_replay_approval else (
                    approval_ref or record.approval_ref),
                idempotency_key=record.idempotency_key)
        except ControlPlaneRuntimeError as exc:
            raise ReplayError(f"dead-letter replay failed: {exc.code}", cause=exc) from exc
        record.replayed = True
        return result

    async def replay(self, dead_letter_id: str, *,
                     approval_ref: str | None = None) -> TransportResult:
        return await self.replay_dead_letter(
            dead_letter_id, approval_ref=approval_ref)

    async def call(self, **kwargs: Any) -> TransportResult:
        return await self.invoke(**kwargs)


__all__ = [
    "AuthorizationRuntimeError", "BindingContext", "BindingResolutionError",
    "CircuitOpenError", "ConnectorRuntime", "ConnectorTimeoutError",
    "ConnectorTestAuthority", "ConnectorTestView", "ConnectorTransport",
    "ControlPlaneRuntimeError", "DeadLetterNotFoundError",
    "DeadLetterRecord", "IdempotencyError", "ReplayError", "RetryExhaustedError",
    "NetworkTransportError", "RuntimeAuthorizationRequest",
    "SecretResolutionError", "SecretResolver",
    "TransportResult", "TransportRuntimeError",
]
