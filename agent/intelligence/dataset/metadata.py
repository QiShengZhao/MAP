"""Deterministic Dataset Registry metadata reads, diffs, and exports (3E0).

This module is deliberately metadata-only.  It reads the existing Dataset
Registry tables, never loads Parquet bytes, and never exposes Sample.payload
or credential-shaped metadata.  Object-store and Parquet export remain an
external concern.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Awaitable, Callable, Mapping
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.dataset_models import Dataset, DatasetVersion, Sample, Split


class DatasetMetadataError(ValueError):
    """Base metadata service error."""


class DatasetMetadataScopeError(DatasetMetadataError):
    """Requested metadata is not in the exact tenant/environment scope."""


class DatasetMetadataExportError(DatasetMetadataError):
    """Metadata cannot be exported under the freeze boundary."""


class DatasetMetadataAuthorizationError(PermissionError):
    """An explicit export authority did not grant the exact scope."""


@dataclass(frozen=True)
class MetadataExportRequest:
    tenant_id: str
    env: str
    dataset_id: str
    version: int
    actor_id: str


ExportAuthorizer = Callable[[MetadataExportRequest], bool | Awaitable[bool]]


@dataclass(frozen=True)
class DatasetMetadataView:
    schema_version: str
    tenant_id: str
    env: str
    dataset_id: str
    dataset: Mapping[str, Any]
    version: Mapping[str, Any]
    splits: tuple[Mapping[str, Any], ...]
    samples: tuple[Mapping[str, Any], ...]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "dataset_id": self.dataset_id,
            "dataset": dict(self.dataset),
            "version": dict(self.version),
            "splits": [dict(item) for item in self.splits],
            "samples": [dict(item) for item in self.samples],
        }


@dataclass(frozen=True)
class DatasetMetadataExport:
    schema_version: str
    tenant_id: str
    env: str
    dataset_id: str
    version: int
    manifest: Mapping[str, Any]
    checksum_algorithm: str
    checksum: str

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "dataset_id": self.dataset_id,
            "version": self.version,
            "manifest": dict(self.manifest),
            "checksum_algorithm": self.checksum_algorithm,
            "checksum": self.checksum,
        }


@dataclass(frozen=True)
class DatasetMetadataDiff:
    schema_version: str
    tenant_id: str
    env: str
    dataset_id: str
    from_version: int
    to_version: int
    summary: Mapping[str, Any]

    def as_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "tenant_id": self.tenant_id,
            "env": self.env,
            "dataset_id": self.dataset_id,
            "from_version": self.from_version,
            "to_version": self.to_version,
            "summary": dict(self.summary),
        }


_SCHEMA_VERSION = "dataset-metadata.v1"
_CHECKSUM_ALGORITHM = "sha256"
_URL_USERINFO = re.compile(
    r"([a-z][a-z0-9+.-]*://)([^/@\s]+)(@)", re.IGNORECASE)
_BEARER = re.compile(r"(\bBearer\s+)[^\s,;]+", re.IGNORECASE)
_LABELLED_SECRET = re.compile(
    r"(?i)\b(secret[_-]?ref|secret|token|password|passwd|credential|"
    r"authorization|cookie|api[_-]?key|private[_-]?key|access[_-]?key|"
    r"signature|sig|hmac)\b(\s*[:=]\s*)[^\s,;&]+")
_SENSITIVE_QUERY = (
    "secret", "token", "password", "passwd", "credential", "auth",
    "cookie", "apikey", "privatekey", "accesskey", "signature", "sig",
    "hmac",
)


def _compact_key(value: Any) -> str:
    camel = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", str(value))
    return re.sub(r"[^a-z0-9]", "", camel.lower())


def _sensitive_key(value: Any) -> bool:
    compact = _compact_key(value)
    return any(marker in compact for marker in (
        "secret", "token", "password", "passwd", "credential", "auth",
        "cookie", "apikey", "privatekey", "accesskey", "bearer",
    ))


def _redact_url_query(value: str) -> str:
    try:
        parsed = urlsplit(value)
    except ValueError:
        return value
    if not parsed.scheme or not parsed.netloc or not parsed.query:
        return value
    pairs = parse_qsl(parsed.query, keep_blank_values=True)
    changed = False
    safe_pairs = []
    for key, item in pairs:
        if any(marker in _compact_key(key) for marker in _SENSITIVE_QUERY):
            item = "[REDACTED]"
            changed = True
        safe_pairs.append((key, item))
    if not changed:
        return value
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path,
                       urlencode(safe_pairs), parsed.fragment))


def _scope(tenant_id: Any, env: Any) -> tuple[str, str]:
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise DatasetMetadataScopeError("tenant_id is required")
    if env not in {"sim", "prod"}:
        raise DatasetMetadataScopeError(f"unsupported env: {env!r}")
    return tenant_id.strip(), env


def _dataset_version_identity(dataset_id: Any, version: Any) -> tuple[str, int]:
    if not isinstance(dataset_id, str) or not dataset_id.strip():
        raise DatasetMetadataScopeError("dataset_id is required")
    if type(version) is not int or version < 1:
        raise DatasetMetadataScopeError("dataset version is invalid")
    return dataset_id.strip(), version


def _time(value: datetime | None) -> str | None:
    if value is None:
        return None
    return value.isoformat()


def _safe(value: Any) -> Any:
    """Return JSON-safe metadata with recursive credential redaction."""
    if isinstance(value, Mapping):
        result: dict[str, Any] = {}
        for key, item in sorted(value.items(), key=lambda pair: str(pair[0])):
            key_text = str(key)
            if _sensitive_key(key_text):
                result[key_text] = "[REDACTED]"
            else:
                result[key_text] = _safe(item)
        return result
    if isinstance(value, (list, tuple, set)):
        return [_safe(item) for item in value]
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, str):
        value = _redact_url_query(value)
        value = _URL_USERINFO.sub(r"\1[REDACTED]@", value)
        value = _BEARER.sub(r"\1[REDACTED]", value)
        return _LABELLED_SECRET.sub(r"\1\2[REDACTED]", value)
    if isinstance(value, (str, int, float, bool)) or value is None:
        return value
    return str(value)


def _canonical(value: Any) -> bytes:
    return json.dumps(_safe(value), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False).encode("utf-8")


def _digest(value: Any) -> str:
    return hashlib.sha256(_canonical(value)).hexdigest()


def _dataset_public(row: Dataset) -> dict[str, Any]:
    return _safe({
        "id": row.id, "tenant_id": row.tenant_id, "name": row.name,
        "dataset_type": row.dataset_type, "description": row.description,
        "status": row.status, "policy": row.policy,
        "retention": row.retention, "created_by": row.created_by,
        "created_at": _time(row.created_at), "updated_at": _time(row.updated_at),
    })


def _version_public(row: DatasetVersion) -> dict[str, Any]:
    return _safe({
        "id": row.id, "dataset_id": row.dataset_id,
        "tenant_id": row.tenant_id, "env": row.env, "version": row.version,
        "manifest_uri": row.manifest_uri, "manifest_hash": row.manifest_hash,
        "sample_count": row.sample_count, "quality_score": row.quality_score,
        "status": row.status, "is_frozen": row.is_frozen,
        "policy_snapshot": row.policy_snapshot, "lineage": row.lineage,
        "created_by": row.created_by, "created_at": _time(row.created_at),
        "approved_by": row.approved_by, "approved_at": _time(row.approved_at),
        "approval_reason": row.approval_reason,
        "proposal_ref": row.proposal_ref, "frozen_at": _time(row.frozen_at),
    })


def _split_public(row: Split) -> dict[str, Any]:
    return _safe({
        "id": row.id, "dataset_version_id": row.dataset_version_id,
        "tenant_id": row.tenant_id, "env": row.env, "name": row.name,
        "sample_count": row.sample_count, "manifest_uri": row.manifest_uri,
        "created_at": _time(row.created_at),
    })


def _sample_public(row: Sample) -> dict[str, Any]:
    # metadata_json and generation_prompt are intentionally absent: they may
    # contain a sample payload or a credential-shaped value.  content_uri is
    # retained only after URL userinfo redaction; bytes are never read.
    return _safe({
        "sample_id": row.sample_id, "tenant_id": row.tenant_id,
        "source": row.source, "consent_scope": row.consent_scope,
        "trajectory_id": row.trajectory_id, "dataset_id": row.dataset_id,
        "dataset_version_id": row.dataset_version_id,
        "split_id": row.split_id, "env": row.env,
        "privacy_class": row.privacy_class,
        "redaction_version": row.redaction_version,
        "label_source": row.label_source, "quality_score": row.quality_score,
        "created_at": _time(row.created_at), "retention": row.retention,
        "content_uri": row.content_uri, "content_hash": row.content_hash,
        "generator_model": row.generator_model,
        "generator_version": row.generator_version,
        "generation_time": _time(row.generation_time),
    })


class DatasetMetadataService:
    """Read/diff/export metadata through the existing ORM authority."""

    def __init__(self, session: AsyncSession,
                 *, export_authorizer: ExportAuthorizer | None = None) -> None:
        self.session = session
        self.export_authorizer = export_authorizer

    async def _load(self, *, dataset_id: str, version: int,
                    tenant_id: str, env: str) -> DatasetMetadataView:
        dataset_id, version = _dataset_version_identity(dataset_id, version)
        tenant_id, env = _scope(tenant_id, env)
        dataset = await self.session.scalar(select(Dataset).where(
            Dataset.id == dataset_id, Dataset.tenant_id == tenant_id))
        version_row = await self.session.scalar(select(DatasetVersion).where(
            DatasetVersion.dataset_id == dataset_id,
            DatasetVersion.version == version,
            DatasetVersion.tenant_id == tenant_id,
            DatasetVersion.env == env))
        if dataset is None or version_row is None:
            raise DatasetMetadataScopeError("dataset version is not in tenant/env scope")

        split_rows = (await self.session.scalars(select(Split).where(
            Split.dataset_version_id == version_row.id,
        ).order_by(Split.name, Split.id))).all()
        if any((row.tenant_id, row.env) != (tenant_id, env)
               for row in split_rows):
            raise DatasetMetadataScopeError("dataset version child scope mismatch")
        sample_rows = (await self.session.scalars(select(Sample).where(
            Sample.dataset_version_id == version_row.id,
        ).order_by(Sample.sample_id))).all()
        if any((row.dataset_id, row.tenant_id, row.env) != (
                dataset_id, tenant_id, env) for row in sample_rows):
            raise DatasetMetadataScopeError("dataset version child scope mismatch")
        return DatasetMetadataView(
            schema_version=_SCHEMA_VERSION, tenant_id=tenant_id, env=env,
            dataset_id=dataset_id, dataset=_dataset_public(dataset),
            version=_version_public(version_row),
            splits=tuple(_split_public(row) for row in split_rows),
            samples=tuple(_sample_public(row) for row in sample_rows),
        )

    async def read(self, *, dataset_id: str, version: int,
                   tenant_id: str, env: str) -> DatasetMetadataView:
        return await self._load(dataset_id=dataset_id, version=version,
                                tenant_id=tenant_id, env=env)

    async def diff(self, *, dataset_id: str, from_version: int,
                   to_version: int, tenant_id: str,
                   env: str) -> DatasetMetadataDiff:
        if from_version == to_version:
            raise DatasetMetadataError("diff requires two different versions")
        before, after = await self._load(
            dataset_id=dataset_id, version=from_version,
            tenant_id=tenant_id, env=env), await self._load(
            dataset_id=dataset_id, version=to_version,
            tenant_id=tenant_id, env=env)
        before_version, after_version = before.version, after.version

        def changed_fields(left: Mapping[str, Any], right: Mapping[str, Any],
                           fields: tuple[str, ...]) -> list[str]:
            return [field for field in fields if left.get(field) != right.get(field)]

        before_samples = {row["sample_id"]: row for row in before.samples}
        after_samples = {row["sample_id"]: row for row in after.samples}
        before_splits = {row["name"]: row for row in before.splits}
        after_splits = {row["name"]: row for row in after.splits}
        sample_added = sorted(set(after_samples) - set(before_samples))
        sample_removed = sorted(set(before_samples) - set(after_samples))
        sample_changed = sorted(
            sample_id for sample_id in set(before_samples) & set(after_samples)
            if _digest(before_samples[sample_id]) != _digest(after_samples[sample_id]))
        split_added = sorted(set(after_splits) - set(before_splits))
        split_removed = sorted(set(before_splits) - set(after_splits))
        split_changed = sorted(
            name for name in set(before_splits) & set(after_splits)
            if _digest(before_splits[name]) != _digest(after_splits[name]))
        manifest_fields = (
            "manifest_uri", "manifest_hash", "sample_count", "status",
            "is_frozen", "approval_reason", "proposal_ref")
        summary = {
            "manifest": {
                "changed": bool(changed_fields(before_version, after_version,
                                                manifest_fields)),
                "changed_fields": changed_fields(before_version, after_version,
                                                   manifest_fields),
                "before_hash": _digest(before_version),
                "after_hash": _digest(after_version),
            },
            "sample": {
                "before_count": len(before_samples), "after_count": len(after_samples),
                "added": sample_added, "removed": sample_removed,
                "changed": sample_changed,
            },
            "split": {
                "before_count": len(before_splits), "after_count": len(after_splits),
                "added": split_added, "removed": split_removed,
                "changed": split_changed,
            },
            "quality": {
                "before_sample_count": before_version.get("sample_count"),
                "after_sample_count": after_version.get("sample_count"),
                "before_score": before_version.get("quality_score"),
                "after_score": after_version.get("quality_score"),
                "delta": after_version.get("quality_score", 0)
                - before_version.get("quality_score", 0),
            },
            "policy": {
                "changed": (before.dataset.get("policy") != after.dataset.get("policy")
                            or before_version.get("policy_snapshot")
                            != after_version.get("policy_snapshot")),
                "before_dataset": before.dataset.get("policy"),
                "after_dataset": after.dataset.get("policy"),
                "before_snapshot": before_version.get("policy_snapshot"),
                "after_snapshot": after_version.get("policy_snapshot"),
            },
            "retention": {
                "changed": before.dataset.get("retention") != after.dataset.get("retention")
                or sorted(row.get("retention", "") for row in before.samples)
                != sorted(row.get("retention", "") for row in after.samples),
                "before_dataset": before.dataset.get("retention"),
                "after_dataset": after.dataset.get("retention"),
                "before_sample_values": sorted(row.get("retention", "") for row in before.samples),
                "after_sample_values": sorted(row.get("retention", "") for row in after.samples),
            },
            "lineage": {
                "changed": before_version.get("lineage") != after_version.get("lineage"),
                "before": before_version.get("lineage"),
                "after": after_version.get("lineage"),
                "before_hash": _digest(before_version.get("lineage", {})),
                "after_hash": _digest(after_version.get("lineage", {})),
            },
        }
        return DatasetMetadataDiff(
            schema_version=_SCHEMA_VERSION, tenant_id=before.tenant_id,
            env=before.env, dataset_id=dataset_id,
            from_version=from_version, to_version=to_version,
            summary=_safe(summary))

    async def export(self, *, dataset_id: str, version: int,
                     tenant_id: str, env: str,
                     actor_id: str) -> DatasetMetadataExport:
        view = await self._load(dataset_id=dataset_id, version=version,
                                tenant_id=tenant_id, env=env)
        if view.version.get("status") != "frozen" or not view.version.get("is_frozen"):
            raise DatasetMetadataExportError(
                "dataset metadata export requires a frozen version")
        if not isinstance(actor_id, str) or not actor_id.strip():
            raise DatasetMetadataAuthorizationError("export actor_id is required")
        if self.export_authorizer is None:
            raise DatasetMetadataAuthorizationError("metadata export authority is required")
        request = MetadataExportRequest(
            tenant_id=view.tenant_id, env=view.env, dataset_id=dataset_id,
            version=version, actor_id=actor_id.strip())
        granted = self.export_authorizer(request)
        if inspect.isawaitable(granted):
            granted = await granted
        if granted is not True:
            raise DatasetMetadataAuthorizationError("metadata export is not authorized")
        manifest = view.as_dict()
        checksum = _digest(manifest)
        return DatasetMetadataExport(
            schema_version=_SCHEMA_VERSION, tenant_id=view.tenant_id,
            env=view.env, dataset_id=dataset_id, version=version,
            manifest=manifest, checksum_algorithm=_CHECKSUM_ALGORITHM,
            checksum=checksum)


__all__ = [
    "DatasetMetadataDiff", "DatasetMetadataError", "DatasetMetadataExport",
    "DatasetMetadataExportError", "DatasetMetadataAuthorizationError",
    "DatasetMetadataScopeError", "DatasetMetadataService",
    "DatasetMetadataView", "MetadataExportRequest",
]
