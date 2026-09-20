"""Durable dataset-version deletion governance authority (3H5).

The Dataset Registry's ``retention`` field remains descriptive metadata.  The
rows here are the separately persisted authority used to decide whether a
*later* deletion authority may act.  They intentionally do not mutate a
frozen ``DatasetVersion`` or represent a physical object-store deletion.
"""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import (Boolean, CheckConstraint, DateTime, ForeignKey, Index,
                        Integer, String, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, validates

from thor.domain.models import Base, now, uid

_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_HEX = frozenset("0123456789abcdef")


def _identity(value: object, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise ValueError("dataset deletion governance identity is invalid")
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in value.lower() for marker in _SENSITIVE)):
        raise ValueError("dataset deletion governance identity is invalid")
    return value


def _sha256(value: object) -> str:
    if not isinstance(value, str) or len(value) != 64 or any(char not in _HEX for char in value):
        raise ValueError("dataset deletion governance hash is invalid")
    return value


class DatasetVersionDeletionGovernance(Base):
    """One audited legal/retention/reference decision for a frozen version."""

    __tablename__ = "dataset_version_deletion_governance"
    __table_args__ = (
        UniqueConstraint("dataset_version_id", name="uq_dataset_deletion_governance_version"),
        UniqueConstraint("tenant_id", "env", "dataset_id", "version",
                         name="uq_dataset_deletion_governance_scope"),
        CheckConstraint("env IN ('sim','prod')", name="ck_dataset_deletion_governance_env"),
        CheckConstraint("version >= 1", name="ck_dataset_deletion_governance_version_positive"),
        CheckConstraint("length(trim(authority)) > 0", name="ck_dataset_deletion_governance_authority"),
        CheckConstraint("length(trim(authority_version)) > 0",
                        name="ck_dataset_deletion_governance_authority_version"),
        Index("ix_dataset_deletion_governance_tenant_env", "tenant_id", "env"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="RESTRICT"), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    legal_hold: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    # Persisted as a UTC-normalized, timezone-naive DB timestamp.  The service
    # treats a non-UTC/naive source value as invalid rather than guessing.
    retention_until: Mapped[datetime] = mapped_column(DateTime, nullable=False)
    references_clear: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    authority: Mapped[str] = mapped_column(String(128), nullable=False)
    authority_version: Mapped[str] = mapped_column(String(64), nullable=False)
    assessed_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)

    @validates("tenant_id", "dataset_id", "dataset_version_id", "authority", "authority_version")
    def _validate_identity(self, _key: str, value: object) -> str:
        return _identity(value)

    @validates("legal_hold", "references_clear")
    def _validate_boolean(self, _key: str, value: object) -> bool:
        if type(value) is not bool:
            raise ValueError("dataset deletion governance state is invalid")
        return value

    @validates("version")
    def _validate_version(self, _key: str, value: object) -> int:
        if type(value) is not int or value < 1:
            raise ValueError("dataset deletion governance version is invalid")
        return value

    @validates("retention_until")
    def _validate_retention_until(self, _key: str, value: object) -> datetime:
        if (not isinstance(value, datetime) or value.tzinfo is None or
                value.utcoffset() is None):
            raise ValueError("dataset deletion retention time is invalid")
        return value.astimezone(timezone.utc).replace(tzinfo=None)


class DatasetPublishedObjectInventory(Base):
    """Exact immutable published-object identity for one dataset version."""

    __tablename__ = "dataset_published_object_inventory"
    __table_args__ = (
        # GovernedParquetPublisher has one canonical object per frozen version;
        # accepting an arbitrary second object would make a deletion receipt
        # unable to express the exact physical scope.
        UniqueConstraint("dataset_version_id", name="uq_dataset_published_object_inventory_version"),
        CheckConstraint("version >= 1", name="ck_dataset_published_object_inventory_version"),
        # SQLite exposes ``instr`` while PostgreSQL exposes ``strpos``.  The
        # two conditional DDL constraints retain the same invariant in both
        # test and production schemas.
        CheckConstraint("length(trim(bucket)) > 0 AND instr(bucket, '://') = 0 "
                        "AND instr(bucket, '@') = 0 AND instr(bucket, '/') = 0",
                        name="ck_dataset_published_object_inventory_bucket").ddl_if(dialect="sqlite"),
        CheckConstraint("length(trim(bucket)) > 0 AND strpos(bucket, '://') = 0 "
                        "AND strpos(bucket, '@') = 0 AND strpos(bucket, '/') = 0",
                        name="ck_dataset_published_object_inventory_bucket").ddl_if(dialect="postgresql"),
        CheckConstraint("length(trim(object_key)) > 0 AND substr(object_key, 1, 1) != '/' "
                        "AND substr(object_key, -1, 1) != '/' AND instr(object_key, '://') = 0 "
                        "AND instr(object_key, '@') = 0 AND instr(object_key, '\\') = 0 "
                        "AND instr(object_key, '..') = 0",
                        name="ck_dataset_published_object_inventory_key").ddl_if(dialect="sqlite"),
        CheckConstraint("length(trim(object_key)) > 0 AND substr(object_key, 1, 1) != '/' "
                        "AND substr(object_key, -1, 1) != '/' AND strpos(object_key, '://') = 0 "
                        "AND strpos(object_key, '@') = 0 AND strpos(object_key, '\\') = 0 "
                        "AND strpos(object_key, '..') = 0",
                        name="ck_dataset_published_object_inventory_key").ddl_if(dialect="postgresql"),
        CheckConstraint("length(content_sha256) = 64",
                        name="ck_dataset_published_object_inventory_sha256"),
        Index("ix_dataset_published_object_inventory_scope", "tenant_id", "env", "dataset_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    dataset_version_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("dataset_versions.id", ondelete="RESTRICT"), nullable=False)
    dataset_id: Mapped[str] = mapped_column(
        String(36), ForeignKey("datasets.id", ondelete="RESTRICT"), nullable=False)
    tenant_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    env: Mapped[str] = mapped_column(String(8), nullable=False, index=True)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    bucket: Mapped[str] = mapped_column(String(128), nullable=False)
    object_key: Mapped[str] = mapped_column(String(512), nullable=False)
    content_sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    published_at: Mapped[datetime] = mapped_column(DateTime, nullable=False, default=now)

    @validates("tenant_id", "dataset_id", "dataset_version_id")
    def _validate_identity(self, _key: str, value: object) -> str:
        return _identity(value)

    @validates("bucket")
    def _validate_bucket(self, _key: str, value: object) -> str:
        text = _identity(value)
        if "/" in text:
            raise ValueError("dataset deletion object bucket is invalid")
        return text

    @validates("object_key")
    def _validate_key(self, _key: str, value: object) -> str:
        text = _identity(value, limit=512)
        if text.startswith("/") or text.endswith("/") or ".." in text:
            raise ValueError("dataset deletion object key is invalid")
        return text

    @validates("content_sha256")
    def _validate_hash(self, _key: str, value: object) -> str:
        return _sha256(value)

    @validates("version")
    def _validate_version(self, _key: str, value: object) -> int:
        if type(value) is not int or value < 1:
            raise ValueError("dataset deletion inventory version is invalid")
        return value


__all__ = ["DatasetPublishedObjectInventory", "DatasetVersionDeletionGovernance"]
