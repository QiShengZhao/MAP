"""Persisted Dataset Registry deletion-governance reader (3H5).

This is deliberately an authority *reader*.  A deletion request cannot supply
legal-hold, retention, reference, or object-key claims: each claim comes from
the independently persisted governance and published-object inventory rows.
It neither deletes Registry metadata nor calls an object store.
"""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any
from sqlalchemy import select

from agent.domain.dataset_deletion_governance_models import (
    DatasetPublishedObjectInventory, DatasetVersionDeletionGovernance,
)
from agent.domain.dataset_models import Dataset, DatasetVersion
from agent.intelligence.dataset.parquet import DATASET_PUBLISHED_BUCKET
from agent.intelligence.dataset.deletion_eligibility import (
    DatasetDeletionEligibilityError, DatasetDeletionEligibilityRequest,
    DatasetDeletionEligibilityReceipt,
)

_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")
_HEX = frozenset("0123456789abcdef")


def _safe_text(value: Any, *, limit: int = 128) -> str:
    if not isinstance(value, str) or not value or len(value) > limit:
        raise DatasetDeletionEligibilityError("dataset deletion governance is invalid")
    lowered = value.lower()
    if ("://" in value or "@" in value or "\\" in value or
            any(ord(char) < 32 or ord(char) == 127 for char in value) or
            any(marker in lowered for marker in _SENSITIVE)):
        raise DatasetDeletionEligibilityError("dataset deletion governance is invalid")
    return value


def _sha256(value: Any) -> str:
    if (not isinstance(value, str) or len(value) != 64 or
            any(char not in _HEX for char in value)):
        raise DatasetDeletionEligibilityError("dataset deletion governance is invalid")
    return value


def _published_identity(*, tenant_id: str, env: str, dataset_id: str,
                        version: int) -> tuple[str, str]:
    """The Publisher's one-object contract, independent of metadata manifests."""
    return DATASET_PUBLISHED_BUCKET, f"datasets/{tenant_id}/{env}/{dataset_id}/v{version}.parquet"


def _utc_naive(value: Any) -> datetime:
    if not isinstance(value, datetime):
        raise DatasetDeletionEligibilityError("dataset deletion governance is invalid")
    if value.tzinfo is None or value.utcoffset() is None:
        # SQLite stores the authority's explicitly UTC-normalized value without
        # timezone metadata.  It is accepted only as this DB representation.
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


