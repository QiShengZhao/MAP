"""3H5 injected Doris tenant/env deletion authority seam.

This module deliberately does not create a Doris client or execute SQL.  It
reuses the fixed table intent from :mod:`governance.deletion`, but passes only
an allowlisted table name and bound tenant/env/request fields to an injected
executor.  A caller can never supply SQL, a connection, or credentials.

The current fixed catalog includes tenant-scoped dimension tables without an
``env`` column.  That is a schema gap for a tenant *and environment* deletion
request.  Until it is resolved, this authority fail-closes with a retryable
``partial`` receipt before calling an executor; it never degrades to a
tenant-wide DELETE.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

from agent.intelligence.governance.deletion import DORIS_TENANT_SCOPED_TABLES


_VALID_ENVS = frozenset({"sim", "prod"})
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_IDENTITY_MAX_LENGTH = 128
_SENSITIVE_IDENTITY_MARKERS = (
    "token", "password", "secret", "credential", "authorization",
    "api_key", "apikey", "private_key", "privatekey",
)
_ENV_SCHEMA_GAP_TABLES = frozenset({
    # These current DDL tables have tenant_id but no env. dim_tenant lacks
    # tenant_id as well; all are intentionally blocked rather than widened.
    "dim_tenant", "dim_agent", "dim_agent_version", "dim_prompt_version",
    "dim_workflow_version", "dim_skill", "dim_experiment",
})
DORIS_FIXED_ALLOWLIST = tuple(DORIS_TENANT_SCOPED_TABLES)
DORIS_ENV_SCHEMA_GAPS = tuple(
    table for table in DORIS_FIXED_ALLOWLIST if table in _ENV_SCHEMA_GAP_TABLES)
DORIS_EXECUTABLE_ALLOWLIST = tuple(
    table for table in DORIS_FIXED_ALLOWLIST if table not in _ENV_SCHEMA_GAP_TABLES)


class DorisDeletionError(ValueError):
    """Stable, secret-free request validation error."""


class DorisTenantEnvExecutor(Protocol):
    """A privileged adapter, deliberately narrower than a DB client."""

    async def delete_tenant_env(
        self, *, table: str, tenant_id: str, env: str, request_id: str,
        authority_version: str, ledger_request_fingerprint: str,
    ) -> Mapping[str, Any]: ...

    async def readback_count(
        self, *, table: str, tenant_id: str, env: str, request_id: str,
        authority_version: str, ledger_request_fingerprint: str,
    ) -> Mapping[str, Any]: ...


def _required_text(value: Any, name: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DorisDeletionError(f"{name}_required")
    return value.strip()


def _identity(value: Any, name: str) -> str:
    """Bound request identities cannot double as credential containers."""
    text = _required_text(value, name)
    lowered = text.lower()
    if (len(text) > _IDENTITY_MAX_LENGTH or
            any(marker in lowered for marker in _SENSITIVE_IDENTITY_MARKERS) or
            "://" in text or "@" in text or "\\" in text or
            any(ord(char) < 32 or ord(char) == 127 for char in text)):
        raise DorisDeletionError(f"{name}_invalid")
    return text


def _utc(value: datetime, name: str) -> datetime:
    if not isinstance(value, datetime):
        raise DorisDeletionError(f"{name}_invalid")
    if value.tzinfo is None:
        raise DorisDeletionError(f"{name}_timezone_required")
    return value.astimezone(timezone.utc)


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=True,
    ).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DorisDeletionRequest:
    request_id: str
    tenant_id: str
    env: str
    authority_tenant_id: str
    authority_version: str
    requested_at: datetime
    ledger_request_fingerprint: str

    def __post_init__(self) -> None:
        request_id = _identity(self.request_id, "request_id")
        tenant_id = _identity(self.tenant_id, "tenant_id")
        authority_tenant_id = _identity(
            self.authority_tenant_id, "authority_tenant_id")
        if authority_tenant_id != tenant_id:
            raise DorisDeletionError("tenant_scope_conflict")
        if self.env not in _VALID_ENVS:
            raise DorisDeletionError("env_invalid")
        authority_version = _identity(self.authority_version, "authority_version")
        if not isinstance(self.ledger_request_fingerprint, str) or not _HEX_64.fullmatch(
                self.ledger_request_fingerprint):
            raise DorisDeletionError("ledger_request_fingerprint_invalid")
        object.__setattr__(self, "request_id", request_id)
        object.__setattr__(self, "tenant_id", tenant_id)
        object.__setattr__(self, "authority_tenant_id", authority_tenant_id)
        object.__setattr__(self, "authority_version", authority_version)
        object.__setattr__(self, "requested_at", _utc(self.requested_at, "requested_at"))

    @property
    def fingerprint(self) -> str:
        return _fingerprint({
            "request_id": self.request_id, "tenant_id": self.tenant_id,
            "env": self.env, "authority_tenant_id": self.authority_tenant_id,
            "authority_version": self.authority_version,
            "requested_at": self.requested_at.isoformat(),
            "ledger_request_fingerprint": self.ledger_request_fingerprint,
            "allowlist": DORIS_FIXED_ALLOWLIST,
        })


@dataclass(frozen=True)
class DorisTableDeletionReceipt:
    table: str
    tenant_id: str
    env: str
    request_id: str
    authority_version: str
    ledger_request_fingerprint: str
    deleted: int
    remaining: int
    completed_at: datetime


@dataclass(frozen=True)
class DorisDeletionReceipt:
    request_id: str
    tenant_id: str
    env: str
    authority_version: str
    fingerprint: str
    ledger_request_fingerprint: str
    status: str
    retryable: bool
    table_receipts: tuple[DorisTableDeletionReceipt, ...]
    completed_at: datetime | None
    error_code: str | None = None


def _receipt_time(value: Any, *, code: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None:
        raise DorisDeletionError(code)
    return value.astimezone(timezone.utc)


def _delete_receipt(value: Any, *, request: DorisDeletionRequest,
                    table: str) -> tuple[int, datetime]:
    expected = {
        "table", "tenant_id", "env", "request_id", "authority_version",
        "ledger_request_fingerprint", "deleted", "completed_at",
    }
    if not isinstance(value, Mapping) or set(value) != expected:
        raise DorisDeletionError("delete_receipt_malformed")
    if (value["table"] != table or value["tenant_id"] != request.tenant_id or
            value["env"] != request.env or value["request_id"] != request.request_id or
            value["authority_version"] != request.authority_version or
            value["ledger_request_fingerprint"] != request.ledger_request_fingerprint):
        raise DorisDeletionError("delete_receipt_scope_conflict")
    count = value["deleted"]
    if isinstance(count, bool) or not isinstance(count, int) or count < 0:
        raise DorisDeletionError("delete_receipt_invalid")
    return count, _receipt_time(value["completed_at"], code="delete_receipt_invalid")


def _readback_receipt(value: Any, *, request: DorisDeletionRequest,
                      table: str) -> tuple[int, datetime]:
    expected = {
        "table", "tenant_id", "env", "request_id", "authority_version",
        "ledger_request_fingerprint", "remaining", "checked_at",
    }
    if not isinstance(value, Mapping) or set(value) != expected:
        raise DorisDeletionError("readback_malformed")
    if (value["table"] != table or value["tenant_id"] != request.tenant_id or
            value["env"] != request.env or value["request_id"] != request.request_id or
            value["authority_version"] != request.authority_version or
            value["ledger_request_fingerprint"] != request.ledger_request_fingerprint):
        raise DorisDeletionError("readback_receipt_scope_conflict")
    remaining = value["remaining"]
    if isinstance(remaining, bool) or not isinstance(remaining, int) or remaining < 0:
        raise DorisDeletionError("readback_receipt_invalid")
    return remaining, _receipt_time(value["checked_at"], code="readback_receipt_invalid")


class DorisDeletionAuthority:
    """In-memory idempotency boundary around an injected privileged executor.

    Durable cross-process request replay belongs to the future deletion request
    ledger.  This seam intentionally stores no external state and cannot claim
    real Doris execution until an executor backed by ACL/readback evidence is
    wired in.
    """

    def __init__(self, *, executor: DorisTenantEnvExecutor | Any) -> None:
        if (not callable(getattr(executor, "delete_tenant_env", None)) or
                not callable(getattr(executor, "readback_count", None))):
            raise DorisDeletionError("executor_contract_required")
        self.executor = executor
        self._receipts: dict[str, DorisDeletionReceipt] = {}

    @staticmethod
    def _partial(request: DorisDeletionRequest, *, error_code: str,
                 table_receipts: tuple[DorisTableDeletionReceipt, ...] = ()) -> DorisDeletionReceipt:
        return DorisDeletionReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            authority_version=request.authority_version, fingerprint=request.fingerprint,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            status="partial", retryable=True, table_receipts=table_receipts,
            completed_at=None, error_code=error_code)

    async def execute(self, request: DorisDeletionRequest) -> DorisDeletionReceipt:
        if not isinstance(request, DorisDeletionRequest):
            raise DorisDeletionError("request_required")
        existing = self._receipts.get(request.request_id)
        if existing is not None:
            if existing.fingerprint != request.fingerprint:
                raise DorisDeletionError("request_payload_conflict")
            return existing
        # This check intentionally occurs before all executor calls. A missing
        # env column cannot be repaired by deleting the whole tenant.
        if DORIS_ENV_SCHEMA_GAPS:
            return self._partial(request, error_code="env_schema_gap")

        receipts: list[DorisTableDeletionReceipt] = []
        last_checked_at: datetime | None = None
        # Schema gaps preempt above.  Once a trusted migration declares all
        # gaps resolved, completed must cover the *entire* fixed deletion
        # contract, never the historical executable subset.
        for table in DORIS_FIXED_ALLOWLIST:
            try:
                deleted = self.executor.delete_tenant_env(
                    table=table, tenant_id=request.tenant_id, env=request.env,
                    request_id=request.request_id,
                    authority_version=request.authority_version,
                    ledger_request_fingerprint=request.ledger_request_fingerprint)
                if inspect.isawaitable(deleted):
                    deleted = await deleted
                deleted_count, completed_at = _delete_receipt(
                    deleted, request=request, table=table)
                remaining = self.executor.readback_count(
                    table=table, tenant_id=request.tenant_id, env=request.env,
                    request_id=request.request_id,
                    authority_version=request.authority_version,
                    ledger_request_fingerprint=request.ledger_request_fingerprint)
                if inspect.isawaitable(remaining):
                    remaining = await remaining
                remaining_count, checked_at = _readback_receipt(
                    remaining, request=request, table=table)
                if remaining_count != 0:
                    raise DorisDeletionError("readback_not_empty")
            except DorisDeletionError as exc:
                return self._partial(
                    request, error_code=str(exc), table_receipts=tuple(receipts))
            except Exception:
                return self._partial(
                    request, error_code="executor_failed", table_receipts=tuple(receipts))
            receipts.append(DorisTableDeletionReceipt(
                table=table, tenant_id=request.tenant_id, env=request.env,
                request_id=request.request_id,
                authority_version=request.authority_version,
                ledger_request_fingerprint=request.ledger_request_fingerprint,
                deleted=deleted_count, remaining=remaining_count,
                completed_at=completed_at))
            last_checked_at = checked_at
        result = DorisDeletionReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            authority_version=request.authority_version, fingerprint=request.fingerprint,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            status="completed", retryable=False, table_receipts=tuple(receipts),
            completed_at=last_checked_at)
        self._receipts[request.request_id] = result
        return result


__all__ = [
    "DORIS_ENV_SCHEMA_GAPS", "DORIS_EXECUTABLE_ALLOWLIST",
    "DORIS_FIXED_ALLOWLIST", "DorisDeletionAuthority", "DorisDeletionError",
    "DorisDeletionReceipt", "DorisDeletionRequest", "DorisTableDeletionReceipt",
    "DorisTenantEnvExecutor",
]
