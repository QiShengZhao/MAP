"""Concrete transport / secret-resolver / policy-checker ports for the
control-plane → execution-layer bridge.

ConnectorRuntime requires three injected ports:

* **transport** — an object with a ``request`` method that makes the actual
  HTTP call to the application's connector endpoint.
* **secret_resolver** — an object with a ``resolve`` method that turns an
  opaque ``secret_ref`` URI into the real credential string.  Two resolvers
  are available via ``make_secret_resolver()``:

  - ``EnvSecretResolver`` (default) — reads the credential from an
    environment variable named by the ``secret_ref``.
  - ``FileSecretResolver`` — reads the credential from a file on disk,
    selected by ``THOR_SECRET_RESOLVER_TYPE=file``.  This is the standard
    Docker/Kubernetes secret-mount pattern (``/run/secrets/<NAME>``).

* **policy_checker** — a callable that receives a ``RuntimeAuthorizationRequest``
  and returns ``True`` to allow the call.  For the MVP we use an always-True
  checker; the pure-function ``assert_binding_allowed`` in contracts.py still
  enforces tenant/env/app/scope/expiry/revocation on every invocation, so the
  security boundary is not weakened—only the finer-grained AccessPolicyRuntime
  checker is deferred.
"""
from __future__ import annotations

import os
from typing import Any, Mapping
from urllib.parse import urlsplit

import httpx

from .contracts import ConnectorContract
from .runtime import SecretResolutionError


class HttpConnectorTransport:
    """HTTP transport for ConnectorRuntime.

    The transport POSTs a JSON body to ``{connector.endpoint}/{operation}``
    with an ``Authorization: Bearer {secret}`` header.  The response body is
    returned as-is (parsed JSON if the content type allows, otherwise raw
    text) and becomes ``TransportResult.payload``.
    """

    async def request(
        self, *, connector: ConnectorContract, secret: str,
        operation: str, payload: Mapping[str, Any], timeout_ms: int,
        idempotency_key: str | None = None,
    ) -> Any:
        url = f"{connector.endpoint.rstrip('/')}/{operation.lstrip('/')}"
        headers: dict[str, str] = {"Content-Type": "application/json"}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        if idempotency_key:
            headers["Idempotency-Key"] = idempotency_key
        try:
            async with httpx.AsyncClient(timeout=timeout_ms / 1000) as client:
                resp = await client.post(url, json=dict(payload), headers=headers)
                resp.raise_for_status()
                try:
                    return resp.json()
                except Exception:
                    return resp.text
        except httpx.TimeoutException as exc:
            raise TimeoutError(str(exc)) from exc
        except httpx.ConnectError as exc:
            raise ConnectionError(str(exc)) from exc

    async def connection_test(
        self, *, connector: ConnectorContract, secret: str,
        timeout_ms: int,
    ) -> Any:
        headers: dict[str, str] = {}
        if secret:
            headers["Authorization"] = f"Bearer {secret}"
        try:
            async with httpx.AsyncClient(timeout=timeout_ms / 1000) as client:
                resp = await client.get(connector.endpoint, headers=headers)
                resp.raise_for_status()
                return {"status": "ok", "code": resp.status_code}
        except httpx.TimeoutException as exc:
            raise TimeoutError(str(exc)) from exc
        except httpx.ConnectError as exc:
            raise ConnectionError(str(exc)) from exc


class EnvSecretResolver:
    """Resolves ``secret_ref`` URIs by looking up environment variables.

    Expected format: ``env://VAR_NAME`` (the ``env`` scheme with the variable
    name in the netloc or path component).  This keeps credentials out of the
    database and configuration files—the ORM stores only the opaque reference.
    """

    def resolve(self, secret_ref: str) -> str:
        if not secret_ref:
            raise SecretResolutionError("secret_ref is empty")
        parsed = urlsplit(secret_ref)
        if parsed.scheme != "env":
            raise SecretResolutionError(
                f"unsupported secret_ref scheme: {parsed.scheme!r}")
        var_name = parsed.netloc or parsed.path.lstrip("/")
        if not var_name:
            raise SecretResolutionError("secret_ref has no variable name")
        value = os.getenv(var_name)
        if not value:
            raise SecretResolutionError(
                f"environment variable {var_name!r} is not set")
        return value


class FileSecretResolver:
    """Resolves ``secret_ref`` URIs by reading files from a base directory.

    Expected format: ``file://VAR_NAME`` — reads the file at
    ``{base_dir}/VAR_NAME`` and returns its stripped content.

    This is the standard Docker/Kubernetes secrets pattern: each secret
    is mounted as a separate file, keeping credentials out of environment
    variables and configuration files.  The ORM stores only the opaque
    ``file://VAR_NAME`` reference.
    """

    def __init__(self, base_dir: str = "/run/secrets") -> None:
        self._base_dir = base_dir

    def resolve(self, secret_ref: str) -> str:
        if not secret_ref:
            raise SecretResolutionError("secret_ref is empty")
        parsed = urlsplit(secret_ref)
        if parsed.scheme != "file":
            raise SecretResolutionError(
                f"unsupported secret_ref scheme: {parsed.scheme!r}")
        var_name = parsed.netloc or parsed.path.lstrip("/")
        if not var_name:
            raise SecretResolutionError("secret_ref has no variable name")
        file_path = os.path.join(self._base_dir, var_name)
        try:
            with open(file_path, "r", encoding="utf-8") as f:
                value = f.read().strip()
        except FileNotFoundError:
            raise SecretResolutionError(
                f"secret file not found: {var_name!r}")
        except OSError as exc:
            raise SecretResolutionError(
                f"failed to read secret file {var_name!r}: {exc}")
        if not value:
            raise SecretResolutionError(
                f"secret file {var_name!r} is empty")
        return value


def make_secret_resolver() -> EnvSecretResolver | FileSecretResolver:
    """Build the configured secret resolver from Settings.

    ``THOR_SECRET_RESOLVER_TYPE=file`` selects ``FileSecretResolver`` with
    ``THOR_SECRET_FILE_DIR`` as the base directory; any other value
    (including the default ``env``) selects ``EnvSecretResolver``.
    """
    from thor_platform.config import settings
    if settings.THOR_SECRET_RESOLVER_TYPE.strip().lower() == "file":
        return FileSecretResolver(base_dir=settings.THOR_SECRET_FILE_DIR)
    return EnvSecretResolver()


class AllowAllPolicyChecker:
    """MVP policy checker — always returns True.

    Security is not weakened: ``ConnectorRuntime._authorize`` still calls
    ``assert_binding_allowed`` (the pure cross-contract check) on every
    invocation, enforcing tenant/env/app/scope/expiry/revocation.  This stub
    only stands in for the finer-grained ``AccessPolicyRuntimeChecker`` whose
    production wiring is a separate, governed decision.
    """

    def __call__(self, request: Any) -> bool:
        return True
