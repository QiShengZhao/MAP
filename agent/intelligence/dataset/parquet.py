"""Governed, deterministic Parquet publishing for frozen dataset versions.

This module is deliberately separate from the metadata Diff/Export service.  The
metadata service never returns dataset bytes; this publisher is the one narrow
path that may materialise the governed sample rows into ``map-datasets``.
"""
from __future__ import annotations

import hashlib
import inspect as pyinspect
import io
import json
import math
import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Awaitable, Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.domain.dataset_deletion_governance_models import DatasetPublishedObjectInventory
from app.domain.dataset_models import Dataset, DatasetVersion, Sample, Split
from .factory import _canonical as _factory_canonical


class ParquetPublishError(RuntimeError):
    """Base error for a fail-closed publication attempt."""


class ParquetScopeError(ParquetPublishError):
    """The requested version or one of its rows is outside the caller scope."""


class ParquetFrozenError(ParquetPublishError):
    """Only an immutable, frozen version can be materialised."""


class ParquetAuthorizationError(ParquetPublishError):
    """An explicit scoped authorizer did not grant the write."""


class ParquetSerializationError(ParquetPublishError):
    """Governance data could not be serialised into the fixed schema."""


class ParquetStorageError(ParquetPublishError):
    """The object store rejected the final write."""


# One frozen DatasetVersion has one governed publication identity. The
# deletion-governance reader consumes the separately persisted inventory row;
# it must never infer the physical object from DatasetVersion.manifest_uri.
DATASET_PUBLISHED_BUCKET = "map-datasets"


class SampleContentResolver:
    """Injected source-content boundary used before dataset materialisation."""

    async def resolve(self, sample: Sample, *, tenant_id: str, env: str) -> Any:
        raise NotImplementedError


class ObjectStorageSampleContentResolver(SampleContentResolver):
    """Read JSON sample content only from an explicitly allowed source scope.

    The default prefix is intentionally separate from the destination
    ``datasets/{tenant}/{env}/`` prefix.  Deployments with a different source
    layout must pass an explicit ``prefix_factory`` rather than broadening this
    reader to arbitrary object-store keys.
    """

    def __init__(self, storage=None, *, allowed_buckets: set[str] | frozenset[str] | None = None,
                 prefix_factory: Callable[[str, str], str] | None = None) -> None:
        if storage is None:
            from app.infra.object_storage import object_storage
            storage = object_storage
        if allowed_buckets is None:
            # Dataset source bytes belong to the Lake raw tier.  Never fall
            # back to the legacy ``agent-artifacts`` bucket for this path.
            from app.infra import lake
            allowed_buckets = {lake.RAW_BUCKET}
        if not allowed_buckets:
            raise ParquetScopeError("source bucket allowlist required")
        self.storage = storage
        self.allowed_buckets = frozenset(allowed_buckets)
        self.prefix_factory = prefix_factory or (lambda tenant, env: f"datasets/{tenant}/{env}/")

    async def resolve(self, sample: Sample, *, tenant_id: str, env: str) -> Any:
        uri = sample.content_uri
        try:
            parsed = urlsplit(uri)
        except (TypeError, ValueError):
            raise ParquetScopeError("invalid source content URI") from None
        if (parsed.scheme != "s3" or not parsed.netloc or parsed.username or parsed.password
                or parsed.query or parsed.fragment):
            raise ParquetScopeError("source content URI is not credential-free")
        key = parsed.path.lstrip("/")
        prefix = self.prefix_factory(tenant_id, env)
        if (parsed.netloc not in self.allowed_buckets or not key or not key.startswith(prefix)
                or any(part in {"", ".", ".."} for part in key.split("/"))):
            raise ParquetScopeError("source content URI is outside allowed scope")
        try:
            body = await self.storage.get(key, bucket=parsed.netloc)
            return json.loads(body.decode("utf-8") if isinstance(body, bytes) else body)
        except Exception:
            raise ParquetSerializationError("source content read failed") from None


@dataclass(frozen=True)
class ParquetExportRequest:
    tenant_id: str
    env: str
    dataset_id: str
    version: int
    actor_id: str
    object_key: str
    row_count: int
    # Hash is deliberately empty during the preflight authorization.  Reading
    # source payloads just to populate a hash would grant data access before
    # the scoped export decision.  The final hash is returned in the result.
    content_hash: str = ""


@dataclass(frozen=True)
class ParquetPublishResult:
    bucket: str
    object_key: str
    content_hash: str
    row_count: int
    schema_version: str = "dataset-governed-v1"


Authorizer = Callable[[ParquetExportRequest], bool | Awaitable[bool]]

