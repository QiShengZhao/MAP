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
import re
import socket
import ssl
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Mapping, Protocol, Sequence
from urllib.parse import parse_qsl, urlsplit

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


class UnsupportedConnectorError(ControlPlaneRuntimeError):
    """The connector protocol has no safe test implementation."""

    code = "unsupported_connector"


class ConnectorEndpointError(TransportRuntimeError):
    """Endpoint policy, DNS, redirect, or response-size gate rejected a call."""

    code = "unsafe_endpoint"


class ProviderResponseError(TransportRuntimeError):
    """The configured provider returned a non-success response."""

    code = "provider_failure"


class SecretResolver(Protocol):
    def resolve(self, secret_ref: str) -> str | Awaitable[str]: ...


class ConnectorTransport(Protocol):
    def request(self, *, connector: ConnectorContract, secret: str,
                operation: str, payload: Mapping[str, Any], timeout_ms: int,
                idempotency_key: str | None = None) -> Any: ...

    def connection_test(self, *, connector: ConnectorContract, secret: str,
                        timeout_ms: int) -> Any: ...


def _network_address_is_private(value: str) -> bool:
    """Return whether an address must never be contacted by a probe."""
    import ipaddress
    try:
        address = ipaddress.ip_address(value)
    except ValueError:
        return False
    return bool(
        address.is_private or address.is_loopback or address.is_link_local
        or address.is_reserved or address.is_multicast or address.is_unspecified
    )


