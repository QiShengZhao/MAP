"""Fail-closed PG deletion authority seam for a tenant *and* environment.

This module intentionally does not import a connection, construct SQL, or
delete ORM rows.  A separately owned executor receives an exact, bounded
command and must return a matching execute+readback receipt.  The legacy PG
targets currently lack an ``env`` column, so the real catalog returns schema
gaps and no executor is ever invoked until that storage contract is repaired.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Awaitable, Callable

from agent.intelligence.governance.deletion import PG_TARGETS, TargetStatus
from agent.intelligence.governance.deletion_ledger import (
    DeletionLedgerError,
    DeletionRequest,
)


_TABLE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
_IDENTIFIER = re.compile(r"^[A-Za-z0-9._:-]{1,128}$")
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE = re.compile(
    r"(?:bearer\s+|password|passwd|secret|credential|authorization|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|client[_-]?secret)", re.IGNORECASE)


def _opaque(value: object, name: str) -> str:
    if not isinstance(value, str) or not _IDENTIFIER.fullmatch(value):
        raise DeletionLedgerError(f"invalid {name}")
    if _SENSITIVE.search(value) or "@" in value or "\\" in value:
        raise DeletionLedgerError(f"invalid {name}")
    return value


def _count(value: object, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DeletionLedgerError(f"invalid {name}")
    return value


@dataclass(frozen=True)
class ScopedPgTarget:
    """An internally curated table whose model has exact tenant+env columns."""

    table_name: str
    tenant_column: str
    env_column: str

    def __post_init__(self) -> None:
        if not _TABLE.fullmatch(self.table_name):
            raise DeletionLedgerError("invalid PG table target")
        if self.tenant_column != "tenant_id" or self.env_column != "env":
            raise DeletionLedgerError("PG target must use canonical tenant/env columns")


@dataclass(frozen=True)
class PgScopeGap:
    table_name: str
    code: str

    def __post_init__(self) -> None:
        if not _TABLE.fullmatch(self.table_name) or self.code not in {"missing_env_column"}:
            raise DeletionLedgerError("invalid PG scope gap")


def safe_pg_target_catalog() -> tuple[tuple[ScopedPgTarget, ...], tuple[PgScopeGap, ...]]:
    """Derive the safe catalog from the legacy targets without weakening scope.

    A target only becomes runnable after its existing ORM table advertises both
    canonical columns.  Missing ``env`` is a schema gap, not permission for a
    tenant-wide delete.
    """
    targets: list[ScopedPgTarget] = []
    gaps: list[PgScopeGap] = []
    for target in PG_TARGETS:
        if target.status != TargetStatus.EXECUTABLE:
            continue
        columns = ({column.name for column in target.model.__table__.columns}
                   if target.model is not None else set())
        if target.tenant_column != "tenant_id" or "tenant_id" not in columns:
            # The public target list is currently curated to have tenant_id;
            # do not expose an unsafe alternative if it ever drifts.
            gaps.append(PgScopeGap(target.table_name, "missing_env_column"))
        elif "env" not in columns:
            gaps.append(PgScopeGap(target.table_name, "missing_env_column"))
        else:
            targets.append(ScopedPgTarget(target.table_name, "tenant_id", "env"))
    return tuple(targets), tuple(gaps)


@dataclass(frozen=True)
class PgScopedDeletionCommand:
    """The only payload handed to a physical PG deletion authority."""

    request_id: str
    request_fingerprint: str
    table_name: str
    tenant_id: str
    env: str
    idempotency_key: str


@dataclass(frozen=True)
class PgDeletionReceipt:
    """Strict, secret-free execute+readback assertion from the PG authority."""

    verdict: str
    request_id: str
    request_fingerprint: str
    idempotency_key: str
    table_name: str
    tenant_id: str
    env: str
    authority_id: str
    verified_at: datetime
    deleted_count: int
    readback_count: int

    def __post_init__(self) -> None:
        if self.verdict != "completed":
            raise DeletionLedgerError("PG receipt is not completed")
        _opaque(self.request_id, "receipt request_id")
        _opaque(self.idempotency_key, "receipt idempotency_key")
        _opaque(self.tenant_id, "receipt tenant_id")
        _opaque(self.authority_id, "receipt authority_id")
        if not _HEX_64.fullmatch(self.request_fingerprint):
            raise DeletionLedgerError("invalid receipt request fingerprint")
        if not _TABLE.fullmatch(self.table_name) or self.env not in {"sim", "prod"}:
            raise DeletionLedgerError("invalid PG receipt scope")
        if not isinstance(self.verified_at, datetime) or self.verified_at.tzinfo is None \
                or self.verified_at.utcoffset() is None:
            raise DeletionLedgerError("receipt verified_at must be timezone-aware")
        _count(self.deleted_count, "receipt deleted_count")
        if _count(self.readback_count, "receipt readback_count") != 0:
            raise DeletionLedgerError("PG receipt readback is not empty")


@dataclass(frozen=True)
class PgDeletionAuthorityResult:
    request_id: str
    request_fingerprint: str
    tenant_id: str
    env: str
    status: str
    receipts: tuple[PgDeletionReceipt, ...]
    gaps: tuple[PgScopeGap, ...]
    failure_codes: tuple[str, ...]

    @property
    def retryable(self) -> bool:
        return self.status == "partial"


Executor = Callable[[PgScopedDeletionCommand], Awaitable[object]]
Catalog = Callable[[], tuple[tuple[ScopedPgTarget, ...], tuple[PgScopeGap, ...]]]


class PgTenantEnvDeletionAuthority:
    """Call a separately owned exact-scope executor, otherwise fail closed."""

    def __init__(self, executor: Executor, *, catalog: Catalog = safe_pg_target_catalog) -> None:
        if not callable(executor) or not callable(catalog):
            raise DeletionLedgerError("PG deletion authority requires callable executor and catalog")
        self._executor = executor
        self._catalog = catalog

    @staticmethod
    def _result(request: DeletionRequest, *, status: str,
                receipts: tuple[PgDeletionReceipt, ...] = (),
                gaps: tuple[PgScopeGap, ...] = (),
                failure_codes: tuple[str, ...] = ()) -> PgDeletionAuthorityResult:
        return PgDeletionAuthorityResult(
            request_id=request.request_id, request_fingerprint=request.fingerprint,
            tenant_id=request.tenant_id, env=request.env, status=status,
            receipts=receipts, gaps=gaps, failure_codes=failure_codes)

    @staticmethod
    def _command(request: DeletionRequest, target: ScopedPgTarget) -> PgScopedDeletionCommand:
        key = hashlib.sha256(json.dumps({
            "request_fingerprint": request.fingerprint,
            "table_name": target.table_name,
            "tenant_id": request.tenant_id,
            "env": request.env,
        }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
        return PgScopedDeletionCommand(
            request_id=request.request_id, request_fingerprint=request.fingerprint,
            table_name=target.table_name, tenant_id=request.tenant_id,
            env=request.env, idempotency_key=key)

    @staticmethod
    def _matches(command: PgScopedDeletionCommand, receipt: PgDeletionReceipt) -> bool:
        return (receipt.request_id == command.request_id
                and receipt.request_fingerprint == command.request_fingerprint
                and receipt.idempotency_key == command.idempotency_key
                and receipt.table_name == command.table_name
                and receipt.tenant_id == command.tenant_id
                and receipt.env == command.env)

    async def execute(self, request: DeletionRequest) -> PgDeletionAuthorityResult:
        if not isinstance(request, DeletionRequest):
            raise DeletionLedgerError("PG deletion authority requires DeletionRequest")
        try:
            targets, gaps = self._catalog()
            if (not isinstance(targets, tuple) or not isinstance(gaps, tuple)
                    or not all(isinstance(target, ScopedPgTarget) for target in targets)
                    or not all(isinstance(gap, PgScopeGap) for gap in gaps)
                    or not targets and not gaps):
                return self._result(request, status="partial", failure_codes=("catalog_untrusted",))
        except Exception:  # catalog detail can reveal internal schema; never return it
            return self._result(request, status="partial", failure_codes=("catalog_untrusted",))

        # A `full` request cannot safely execute a subset just because another
        # legacy target lacks env.  Record the gap and leave all tables untouched.
        if gaps:
            return self._result(request, status="partial", gaps=gaps)

        receipts: list[PgDeletionReceipt] = []
        for target in targets:
            command = self._command(request, target)
            try:
                raw = await self._executor(command)
            except Exception:  # deliberately omit raw exception / secret content
                return self._result(request, status="partial", receipts=tuple(receipts),
                                    failure_codes=("executor_unavailable",))
            if not isinstance(raw, PgDeletionReceipt) or not self._matches(command, raw):
                return self._result(request, status="partial", receipts=tuple(receipts),
                                    failure_codes=("receipt_untrusted",))
            receipts.append(raw)

        return self._result(request, status="completed", receipts=tuple(receipts))


__all__ = [
    "PgDeletionAuthorityResult", "PgDeletionReceipt", "PgScopeGap",
    "PgScopedDeletionCommand", "PgTenantEnvDeletionAuthority", "ScopedPgTarget",
    "safe_pg_target_catalog",
]
