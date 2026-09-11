"""3H5 Dataset exact-object deletion execution seam.

The Dataset governance reader remains the source of deletion eligibility.  This
module consumes that persisted evidence, obtains one fixed inventory identity,
and only then permits a narrow storage executor to delete and prove absence.
It does not construct a storage client or accept bucket/key/credential input.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Mapping, Protocol

from sqlalchemy import delete, select

from agent.intelligence.dataset.deletion_eligibility import DatasetDeletionEligibilityRequest
from agent.intelligence.dataset.deletion_governance import DatasetDeletionGovernanceAuthority
from agent.intelligence.dataset.parquet import DATASET_PUBLISHED_BUCKET
from map_platform.object_storage import object_storage
from agent.domain.dataset_deletion_governance_models import (
    DatasetPublishedObjectInventory, DatasetVersionDeletionGovernance,
)
from agent.domain.dataset_models import Dataset, DatasetVersion, Sample, Split


_HEX = re.compile(r"^[0-9a-f]{64}$")
_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")


class DatasetDeletionExecutionError(ValueError):
    """Stable, secret-free Dataset deletion execution failure."""


def _identity(value: Any, name: str, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetDeletionExecutionError(f"{name}_required")
    text = value.strip()
    if (len(text) > limit or "://" in text or "@" in text or "\\" in text or
            any(ord(char) < 32 or ord(char) == 127 for char in text) or
            any(marker in text.lower() for marker in _SENSITIVE)):
        raise DatasetDeletionExecutionError(f"{name}_invalid")
    return text


def _sha256(value: Any, name: str) -> str:
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise DatasetDeletionExecutionError(f"{name}_invalid")
    return value


def _aware(value: Any, name: str) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise DatasetDeletionExecutionError(f"{name}_invalid")
    return value.astimezone(timezone.utc)


def _fingerprint(value: Mapping[str, Any]) -> str:
    return hashlib.sha256(json.dumps(dict(value), sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


@dataclass(frozen=True)
class DatasetDeletionExecutionRequest:
    request_id: str
    ledger_request_fingerprint: str
    tenant_id: str
    env: str
    dataset_id: str
    dataset_version_id: str
    version: int

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _identity(self.request_id, "request_id"))
        object.__setattr__(self, "ledger_request_fingerprint", _sha256(
            self.ledger_request_fingerprint, "ledger_request_fingerprint"))
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id, "tenant_id"))
        if self.env not in {"sim", "prod"}:
            raise DatasetDeletionExecutionError("env_invalid")
        object.__setattr__(self, "dataset_id", _identity(self.dataset_id, "dataset_id"))
        object.__setattr__(self, "dataset_version_id", _identity(
            self.dataset_version_id, "dataset_version_id"))
        if type(self.version) is not int or self.version < 1:
            raise DatasetDeletionExecutionError("version_invalid")

    @property
    def fingerprint(self) -> str:
        return _fingerprint({
            "request_id": self.request_id,
            "ledger_request_fingerprint": self.ledger_request_fingerprint,
            "tenant_id": self.tenant_id, "env": self.env,
            "dataset_id": self.dataset_id, "dataset_version_id": self.dataset_version_id,
            "version": self.version,
        })


@dataclass(frozen=True)
class DatasetObjectDeletionReceipt:
    bucket: str
    object_key: str
    tenant_id: str
    env: str
    dataset_id: str
    dataset_version_id: str
    version: int
    request_id: str
    ledger_request_fingerprint: str
    authority: str
    authority_version: str
    deleted: int
    absent: bool
    completed_at: datetime
    checked_at: datetime


@dataclass(frozen=True)
class DatasetDeletionExecutionReceipt:
    request_id: str
    ledger_request_fingerprint: str
    tenant_id: str
    env: str
    dataset_id: str
    dataset_version_id: str
    version: int
    fingerprint: str
    status: str
    retryable: bool
    metadata_deleted: bool
    dataset_deleted: bool
    object_receipt: DatasetObjectDeletionReceipt | None
    completed_at: datetime | None
    error_code: str | None = None


class DatasetObjectStorageExecutor(Protocol):
    async def delete_object(self, **scope: Any) -> Mapping[str, Any]: ...
    async def readback_object(self, **scope: Any) -> Mapping[str, Any]: ...


def _scope(request: DatasetDeletionExecutionRequest, *, bucket: str, object_key: str,
           authority: str, authority_version: str) -> dict[str, Any]:
    # bucket/key originate exclusively from persisted inventory, after the
    # governance reader checked the publisher's exact one-object contract.
    return {
        "bucket": bucket, "object_key": object_key, "tenant_id": request.tenant_id,
        "env": request.env, "dataset_id": request.dataset_id,
        "dataset_version_id": request.dataset_version_id, "version": request.version,
        "request_id": request.request_id,
        "ledger_request_fingerprint": request.ledger_request_fingerprint,
        "authority": authority, "authority_version": authority_version,
    }


def _delete_receipt(value: Any, *, scope: Mapping[str, Any]) -> tuple[int, datetime]:
    expected = set(scope) | {"deleted", "completed_at"}
    if not isinstance(value, Mapping) or set(value) != expected:
        raise DatasetDeletionExecutionError("delete_receipt_malformed")
    if any(value[key] != expected_value for key, expected_value in scope.items()):
        raise DatasetDeletionExecutionError("delete_receipt_scope_conflict")
    if isinstance(value["deleted"], bool) or not isinstance(value["deleted"], int) or value["deleted"] < 0:
        raise DatasetDeletionExecutionError("delete_receipt_invalid")
    return value["deleted"], _aware(value["completed_at"], "delete_receipt_time")


def _readback_receipt(value: Any, *, scope: Mapping[str, Any], completed_at: datetime) -> datetime:
    expected = set(scope) | {"absent", "checked_at"}
    if not isinstance(value, Mapping) or set(value) != expected:
        raise DatasetDeletionExecutionError("readback_receipt_malformed")
    if any(value[key] != expected_value for key, expected_value in scope.items()):
        raise DatasetDeletionExecutionError("readback_receipt_scope_conflict")
    if value["absent"] is not True:
        raise DatasetDeletionExecutionError("object_readback_not_absent")
    checked_at = _aware(value["checked_at"], "readback_receipt_time")
    if checked_at < completed_at:
        raise DatasetDeletionExecutionError("readback_receipt_time_order")
    return checked_at


class DatasetObjectStorageAdapter:
    """Disabled-by-default exact object adapter; never accepts caller storage identity."""
    def __init__(self, *, execution_enabled: bool, clock: Any, authority: str,
                 authority_version: str) -> None:
        if type(execution_enabled) is not bool:
            raise DatasetDeletionExecutionError("storage_execution_switch_required")
        if not callable(clock):
            raise DatasetDeletionExecutionError("clock_required")
        self.enabled, self.clock = execution_enabled, clock
        self.authority = _identity(authority, "authority")
        self.authority_version = _identity(authority_version, "authority_version")

    def _check(self, scope: Mapping[str, Any]) -> None:
        if not self.enabled:
            raise DatasetDeletionExecutionError("storage_execution_disabled")
        if (scope["bucket"] != DATASET_PUBLISHED_BUCKET or
                scope["object_key"] != f"datasets/{scope['tenant_id']}/{scope['env']}/"
                f"{scope['dataset_id']}/v{scope['version']}.parquet" or
                scope["authority"] != self.authority or
                scope["authority_version"] != self.authority_version):
            raise DatasetDeletionExecutionError("storage_scope_conflict")

    def _now(self) -> datetime:
        try:
            return _aware(self.clock(), "storage_clock")
        except Exception:
            raise DatasetDeletionExecutionError("storage_clock_invalid") from None

    async def delete_object(self, **scope: Any) -> Mapping[str, Any]:
        self._check(scope)
        try:
            present = await object_storage.exists(scope["object_key"], bucket=scope["bucket"])
            if present:
                await object_storage.delete(scope["object_key"], bucket=scope["bucket"])
        except Exception:
            raise DatasetDeletionExecutionError("storage_delete_failed") from None
        return {**scope, "deleted": 1 if present else 0, "completed_at": self._now()}

    async def readback_object(self, **scope: Any) -> Mapping[str, Any]:
        self._check(scope)
        try:
            absent = not await object_storage.exists(scope["object_key"], bucket=scope["bucket"])
        except Exception:
            raise DatasetDeletionExecutionError("storage_readback_failed") from None
        return {**scope, "absent": absent, "checked_at": self._now()}


class DatasetDeletionExecutionAuthority:
    """Object-readback-gated Registry metadata deletion; no storage client."""

    def __init__(self, session: Any, *, storage_executor: DatasetObjectStorageExecutor | Any | None,
                 clock: Any) -> None:
        if not callable(clock):
            raise DatasetDeletionExecutionError("clock_required")
        if storage_executor is not None and (
                not callable(getattr(storage_executor, "delete_object", None)) or
                not callable(getattr(storage_executor, "readback_object", None))):
            raise DatasetDeletionExecutionError("storage_executor_contract_required")
        self.session = session
        self.storage_executor = storage_executor
        self.clock = clock
        self._completed: dict[str, DatasetDeletionExecutionReceipt] = {}

    @staticmethod
    def _partial(request: DatasetDeletionExecutionRequest, *, error_code: str,
                 object_receipt: DatasetObjectDeletionReceipt | None = None
                 ) -> DatasetDeletionExecutionReceipt:
        return DatasetDeletionExecutionReceipt(
            request_id=request.request_id,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            tenant_id=request.tenant_id, env=request.env, dataset_id=request.dataset_id,
            dataset_version_id=request.dataset_version_id, version=request.version,
            fingerprint=request.fingerprint, status="partial", retryable=True,
            metadata_deleted=False, dataset_deleted=False, object_receipt=object_receipt,
            completed_at=None, error_code=error_code)

    async def _persisted_scope(self, request: DatasetDeletionExecutionRequest
                               ) -> tuple[Dataset, DatasetVersion, DatasetPublishedObjectInventory,
                                          DatasetVersionDeletionGovernance, str, str]:
        # The governance authority independently reads persisted decision and
        # inventory rows; no eligibility flags, authority, bucket, or object key
        # are accepted from this execution request.
        eligibility_request = DatasetDeletionEligibilityRequest(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version_ids=(request.dataset_version_id,))
        eligibility = await DatasetDeletionGovernanceAuthority(
            self.session, clock=self.clock).assess_deletion(eligibility_request)
        dataset = await self.session.scalar(select(Dataset).where(
            Dataset.id == request.dataset_id, Dataset.tenant_id == request.tenant_id))
        version = await self.session.scalar(select(DatasetVersion).where(
            DatasetVersion.id == request.dataset_version_id,
            DatasetVersion.dataset_id == request.dataset_id,
            DatasetVersion.tenant_id == request.tenant_id,
            DatasetVersion.env == request.env, DatasetVersion.version == request.version))
        inventory = await self.session.scalar(select(DatasetPublishedObjectInventory).where(
            DatasetPublishedObjectInventory.dataset_version_id == request.dataset_version_id,
            DatasetPublishedObjectInventory.dataset_id == request.dataset_id,
            DatasetPublishedObjectInventory.tenant_id == request.tenant_id,
            DatasetPublishedObjectInventory.env == request.env,
            DatasetPublishedObjectInventory.version == request.version))
        governance = await self.session.scalar(select(DatasetVersionDeletionGovernance).where(
            DatasetVersionDeletionGovernance.dataset_version_id == request.dataset_version_id,
            DatasetVersionDeletionGovernance.dataset_id == request.dataset_id,
            DatasetVersionDeletionGovernance.tenant_id == request.tenant_id,
            DatasetVersionDeletionGovernance.env == request.env,
            DatasetVersionDeletionGovernance.version == request.version))
        if any(item is None for item in (dataset, version, inventory, governance)):
            raise DatasetDeletionExecutionError("persisted_scope_invalid")
        return (dataset, version, inventory, governance,
                eligibility.authority, eligibility.authority_version)

    async def execute(self, request: DatasetDeletionExecutionRequest) -> DatasetDeletionExecutionReceipt:
        if not isinstance(request, DatasetDeletionExecutionRequest):
            raise DatasetDeletionExecutionError("request_required")
        existing = self._completed.get(request.request_id)
        if existing is not None:
            if existing.fingerprint != request.fingerprint:
                raise DatasetDeletionExecutionError("request_payload_conflict")
            return existing
        if self.storage_executor is None:
            return self._partial(request, error_code="storage_not_configured")
        try:
            dataset, version, inventory, governance, authority, authority_version = \
                await self._persisted_scope(request)
        except DatasetDeletionExecutionError as exc:
            return self._partial(request, error_code=str(exc))
        except Exception:
            return self._partial(request, error_code="eligibility_unavailable")
        scope = _scope(request, bucket=inventory.bucket, object_key=inventory.object_key,
                       authority=authority, authority_version=authority_version)
        try:
            deleted = self.storage_executor.delete_object(**scope)
            if inspect.isawaitable(deleted):
                deleted = await deleted
            deleted_count, completed_at = _delete_receipt(deleted, scope=scope)
            readback = self.storage_executor.readback_object(**scope)
            if inspect.isawaitable(readback):
                readback = await readback
            checked_at = _readback_receipt(readback, scope=scope, completed_at=completed_at)
        except DatasetDeletionExecutionError as exc:
            return self._partial(request, error_code=str(exc))
        except Exception:
            return self._partial(request, error_code="storage_executor_failed")
        object_receipt = DatasetObjectDeletionReceipt(
            **scope, deleted=deleted_count, absent=True,
            completed_at=completed_at, checked_at=checked_at)
        try:
            async with self.session.begin_nested():
                # Sample.dataset_version_id has no FK: it must be explicitly
                # scoped, then deletion proceeds through RESTRICT dependents.
                await self.session.execute(delete(Sample).where(
                    Sample.tenant_id == request.tenant_id, Sample.env == request.env,
                    Sample.dataset_id == request.dataset_id,
                    Sample.dataset_version_id == request.dataset_version_id))
                await self.session.execute(delete(Split).where(
                    Split.tenant_id == request.tenant_id, Split.env == request.env,
                    Split.dataset_version_id == request.dataset_version_id))
                await self.session.delete(inventory)
                await self.session.delete(governance)
                await self.session.delete(version)
                await self.session.flush()
                remaining = list((await self.session.scalars(select(DatasetVersion.id).where(
                    DatasetVersion.dataset_id == request.dataset_id,
                    DatasetVersion.tenant_id == request.tenant_id))).all())
                dataset_deleted = not remaining
                if dataset_deleted:
                    await self.session.delete(dataset)
                    await self.session.flush()
        except Exception:
            return self._partial(request, error_code="metadata_delete_failed",
                                 object_receipt=object_receipt)
        result = DatasetDeletionExecutionReceipt(
            request_id=request.request_id,
            ledger_request_fingerprint=request.ledger_request_fingerprint,
            tenant_id=request.tenant_id, env=request.env, dataset_id=request.dataset_id,
            dataset_version_id=request.dataset_version_id, version=request.version,
            fingerprint=request.fingerprint, status="completed", retryable=False,
            metadata_deleted=True, dataset_deleted=dataset_deleted,
            object_receipt=object_receipt, completed_at=checked_at)
        self._completed[request.request_id] = result
        return result


__all__ = [
    "DatasetDeletionExecutionAuthority", "DatasetDeletionExecutionError",
    "DatasetDeletionExecutionReceipt", "DatasetDeletionExecutionRequest",
    "DatasetObjectDeletionReceipt", "DatasetObjectStorageAdapter", "DatasetObjectStorageExecutor",
]
