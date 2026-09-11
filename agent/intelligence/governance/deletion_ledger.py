"""Fail-closed durable coordination ledger for four-layer deletion requests.

This authority records a request's immutable identity and small, opaque layer
receipt summaries.  It neither plans nor executes physical deletion: PG,
Lake, Doris and Dataset remain separate authorities.  Consequently SQLite
tests prove idempotency/state semantics only, never actual erasure.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.deletion_ledger_models import DeletionLayerRecord, DeletionRequestRecord


LAYERS = ("pg", "lake", "doris", "dataset")
_LAYER_SET = frozenset(LAYERS)
_HEX_64 = re.compile(r"^[0-9a-f]{64}$")
_CONTROL = re.compile(r"[\x00-\x1f\x7f]")
_SENSITIVE = re.compile(
    r"(?:bearer\s+|password|passwd|secret|credential|authorization|api[_-]?key|"
    r"access[_-]?key|private[_-]?key|client[_-]?secret)", re.IGNORECASE)


class DeletionLedgerError(ValueError):
    """Untrusted request/receipt or immutable ledger conflict."""


def _identifier(value: Any, name: str, *, max_length: int = 128) -> str:
    if not isinstance(value, str):
        raise DeletionLedgerError(f"invalid {name}")
    value = value.strip()
    if not value or len(value) > max_length:
        raise DeletionLedgerError(f"invalid {name}")
    if (_CONTROL.search(value) or _SENSITIVE.search(value) or "://" in value
            or "@" in value or "\\" in value):
        raise DeletionLedgerError(f"invalid {name}")
    return value


def _digest(value: Mapping[str, str]) -> str:
    return hashlib.sha256(json.dumps(dict(value), sort_keys=True,
                                     separators=(",", ":")).encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class DeletionRequest:
    request_id: str
    tenant_id: str
    env: str
    scope: str
    approval_ref: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _identifier(self.request_id, "request_id"))
        object.__setattr__(self, "tenant_id", _identifier(self.tenant_id, "tenant_id"))
        if self.env not in {"sim", "prod"}:
            raise DeletionLedgerError("invalid env")
        if self.scope != "full":
            raise DeletionLedgerError("unsupported deletion scope")
        object.__setattr__(self, "approval_ref", _identifier(
            self.approval_ref, "approval_ref", max_length=256))

    @property
    def fingerprint(self) -> str:
        return _digest({
            "request_id": self.request_id, "tenant_id": self.tenant_id,
            "env": self.env, "scope": self.scope, "approval_ref": self.approval_ref,
        })


@dataclass(frozen=True)
class DeletionLayerReceipt:
    layer: str
    state: str
    receipt_id: str
    summary_sha256: str
    request_id: str
    tenant_id: str
    env: str
    request_fingerprint: str

    def __post_init__(self) -> None:
        if self.layer not in _LAYER_SET:
            raise DeletionLedgerError("unknown deletion layer")
        if self.state not in {"completed", "failed"}:
            raise DeletionLedgerError("invalid layer receipt state")
        object.__setattr__(self, "receipt_id", _identifier(
            self.receipt_id, "receipt_id"))
        object.__setattr__(self, "request_id", _identifier(
            self.request_id, "receipt request_id"))
        object.__setattr__(self, "tenant_id", _identifier(
            self.tenant_id, "receipt tenant_id"))
        if self.env not in {"sim", "prod"}:
            raise DeletionLedgerError("invalid receipt env")
        if not isinstance(self.summary_sha256, str) or not _HEX_64.fullmatch(self.summary_sha256):
            raise DeletionLedgerError("invalid receipt summary hash")
        if (not isinstance(self.request_fingerprint, str)
                or not _HEX_64.fullmatch(self.request_fingerprint)):
            raise DeletionLedgerError("invalid receipt request fingerprint")


@dataclass(frozen=True)
class DeletionLayerView:
    layer: str
    state: str
    receipt_id: str
    summary_sha256: str
    recorded_at: datetime


@dataclass(frozen=True)
class DeletionRequestView:
    request_id: str
    tenant_id: str
    env: str
    scope: str
    approval_ref: str
    fingerprint: str
    status: str
    layers: Mapping[str, DeletionLayerView]
    created_at: datetime
    updated_at: datetime

    @property
    def retryable(self) -> bool:
        return self.status != "completed"


class DeletionRequestLedger:
    """One durable request identity plus four bounded layer receipt states."""

    def __init__(self, session: AsyncSession) -> None:
        if not isinstance(session, AsyncSession):
            raise DeletionLedgerError("AsyncSession is required")
        self._session = session

    async def _request(self, request_id: str) -> DeletionRequestRecord | None:
        return await self._session.scalar(select(DeletionRequestRecord).where(
            DeletionRequestRecord.request_id == request_id))

    async def _layers(self, record_id: str) -> tuple[DeletionLayerRecord, ...]:
        return tuple((await self._session.scalars(select(DeletionLayerRecord).where(
            DeletionLayerRecord.request_record_id == record_id))).all())

    @staticmethod
    def _view(record: DeletionRequestRecord,
              rows: tuple[DeletionLayerRecord, ...]) -> DeletionRequestView:
        layers = {
            row.layer: DeletionLayerView(
                layer=row.layer, state=row.state, receipt_id=row.receipt_id,
                summary_sha256=row.summary_sha256, recorded_at=row.recorded_at)
            for row in rows
        }
        if set(layers) != _LAYER_SET:
            raise DeletionLedgerError("ledger is missing required layer state")
        return DeletionRequestView(
            request_id=record.request_id, tenant_id=record.tenant_id, env=record.env,
            scope=record.scope, approval_ref=record.approval_ref,
            fingerprint=record.fingerprint, status=record.status, layers=layers,
            created_at=record.created_at, updated_at=record.updated_at)

    async def _existing_or_conflict(self, request: DeletionRequest) -> DeletionRequestRecord | None:
        record = await self._request(request.request_id)
        if record is not None and record.fingerprint != request.fingerprint:
            raise DeletionLedgerError("request_id payload is immutable")
        return record

    async def schedule(self, request: DeletionRequest) -> DeletionRequestView:
        if not isinstance(request, DeletionRequest):
            raise DeletionLedgerError("schedule requires DeletionRequest")
        existing = await self._existing_or_conflict(request)
        if existing is not None:
            return self._view(existing, await self._layers(existing.id))
        record = DeletionRequestRecord(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            scope=request.scope, approval_ref=request.approval_ref,
            fingerprint=request.fingerprint, status="pending")
        try:
            async with self._session.begin_nested():
                self._session.add(record)
                await self._session.flush()
                for layer in LAYERS:
                    self._session.add(DeletionLayerRecord(
                        request_record_id=record.id, layer=layer, state="pending",
                        receipt_id="pending", summary_sha256="0" * 64))
                await self._session.flush()
        except IntegrityError:
            # A second process won the unique request_id race.  Its immutable
            # fingerprint is rechecked before this caller receives a replay.
            existing = await self._existing_or_conflict(request)
            if existing is None:  # pragma: no cover - database contract breach
                raise DeletionLedgerError("request creation conflicted")
            return self._view(existing, await self._layers(existing.id))
        return self._view(record, await self._layers(record.id))

    @staticmethod
    def _overall(rows: tuple[DeletionLayerRecord, ...]) -> str:
        states = {row.state for row in rows}
        if states == {"completed"}:
            return "completed"
        if "failed" in states:
            return "failed"
        if "completed" in states:
            return "partial"
        return "pending"

    async def record(self, request: DeletionRequest,
                     receipt: DeletionLayerReceipt) -> DeletionRequestView:
        if not isinstance(request, DeletionRequest) or not isinstance(receipt, DeletionLayerReceipt):
            raise DeletionLedgerError("record requires request and layer receipt")
        # This check must precede schedule(): a mismatched receipt may not
        # bootstrap even a pending request/layer row on a previously empty DB.
        if (receipt.request_id != request.request_id
                or receipt.tenant_id != request.tenant_id
                or receipt.env != request.env
                or receipt.request_fingerprint != request.fingerprint):
            raise DeletionLedgerError("layer receipt scope does not match request")
        await self.schedule(request)  # exact replay or immutable conflict before mutation
        record = await self._existing_or_conflict(request)
        assert record is not None
        # Recheck against durable state after replay/creation.  This is a
        # defense-in-depth guard if rows are ever corrupted or bypassed.
        if (receipt.request_id != record.request_id
                or receipt.tenant_id != record.tenant_id
                or receipt.env != record.env
                or receipt.request_fingerprint != record.fingerprint):
            raise DeletionLedgerError("layer receipt scope does not match request")
        rows = await self._layers(record.id)
        current = next((row for row in rows if row.layer == receipt.layer), None)
        if current is None:  # pragma: no cover - guarded by DB/bootstrap state
            raise DeletionLedgerError("ledger layer state is unavailable")
        same = (current.state == receipt.state and current.receipt_id == receipt.receipt_id
                and current.summary_sha256 == receipt.summary_sha256)
        if current.state == "completed":
            if not same:
                raise DeletionLedgerError("completed layer receipt is immutable")
            return self._view(record, rows)
        if current.state == "failed" and receipt.state == "failed":
            if not same:
                raise DeletionLedgerError("failed layer receipt is immutable until retry")
            return self._view(record, rows)
        current.state = receipt.state
        current.receipt_id = receipt.receipt_id
        current.summary_sha256 = receipt.summary_sha256
        current.recorded_at = datetime.utcnow()
        rows = await self._layers(record.id)
        record.status = self._overall(rows)
        await self._session.flush()
        return self._view(record, await self._layers(record.id))


__all__ = [
    "DeletionLayerReceipt", "DeletionLayerView", "DeletionLedgerError",
    "DeletionRequest", "DeletionRequestLedger", "DeletionRequestView", "LAYERS",
]
