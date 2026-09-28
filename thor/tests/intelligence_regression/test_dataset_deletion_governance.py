"""3H5 persisted Dataset deletion-governance authority is read-only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.exc import IntegrityError

from thor.domain.dataset_deletion_governance_models import DatasetPublishedObjectInventory, DatasetVersionDeletionGovernance
from thor.domain.dataset_models import Dataset, DatasetVersion
from thor.core.db_bindings import PLATFORM, TABLE_DB
from thor.intelligence.dataset.deletion_eligibility import (
    DatasetDeletionEligibilityRequest, DatasetDeletionEligibilityService,
)
from thor.intelligence.dataset.deletion_governance import DatasetDeletionGovernanceAuthority
from thor.intelligence.dataset.parquet import (
    GovernedParquetPublisher,
    ParquetAuthorizationReceipt,
    SampleContentResolver,
)
from thor.tests.intelligence_regression.historical_migrations import (
    FROZEN_VERSIONS, frozen_script_directory,
)

_NOW = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)


class _Store:
    def __init__(self):
        self.objects = {}

    async def put(self, key, body, *, mime, bucket):
        self.objects[(bucket, key)] = body

    async def get(self, key, *, bucket):
        return self.objects[(bucket, key)]


class _EmptyResolver(SampleContentResolver):
    async def resolve(self, sample, *, tenant_id, env):  # pragma: no cover - empty version
        raise AssertionError("empty version must not resolve samples")


def test_0151_migration_isolated_from_stamped_0150(tmp_path, monkeypatch):
    db_path = tmp_path / "dataset-governance-0151.db"
    backend_root = Path(__file__).resolve().parents[3] / "thor"
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    config.set_main_option("version_locations", str(FROZEN_VERSIONS))
    scripts = frozen_script_directory()
    # Standard stamp/upgrade operations, with an AST-loaded historical graph:
    # only the actual frozen 0151 DDL is imported/executed, not Commerce ORM.
    monkeypatch.setattr(ScriptDirectory, "from_config", lambda _config: scripts)
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    command.stamp(config, "0150")
    command.upgrade(config, "0151")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        inspector = inspect(engine)
        assert {"dataset_version_deletion_governance", "dataset_published_object_inventory"} <= set(
            inspector.get_table_names())
        unique = {item["name"] for item in inspector.get_unique_constraints(
            "dataset_published_object_inventory")}
        assert "uq_dataset_published_object_inventory_version" in unique
    finally:
        engine.dispose()


async def _seed(session, *, legal_hold=False, references_clear=True,
                retention_until=None, inventory=True):
    dataset = Dataset(tenant_id="tenant-governance", name=f"governance-{legal_hold}-{inventory}",
                      dataset_type="sft", status="approved", retention="free-text-is-not-authority")
    session.add(dataset)
    await session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id=dataset.tenant_id, env="sim", version=1,
        manifest_uri="s3://metadata-manifests/registry-v1.json",
        manifest_hash="m" * 64, sample_count=0, quality_score=0, status="frozen", is_frozen=True,
        policy_snapshot={}, lineage={}, approved_by="owner", approval_reason="approved",
        proposal_ref="proposal", frozen_at=_NOW.replace(tzinfo=None))
    session.add(version)
    await session.flush()
    session.add(DatasetVersionDeletionGovernance(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=1, legal_hold=legal_hold,
        retention_until=retention_until or (_NOW - timedelta(days=1)),
        references_clear=references_clear, authority="governance-registry", authority_version="v1",
        assessed_at=_NOW.replace(tzinfo=None)))
    await session.flush()
    return dataset, version


async def _publish_inventory(session, dataset, version):
    store = _Store()

    def authorize(request):
        return ParquetAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id,
            env=request.env, dataset_id=request.dataset_id,
            version=request.version, actor_id=request.actor_id,
            object_key=request.object_key, row_count=request.row_count,
            content_hash=request.content_hash, operation=request.operation,
            allowed=True, authority="deletion-governance-test",
            authority_version="v1", authorized_at=_NOW.isoformat())

    publisher = GovernedParquetPublisher(
        session, storage=store, bucket="map-datasets", bucket_ensurer=lambda _bucket: None,
        authorizer=authorize, content_resolver=_EmptyResolver())
    result = await publisher.publish(tenant_id=dataset.tenant_id, env="sim",
                                     dataset_id=dataset.id, version=version.version, actor_id="reviewer")
    inventory = await session.scalar(select(DatasetPublishedObjectInventory).where(
        DatasetPublishedObjectInventory.dataset_version_id == version.id))
    assert inventory is not None
    assert (inventory.bucket, inventory.object_key, inventory.content_sha256) == (
        result.bucket, result.object_key, result.content_hash)
    return result


async def _add_frozen_version(session, dataset, *, number: int, authority: str,
                              assessed_at: datetime):
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id=dataset.tenant_id, env="sim", version=number,
        manifest_uri=f"s3://metadata-manifests/registry-v{number}.json", manifest_hash="m" * 64,
        sample_count=0, quality_score=0, status="frozen", is_frozen=True,
        policy_snapshot={}, lineage={}, approved_by="owner", approval_reason="approved",
        proposal_ref=f"proposal-{number}", frozen_at=assessed_at.replace(tzinfo=None))
    session.add(version)
    await session.flush()
    session.add(DatasetVersionDeletionGovernance(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=number, legal_hold=False, retention_until=_NOW - timedelta(days=1),
        references_clear=True, authority=authority, authority_version="v1", assessed_at=assessed_at))
    await session.flush()
    await _publish_inventory(session, dataset, version)
    return version


def _request(dataset, version, **changes):
    values = {"request_id": "governance-request", "tenant_id": dataset.tenant_id,
              "env": "sim", "dataset_id": dataset.id, "version_ids": (version.id,)}
    values.update(changes)
    return DatasetDeletionEligibilityRequest(**values)


@pytest.mark.asyncio
async def test_persisted_governance_and_exact_inventory_make_replayable_read_only_receipt(db_session):
    dataset, version = await _seed(db_session)
    await _publish_inventory(db_session, dataset, version)
    request = _request(dataset, version)
    authority = DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW)
    service = DatasetDeletionEligibilityService(db_session, authority)
    first = await service.assess(request)
    second = await service.assess(request)
    assert first.as_dict() == second.as_dict()
    assert first.eligible is True
    assert first.metadata_deleted is False and first.objects_deleted is False
    assert first.receipt is not None and first.receipt.authority == "governance-registry"
    assert await db_session.scalar(select(DatasetVersion).where(DatasetVersion.id == version.id)) is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", (
    {"legal_hold": True},
    {"references_clear": False},
    {"retention_until": _NOW + timedelta(seconds=1)},
))
async def test_hold_reference_or_active_retention_fail_closed(db_session, changes):
    dataset, version = await _seed(db_session, **changes)
    report = await DatasetDeletionEligibilityService(
        db_session, DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW),
    ).assess(_request(dataset, version))
    assert report.eligible is False and report.reason == "dataset_deletion_receipt_invalid"


@pytest.mark.asyncio
async def test_missing_or_extra_inventory_fails_closed_without_leaking_values(db_session):
    dataset, version = await _seed(db_session, inventory=False)
    authority = DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW)
    missing = await DatasetDeletionEligibilityService(db_session, authority).assess(_request(dataset, version))
    assert missing.eligible is False and missing.reason == "dataset_deletion_receipt_invalid"
    await _publish_inventory(db_session, dataset, version)
    db_session.add(DatasetPublishedObjectInventory(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=1, bucket="map-datasets",
        object_key=f"datasets/{dataset.tenant_id}/sim/{dataset.id}/unexpected.parquet", content_sha256="b" * 64))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_scope_and_persisted_governance_conflicts_cannot_replay(db_session):
    dataset, version = await _seed(db_session)
    authority = DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW)
    with pytest.raises(ValueError, match="scope"):
        await authority.assess_deletion(_request(dataset, version, tenant_id="tenant-other"))
    db_session.add(DatasetVersionDeletionGovernance(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=1, legal_hold=False, retention_until=_NOW,
        references_clear=True, authority="other", authority_version="v1", assessed_at=_NOW.replace(tzinfo=None)))
    with pytest.raises(IntegrityError):
        await db_session.flush()
    await db_session.rollback()


@pytest.mark.asyncio
async def test_multi_version_receipt_requires_one_authority_and_uses_latest_assessment(db_session):
    dataset, first = await _seed(db_session)
    await _publish_inventory(db_session, dataset, first)
    second = await _add_frozen_version(db_session, dataset, number=2,
                                       authority="governance-registry",
                                       assessed_at=_NOW + timedelta(hours=1))
    report = await DatasetDeletionEligibilityService(
        db_session, DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW + timedelta(days=2)),
    ).assess(_request(dataset, first, version_ids=(first.id, second.id)))
    assert report.eligible is True and report.receipt is not None
    assert report.receipt.assessed_at == "2026-08-25T13:00:00+00:00"

    third = await _add_frozen_version(db_session, dataset, number=3, authority="other-authority",
                                      assessed_at=_NOW + timedelta(hours=2))
    inconsistent = await DatasetDeletionEligibilityService(
        db_session, DatasetDeletionGovernanceAuthority(db_session, clock=lambda: _NOW + timedelta(days=2)),
    ).assess(_request(dataset, first, version_ids=(first.id, third.id)))
    assert inconsistent.eligible is False and inconsistent.reason == "dataset_deletion_receipt_invalid"


@pytest.mark.asyncio
async def test_inventory_rejects_credential_uri_and_wide_prefix_at_persistence_boundary(db_session):
    dataset, version = await _seed(db_session, inventory=False)
    with pytest.raises(ValueError) as error:
        DatasetPublishedObjectInventory(
            dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
            env="sim", version=1, bucket="access-key@bucket", object_key="/", content_sha256="c" * 64)
    assert "access-key" not in str(error.value)


def test_new_governance_tables_are_registered_to_platform_database():
    assert TABLE_DB["dataset_version_deletion_governance"] == PLATFORM
    assert TABLE_DB["dataset_published_object_inventory"] == PLATFORM
