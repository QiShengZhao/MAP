"""Audited, scope-bound application access for Dataset Registry metadata.

The underlying :mod:`metadata` service remains the sole metadata authority and
owns redaction.  This narrow seam adds a second, application-facing boundary:
an injected authorization receipt and audit acknowledgement must both be exact
before a caller receives a read, diff, or export result.  It deliberately has
no HTTP, identity-provider, or audit-backend client.
"""
from __future__ import annotations

import inspect
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Literal

from .metadata import (
    DatasetMetadataDiff,
    DatasetMetadataAuthorizationError,
    DatasetMetadataExportError,
    DatasetMetadataExport,
    DatasetMetadataScopeError,
    DatasetMetadataService,
    DatasetMetadataView,
)


MetadataOperation = Literal["read", "diff", "export"]
MetadataResult = DatasetMetadataView | DatasetMetadataDiff | DatasetMetadataExport


class DatasetMetadataAccessError(PermissionError):
    """An application metadata access request cannot be completed safely."""


@dataclass(frozen=True, slots=True)
class DatasetMetadataAccessRequest:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    operation: MetadataOperation
    version: int | None = None
    from_version: int | None = None
    to_version: int | None = None
    # HTTP callers bind an export approval reference to the authorization
    # request.  It is intentionally not part of the result/audit scope
    # comparison: existing non-HTTP callers predate this optional hint, and
    # the receipt's own approval_ref remains the authority-owned value.
    approval_ref: str | None = None


@dataclass(frozen=True, slots=True)
class DatasetMetadataAccessAuthorizationReceipt:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    operation: MetadataOperation
    version: int | None
    from_version: int | None
    to_version: int | None
    allowed: bool
    role: str
    authority: str
    authority_version: str
    authorized_at: str
    approval_ref: str | None


@dataclass(frozen=True, slots=True)
class DatasetMetadataAccessAuditEvent:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    operation: MetadataOperation
    version: int | None
    from_version: int | None
    to_version: int | None
    authority: str
    authority_version: str
    role: str
    approval_ref: str | None
    authorized_at: str


@dataclass(frozen=True, slots=True)
class DatasetMetadataAccessAuditAck:
    request_id: str
    tenant_id: str
    env: str
    actor_id: str
    dataset_id: str
    operation: MetadataOperation
    version: int | None
    from_version: int | None
    to_version: int | None
    recorded: bool
    audit_ref: str
    recorded_at: str


MetadataAccessAuthorizer = Callable[
    [DatasetMetadataAccessRequest],
    DatasetMetadataAccessAuthorizationReceipt | Awaitable[DatasetMetadataAccessAuthorizationReceipt],
]
MetadataAccessAuditSink = Callable[
    [DatasetMetadataAccessAuditEvent],
    DatasetMetadataAccessAuditAck | Awaitable[DatasetMetadataAccessAuditAck],
]

_SAFE_ROLES = frozenset({"platform_admin", "tenant_admin", "dataset_reviewer", "dataset_reader"})
_EXPORT_ROLES = frozenset({"platform_admin", "tenant_admin", "dataset_reviewer"})
_SECRET_MARKERS = (
    "secret", "token", "password", "passwd", "credential", "authorization",
    "api_key", "access_key", "private_key", "bearer", "cookie",
)


def _safe_identity(value: Any, *, limit: int = 160) -> bool:
    if not isinstance(value, str) or not value or len(value) > limit:
        return False
    if "://" in value or "@" in value or "\\" in value:
        return False
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        return False
    lowered = value.lower()
    return not any(marker in lowered for marker in _SECRET_MARKERS)


def _version(value: Any) -> bool:
    return type(value) is int and value > 0


