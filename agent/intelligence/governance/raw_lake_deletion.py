"""3H5 exact Raw Lake tenant/env deletion authority seam.

Only the existing executable Raw Lake prefixes are in scope: tenant-separated
``events/`` and ``trajectories/``.  Bucket and prefix are internal constants;
callers cannot pass a bucket, prefix, storage client, credential, or query.
No executor is constructed by default, so an unconfigured process reports an
honest retryable ``partial`` result instead of contacting S3/MinIO.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Mapping, Protocol

from agent.data import lake


RAW_BUCKET = lake.RAW_BUCKET


_VALID_ENVS = frozenset({"sim", "prod"})
_IDENTITY_MAX_LENGTH = 128
_SHA256 = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE_IDENTITY_MARKERS = (
    "token", "password", "secret", "credential", "authorization",
    "api_key", "apikey", "private_key", "privatekey",
)
RAW_LAKE_PREFIX_TEMPLATES = (
    "events/{env}/{tenant_id}/",
    "trajectories/{env}/{tenant_id}/",
)


class RawLakeDeletionError(ValueError):
    """Stable, secret-free request validation error."""


class RawLakeDeletionExecutor(Protocol):
    """Privileged adapter with no arbitrary bucket/prefix API."""

    async def delete_prefix(
        self, *, bucket: str, prefix: str, tenant_id: str, env: str,
        request_id: str, ledger_request_fingerprint: str,
        approval_authority: str, approval_version: str,
    ) -> Mapping[str, Any]: ...

    async def readback_prefix(
        self, *, bucket: str, prefix: str, tenant_id: str, env: str,
        request_id: str, ledger_request_fingerprint: str,
        approval_authority: str, approval_version: str,
    ) -> Mapping[str, Any]: ...


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise RawLakeDeletionError(f"{name}_required")
    return value.strip()


def _identity(value: Any, name: str) -> str:
    text = _required_text(value, name)
    lowered = text.lower()
    if (len(text) > _IDENTITY_MAX_LENGTH or
            any(marker in lowered for marker in _SENSITIVE_IDENTITY_MARKERS) or
            "://" in text or "@" in text or "\\" in text or
            any(ord(char) < 32 or ord(char) == 127 for char in text)):
        raise RawLakeDeletionError(f"{name}_invalid")
    return text


def _aware(value: Any, *, code: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise RawLakeDeletionError(code)
    return value.astimezone(timezone.utc)


def _sha256(value: Any, *, code: str) -> str:
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise RawLakeDeletionError(code)
    return value


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class RawLakeDeletionRequest:
    request_id: str
    tenant_id: str
    env: str
    approval_tenant_id: str
    approval_authority: str
    approval_version: str
    approved_at: datetime
    ledger_request_fingerprint: str

    def __post_init__(self) -> None:
        request_id = _identity(self.request_id, "request_id")
        tenant_id = _identity(self.tenant_id, "tenant_id")
        approval_tenant_id = _identity(self.approval_tenant_id, "approval_tenant_id")
        if approval_tenant_id != tenant_id:
            raise RawLakeDeletionError("approval_tenant_scope_conflict")
        if self.env not in _VALID_ENVS:
            raise RawLakeDeletionError("env_invalid")
        authority = _identity(self.approval_authority, "approval_authority")
        version = _identity(self.approval_version, "approval_version")
        object.__setattr__(self, "request_id", request_id)
        object.__setattr__(self, "tenant_id", tenant_id)
        object.__setattr__(self, "approval_tenant_id", approval_tenant_id)
        object.__setattr__(self, "approval_authority", authority)
        object.__setattr__(self, "approval_version", version)
        object.__setattr__(self, "approved_at", _aware(
            self.approved_at, code="approved_at_timezone_required"))
        object.__setattr__(self, "ledger_request_fingerprint", _sha256(
            self.ledger_request_fingerprint,
            code="ledger_request_fingerprint_invalid"))

    @property
    def fingerprint(self) -> str:
        return _fingerprint({
            "request_id": self.request_id, "tenant_id": self.tenant_id,
            "env": self.env, "approval_tenant_id": self.approval_tenant_id,
            "approval_authority": self.approval_authority,
            "approval_version": self.approval_version,
            "approved_at": self.approved_at.isoformat(), "bucket": RAW_BUCKET,
            "ledger_request_fingerprint": self.ledger_request_fingerprint,
            "prefix_templates": RAW_LAKE_PREFIX_TEMPLATES,
        })


@dataclass(frozen=True)
class RawLakePrefixReceipt:
    bucket: str
    prefix: str
    tenant_id: str
    env: str
    request_id: str
    ledger_request_fingerprint: str
    approval_authority: str
    approval_version: str
    deleted: int
    remaining: int
    completed_at: datetime


@dataclass(frozen=True)
class RawLakeDeletionReceipt:
    request_id: str
    tenant_id: str
    env: str
    approval_authority: str
    approval_version: str
    ledger_request_fingerprint: str
    fingerprint: str
    status: str
    retryable: bool
    prefix_receipts: tuple[RawLakePrefixReceipt, ...]
    completed_at: datetime | None
    error_code: str | None = None


def _delete_receipt(value: Any, *, request: RawLakeDeletionRequest,
                    prefix: str) -> tuple[int, datetime]:
    expected = {
        "bucket", "prefix", "tenant_id", "env", "request_id",
        "ledger_request_fingerprint", "approval_authority", "approval_version",
        "deleted", "completed_at",
    }
    if not isinstance(value, Mapping) or set(value) != expected:
        raise RawLakeDeletionError("delete_receipt_malformed")
    if (value["bucket"] != RAW_BUCKET or value["prefix"] != prefix or
            value["tenant_id"] != request.tenant_id or value["env"] != request.env or
            value["request_id"] != request.request_id or
            value["ledger_request_fingerprint"] != request.ledger_request_fingerprint or
            value["approval_authority"] != request.approval_authority or
            value["approval_version"] != request.approval_version):
        raise RawLakeDeletionError("delete_receipt_scope_conflict")
    deleted = value["deleted"]
    if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted < 0:
        raise RawLakeDeletionError("delete_receipt_invalid")
    return deleted, _aware(value["completed_at"], code="delete_receipt_invalid")


def _readback_receipt(value: Any, *, request: RawLakeDeletionRequest,
                      prefix: str) -> tuple[int, datetime]:
    expected = {
        "bucket", "prefix", "tenant_id", "env", "request_id",
        "ledger_request_fingerprint", "approval_authority", "approval_version",
        "remaining", "checked_at",
    }
    if not isinstance(value, Mapping) or set(value) != expected:
        raise RawLakeDeletionError("readback_receipt_malformed")
    if (value["bucket"] != RAW_BUCKET or value["prefix"] != prefix or
            value["tenant_id"] != request.tenant_id or value["env"] != request.env or
            value["request_id"] != request.request_id or
            value["ledger_request_fingerprint"] != request.ledger_request_fingerprint or
            value["approval_authority"] != request.approval_authority or
            value["approval_version"] != request.approval_version):
        raise RawLakeDeletionError("readback_receipt_scope_conflict")
    remaining = value["remaining"]
    if isinstance(remaining, bool) or not isinstance(remaining, int) or remaining < 0:
        raise RawLakeDeletionError("readback_receipt_invalid")
    return remaining, _aware(value["checked_at"], code="readback_receipt_invalid")


class RawLakeStorageExecutor:
    """Concrete, explicitly-enabled adapter over the approved Lake primitives.

    It is deliberately an executor for :class:`RawLakeDeletionAuthority`, not
    a generic storage client.  Its methods retain the narrow seam signature so
    the authority can bind a receipt to its fixed scope, then independently
    reject every caller-supplied scope value before an I/O call.
    """

    def __init__(
        self, *, execution_enabled: bool, clock: Callable[[], datetime],
        authority: str, authority_version: str,
    ) -> None:
        if not isinstance(execution_enabled, bool):
            raise RawLakeDeletionError("storage_execution_switch_required")
        if not callable(clock):
            raise RawLakeDeletionError("storage_clock_required")
        self._execution_enabled = execution_enabled
        self._clock = clock
        self._authority = _identity(authority, "storage_authority")
        self._authority_version = _identity(
            authority_version, "storage_authority_version")

    def _scope(
        self, *, bucket: str, prefix: str, tenant_id: str, env: str,
        request_id: str, ledger_request_fingerprint: str,
        approval_authority: str, approval_version: str,
    ) -> None:
        if not self._execution_enabled:
            raise RawLakeDeletionError("storage_execution_disabled")
        tenant_id = _identity(tenant_id, "tenant_id")
        _identity(request_id, "request_id")
        _sha256(ledger_request_fingerprint, code="ledger_request_fingerprint_invalid")
        approval_authority = _identity(approval_authority, "approval_authority")
        approval_version = _identity(approval_version, "approval_version")
        if env not in _VALID_ENVS:
            raise RawLakeDeletionError("env_invalid")
        expected_prefixes = {
            template.format(env=env, tenant_id=tenant_id)
            for template in RAW_LAKE_PREFIX_TEMPLATES
        }
        if bucket != RAW_BUCKET or prefix not in expected_prefixes:
            raise RawLakeDeletionError("storage_scope_conflict")
        if (approval_authority != self._authority or
                approval_version != self._authority_version):
            raise RawLakeDeletionError("storage_authority_conflict")

    @staticmethod
    def _unsafe_inventory_key(key: str) -> bool:
        lowered = key.lower()
        return (
            any(marker in lowered for marker in _SENSITIVE_IDENTITY_MARKERS) or
            "://" in key or "@" in key or "\\" in key or
            any(ord(char) < 32 or ord(char) == 127 for char in key)
        )

    async def _inventory(self, *, prefix: str) -> list[str]:
        try:
            keys = await lake.list_prefix(RAW_BUCKET, prefix)
        except Exception:
            raise RawLakeDeletionError("storage_list_failed") from None
        if not isinstance(keys, list):
            raise RawLakeDeletionError("inventory_invalid")
        if any(
            not isinstance(key, str) or not key.startswith(prefix) or
            self._unsafe_inventory_key(key)
            for key in keys
        ):
            raise RawLakeDeletionError("inventory_scope_invalid")
        return keys

    def _receipt_time(self) -> datetime:
        try:
            return _aware(self._clock(), code="storage_clock_invalid")
        except RawLakeDeletionError:
            raise
        except Exception:
            raise RawLakeDeletionError("storage_clock_invalid") from None

    async def delete_prefix(
        self, *, bucket: str, prefix: str, tenant_id: str, env: str,
        request_id: str, ledger_request_fingerprint: str,
        approval_authority: str, approval_version: str,
    ) -> Mapping[str, Any]:
        self._scope(
            bucket=bucket, prefix=prefix, tenant_id=tenant_id, env=env,
            request_id=request_id, ledger_request_fingerprint=ledger_request_fingerprint,
            approval_authority=approval_authority,
            approval_version=approval_version)
        inventory = await self._inventory(prefix=prefix)
        try:
            deleted = await lake.delete_prefix(RAW_BUCKET, prefix)
        except Exception:
            raise RawLakeDeletionError("storage_delete_failed") from None
        if isinstance(deleted, bool) or not isinstance(deleted, int) or deleted < 0:
            raise RawLakeDeletionError("delete_count_invalid")
        if deleted != len(inventory):
            raise RawLakeDeletionError("delete_count_mismatch")
        return {
            "bucket": RAW_BUCKET, "prefix": prefix, "tenant_id": tenant_id,
            "env": env, "request_id": request_id,
            "ledger_request_fingerprint": ledger_request_fingerprint,
            "approval_authority": approval_authority,
            "approval_version": approval_version, "deleted": deleted,
            "completed_at": self._receipt_time(),
        }

    async def readback_prefix(
        self, *, bucket: str, prefix: str, tenant_id: str, env: str,
        request_id: str, ledger_request_fingerprint: str,
        approval_authority: str, approval_version: str,
    ) -> Mapping[str, Any]:
        self._scope(
            bucket=bucket, prefix=prefix, tenant_id=tenant_id, env=env,
            request_id=request_id, ledger_request_fingerprint=ledger_request_fingerprint,
            approval_authority=approval_authority,
            approval_version=approval_version)
        remaining = len(await self._inventory(prefix=prefix))
        return {
            "bucket": RAW_BUCKET, "prefix": prefix, "tenant_id": tenant_id,
            "env": env, "request_id": request_id,
            "ledger_request_fingerprint": ledger_request_fingerprint,
            "approval_authority": approval_authority,
            "approval_version": approval_version, "remaining": remaining,
            "checked_at": self._receipt_time(),
        }


class RawLakeDeletionAuthority:
    """In-memory completion replay around a narrowly injected storage executor."""

    def __init__(self, *, executor: RawLakeDeletionExecutor | Any | None = None) -> None:
        if executor is not None and (
                not callable(getattr(executor, "delete_prefix", None)) or
                not callable(getattr(executor, "readback_prefix", None))):
            raise RawLakeDeletionError("executor_contract_required")
        self.executor = executor
        self._receipts: dict[str, RawLakeDeletionReceipt] = {}

    @staticmethod
    def _partial(request: RawLakeDeletionRequest, *, error_code: str,
                 prefix_receipts: tuple[RawLakePrefixReceipt, ...] = ()) -> RawLakeDeletionReceipt:
        return RawLakeDeletionReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            approval_authority=request.approval_authority,
            approval_version=request.approval_version,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            fingerprint=request.fingerprint,
            status="partial", retryable=True, prefix_receipts=prefix_receipts,
            completed_at=None, error_code=error_code)

    async def execute(self, request: RawLakeDeletionRequest) -> RawLakeDeletionReceipt:
        if not isinstance(request, RawLakeDeletionRequest):
            raise RawLakeDeletionError("request_required")
        existing = self._receipts.get(request.request_id)
        if existing is not None:
            if existing.fingerprint != request.fingerprint:
                raise RawLakeDeletionError("request_payload_conflict")
            return existing
        if self.executor is None:
            return self._partial(request, error_code="storage_not_configured")

        receipts: list[RawLakePrefixReceipt] = []
        last_checked_at: datetime | None = None
        for template in RAW_LAKE_PREFIX_TEMPLATES:
            prefix = template.format(env=request.env, tenant_id=request.tenant_id)
            try:
                deleted = self.executor.delete_prefix(
                    bucket=RAW_BUCKET, prefix=prefix, tenant_id=request.tenant_id,
                    env=request.env, request_id=request.request_id,
                    ledger_request_fingerprint=request.ledger_request_fingerprint,
                    approval_authority=request.approval_authority,
                    approval_version=request.approval_version)
                if inspect.isawaitable(deleted):
                    deleted = await deleted
                deleted_count, completed_at = _delete_receipt(
                    deleted, request=request, prefix=prefix)
                readback = self.executor.readback_prefix(
                    bucket=RAW_BUCKET, prefix=prefix, tenant_id=request.tenant_id,
                    env=request.env, request_id=request.request_id,
                    ledger_request_fingerprint=request.ledger_request_fingerprint,
                    approval_authority=request.approval_authority,
                    approval_version=request.approval_version)
                if inspect.isawaitable(readback):
                    readback = await readback
                remaining_count, checked_at = _readback_receipt(
                    readback, request=request, prefix=prefix)
                if remaining_count != 0:
                    raise RawLakeDeletionError("readback_not_empty")
            except RawLakeDeletionError as exc:
                return self._partial(
                    request, error_code=str(exc), prefix_receipts=tuple(receipts))
            except Exception:
                return self._partial(
                    request, error_code="executor_failed", prefix_receipts=tuple(receipts))
            receipts.append(RawLakePrefixReceipt(
                bucket=RAW_BUCKET, prefix=prefix, tenant_id=request.tenant_id,
                env=request.env, request_id=request.request_id,
                ledger_request_fingerprint=request.ledger_request_fingerprint,
                approval_authority=request.approval_authority,
                approval_version=request.approval_version, deleted=deleted_count,
                remaining=remaining_count, completed_at=completed_at))
            last_checked_at = checked_at

        result = RawLakeDeletionReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            approval_authority=request.approval_authority,
            approval_version=request.approval_version,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            fingerprint=request.fingerprint,
            status="completed", retryable=False, prefix_receipts=tuple(receipts),
            completed_at=last_checked_at)
        self._receipts[request.request_id] = result
        return result


__all__ = [
    "RAW_LAKE_PREFIX_TEMPLATES", "RawLakeDeletionAuthority",
    "RawLakeDeletionError", "RawLakeDeletionExecutor", "RawLakeDeletionReceipt",
    "RawLakeDeletionRequest", "RawLakePrefixReceipt", "RawLakeStorageExecutor",
]