_SAFE_SEGMENT = re.compile(r"^[A-Za-z0-9._-]+$")
_SENSITIVE_COMPACT = (
    "token", "password", "passwd", "secret", "credential", "authorization",
    "cookie", "api_key", "apikey", "private", "accesskey", "access_key",
)
_SENSITIVE_QUERY = {
    "token", "access_token", "refresh_token", "signature", "x-amz-signature",
    "x-amz-credential", "authorization", "password", "secret", "api_key",
    "apikey", "credential", "private_key",
}


def _sensitive_key(key: str) -> bool:
    compact = re.sub(r"[^a-z0-9]", "", str(key).lower())
    return any(part.replace("_", "") in compact for part in _SENSITIVE_COMPACT)


def _safe_string(value: str) -> str:
    """Redact common URI/header secret forms before policy/lineage is stored."""
    text = value
    text = re.sub(r"(?i)(bearer\s+)[^\s,;]+", r"\1[REDACTED]", text)
    text = re.sub(
        r"(?i)(\b(?:token|password|secret|credential|api[_ -]?key|private[_ -]?key)\s*[:=]\s*)[^\s,;&]+",
        r"\1[REDACTED]", text)
    try:
        parsed = urlsplit(text)
        if parsed.scheme and parsed.netloc:
            netloc = parsed.hostname or ""
            if parsed.port:
                netloc += f":{parsed.port}"
            if parsed.username or parsed.password:
                text = urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))
                parsed = urlsplit(text)
            pairs = parse_qsl(parsed.query, keep_blank_values=True)
            if pairs:
                query = urlencode(
                    [(name, "[REDACTED]" if _sensitive_key(name) or name.lower() in _SENSITIVE_QUERY else val)
                     for name, val in pairs]
                )
                text = urlunsplit((parsed.scheme, parsed.netloc, parsed.path, query, parsed.fragment))
    except (ValueError, UnicodeError):
        # A non-URI governance string remains safe after header/labeled-redaction.
        pass
    return text


def _safe_value(value: Any, *, key: str = "") -> Any:
    if key and _sensitive_key(key):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {str(k): _safe_value(v, key=str(k)) for k, v in sorted(value.items(), key=lambda pair: str(pair[0]))}
    if isinstance(value, (list, tuple)):
        return [_safe_value(item) for item in value]
    if isinstance(value, str):
        return _safe_string(value)
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if value is None or isinstance(value, (bool, int, float)):
        return value
    raise TypeError("unsupported governance value")


