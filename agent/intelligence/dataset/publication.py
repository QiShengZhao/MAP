"""Strict FactoryResult -> frozen Registry -> governed Parquet publication seam.

This service does not rebuild Factory output and does not write Dataset
metadata.  It verifies a real ``FactoryResult`` against the already-frozen
Registry authority, then delegates physical publication to the existing
``GovernedParquetPublisher``.  A result is complete only when that publisher
has also persisted the exact object inventory row.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Mapping

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from agent.domain.dataset_deletion_governance_models import DatasetPublishedObjectInventory
from agent.domain.dataset_publication_request_models import DatasetPublicationRequestRecord
from agent.domain.dataset_models import Dataset, DatasetVersion, Sample, Split
from agent.intelligence.dataset.factory import (
    FactoryResult, PreparedSample, STAGE_NAMES, StageManifest,
)
from agent.intelligence.dataset.parquet import GovernedParquetPublisher, ParquetPublishResult


class DatasetBuildPublicationError(ValueError):
    """Stable, secret-free publication contract failure."""


_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_HEX = frozenset("0123456789abcdef")
_RECEIPT_FIELDS = frozenset({
    "request_id", "request_fingerprint", "tenant_id", "env", "dataset_id",
    "dataset_version_id", "version", "manifest_hash", "object_bucket",
    "object_key", "content_sha256", "row_count", "training_eligible",
    "completed", "published_at",
})


def _identity(value: Any, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise DatasetBuildPublicationError("dataset publication identity is invalid")
    lowered = value.lower()
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise DatasetBuildPublicationError("dataset publication identity is invalid")
    return value


def _sha256(value: Any) -> str:
    if (not isinstance(value, str) or len(value) != 64 or
            any(character not in _HEX for character in value)):
        raise DatasetBuildPublicationError("dataset publication fingerprint is invalid")
    return value


def _canonical(value: Any) -> bytes:
    def default(item: Any) -> str:
        if isinstance(item, datetime):
            return item.isoformat()
        raise TypeError("unsupported dataset publication value")
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), default=default).encode("utf-8")
    except (TypeError, ValueError, OverflowError):
        raise DatasetBuildPublicationError("dataset publication factory result is invalid") from None


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _sample_record(sample: PreparedSample) -> dict[str, Any]:
    """The public FactoryResult projection hashed by DatasetFactory.build."""
    return {
        "sample_id": sample.sample_id, "tenant_id": sample.tenant_id,
        "env": sample.env, "source": sample.source,
        "consent_scope": sample.consent_scope, "payload": sample.payload,
        "quality_score": sample.quality_score, "label_source": sample.label_source,
        "retention": sample.retention, "trajectory_id": sample.trajectory_id,
        "pii_types": list(sample.pii_types), "redaction_version": sample.redaction_version,
        "privacy_class": sample.privacy_class,
        "evaluation_status": sample.evaluation_status, "content_hash": sample.content_hash,
    }


def _stage_payload(factory: FactoryResult) -> dict[str, Any]:
    return {
        "stages": [factory.manifests[stage].as_dict() for stage in STAGE_NAMES],
        "samples": [_sample_record(sample) for sample in factory.samples],
        "training_eligible": factory.training_eligible,
    }


def _factory_final_payload(request: "DatasetBuildPublicationRequest", dataset: Dataset) -> dict[str, Any]:
    return {
        "dataset_name": dataset.name,
        "dataset_type": dataset.dataset_type,
        "tenant_id": request.tenant_id,
        "env": request.env,
        **_stage_payload(request.factory_result),
    }


@dataclass(frozen=True)
class DatasetBuildPublicationRequest:
    request_id: str
    tenant_id: str
    env: str
    dataset_id: str
    version: int
    actor_id: str
    factory_result: FactoryResult

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _identity(self.request_id))
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id))
        if self.env not in {"sim", "prod"}:
            raise DatasetBuildPublicationError("dataset publication environment is invalid")
        object.__setattr__(self, "dataset_id", _identity(self.dataset_id))
        if type(self.version) is not int or self.version < 1:
            raise DatasetBuildPublicationError("dataset publication version is invalid")
        object.__setattr__(self, "actor_id", _identity(self.actor_id))
        if type(self.factory_result) is not FactoryResult:
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")


@dataclass(frozen=True)
class DatasetBuildPublicationReceipt:
    request_id: str
    request_fingerprint: str
    tenant_id: str
    env: str
    dataset_id: str
    dataset_version_id: str
    version: int
    manifest_hash: str
    object_bucket: str
    object_key: str
    content_sha256: str
    row_count: int
    training_eligible: bool
    completed: bool
    published_at: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _identity(self.request_id))
        object.__setattr__(self, "request_fingerprint", _sha256(self.request_fingerprint))
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id))
        if self.env not in {"sim", "prod"}:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        object.__setattr__(self, "dataset_id", _identity(self.dataset_id))
        object.__setattr__(self, "dataset_version_id", _identity(self.dataset_version_id))
        if type(self.version) is not int or self.version < 1:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        object.__setattr__(self, "manifest_hash", _sha256(self.manifest_hash))
        if self.object_bucket != "map-datasets":
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        object.__setattr__(self, "object_bucket", _identity(self.object_bucket))
        expected_key = (f"datasets/{self.tenant_id}/{self.env}/{self.dataset_id}/"
                        f"v{self.version}.parquet")
        if _identity(self.object_key, limit=512) != expected_key:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        if type(self.row_count) is not int or self.row_count < 0:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        if type(self.training_eligible) is not bool or self.completed is not True:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        object.__setattr__(self, "content_sha256", _sha256(self.content_sha256))
        if not isinstance(self.published_at, str):
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        try:
            published_at = datetime.fromisoformat(self.published_at.replace("Z", "+00:00"))
        except ValueError:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid") from None
        if published_at.tzinfo is None or published_at.utcoffset() is None:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        object.__setattr__(self, "published_at",
                           published_at.astimezone(timezone.utc).isoformat())

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


class DatasetBuildPublicationService:
    """Verify FactoryResult/Registry identity before invoking one publisher."""

    def __init__(self, session: Any, *, publisher: GovernedParquetPublisher | Any,
                 clock: Any = lambda: datetime.now(timezone.utc)) -> None:
        if publisher is None or not callable(getattr(publisher, "publish", None)):
            raise DatasetBuildPublicationError("dataset publication publisher is required")
        if not callable(clock):
            raise DatasetBuildPublicationError("dataset publication clock is invalid")
        self.session = session
        self.publisher = publisher
        self.clock = clock

    @staticmethod
    def _factory_fingerprint(request: DatasetBuildPublicationRequest) -> str:
        try:
            factory = request.factory_result
            return _digest({
                "request_id": request.request_id, "tenant_id": request.tenant_id,
                "env": request.env, "dataset_id": request.dataset_id,
                "version": request.version, "actor_id": request.actor_id,
                "factory_manifest_hash": factory.manifest_hash,
                "factory": _stage_payload(factory),
            })
        except DatasetBuildPublicationError:
            raise
        except Exception:
            raise DatasetBuildPublicationError(
                "dataset publication factory result is invalid") from None

    @staticmethod
    def _validate_factory(request: DatasetBuildPublicationRequest) -> None:
        factory = request.factory_result
        _sha256(factory.manifest_hash)
        if type(factory.samples) is not tuple or type(factory.manifests) is not dict:
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")
        # Publishing a governed evaluation/analysis dataset is distinct from
        # authorizing it for training. The Factory's boolean is retained as
        # auditable receipt evidence, never silently promoted to ``True``.
        if type(factory.training_eligible) is not bool:
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")
        if tuple(factory.manifests) != STAGE_NAMES:
            raise DatasetBuildPublicationError("dataset publication stages are invalid")
        previous_ids: set[str] | None = None
        for name in STAGE_NAMES:
            manifest = factory.manifests[name]
            if type(manifest) is not StageManifest or manifest.stage != name:
                raise DatasetBuildPublicationError("dataset publication stages are invalid")
            if type(manifest.sample_ids) is not tuple or type(manifest.excluded_sample_ids) is not tuple:
                raise DatasetBuildPublicationError("dataset publication stages are invalid")
            ids = tuple(_identity(item) for item in manifest.sample_ids)
            if ids != tuple(sorted(ids)) or len(set(ids)) != len(ids):
                raise DatasetBuildPublicationError("dataset publication stages are invalid")
            excluded = tuple(_identity(item) for item in manifest.excluded_sample_ids)
            if len(set(excluded)) != len(excluded) or set(ids) & set(excluded):
                raise DatasetBuildPublicationError("dataset publication stages are invalid")
            if previous_ids is not None and not set(ids) <= previous_ids:
                raise DatasetBuildPublicationError("dataset publication stages are invalid")
            previous_ids = set(ids)
        if type(factory.samples) is not tuple:
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")
        sample_ids: list[str] = []
        for sample in factory.samples:
            if type(sample) is not PreparedSample:
                raise DatasetBuildPublicationError("dataset publication factory result is invalid")
            if sample.tenant_id != request.tenant_id or sample.env != request.env:
                raise DatasetBuildPublicationError("dataset publication factory scope is invalid")
            sample_ids.append(_identity(sample.sample_id))
            _sha256(sample.content_hash)
            _identity(sample.source)
            _identity(sample.label_source)
            _identity(sample.retention)
            _identity(sample.redaction_version)
            _identity(sample.privacy_class)
            _identity(sample.evaluation_status)
            if not isinstance(sample.created_at, datetime):
                raise DatasetBuildPublicationError("dataset publication factory result is invalid")
        if len(set(sample_ids)) != len(sample_ids) or tuple(sorted(sample_ids)) != tuple(sample_ids):
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")
        if tuple(factory.manifests["version"].sample_ids) != tuple(sample_ids):
            raise DatasetBuildPublicationError("dataset publication factory result is invalid")

    async def _load_and_validate_registry(self, request: DatasetBuildPublicationRequest) -> DatasetVersion:
        dataset = await self.session.scalar(select(Dataset).where(
            Dataset.id == request.dataset_id, Dataset.tenant_id == request.tenant_id))
        version = await self.session.scalar(select(DatasetVersion).where(
            DatasetVersion.dataset_id == request.dataset_id,
            DatasetVersion.tenant_id == request.tenant_id,
            DatasetVersion.env == request.env, DatasetVersion.version == request.version))
        if dataset is None or version is None:
            raise DatasetBuildPublicationError("dataset publication scope is invalid")
        if (version.status != "frozen" or version.is_frozen is not True or
                not all(isinstance(value, str) and value.strip() for value in (
                    version.approved_by, version.approval_reason, version.proposal_ref)) or
                version.approved_at is None or version.frozen_at is None):
            raise DatasetBuildPublicationError("dataset publication version is not approved and frozen")
        factory = request.factory_result
        # FactoryResult has enough public structure to recompute its exact
        # final digest once the Registry supplies the dataset name/type.
        if (_digest(_factory_final_payload(request, dataset)) != factory.manifest_hash or
                version.manifest_hash != factory.manifest_hash or
                version.sample_count != len(factory.samples)):
            raise DatasetBuildPublicationError("dataset publication registry identity is invalid")
        samples = list((await self.session.scalars(select(Sample).where(
            Sample.dataset_id == request.dataset_id, Sample.dataset_version_id == version.id,
            Sample.tenant_id == request.tenant_id, Sample.env == request.env).order_by(Sample.sample_id))).all())
        if len(samples) != len(factory.samples):
            raise DatasetBuildPublicationError("dataset publication samples are incomplete")
        prepared = {sample.sample_id: sample for sample in factory.samples}
        if set(prepared) != {row.sample_id for row in samples}:
            raise DatasetBuildPublicationError("dataset publication samples are incomplete")
        split_rows = list((await self.session.scalars(select(Split).where(
            Split.dataset_version_id == version.id, Split.tenant_id == request.tenant_id,
            Split.env == request.env))).all())
        split_by_id = {row.id: row for row in split_rows}
        if not split_by_id or sum(row.sample_count for row in split_rows) != len(samples):
            raise DatasetBuildPublicationError("dataset publication splits are incomplete")
        for row in samples:
            expected = prepared[row.sample_id]
            if (row.split_id not in split_by_id or row.source != expected.source or
                    row.consent_scope != expected.consent_scope or
                    row.trajectory_id != expected.trajectory_id or
                    row.content_hash != expected.content_hash or
                    row.privacy_class != expected.privacy_class or
                    row.redaction_version != expected.redaction_version or
                    row.label_source != expected.label_source or
                    row.retention != expected.retention or
                    not isinstance(row.metadata_json, Mapping) or
                    row.metadata_json.get("evaluation_status") != expected.evaluation_status or
                    float(row.quality_score) != float(expected.quality_score)):
                raise DatasetBuildPublicationError("dataset publication samples are inconsistent")
        return version

    @staticmethod
    def _record_matches(record: DatasetPublicationRequestRecord,
                        request: DatasetBuildPublicationRequest, fingerprint: str) -> bool:
        return (
            record.request_id == request.request_id and record.fingerprint == fingerprint and
            record.tenant_id == request.tenant_id and record.env == request.env and
            record.dataset_id == request.dataset_id and record.version == request.version and
            record.actor_id == request.actor_id
        )

    async def _completed_receipt(self, record: DatasetPublicationRequestRecord,
                                 request: DatasetBuildPublicationRequest,
                                 fingerprint: str,
                                 version: DatasetVersion) -> DatasetBuildPublicationReceipt:
        if (record.status != "completed" or not self._record_matches(record, request, fingerprint)
                or type(record.receipt_json) is not str or record.completed_at is None):
            raise DatasetBuildPublicationError("dataset publication durable receipt is invalid")
        try:
            payload = json.loads(record.receipt_json)
            if type(payload) is not dict or frozenset(payload) != _RECEIPT_FIELDS:
                raise ValueError
            receipt = DatasetBuildPublicationReceipt(**payload)
            published_at = datetime.fromisoformat(receipt.published_at)
        except (TypeError, ValueError, DatasetBuildPublicationError):
            raise DatasetBuildPublicationError("dataset publication durable receipt is invalid") from None
        if (
            receipt.request_id != request.request_id or
            receipt.request_fingerprint != fingerprint or
            receipt.tenant_id != request.tenant_id or receipt.env != request.env or
            receipt.dataset_id != request.dataset_id or receipt.version != request.version or
            receipt.dataset_version_id != version.id or
            receipt.manifest_hash != request.factory_result.manifest_hash or
            receipt.row_count != len(request.factory_result.samples) or
            receipt.training_eligible is not request.factory_result.training_eligible or
            record.completed_at != published_at.astimezone(timezone.utc).replace(tzinfo=None)
        ):
            raise DatasetBuildPublicationError("dataset publication durable receipt is invalid")
        inventory = await self.session.scalar(select(DatasetPublishedObjectInventory).where(
            DatasetPublishedObjectInventory.dataset_version_id == version.id))
        if inventory is None or not self._inventory_matches(inventory, request, ParquetPublishResult(
                receipt.object_bucket, receipt.object_key, receipt.content_sha256,
                receipt.row_count)):
            raise DatasetBuildPublicationError("dataset publication durable receipt is invalid")
        return receipt

    async def _create_partial_record(self, request: DatasetBuildPublicationRequest,
                                     fingerprint: str) -> DatasetPublicationRequestRecord:
        """Claim the request ID under its database uniqueness constraint.

        A competing insert is never allowed to fall through to the publisher.
        The caller may retry after the winning transaction becomes visible.
        """
        record = DatasetPublicationRequestRecord(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version=request.version, actor_id=request.actor_id,
            fingerprint=fingerprint, status="partial")
        try:
            async with self.session.begin_nested():
                self.session.add(record)
                await self.session.flush()
            return record
        except IntegrityError:
            existing = await self.session.scalar(select(DatasetPublicationRequestRecord).where(
                DatasetPublicationRequestRecord.request_id == request.request_id))
            if existing is None:
                raise DatasetBuildPublicationError("dataset publication reservation unavailable") from None
            return existing

    async def publish(self, request: DatasetBuildPublicationRequest) -> DatasetBuildPublicationReceipt:
        if type(request) is not DatasetBuildPublicationRequest:
            raise DatasetBuildPublicationError("dataset publication request is invalid")
        fingerprint = self._factory_fingerprint(request)
        durable = await self.session.scalar(select(DatasetPublicationRequestRecord).where(
            DatasetPublicationRequestRecord.request_id == request.request_id))
        if durable is not None:
            if not self._record_matches(durable, request, fingerprint):
                raise DatasetBuildPublicationError("dataset publication request conflicts")
            if durable.status == "completed":
                self._validate_factory(request)
                version = await self._load_and_validate_registry(request)
                return await self._completed_receipt(durable, request, fingerprint, version)
            if (durable.status != "partial" or durable.receipt_json is not None or
                    durable.completed_at is not None):
                raise DatasetBuildPublicationError("dataset publication durable receipt is invalid")

        # Validation must precede creation of a durable partial record: a
        # malformed first attempt must not squat on a request ID.
        self._validate_factory(request)
        version = await self._load_and_validate_registry(request)
        if durable is None:
            durable = await self._create_partial_record(request, fingerprint)
            if not self._record_matches(durable, request, fingerprint):
                raise DatasetBuildPublicationError("dataset publication request conflicts")
            if durable.status == "completed":
                return await self._completed_receipt(durable, request, fingerprint, version)
            if (durable.status != "partial" or durable.receipt_json is not None or
                    durable.completed_at is not None):
                raise DatasetBuildPublicationError("dataset publication durable receipt is invalid")
        try:
            result = await self.publisher.publish(
                tenant_id=request.tenant_id, env=request.env,
                dataset_id=request.dataset_id, version=request.version,
                actor_id=request.actor_id, request_id=request.request_id)
        except Exception:
            raise DatasetBuildPublicationError("dataset publication failed") from None
        if type(result) is not ParquetPublishResult or result.schema_version != "dataset-governed-v1":
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        if type(result.row_count) is not int or result.row_count < 0:
            raise DatasetBuildPublicationError("dataset publication receipt is invalid")
        inventory = await self.session.scalar(select(DatasetPublishedObjectInventory).where(
            DatasetPublishedObjectInventory.dataset_version_id == version.id))
        if inventory is None or not self._inventory_matches(inventory, request, result):
            raise DatasetBuildPublicationError("dataset publication inventory is invalid")
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise DatasetBuildPublicationError("dataset publication clock is invalid")
        receipt = DatasetBuildPublicationReceipt(
            request_id=request.request_id, request_fingerprint=fingerprint,
            tenant_id=request.tenant_id, env=request.env, dataset_id=request.dataset_id,
            dataset_version_id=version.id, version=request.version,
            manifest_hash=request.factory_result.manifest_hash,
            object_bucket=_identity(result.bucket), object_key=_identity(result.object_key, limit=512),
            content_sha256=_sha256(result.content_hash), row_count=result.row_count,
            training_eligible=request.factory_result.training_eligible,
            completed=True, published_at=now.astimezone(timezone.utc).isoformat(),
        )
        durable.status = "completed"
        durable.receipt_json = json.dumps(receipt.as_dict(), sort_keys=True, separators=(",", ":"))
        durable.completed_at = now.astimezone(timezone.utc).replace(tzinfo=None)
        await self.session.flush()
        return receipt

    @staticmethod
    def _inventory_matches(inventory: DatasetPublishedObjectInventory,
                           request: DatasetBuildPublicationRequest,
                           result: ParquetPublishResult) -> bool:
        return (
            inventory.dataset_id == request.dataset_id and
            inventory.tenant_id == request.tenant_id and inventory.env == request.env and
            inventory.version == request.version and inventory.bucket == result.bucket and
            inventory.object_key == result.object_key and
            inventory.content_sha256 == result.content_hash and
            result.row_count == len(request.factory_result.samples)
        )


__all__ = [
    "DatasetBuildPublicationError", "DatasetBuildPublicationReceipt",
    "DatasetBuildPublicationRequest", "DatasetBuildPublicationService",
]