class DatasetDeletionGovernanceAuthority:
    """Read persisted governance rows and return an exact eligibility receipt.

    The object implements the existing injected ``assess_deletion`` authority
    protocol, so callers can wire it into ``DatasetDeletionEligibilityService``
    without a second experiment/deletion control plane.
    """

    def __init__(self, session: Any, *, clock: Any = lambda: datetime.now(timezone.utc)) -> None:
        if not callable(clock):
            raise DatasetDeletionEligibilityError("dataset deletion clock is invalid")
        self.session = session
        self.clock = clock

    async def assess_deletion(self, request: DatasetDeletionEligibilityRequest) -> DatasetDeletionEligibilityReceipt:
        if not isinstance(request, DatasetDeletionEligibilityRequest):
            raise DatasetDeletionEligibilityError("dataset deletion request is invalid")
        now = self.clock()
        if not isinstance(now, datetime) or now.tzinfo is None or now.utcoffset() is None:
            raise DatasetDeletionEligibilityError("dataset deletion clock is invalid")
        dataset = await self.session.scalar(select(Dataset).where(
            Dataset.id == request.dataset_id, Dataset.tenant_id == request.tenant_id))
        if dataset is None:
            raise DatasetDeletionEligibilityError("dataset deletion scope is invalid")
        versions = list((await self.session.scalars(select(DatasetVersion).where(
            DatasetVersion.id.in_(request.version_ids),
            DatasetVersion.dataset_id == request.dataset_id,
            DatasetVersion.tenant_id == request.tenant_id,
            DatasetVersion.env == request.env))).all())
        by_id = {row.id: row for row in versions}
        if set(by_id) != set(request.version_ids):
            raise DatasetDeletionEligibilityError("dataset deletion scope is invalid")
        if any(row.status != "frozen" or row.is_frozen is not True for row in versions):
            raise DatasetDeletionEligibilityError("dataset deletion governance is ineligible")

        governance = list((await self.session.scalars(select(DatasetVersionDeletionGovernance).where(
            DatasetVersionDeletionGovernance.dataset_version_id.in_(request.version_ids)))).all())
        governance_by_version = {row.dataset_version_id: row for row in governance}
        if len(governance_by_version) != len(governance) or set(governance_by_version) != set(request.version_ids):
            raise DatasetDeletionEligibilityError("dataset deletion governance is incomplete")

        inventory = list((await self.session.scalars(select(DatasetPublishedObjectInventory).where(
            DatasetPublishedObjectInventory.dataset_version_id.in_(request.version_ids)))).all())
        inventory_by_version: dict[str, list[DatasetPublishedObjectInventory]] = {}
        for row in inventory:
            inventory_by_version.setdefault(row.dataset_version_id, []).append(row)

        for version_id in request.version_ids:
            version = by_id[version_id]
            decision = governance_by_version[version_id]
            if (decision.dataset_id != request.dataset_id or decision.tenant_id != request.tenant_id or
                    decision.env != request.env or decision.version != version.version or
                    type(decision.legal_hold) is not bool or type(decision.references_clear) is not bool):
                raise DatasetDeletionEligibilityError("dataset deletion governance is invalid")
            _safe_text(decision.authority)
            _safe_text(decision.authority_version, limit=64)
            if decision.legal_hold or not decision.references_clear:
                raise DatasetDeletionEligibilityError("dataset deletion governance is ineligible")
            if _utc_naive(decision.retention_until) > now.astimezone(timezone.utc).replace(tzinfo=None):
                raise DatasetDeletionEligibilityError("dataset deletion governance is ineligible")
            rows = inventory_by_version.get(version_id, [])
            if len(rows) != 1:
                raise DatasetDeletionEligibilityError("dataset deletion inventory is incomplete")
            row = rows[0]
            expected_bucket, expected_key = _published_identity(
                tenant_id=request.tenant_id, env=request.env,
                dataset_id=request.dataset_id, version=version.version)
            if (row.dataset_id != request.dataset_id or row.tenant_id != request.tenant_id or
                    row.env != request.env or row.version != version.version or
                    _safe_text(row.bucket) != expected_bucket or
                    _safe_text(row.object_key, limit=512) != expected_key or
                    _sha256(row.content_sha256) != row.content_sha256):
                raise DatasetDeletionEligibilityError("dataset deletion inventory is invalid")

        # A receipt is constructed only from persisted rows and the bounded
        # request.  Stable replay yields the same evidence while no deletion is
        # attempted; a changed request scope cannot match these rows.
        decisions = [governance_by_version[version_id] for version_id in request.version_ids]
        authority_pairs = {(decision.authority, decision.authority_version) for decision in decisions}
        if len(authority_pairs) != 1:
            raise DatasetDeletionEligibilityError("dataset deletion governance is inconsistent")
        assessed_times = [_utc_naive(decision.assessed_at) for decision in decisions]
        authority, authority_version = authority_pairs.pop()
        assessed_at = max(assessed_times).replace(tzinfo=timezone.utc).isoformat()
        return DatasetDeletionEligibilityReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version_ids=request.version_ids,
            legal_hold=False, retention_expired=True,
            frozen_references_clear=True, authority=_safe_text(authority),
            authority_version=_safe_text(authority_version, limit=64),
            assessed_at=assessed_at,
        )


__all__ = ["DatasetDeletionGovernanceAuthority"]
