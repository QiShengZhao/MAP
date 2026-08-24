"""Strict completed-layer result -> durable deletion-ledger bridge.

This module is deliberately not a coordinator: it has no executor, client, or
retry loop.  It accepts only fully completed, scope-bound evidence already
returned by a layer authority and records a compact canonical summary in the
durable request ledger.  Partial, gap, malformed, foreign, or raw results are
rejected before ``ledger.record`` can create or mutate any row.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, fields
from datetime import datetime
from typing import Any

from agent.intelligence.governance.deletion_ledger import (
    DeletionLayerReceipt,
    DeletionLedgerError,
    DeletionRequest,
    DeletionRequestLedger,
    DeletionRequestView,
)
from agent.intelligence.governance.doris_deletion import (
    DORIS_FIXED_ALLOWLIST,
    DorisDeletionReceipt,
    DorisTableDeletionReceipt,
)
from agent.intelligence.governance.pg_deletion_authority import (
    PgDeletionAuthorityResult,
    PgDeletionReceipt,
)
from agent.intelligence.governance.raw_lake_deletion import (
    RAW_LAKE_PREFIX_TEMPLATES,
    RawLakeDeletionReceipt,
    RawLakePrefixReceipt,
)
from agent.intelligence.dataset.deletion_execution import (
    DatasetDeletionExecutionReceipt,
    DatasetObjectDeletionReceipt,
)


_IDENTITY = re.compile(r"^[A-Za-z0-9._:/-]{1,256}$")
_TABLE = re.compile(r"^[a-z][a-z0-9_]{0,127}$")
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE = re.compile(
    r"(?:bearer\s+|password|passwd|secret|credential|authorization|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|client[_-]?secret)", re.IGNORECASE)


class DeletionLedgerBridgeError(ValueError):
    """The source result is not safe to make durable evidence."""


def _identity(value: Any, name: str) -> str:
    if (not isinstance(value, str) or not _IDENTITY.fullmatch(value)
            or _SENSITIVE.search(value) or "@" in value or "\\" in value):
        raise DeletionLedgerBridgeError(f"invalid {name}")
    return value


def _count(value: Any, name: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise DeletionLedgerBridgeError(f"invalid {name}")
    return value


def _aware(value: Any, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DeletionLedgerBridgeError(f"invalid {name}")
    return value


def _exact_dataclass(value: object, expected_type: type) -> bool:
    """Reject monkeypatched/forged dataclasses carrying undeclared evidence."""
    return (type(value) is expected_type
            and set(vars(value)) == {field.name for field in fields(expected_type)})


def _scope(request: DeletionRequest, *, request_id: Any, tenant_id: Any,
           env: Any) -> None:
    if (request_id != request.request_id or tenant_id != request.tenant_id
            or env != request.env):
        raise DeletionLedgerBridgeError("source result scope does not match request")


def _ledger_correlation(request: DeletionRequest, value: Any) -> None:
    if value != request.fingerprint:
        raise DeletionLedgerBridgeError("source result ledger correlation does not match request")


def _layer_fingerprint(value: Any, name: str) -> None:
    if not isinstance(value, str) or not _HEX_64.fullmatch(value):
        raise DeletionLedgerBridgeError(f"invalid {name}")


def _summary(layer: str, evidence: dict[str, Any]) -> str:
    # The only durable payload is a deterministic SHA-256 of bounded table/
    # prefix identities, counts and authority version identities.  Never put a
    # source object, error, approval ref, raw request, SQL or credentials here.
    canonical = json.dumps({"layer": layer, "evidence": evidence}, sort_keys=True,
                           separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _pg_idempotency_key(request: DeletionRequest, table_name: str) -> str:
    """Match the authority-owned canonical command identity exactly."""
    canonical = json.dumps({
        "request_fingerprint": request.fingerprint,
        "table_name": table_name,
        "tenant_id": request.tenant_id,
        "env": request.env,
    }, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _dataset_delivery_fingerprint(result: DatasetDeletionExecutionReceipt) -> str:
    """Validate the Dataset authority's own delivery-idempotency identity."""
    canonical = json.dumps({
        "request_id": result.request_id,
        "ledger_request_fingerprint": result.ledger_request_fingerprint,
        "tenant_id": result.tenant_id,
        "env": result.env,
        "dataset_id": result.dataset_id,
        "dataset_version_id": result.dataset_version_id,
        "version": result.version,
    }, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class _PreparedLayer:
    layer: str
    summary_sha256: str

    @property
    def receipt_id(self) -> str:
        return f"{self.layer}-{self.summary_sha256[:48]}"


class DeletionLedgerBridge:
    """Narrow bridge that makes completed authority receipts durable."""

    def __init__(self, ledger: DeletionRequestLedger) -> None:
        if not isinstance(ledger, DeletionRequestLedger):
            raise DeletionLedgerBridgeError("DeletionRequestLedger is required")
        self._ledger = ledger

    @staticmethod
    def _pg(request: DeletionRequest, result: object) -> _PreparedLayer:
        if not _exact_dataclass(result, PgDeletionAuthorityResult):
            raise DeletionLedgerBridgeError("PG result type is untrusted")
        _scope(request, request_id=result.request_id, tenant_id=result.tenant_id,
               env=result.env)
        _ledger_correlation(request, result.request_fingerprint)
        if (result.status != "completed" or result.retryable or result.gaps
                or result.failure_codes or not isinstance(result.receipts, tuple)):
            raise DeletionLedgerBridgeError("PG result is not fully completed")
        rows: list[dict[str, Any]] = []
        seen: set[str] = set()
        for receipt in result.receipts:
            if not _exact_dataclass(receipt, PgDeletionReceipt):
                raise DeletionLedgerBridgeError("PG receipt type is untrusted")
            if receipt.table_name in seen or not _TABLE.fullmatch(receipt.table_name):
                raise DeletionLedgerBridgeError("invalid PG receipt table")
            seen.add(receipt.table_name)
            _scope(request, request_id=receipt.request_id, tenant_id=receipt.tenant_id,
                   env=receipt.env)
            _ledger_correlation(request, receipt.request_fingerprint)
            if (receipt.verdict != "completed" or receipt.readback_count != 0
                    or receipt.idempotency_key != _pg_idempotency_key(
                        request, receipt.table_name)):
                raise DeletionLedgerBridgeError("PG receipt is incomplete")
            _identity(receipt.authority_id, "PG authority_id")
            _aware(receipt.verified_at, "PG verified_at")
            rows.append({"table": receipt.table_name,
                         "deleted_count": _count(receipt.deleted_count, "PG deleted_count"),
                         "readback_count": 0,
                         "authority_id": receipt.authority_id})
        if not rows:
            raise DeletionLedgerBridgeError("PG result has no receipts")
        return _PreparedLayer("pg", _summary("pg", {"tables": sorted(rows, key=lambda row: row["table"])}))

    @staticmethod
    def _lake(request: DeletionRequest, result: object) -> _PreparedLayer:
        if not _exact_dataclass(result, RawLakeDeletionReceipt):
            raise DeletionLedgerBridgeError("Raw Lake result type is untrusted")
        _scope(request, request_id=result.request_id, tenant_id=result.tenant_id,
               env=result.env)
        _ledger_correlation(request, getattr(result, "ledger_request_fingerprint", None))
        _layer_fingerprint(result.fingerprint, "Raw Lake delivery fingerprint")
        if (result.status != "completed" or result.retryable or result.error_code is not None
                or type(result.prefix_receipts) is not tuple):
            raise DeletionLedgerBridgeError("Raw Lake result is not fully completed")
        _identity(result.approval_authority, "Raw Lake authority")
        _identity(result.approval_version, "Raw Lake authority version")
        _aware(result.completed_at, "Raw Lake completed_at")
        expected = {
            template.format(env=request.env, tenant_id=request.tenant_id)
            for template in RAW_LAKE_PREFIX_TEMPLATES
        }
        rows: list[dict[str, Any]] = []
        for receipt in result.prefix_receipts:
            if not _exact_dataclass(receipt, RawLakePrefixReceipt):
                raise DeletionLedgerBridgeError("Raw Lake prefix receipt type is untrusted")
            if (receipt.prefix not in expected or receipt.bucket != "map-raw"
                    or receipt.approval_authority != result.approval_authority
                    or receipt.approval_version != result.approval_version):
                raise DeletionLedgerBridgeError("invalid Raw Lake prefix identity")
            _scope(request, request_id=receipt.request_id, tenant_id=receipt.tenant_id,
                   env=receipt.env)
            _ledger_correlation(request, receipt.ledger_request_fingerprint)
            if receipt.remaining != 0:
                raise DeletionLedgerBridgeError("Raw Lake readback is not empty")
            _aware(receipt.completed_at, "Raw Lake prefix completed_at")
            rows.append({"bucket": receipt.bucket, "prefix": receipt.prefix,
                         "deleted_count": _count(receipt.deleted, "Raw Lake deleted_count"),
                         "readback_count": 0})
        if {row["prefix"] for row in rows} != expected or len(rows) != len(expected):
            raise DeletionLedgerBridgeError("Raw Lake prefix receipts are incomplete")
        return _PreparedLayer("lake", _summary("lake", {
            "authority": {"id": result.approval_authority, "version": result.approval_version},
            "prefixes": sorted(rows, key=lambda row: row["prefix"]),
        }))

    @staticmethod
    def _doris(request: DeletionRequest, result: object) -> _PreparedLayer:
        if not _exact_dataclass(result, DorisDeletionReceipt):
            raise DeletionLedgerBridgeError("Doris result type is untrusted")
        _scope(request, request_id=result.request_id, tenant_id=result.tenant_id,
               env=result.env)
        _ledger_correlation(request, result.ledger_request_fingerprint)
        _layer_fingerprint(result.fingerprint, "Doris delivery fingerprint")
        if (result.status != "completed" or result.retryable or result.error_code is not None
                or type(result.table_receipts) is not tuple):
            raise DeletionLedgerBridgeError("Doris result is not fully completed")
        _identity(result.authority_version, "Doris authority version")
        _aware(result.completed_at, "Doris completed_at")
        # A completion proof is valid only for the complete fixed contract.
        # The Doris authority preempts while its current env schema gaps exist.
        expected = set(DORIS_FIXED_ALLOWLIST)
        rows: list[dict[str, Any]] = []
        for receipt in result.table_receipts:
            if not _exact_dataclass(receipt, DorisTableDeletionReceipt):
                raise DeletionLedgerBridgeError("Doris table receipt type is untrusted")
            if (receipt.table not in expected or receipt.authority_version != result.authority_version):
                raise DeletionLedgerBridgeError("invalid Doris table identity")
            _scope(request, request_id=receipt.request_id, tenant_id=receipt.tenant_id,
                   env=receipt.env)
            _ledger_correlation(request, receipt.ledger_request_fingerprint)
            if receipt.remaining != 0:
                raise DeletionLedgerBridgeError("Doris readback is not empty")
            _aware(receipt.completed_at, "Doris table completed_at")
            rows.append({"table": receipt.table,
                         "deleted_count": _count(receipt.deleted, "Doris deleted_count"),
                         "readback_count": 0})
        if {row["table"] for row in rows} != expected or len(rows) != len(expected):
            raise DeletionLedgerBridgeError("Doris table receipts are incomplete")
        return _PreparedLayer("doris", _summary("doris", {
            "authority_version": result.authority_version,
            "tables": sorted(rows, key=lambda row: row["table"]),
        }))

    @staticmethod
    def _dataset(request: DeletionRequest, result: object) -> _PreparedLayer:
        if not _exact_dataclass(result, DatasetDeletionExecutionReceipt):
            raise DeletionLedgerBridgeError("Dataset result type is untrusted")
        _scope(request, request_id=result.request_id, tenant_id=result.tenant_id,
               env=result.env)
        _ledger_correlation(request, result.ledger_request_fingerprint)
        _identity(result.dataset_id, "Dataset id")
        _identity(result.dataset_version_id, "Dataset version id")
        if type(result.version) is not int or result.version < 1:
            raise DeletionLedgerBridgeError("invalid Dataset version")
        _layer_fingerprint(result.fingerprint, "Dataset delivery fingerprint")
        if result.fingerprint != _dataset_delivery_fingerprint(result):
            raise DeletionLedgerBridgeError("Dataset delivery fingerprint does not match execution request")
        if (type(result.status) is not str or result.status != "completed"
                or result.retryable is not False or result.metadata_deleted is not True
                or type(result.dataset_deleted) is not bool or result.error_code is not None
                or not _exact_dataclass(result.object_receipt, DatasetObjectDeletionReceipt)):
            raise DeletionLedgerBridgeError("Dataset result is not fully completed")
        _aware(result.completed_at, "Dataset completed_at")
        receipt = result.object_receipt
        assert isinstance(receipt, DatasetObjectDeletionReceipt)  # narrowed above
        _scope(request, request_id=receipt.request_id, tenant_id=receipt.tenant_id,
               env=receipt.env)
        _ledger_correlation(request, receipt.ledger_request_fingerprint)
        if (type(receipt.version) is not int or receipt.version < 1
                or receipt.dataset_id != result.dataset_id
                or receipt.dataset_version_id != result.dataset_version_id
                or receipt.version != result.version
                or receipt.bucket != "map-datasets"
                or receipt.object_key != (
                    f"datasets/{request.tenant_id}/{request.env}/"
                    f"{result.dataset_id}/v{result.version}.parquet")
                or receipt.absent is not True):
            raise DeletionLedgerBridgeError("invalid Dataset object receipt scope")
        _identity(receipt.authority, "Dataset authority")
        _identity(receipt.authority_version, "Dataset authority version")
        completed_at = _aware(receipt.completed_at, "Dataset object completed_at")
        checked_at = _aware(receipt.checked_at, "Dataset object checked_at")
        if checked_at < completed_at or result.completed_at != checked_at:
            raise DeletionLedgerBridgeError("Dataset object readback timing is invalid")
        evidence = {
            "dataset_id": result.dataset_id,
            "dataset_version_id": result.dataset_version_id,
            "version": result.version,
            "bucket": receipt.bucket,
            "object_key": receipt.object_key,
            "deleted_count": _count(receipt.deleted, "Dataset deleted_count"),
            "authority": receipt.authority,
            "authority_version": receipt.authority_version,
            "readback_absent": True,
        }
        return _PreparedLayer("dataset", _summary("dataset", evidence))

    async def _record(self, request: DeletionRequest, prepared: _PreparedLayer) -> DeletionRequestView:
        if not isinstance(request, DeletionRequest):
            raise DeletionLedgerBridgeError("DeletionRequest is required")
        receipt = DeletionLayerReceipt(
            layer=prepared.layer, state="completed", receipt_id=prepared.receipt_id,
            summary_sha256=prepared.summary_sha256, request_id=request.request_id,
            tenant_id=request.tenant_id, env=request.env,
            request_fingerprint=request.fingerprint)
        return await self._ledger.record(request, receipt)

    async def record_pg(self, request: DeletionRequest, result: object) -> DeletionRequestView:
        return await self._record(request, self._pg(request, result))

    async def record_lake(self, request: DeletionRequest, result: object) -> DeletionRequestView:
        return await self._record(request, self._lake(request, result))

    async def record_doris(self, request: DeletionRequest, result: object) -> DeletionRequestView:
        return await self._record(request, self._doris(request, result))

    async def record_dataset(self, request: DeletionRequest, result: object) -> DeletionRequestView:
        return await self._record(request, self._dataset(request, result))


__all__ = ["DeletionLedgerBridge", "DeletionLedgerBridgeError"]