def _aware_time(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 64 or any(ord(char) < 32 for char in value):
        return False
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def _request_is_valid(request: Any) -> bool:
    if type(request) is not DatasetMetadataAccessRequest:
        return False
    if request.env not in {"sim", "prod"} or request.operation not in {"read", "diff", "export"}:
        return False
    if not all(_safe_identity(value) for value in (
            request.request_id, request.tenant_id, request.actor_id, request.dataset_id)):
        return False
    if request.operation in {"read", "export"}:
        return _version(request.version) and request.from_version is None and request.to_version is None
    return (request.version is None and _version(request.from_version)
            and _version(request.to_version) and request.from_version != request.to_version)


def _same_scope(left: Any, right: Any) -> bool:
    return all(getattr(left, field) == getattr(right, field) for field in (
        "request_id", "tenant_id", "env", "actor_id", "dataset_id", "operation",
        "version", "from_version", "to_version"))


class DatasetMetadataAccessService:
    """Fail-closed metadata application adapter with mandatory audit evidence."""

    def __init__(self, metadata_service: DatasetMetadataService, *,
                 authorizer: MetadataAccessAuthorizer | None,
                 audit_sink: MetadataAccessAuditSink | None) -> None:
        # Exact concrete service prevents a caller from injecting a lookalike
        # that bypasses the redaction contract.
        if type(metadata_service) is not DatasetMetadataService:
            raise DatasetMetadataAccessError("metadata authority is invalid")
        self.metadata_service = metadata_service
        self.authorizer = authorizer
        self.audit_sink = audit_sink

    async def _authorize(self, request: DatasetMetadataAccessRequest) -> DatasetMetadataAccessAuthorizationReceipt:
        if self.authorizer is None or not callable(self.authorizer):
            raise DatasetMetadataAccessError("metadata access authority is unavailable")
        try:
            receipt = self.authorizer(request)
            if inspect.isawaitable(receipt):
                receipt = await receipt
        except Exception:
            raise DatasetMetadataAccessError("metadata access authorization failed") from None
        if type(receipt) is not DatasetMetadataAccessAuthorizationReceipt or not _same_scope(receipt, request):
            raise DatasetMetadataAccessError("metadata access authorization is invalid")
        if (receipt.allowed is not True or receipt.role not in _SAFE_ROLES
                or not _safe_identity(receipt.authority)
                or not _safe_identity(receipt.authority_version)
                or not _aware_time(receipt.authorized_at)):
            raise DatasetMetadataAccessError("metadata access authorization is invalid")
        if request.operation == "export":
            if receipt.role not in _EXPORT_ROLES or not _safe_identity(receipt.approval_ref):
                raise DatasetMetadataAccessError("metadata export authorization is invalid")
        elif receipt.approval_ref is not None:
            raise DatasetMetadataAccessError("metadata access authorization is invalid")
        return receipt

    async def _audit(self, request: DatasetMetadataAccessRequest,
                     receipt: DatasetMetadataAccessAuthorizationReceipt) -> None:
        if self.audit_sink is None or not callable(self.audit_sink):
            raise DatasetMetadataAccessError("metadata audit sink is unavailable")
        event = DatasetMetadataAccessAuditEvent(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            actor_id=request.actor_id, dataset_id=request.dataset_id, operation=request.operation,
            version=request.version, from_version=request.from_version, to_version=request.to_version,
            authority=receipt.authority, authority_version=receipt.authority_version,
            role=receipt.role, approval_ref=receipt.approval_ref,
            authorized_at=receipt.authorized_at)
        try:
            ack = self.audit_sink(event)
            if inspect.isawaitable(ack):
                ack = await ack
        except Exception:
            raise DatasetMetadataAccessError("metadata audit failed") from None
        if type(ack) is not DatasetMetadataAccessAuditAck or not _same_scope(ack, request):
            raise DatasetMetadataAccessError("metadata audit acknowledgement is invalid")
        if ack.recorded is not True or not _safe_identity(ack.audit_ref) or not _aware_time(ack.recorded_at):
            raise DatasetMetadataAccessError("metadata audit acknowledgement is invalid")

    async def execute(self, request: DatasetMetadataAccessRequest) -> MetadataResult:
        if not _request_is_valid(request):
            raise DatasetMetadataAccessError("metadata access request is invalid")
        receipt = await self._authorize(request)
        try:
            if request.operation == "read":
                result: MetadataResult = await self.metadata_service.read(
                    dataset_id=request.dataset_id, version=request.version,
                    tenant_id=request.tenant_id, env=request.env)
            elif request.operation == "diff":
                result = await self.metadata_service.diff(
                    dataset_id=request.dataset_id, from_version=request.from_version,
                    to_version=request.to_version, tenant_id=request.tenant_id, env=request.env)
            else:
                result = await self.metadata_service.export(
                    dataset_id=request.dataset_id, version=request.version,
                    tenant_id=request.tenant_id, env=request.env, actor_id=request.actor_id)
        except DatasetMetadataScopeError:
            # Preserve only the bounded class of the authority failure.  The
            # HTTP adapter maps this to a 404 without returning dataset
            # existence details or ORM/driver text.
            raise DatasetMetadataAccessError("metadata scope not found") from None
        except DatasetMetadataExportError:
            raise DatasetMetadataAccessError("metadata export unavailable") from None
        except DatasetMetadataAuthorizationError:
            raise DatasetMetadataAccessError(
                "metadata export authorization denied") from None
        except Exception:
            raise DatasetMetadataAccessError("metadata access unavailable") from None
        expected = {"read": DatasetMetadataView, "diff": DatasetMetadataDiff,
                    "export": DatasetMetadataExport}[request.operation]
        if type(result) is not expected:
            raise DatasetMetadataAccessError("metadata result is invalid")
        await self._audit(request, receipt)
        return result

    async def read(self, request: DatasetMetadataAccessRequest) -> DatasetMetadataView:
        if type(request) is not DatasetMetadataAccessRequest or request.operation != "read":
            raise DatasetMetadataAccessError("metadata access request is invalid")
        result = await self.execute(request)
        return result  # type: ignore[return-value]

    async def diff(self, request: DatasetMetadataAccessRequest) -> DatasetMetadataDiff:
        if type(request) is not DatasetMetadataAccessRequest or request.operation != "diff":
            raise DatasetMetadataAccessError("metadata access request is invalid")
        result = await self.execute(request)
        return result  # type: ignore[return-value]

    async def export(self, request: DatasetMetadataAccessRequest) -> DatasetMetadataExport:
        if type(request) is not DatasetMetadataAccessRequest or request.operation != "export":
            raise DatasetMetadataAccessError("metadata access request is invalid")
        result = await self.execute(request)
        return result  # type: ignore[return-value]


__all__ = [
    "DatasetMetadataAccessAuditAck", "DatasetMetadataAccessAuditEvent",
    "DatasetMetadataAccessAuthorizationReceipt", "DatasetMetadataAccessError",
    "DatasetMetadataAccessRequest", "DatasetMetadataAccessService",
    "MetadataAccessAuditSink", "MetadataAccessAuthorizer", "MetadataOperation", "MetadataResult",
]