class HTTPSConnectorTransport:
    """Small, bounded HTTPS transport for read-only connector probes.

    This is intentionally not a general connector implementation.  A
    deployment must configure either exact registered endpoint strings or an
    exact host allowlist.  DNS is resolved and every returned address is
    checked before the request; redirects are disabled and response bodies
    are streamed with a hard cap.  A custom ``client_factory``/``dns_resolver``
    is provided so production can inject a pinned resolver/egress transport
    and tests never need to contact a real provider.
    """

    _PROBE_PROTOCOLS = frozenset({"http_api", "data_api", "mcp"})

    def __init__(
        self, *, allowed_hosts: Sequence[str] = (),
        allowed_endpoints: Sequence[str] = (),
        max_timeout_ms: int = 10_000, max_body_bytes: int = 64 * 1024,
        dns_resolver: Callable[..., Any] | None = None,
        client_factory: Callable[..., Any] | None = None,
    ) -> None:
        self.allowed_hosts = frozenset(
            item.strip().lower().rstrip(".") for item in allowed_hosts
            if isinstance(item, str) and item.strip())
        self.allowed_endpoints = frozenset(
            item.strip() for item in allowed_endpoints
            if isinstance(item, str) and item.strip())
        if not self.allowed_hosts and not self.allowed_endpoints:
            raise ValueError("an exact endpoint or host allowlist is required")
        if (isinstance(max_timeout_ms, bool) or not isinstance(max_timeout_ms, int)
                or max_timeout_ms < 1 or max_timeout_ms > 60_000):
            raise ValueError("max_timeout_ms must be between 1 and 60000")
        if (isinstance(max_body_bytes, bool) or not isinstance(max_body_bytes, int)
                or max_body_bytes < 1 or max_body_bytes > 1_048_576):
            raise ValueError("max_body_bytes must be between 1 and 1048576")
        self.max_timeout_ms = max_timeout_ms
        self.max_body_bytes = max_body_bytes
        self.dns_resolver = dns_resolver or socket.getaddrinfo
        self.client_factory = client_factory

    @staticmethod
    def _endpoint_identity(endpoint: str) -> tuple[str, str, int | None, str]:
        try:
            parsed = urlsplit(endpoint)
        except ValueError as exc:
            raise ConnectorEndpointError("connector endpoint is not safe for HTTPS probe") from exc
        hostname = (parsed.hostname or "").lower().rstrip(".")
        sensitive_query_markers = (
            "token", "password", "secret", "credential", "authorization",
            "bearer", "signature", "apikey", "accesskey", "privatekey",
            "clientsecret", "cookie", "auth",
        )
        if (parsed.scheme != "https" or parsed.username is not None
                or parsed.password is not None or not hostname
                or parsed.fragment or any(
                    any(marker in "".join(ch for ch in key.lower()
                                          if ch.isalnum())
                        for marker in sensitive_query_markers)
                    or re.search(
                        r"(?i)\b(?:bearer|token|password|secret|api[_-]?key|"
                        r"credential|authorization)\s*[:= ]\s*\S+", value)
                    for key, value in parse_qsl(
                        parsed.query, keep_blank_values=True))):
            raise ConnectorEndpointError("connector endpoint is not safe for HTTPS probe")
        try:
            port = parsed.port
        except ValueError as exc:
            raise ConnectorEndpointError("connector endpoint is not safe for HTTPS probe") from exc
        return parsed.scheme, hostname, port, parsed.geturl()

    def _check_endpoint(self, connector: ConnectorContract) -> tuple[str, str, int | None, str, str]:
        if connector.protocol not in self._PROBE_PROTOCOLS:
            raise UnsupportedConnectorError(
                f"connector protocol {connector.protocol!r} has no safe test")
        endpoint = connector.endpoint or ""
        scheme, hostname, port, canonical = self._endpoint_identity(endpoint)
        if endpoint.strip() not in self.allowed_endpoints and hostname not in self.allowed_hosts:
            raise ConnectorEndpointError("connector endpoint is not allowlisted")
        if (hostname in {"localhost", "localhost.localdomain", "ip6-localhost", "ip6-loopback"}
                or hostname.endswith((".local", ".internal", ".intranet", ".lan", ".corp"))
                or _network_address_is_private(hostname)):
            raise ConnectorEndpointError("connector endpoint resolves to a private target")
        try:
            try:
                records = self.dns_resolver(
                    hostname, port or 443, type=socket.SOCK_STREAM)
            except TypeError:
                # Keep the resolver injection seam friendly to minimal test
                # doubles while the production default remains getaddrinfo.
                records = self.dns_resolver(hostname, port or 443)
            # ``getaddrinfo`` returns (family, type, proto, canonname, sockaddr).
            addresses = []
            for item in records:
                if isinstance(item, str):
                    addresses.append(item)
                elif isinstance(item, (tuple, list)) and len(item) >= 5:
                    sockaddr = item[4]
                    if isinstance(sockaddr, (tuple, list)) and sockaddr:
                        addresses.append(sockaddr[0])
        except Exception as exc:
            raise ConnectorEndpointError("connector endpoint DNS resolution failed") from exc
        if not addresses:
            raise ConnectorEndpointError("connector endpoint resolves to no address")
        try:
            import ipaddress
            parsed_addresses = [ipaddress.ip_address(address) for address in addresses]
        except ValueError as exc:
            raise ConnectorEndpointError("connector endpoint DNS result is invalid") from exc
        if any(
                address.is_private or address.is_loopback
                or address.is_link_local or address.is_reserved
                or address.is_multicast or address.is_unspecified
                for address in parsed_addresses):
            raise ConnectorEndpointError("connector endpoint resolves to a private target")
        return scheme, hostname, port, canonical, addresses[0]

    async def _read_bounded(self, response: Any) -> int:
        total = 0
        iterator = getattr(response, "aiter_bytes", None)
        if callable(iterator):
            async for chunk in iterator():
                total += len(chunk)
                if total > self.max_body_bytes:
                    raise ConnectorEndpointError("connector response body is too large")
            return total
        body = getattr(response, "content", b"") or b""
        total = len(body)
        if total > self.max_body_bytes:
            raise ConnectorEndpointError("connector response body is too large")
        return total

    async def _pinned_request(
        self, *, hostname: str, address: str, port: int | None,
        endpoint: str, secret: str, timeout_seconds: float,
    ) -> Mapping[str, Any]:
        """Issue a minimal HTTP/1.1 GET to the already-checked IP.

        TLS still receives the registered hostname as SNI, so certificate
        validation remains meaningful while the socket destination cannot be
        changed by a second DNS lookup.  This path is the safe default; an
        injected client is only for deployments with an equivalent pinned
        egress implementation (and isolated tests).
        """
        parsed = urlsplit(endpoint)
        target = parsed.path or "/"
        if parsed.query:
            target += "?" + parsed.query
        context = ssl.create_default_context()
        writer = None
        try:
            open_socket = asyncio.open_connection(
                address, port or 443, ssl=context, server_hostname=hostname)
            reader, writer = await asyncio.wait_for(open_socket, timeout_seconds)
            request = (
                f"GET {target} HTTP/1.1\r\n"
                f"Host: {('[' + hostname + ']' if ':' in hostname else hostname)}"
                f"{':' + str(port) if port and port != 443 else ''}\r\n"
                f"Authorization: Bearer {secret}\r\n"
                "Connection: close\r\n\r\n"
            ).encode("ascii")
            writer.write(request)
            await asyncio.wait_for(writer.drain(), timeout_seconds)
            status_line = await asyncio.wait_for(reader.readline(), timeout_seconds)
            if len(status_line) > 4096:
                raise ConnectorEndpointError("connector response status is too large")
            try:
                status_code = int(status_line.split(None, 2)[1])
            except (IndexError, ValueError) as exc:
                raise ProviderResponseError("connector provider returned an invalid response") from exc
            # Consume bounded headers before inspecting the body.  Redirects
            # and non-success responses are rejected without reading provider
            # payload data.
            header_bytes = 0
            while True:
                line = await asyncio.wait_for(reader.readline(), timeout_seconds)
                header_bytes += len(line)
                if header_bytes > 16 * 1024:
                    raise ConnectorEndpointError("connector response headers are too large")
                if line in {b"\r\n", b"\n", b""}:
                    break
            if 300 <= status_code < 400:
                raise ConnectorEndpointError("connector redirects are forbidden")
            if status_code < 200 or status_code >= 300:
                raise ProviderResponseError(
                    f"connector provider returned HTTP {status_code}")
            total = 0
            while total <= self.max_body_bytes:
                chunk = await asyncio.wait_for(
                    reader.read(min(8192, self.max_body_bytes + 1 - total)),
                    timeout_seconds)
                if not chunk:
                    break
                total += len(chunk)
                if total > self.max_body_bytes:
                    raise ConnectorEndpointError("connector response body is too large")
            return {"status_code": status_code, "body_bytes": total}
        except ConnectorEndpointError:
            raise
        except ProviderResponseError:
            raise
        except asyncio.TimeoutError as exc:
            raise ConnectorTimeoutError("connector probe timed out", cause=exc) from exc
        except (ConnectionError, OSError, ssl.SSLError) as exc:
            raise NetworkTransportError("connector provider unavailable", cause=exc) from exc
        finally:
            if writer is not None:
                writer.close()
                try:
                    await writer.wait_closed()
                except Exception:
                    pass

    async def connection_test(self, *, connector: ConnectorContract, secret: str,
                              timeout_ms: int) -> Mapping[str, Any]:
        bounded_timeout_ms = min(timeout_ms, self.max_timeout_ms)
        if bounded_timeout_ms < 1:
            raise ConnectorTimeoutError("connector probe timeout is invalid")
        timeout_seconds = bounded_timeout_ms / 1000
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        try:
            _scheme, hostname, port, endpoint, address = await asyncio.wait_for(
                asyncio.to_thread(self._check_endpoint, connector), timeout_seconds)
        except asyncio.TimeoutError as exc:
            raise ConnectorTimeoutError("connector probe timed out", cause=exc) from exc
        if not isinstance(secret, str) or not secret.strip():
            raise SecretResolutionError("connector secret is unavailable")
        remaining = deadline - asyncio.get_running_loop().time()
        if remaining <= 0:
            raise ConnectorTimeoutError("connector probe timed out")
        if self.client_factory is None:
            try:
                # ``_pinned_request`` also bounds each socket operation, while
                # this outer deadline prevents a slow peer from consuming a
                # fresh timeout for every header or body chunk.
                return await asyncio.wait_for(self._pinned_request(
                    hostname=hostname, address=address, port=port,
                    endpoint=endpoint, secret=secret,
                    timeout_seconds=remaining), remaining)
            except asyncio.TimeoutError as exc:
                raise ConnectorTimeoutError(
                    "connector probe timed out", cause=exc) from exc
        # An injected client is an advanced deployment seam.  It must provide
        # equivalent pinned egress semantics; the safe default above uses the
        # checked IP directly and never performs a second hostname lookup.
        factory = self.client_factory
        client = factory(timeout=remaining, follow_redirects=False)
        headers = {"Authorization": f"Bearer {secret}"}
        try:
            async with asyncio.timeout(remaining):
                async with client:
                    stream = getattr(client, "stream", None)
                    if not callable(stream):
                        raise ConnectorEndpointError("HTTPS transport does not support bounded streaming")
                    async with stream(
                        "GET", endpoint, headers=headers,
                        timeout=remaining, follow_redirects=False,
                    ) as response:
                        status_code = int(getattr(response, "status_code", 0))
                        if 300 <= status_code < 400:
                            raise ConnectorEndpointError("connector redirects are forbidden")
                        if status_code < 200 or status_code >= 300:
                            # Do not read or include the provider response body.
                            raise ProviderResponseError(
                                f"connector provider returned HTTP {status_code}")
                        body_bytes = await self._read_bounded(response)
                        return {"status_code": status_code, "body_bytes": body_bytes}
        except ConnectorEndpointError:
            raise
        except ProviderResponseError:
            raise
        except asyncio.TimeoutError as exc:
            raise ConnectorTimeoutError("connector probe timed out", cause=exc) from exc
        except (ConnectionError, TimeoutError) as exc:
            raise NetworkTransportError("connector provider unavailable", cause=exc) from exc
        except ControlPlaneRuntimeError:
            raise
        except Exception as exc:
            # httpx exceptions (and injected client errors) never cross the
            # boundary; their text may contain URLs or provider data.
            raise NetworkTransportError("connector provider unavailable", cause=exc) from exc

    async def request(self, *, connector: ConnectorContract, secret: str,
                      operation: str, payload: Mapping[str, Any], timeout_ms: int,
                      idempotency_key: str | None = None) -> Any:
        # Health/test is the only operation supported by this transport.  A
        # generic invoke must not accidentally turn this GET probe into an API
        # client with arbitrary payload forwarding.
        if operation != "__connection_test__" or payload:
            raise UnsupportedConnectorError("HTTPS transport only supports connection tests")
        return await self.connection_test(
            connector=connector, secret=secret, timeout_ms=timeout_ms)