def _canonical_json(value: Any) -> str:
    try:
        safe = _safe_value(value)
        return json.dumps(safe, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ParquetSerializationError("governance serialization failed") from None


def _iso(value: datetime | None) -> str:
    return value.isoformat() if value is not None else ""


class GovernedParquetPublisher:
    """Publish one frozen, precisely scoped ``DatasetVersion`` to the Lake."""

    def __init__(
        self,
        session,
        *,
        storage=None,
        bucket: str | None = None,
        bucket_ensurer: Callable[[str], Any] | None = None,
        authorizer: Authorizer | None = None,
        content_resolver: SampleContentResolver | None = None,
    ) -> None:
        if authorizer is None:
            raise ParquetAuthorizationError("scoped authorizer required")
        if content_resolver is None:
            raise ParquetScopeError("sample content resolver required")
        self.session = session
        if storage is None:
            from app.infra.object_storage import object_storage
            storage = object_storage
        if bucket is None:
            from app.infra.lake import DATASETS_BUCKET
            bucket = DATASETS_BUCKET
        if bucket != DATASET_PUBLISHED_BUCKET:
            raise ParquetScopeError("dataset destination bucket is invalid")
        if bucket_ensurer is None:
            from app.infra import lake
            bucket_ensurer = lambda name: lake.ensure_buckets((name,))
        self.storage = storage
        self.bucket = bucket
        self.bucket_ensurer = bucket_ensurer
        self.authorizer = authorizer
        self.content_resolver = content_resolver

    @staticmethod
    def _validate_scope(tenant_id: str, env: str, dataset_id: str, version: int, actor_id: str) -> None:
        if not tenant_id or not actor_id or not dataset_id or env not in {"sim", "prod"}:
            raise ParquetScopeError("invalid export scope")
        if not all(_SAFE_SEGMENT.fullmatch(part) for part in (tenant_id, env, dataset_id)):
            raise ParquetScopeError("invalid export scope")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise ParquetScopeError("invalid export version")

    async def publish(self, *, tenant_id: str, env: str, dataset_id: str, version: int, actor_id: str) -> ParquetPublishResult:
        self._validate_scope(tenant_id, env, dataset_id, version, actor_id)
        dataset = (await self.session.execute(
            select(Dataset).where(Dataset.id == dataset_id, Dataset.tenant_id == tenant_id)
        )).scalar_one_or_none()
        if dataset is None:
            raise ParquetScopeError("dataset is outside export scope")
        dataset_version = (await self.session.execute(
            select(DatasetVersion).where(
                DatasetVersion.id.is_not(None), DatasetVersion.dataset_id == dataset_id,
                DatasetVersion.tenant_id == tenant_id, DatasetVersion.env == env,
                DatasetVersion.version == version,
            )
        )).scalar_one_or_none()
        if dataset_version is None:
            raise ParquetScopeError("dataset version is outside export scope")
        if dataset_version.status != "frozen" or dataset_version.is_frozen is not True:
            raise ParquetFrozenError("dataset version is not frozen")
        if dataset_version.dataset_id != dataset.id or dataset_version.tenant_id != tenant_id or dataset_version.env != env:
            raise ParquetScopeError("dataset version scope mismatch")

        splits = (await self.session.execute(
            select(Split).where(
                Split.dataset_version_id == dataset_version.id,
                Split.tenant_id == tenant_id, Split.env == env,
            ).order_by(Split.name)
        )).scalars().all()
        split_by_id = {split.id: split for split in splits}
        samples = (await self.session.execute(
            select(Sample).where(
                Sample.dataset_id == dataset_id, Sample.dataset_version_id == dataset_version.id,
                Sample.tenant_id == tenant_id, Sample.env == env,
            ).order_by(Sample.sample_id)
        )).scalars().all()
        if len(samples) != dataset_version.sample_count:
            raise ParquetScopeError("dataset sample count mismatch")
        object_key = f"datasets/{tenant_id}/{env}/{dataset_id}/v{version}.parquet"
        request = ParquetExportRequest(
            tenant_id=tenant_id, env=env, dataset_id=dataset_id, version=version,
            actor_id=actor_id, object_key=object_key, row_count=len(samples),
        )
        await self._authorize(request)
        rows = await self._rows(dataset, dataset_version, samples, split_by_id)
        body = self._serialize(rows)
        digest = hashlib.sha256(body).hexdigest()
        result = ParquetPublishResult(self.bucket, object_key, digest, len(rows))
        existing = await self.session.scalar(select(DatasetPublishedObjectInventory).where(
            DatasetPublishedObjectInventory.dataset_version_id == dataset_version.id))
        if existing is not None:
            if self._inventory_matches(existing, dataset_version, result):
                return result
            raise ParquetStorageError("dataset object inventory conflict")
        await self._write(object_key, body)
        await self._record_inventory(dataset_version, result)
        return result

    @staticmethod
    def _inventory_matches(inventory: DatasetPublishedObjectInventory,
                           version: DatasetVersion,
                           result: ParquetPublishResult) -> bool:
        return (
            inventory.dataset_id == version.dataset_id and
            inventory.tenant_id == version.tenant_id and
            inventory.env == version.env and
            inventory.version == version.version and
            inventory.bucket == result.bucket and
            inventory.object_key == result.object_key and
            inventory.content_sha256 == result.content_hash
        )

    async def _record_inventory(self, version: DatasetVersion,
                                result: ParquetPublishResult) -> None:
        """Persist exact inventory only after the storage put succeeds.

        A database error intentionally turns a completed put into a stable
        failure: no publish result is returned without inventory authority.
        The resulting orphan can only be reconciled by a later storage
        authority; this publisher never deletes by prefix.
        """
        record = DatasetPublishedObjectInventory(
            dataset_version_id=version.id, dataset_id=version.dataset_id,
            tenant_id=version.tenant_id, env=version.env, version=version.version,
            bucket=result.bucket, object_key=result.object_key,
            content_sha256=result.content_hash,
        )
        try:
            async with self.session.begin_nested():
                self.session.add(record)
                await self.session.flush()
        except (IntegrityError, ValueError):
            raise ParquetStorageError("dataset object inventory recording failed") from None
        except Exception:
            raise ParquetStorageError("dataset object inventory recording failed") from None

    async def _authorize(self, request: ParquetExportRequest) -> None:
        try:
            granted = self.authorizer(request)
            if pyinspect.isawaitable(granted):
                granted = await granted
        except Exception:
            raise ParquetAuthorizationError("export authorization unavailable") from None
        if granted is not True:
            raise ParquetAuthorizationError("export authorization denied")

    async def _write(self, object_key: str, body: bytes) -> None:
        try:
            ensured = self.bucket_ensurer(self.bucket)
            if pyinspect.isawaitable(ensured):
                await ensured
            await self.storage.put(
                object_key, body, mime="application/vnd.apache.parquet", bucket=self.bucket,
            )
        except Exception:
            raise ParquetStorageError("dataset object write failed") from None

    async def _rows(self, dataset, version, samples, split_by_id) -> list[dict[str, Any]]:
        rows: list[dict[str, Any]] = []
        for sample in samples:
            split = split_by_id.get(sample.split_id)
            if split is None:
                raise ParquetScopeError("sample split is outside version scope")
            if any((sample.tenant_id != version.tenant_id, sample.env != version.env,
                    sample.dataset_id != version.dataset_id,
                    sample.dataset_version_id != version.id,
                    split.dataset_version_id != version.id,
                    split.tenant_id != version.tenant_id, split.env != version.env)):
                raise ParquetScopeError("sample governance scope mismatch")
            if not sample.sample_id or not sample.source or not sample.privacy_class or not sample.redaction_version or not sample.label_source or not sample.retention or not sample.content_hash:
                raise ParquetSerializationError("required governance field missing")
            if not math.isfinite(float(sample.quality_score)) or not 0 <= float(sample.quality_score) <= 1:
                raise ParquetSerializationError("invalid sample quality score")
            try:
                payload = await self.content_resolver.resolve(sample, tenant_id=version.tenant_id, env=version.env)
                if not isinstance(payload, Mapping):
                    raise TypeError("sample payload must be an object")
                # Resolver output is treated as de-identified.  Redaction here
                # is a final safety net; the hash is checked over exactly the
                # canonical bytes that will be written, matching Factory._sha.
                payload_json = _factory_canonical(_safe_value(payload)).decode("utf-8")
                payload_hash = hashlib.sha256(payload_json.encode("utf-8")).hexdigest()
            except ParquetPublishError:
                raise
            except Exception:
                raise ParquetSerializationError("sample payload serialization failed") from None
            if payload_hash != sample.content_hash:
                raise ParquetSerializationError("sample content hash mismatch")
            rows.append({
                "sample_id": sample.sample_id, "tenant_id": sample.tenant_id, "env": sample.env,
                "dataset_id": dataset.id, "dataset_version_id": version.id, "dataset_version": version.version,
                "split_id": split.id, "split": split.name, "source": sample.source,
                "consent_scope": sample.consent_scope, "trajectory_id": sample.trajectory_id,
                "privacy_class": sample.privacy_class, "redaction_version": sample.redaction_version,
                "label_source": sample.label_source, "quality_score": float(sample.quality_score),
                "retention": sample.retention, "content_hash": sample.content_hash,
                "payload_json": payload_json,
                "created_at": _iso(sample.created_at), "dataset_type": dataset.dataset_type,
                "dataset_retention": dataset.retention,
                "dataset_policy_json": _canonical_json(dataset.policy),
                "version_policy_json": _canonical_json(version.policy_snapshot),
                "version_lineage_json": _canonical_json(version.lineage),
            })
        return rows

    @staticmethod
    def _serialize(rows: list[dict[str, Any]]) -> bytes:
        try:
            import pyarrow as pa
            import pyarrow.parquet as pq
            schema = pa.schema([
                ("sample_id", pa.string()), ("tenant_id", pa.string()), ("env", pa.string()),
                ("dataset_id", pa.string()), ("dataset_version_id", pa.string()), ("dataset_version", pa.int64()),
                ("split_id", pa.string()), ("split", pa.string()), ("source", pa.string()),
                ("consent_scope", pa.string()), ("trajectory_id", pa.string()),
                ("privacy_class", pa.string()), ("redaction_version", pa.string()),
                ("label_source", pa.string()), ("quality_score", pa.float64()),
                ("retention", pa.string()), ("content_hash", pa.string()), ("created_at", pa.string()),
                ("payload_json", pa.string()),
                ("dataset_type", pa.string()), ("dataset_retention", pa.string()),
                ("dataset_policy_json", pa.string()), ("version_policy_json", pa.string()),
                ("version_lineage_json", pa.string()),
            ])
            table = pa.Table.from_pylist(rows, schema=schema)
            sink = io.BytesIO()
            pq.write_table(table, sink, compression="zstd", use_dictionary=False,
                           write_statistics=False, data_page_version="1.0")
            return sink.getvalue()
        except ParquetSerializationError:
            raise
        except Exception:
            raise ParquetSerializationError("parquet serialization failed") from None


__all__ = [
    "DATASET_PUBLISHED_BUCKET", "GovernedParquetPublisher", "ParquetAuthorizationError", "ParquetExportRequest",
    "ParquetFrozenError", "ParquetPublishError", "ParquetPublishResult",
    "ParquetScopeError", "ParquetSerializationError", "ParquetStorageError",
    "SampleContentResolver", "ObjectStorageSampleContentResolver",
]
