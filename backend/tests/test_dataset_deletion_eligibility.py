"""3H5 dataset deletion stops at strict read-only eligibility."""
from __future__ import annotations

from datetime import datetime

import pytest
from sqlalchemy import select

from thor.domain.dataset_models import Dataset, DatasetVersion
from thor.intelligence.dataset.deletion_eligibility import (
    DatasetDeletionEligibilityRequest, DatasetDeletionEligibilityService,
)


async def _seed(session, *, frozen=True):
    dataset = Dataset(tenant_id="tenant-delete", name=f"delete-source-{frozen}", dataset_type="sft",
                      status="approved", policy={"consent": "own_models"}, retention="90d")
    session.add(dataset)
    await session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id="tenant-delete", env="sim", version=1,
        manifest_uri="s3://map-datasets/tenant-delete/sim/delete-source/v1.parquet",
        manifest_hash="a" * 64, sample_count=0, quality_score=0,
        status="frozen" if frozen else "approved", is_frozen=frozen,
        policy_snapshot={}, lineage={}, approved_by="owner", approval_reason="approved",
        proposal_ref="proposal-1", frozen_at=datetime(2026, 8, 24) if frozen else None)
    session.add(version)
    await session.flush()
    return dataset, version


def _request(dataset, version):
    return DatasetDeletionEligibilityRequest(
        request_id="delete-request-1", tenant_id="tenant-delete", env="sim",
        dataset_id=dataset.id, version_ids=(version.id,))


def _receipt(request, **changes):
    value = {
        **request.as_dict(), "legal_hold": False, "retention_expired": True,
        "frozen_references_clear": True, "authority": "retention-authority",
        "authority_version": "v1", "assessed_at": "2026-08-24T12:00:00+00:00",
    }
    value.update(changes)
    return value


class _Authority:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def assess_deletion(self, request):
        self.calls += 1
        return self.value(request) if callable(self.value) else self.value


@pytest.mark.asyncio
async def test_eligibility_is_read_only_even_with_a_valid_retention_receipt(db_session):
    dataset, version = await _seed(db_session)
    request = _request(dataset, version)
    authority = _Authority(lambda value: _receipt(value))
    report = await DatasetDeletionEligibilityService(db_session, authority).assess(request)
    assert report.eligible is True
    assert report.metadata_deleted is False and report.objects_deleted is False
    assert report.reason == "dataset_deletion_eligible_not_executed"
    assert await db_session.scalar(select(Dataset).where(Dataset.id == dataset.id)) is not None
    assert await db_session.scalar(select(DatasetVersion).where(DatasetVersion.id == version.id)) is not None


@pytest.mark.asyncio
async def test_missing_authority_or_unfrozen_version_never_bypasses_eligibility(db_session):
    dataset, version = await _seed(db_session)
    missing = await DatasetDeletionEligibilityService(db_session, None).assess(_request(dataset, version))
    assert missing.eligible is False and missing.reason == "dataset_deletion_authority_missing"

    dataset, version = await _seed(db_session, frozen=False)
    authority = _Authority(lambda value: _receipt(value))
    report = await DatasetDeletionEligibilityService(db_session, authority).assess(_request(dataset, version))
    assert report.eligible is False and report.reason == "dataset_versions_not_frozen"
    assert authority.calls == 0


@pytest.mark.asyncio
@pytest.mark.parametrize("change", (
    {"legal_hold": True}, {"retention_expired": False},
    {"frozen_references_clear": False}, {"tenant_id": "tenant-other"},
    {"secret_token": "do-not-leak"},
))
async def test_hold_retention_frozen_reference_scope_and_extra_receipts_fail_closed(db_session, change):
    dataset, version = await _seed(db_session)
    request = _request(dataset, version)
    report = await DatasetDeletionEligibilityService(
        db_session, _Authority(lambda value: _receipt(value, **change))).assess(request)
    assert report.eligible is False and report.reason == "dataset_deletion_receipt_invalid"
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.parametrize("field,value", (
    ("request_id", "token=do-not-leak"), ("dataset_id", "s3://bucket/other"),
    ("version_ids", ("version@other",)),
))
def test_request_rejects_credential_and_cross_scope_shaped_identities(field, value):
    values = {"request_id": "request-1", "tenant_id": "tenant-delete", "env": "sim",
              "dataset_id": "dataset-1", "version_ids": ("version-1",)}
    values[field] = value
    with pytest.raises(ValueError, match="identity") as error:
        DatasetDeletionEligibilityRequest(**values)
    assert "do-not-leak" not in str(error.value)