_CONNECTOR_TEST_ERROR_CODES = frozenset({
    "runtime_error", "binding_resolution_failed", "authorization_denied",
    "secret_resolution_failed", "transport_failed", "network_unavailable",
    "timeout", "retry_exhausted", "circuit_open", "idempotency_required",
    "dead_letter_not_found", "replay_failed",
    "unsupported_connector", "unsafe_endpoint", "provider_failure",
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
    policy_id: str | None = None
    policy_allowed: bool = True

    def __post_init__(self) -> None:
        for name in ("application_version", "resolved_data_source_id", "resolved_connector_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise ValueError(f"{name} is required")
        if self.policy_id is not None and (
                not isinstance(self.policy_id, str) or not self.policy_id.strip()):
            raise ValueError("policy_id must be non-empty when supplied")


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
        application_version: str | None = None,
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
        resolved_application_version = None
        resolved_data_source_id = None
        resolved_connector_id = None
        if isinstance(resolved, BindingContext):
            return resolved
        if isinstance(resolved, Mapping):
            capability = resolved.get("capability", capability)
            connector = resolved.get("connector", connector)
            resolved_application_version = resolved.get("application_version")
            resolved_data_source_id = resolved.get("resolved_data_source_id")
            resolved_connector_id = resolved.get("resolved_connector_id")
            resolved = resolved.get("binding", resolved)
        elif isinstance(resolved, Sequence) and not isinstance(resolved, (str, bytes)):
            if len(resolved) != 3:
                raise BindingResolutionError("binding resolver must return binding context")
            capability, resolved, connector = resolved
        else:
            # Direct-contract path: binding was passed as an AgentBindingContract
            # (or coerced to one) without a binding_resolver.  Populate the
            # BindingContext fields from the contracts and the caller-supplied
            # application_version so _authorize can verify consistency.
            resolved_application_version = application_version
        binding_contract = _as_contract(resolved, AgentBindingContract, "binding")
        if resolved_data_source_id is None:
            resolved_data_source_id = binding_contract.data_source_id
        if resolved_connector_id is None and connector is not None:
            resolved_connector_id = _as_contract(
                connector, ConnectorContract, "connector").connector_id
        if capability is None or connector is None:
            raise BindingResolutionError(
                "resolved binding must include capability and connector")
        try:
            return BindingContext(
                capability=_as_contract(capability, CapabilityContract, "capability"),
                binding=binding_contract,
                connector=_as_contract(connector, ConnectorContract, "connector"),
                application_version=resolved_application_version,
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
            capability=capability, connector=connector,
            application_version=application_version)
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
            capability=capability, connector=connector,
            application_version=application_version)
        requested_scopes = (operation_scope,) if isinstance(operation_scope, str) else tuple(operation_scope)
        if not requested_scopes:
            raise AuthorizationRuntimeError("operation scope is required")
        capability, binding_contract, connector = await self._authorize(
            context, tenant_id=tenant_id, env=env,
            # ``__connection_test__`` is the transport operation, while the
            # policy resource is the declared connector operation scope.  The
            # runtime still records/transports the stable internal operation
            # name below; authorization must match the explicit policy scope.
            operation=requested_scopes[0], operation_scope=requested_scopes,
            approval_ref=approval_ref,
            idempotency_key=None, application_version=application_version,
            payload={})
        del capability, binding_contract
        circuit_key = self._circuit_key(context.capability, connector)
        self._check_circuit(circuit_key)
        secret = await self._resolve_secret(connector.secret_ref or "")
        method = getattr(self.transport, "connection_test", None)
        if callable(method):
            try:
                result = method(connector=connector, secret=secret,
                                timeout_ms=connector.timeout_ms)
                result = await asyncio.wait_for(
                    _maybe_await(result), connector.timeout_ms / 1000)
            except asyncio.TimeoutError as exc:
                self._record_failure(circuit_key)
                raise ConnectorTimeoutError("connection test timed out", cause=exc) from exc
            except ControlPlaneRuntimeError:
                self._record_failure(circuit_key)
                raise
            except Exception as exc:
                self._record_failure(circuit_key)
                raise TransportRuntimeError("connection test failed", cause=exc) from exc
        else:
            try:
                result = await self._request_once(
                    connector, secret, operation="__connection_test__", payload={},
                    idempotency_key=None)
            except ControlPlaneRuntimeError:
                self._record_failure(circuit_key)
                raise
        self._record_success(circuit_key)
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


class RegistryConnectorTestAuthority:
    """Registry-backed, read-only connector test/health authority.

    The API supplies only an exact tenant/environment/application scope.  The
    registry resolves the active connector and its one matching binding, then
    ``ConnectorRuntime`` re-authorizes through the injected AccessPolicy
    checker before asking the injected secret resolver or transport to run.
    A successful or failed provider execution gets a durable, secret-free
    control-plane audit receipt.  No local fixture or fallback transport is
    ever selected.
    """

    def __init__(
        self, *, registry: Any, runtime: ConnectorRuntime | None = None,
        transport: ConnectorTransport | None = None,
        secret_resolver: SecretResolver | Callable[[str], Any] | None = None,
        policy_checker: Callable[..., Any] | None = None,
        commit_audit: bool = True,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        binding_resolver = None if registry is None else getattr(
            registry, "resolve_connector_test_binding", None)
        if not callable(binding_resolver) and registry is not None:
            binding_resolver = getattr(registry, "resolve_runtime_binding", None)
        if registry is None or not callable(binding_resolver):
            raise ValueError("registry binding resolution is required")
        if not callable(getattr(registry, "record_connector_test", None)):
            raise ValueError("registry audit receipt writer is required")
        if runtime is None:
            if transport is None or secret_resolver is None or not callable(policy_checker):
                raise ValueError(
                    "runtime or transport, secret_resolver, and policy_checker are required")
            runtime = ConnectorRuntime(
                transport=transport, secret_resolver=secret_resolver,
                policy_checker=policy_checker)
        if not isinstance(commit_audit, bool):
            raise ValueError("commit_audit must be boolean")
        self.registry = registry
        self.binding_resolver = binding_resolver
        self.runtime = runtime
        self.commit_audit = commit_audit
        self.clock = clock

    async def _audit(
        self, *, connector_id: str, tenant_id: str, env: str,
        application_id: str, application_version: str, binding_id: str,
        operation_scope: Sequence[str], status: str, attempts: int,
        latency_ms: float | None, error_code: str | None,
        actor_id: str, idempotency_key: str | None,
    ) -> None:
        # The registry is the only object allowed to materialize durable audit
        # rows.  Its implementation strips credential-shaped fields and stores
        # only ``secret_ref_present`` metadata.
        await _maybe_await(self.registry.record_connector_test(
            connector_id=connector_id, tenant_id=tenant_id, env=env,
            application_id=application_id, application_version=application_version,
            binding_id=binding_id, operation_scope=tuple(operation_scope),
            status=status, attempts=attempts, latency_ms=latency_ms,
            error_code=error_code, actor_id=actor_id,
            idempotency_key=idempotency_key or ""))
        if self.commit_audit:
            session = getattr(self.registry, "session", None)
            commit = getattr(session, "commit", None)
            if callable(commit):
                await _maybe_await(commit())

    async def test_connector(
        self, *, connector_id: str, tenant_id: str, env: str,
        application_id: str, application_version: str,
        operation_scope: Sequence[str], idempotency_key: str | None,
        actor_id: str,
    ) -> ConnectorTestView:
        started = self.clock()
        context = await _maybe_await(self.binding_resolver(
            connector_id, tenant_id=tenant_id, env=env,
            application_id=application_id, application_version=application_version,
            operation_scope=tuple(operation_scope)))
        binding_id = context.binding.binding_id
        attempts = 1
        try:
            result = await self.runtime.connection_test(
                binding=context, tenant_id=tenant_id, env=env,
                operation_scope=tuple(operation_scope),
                application_version=application_version,
                approval_ref=context.binding.approval_ref,
            )
            attempts = max(1, result.attempts)
        except ControlPlaneRuntimeError as exc:
            attempts = max(1, int(exc.attempts or 1))
            elapsed = max(0.0, (self.clock() - started) * 1000)
            await self._audit(
                connector_id=connector_id, tenant_id=tenant_id, env=env,
                application_id=application_id, application_version=application_version,
                binding_id=binding_id, operation_scope=operation_scope,
                status="unhealthy", attempts=attempts, latency_ms=elapsed,
                error_code=exc.code, actor_id=actor_id,
                idempotency_key=idempotency_key)
            raise
        except Exception as exc:
            # A custom runtime/transport implementation is still required to
            # fail through the stable runtime taxonomy. Normalize accidental
            # provider exceptions before they reach the API; their text may
            # contain response data or credentials.
            normalized = TransportRuntimeError(
                "connector test provider failed", cause=exc, attempts=attempts)
            elapsed = max(0.0, (self.clock() - started) * 1000)
            await self._audit(
                connector_id=connector_id, tenant_id=tenant_id, env=env,
                application_id=application_id, application_version=application_version,
                binding_id=binding_id, operation_scope=operation_scope,
                status="unhealthy", attempts=attempts, latency_ms=elapsed,
                error_code=normalized.code, actor_id=actor_id,
                idempotency_key=idempotency_key)
            raise normalized from exc
        elapsed = max(0.0, (self.clock() - started) * 1000)
        await self._audit(
            connector_id=connector_id, tenant_id=tenant_id, env=env,
            application_id=application_id, application_version=application_version,
            binding_id=binding_id, operation_scope=operation_scope,
            status="healthy", attempts=attempts, latency_ms=elapsed,
            error_code=None, actor_id=actor_id, idempotency_key=idempotency_key)
        # ``result.payload`` is deliberately ignored.  The transport may have
        # returned provider data, but the public result is operational metadata.
        return ConnectorTestView(
            status="healthy", connector_id=connector_id,
            tenant_id=tenant_id, env=env, application_id=application_id,
            application_version=application_version, attempts=attempts,
            latency_ms=elapsed)

    async def health_connector(self, **kwargs: Any) -> ConnectorTestView:
        """Health is the same bounded read-only probe with a distinct API seam."""
        return await self.test_connector(**kwargs)


__all__ = [
    "AuthorizationRuntimeError", "BindingContext", "BindingResolutionError",
    "CircuitOpenError", "ConnectorRuntime", "ConnectorTimeoutError",
    "ConnectorTestAuthority", "ConnectorTestView", "ConnectorTransport",
    "ConnectorEndpointError", "HTTPSConnectorTransport",
    "ControlPlaneRuntimeError", "DeadLetterNotFoundError",
    "DeadLetterRecord", "IdempotencyError", "ReplayError", "RetryExhaustedError",
    "NetworkTransportError", "ProviderResponseError", "RegistryConnectorTestAuthority",
    "RuntimeAuthorizationRequest", "UnsupportedConnectorError",
    "SecretResolutionError", "SecretResolver",
    "TransportResult", "TransportRuntimeError",
]
