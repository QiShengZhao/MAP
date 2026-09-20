"""3E0-1 Dataset Registry metadata and governance boundaries."""
from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from thor.domain.dataset_models import (DATASET_TYPES, Dataset, DatasetSample,
                                        DatasetSplit, DatasetVersion, Sample,
                                        Split)
from thor_platform.db_bindings import PLATFORM, TABLE_DB

def _dataset(**overrides):
    payload = dict(
        tenant_id="tenant-1", name="commerce-sft", dataset_type="sft",
        description="successful commerce trajectories", status="draft",
        policy={"consent": "shared_models"}, retention="90d",
        created_by="user-1")
    payload.update(overrides)
    return Dataset(**payload)


def _version(dataset_id="dataset-1", **overrides):
    payload = dict(
        dataset_id=dataset_id, tenant_id="tenant-1", version=1, env="sim",
        manifest_uri="s3://map-datasets/manifest.json",
        manifest_hash="a" * 64, sample_count=1, quality_score=0.9,
        status="draft", is_frozen=False, policy_snapshot={"consent": "none"},
        created_by="user-1")
    payload.update(overrides)
    return DatasetVersion(**payload)


def _sample(**overrides):
    payload = dict(
        sample_id="sample-1", tenant_id="tenant-1", source="trajectory",
        consent_scope="shared_models", trajectory_id="trajectory-1",
        dataset_id="dataset-1", dataset_version_id="version-1", env="sim",
        privacy_class="internal", redaction_version="pii-v1",
        label_source="outcome", quality_score=0.8,
        created_at=datetime(2026, 8, 23), retention="90d")
    payload.update(overrides)
    return Sample(**payload)


def test_registry_exports_four_tables_and_platform_ownership():
    assert DATASET_TYPES == {
        "sft", "preference", "tool_use", "planning", "agent_trajectory",
        "failure", "hard_example", "evaluation", "regression", "reward",
        "rag", "synthetic", "distillation",
    }
    assert DatasetSample is Sample
    assert DatasetSplit is Split
    for table in ("datasets", "dataset_versions", "dataset_splits",
                  "dataset_samples"):
        assert TABLE_DB[table] == PLATFORM


def test_models_expose_tenant_and_environment_boundaries():
    assert "tenant_id" in Dataset.__table__.columns
    assert "tenant_id" in DatasetVersion.__table__.columns
    assert "env" in DatasetVersion.__table__.columns
    assert "tenant_id" in Sample.__table__.columns
    assert "env" in Sample.__table__.columns
    assert any(
        index.name == "ix_dataset_versions_tenant_env"
        for index in DatasetVersion.__table__.indexes)


async def test_dataset_metadata_and_version_are_persistable(db_session):
    dataset = _dataset()
    db_session.add(dataset)
    await db_session.commit()
    version = _version(dataset_id=dataset.id)
    db_session.add(version)
    await db_session.commit()

    row = await db_session.scalar(select(Dataset).where(
        Dataset.tenant_id == "tenant-1", Dataset.name == "commerce-sft"))
    assert row is not None
    assert version.dataset_id == row.id
    assert version.version == 1


async def test_dataset_version_is_immutable_after_freeze(db_session):
    version = _version()
    db_session.add(version)
    await db_session.commit()
    version.is_frozen = True
    version.status = "frozen"
    await db_session.commit()

    version.sample_count = 99
    with pytest.raises(ValueError, match="frozen"):
        await db_session.commit()
    await db_session.rollback()


async def test_sample_requires_governance_fields_and_quality_range(db_session):
    db_session.add(_sample())
    await db_session.commit()

    db_session.add(_sample(sample_id="bad-quality", quality_score=1.1))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_synthetic_sample_requires_six_field_marker_set(db_session):
    db_session.add(_sample(sample_id="synthetic-missing", source="synthetic"))
    with pytest.raises(IntegrityError, match="synthetic"):
        await db_session.commit()
    await db_session.rollback()

    db_session.add(_sample(
        sample_id="synthetic-ok", source="synthetic",
        generator_model="teacher-v1", generator_version="1.0",
        generation_prompt="classify intent", generation_time=datetime(2026, 8, 23)))
    await db_session.commit()


async def test_dataset_scoped_uniqueness_prevents_duplicate_version(db_session):
    db_session.add(_version())
    await db_session.commit()
    db_session.add(_version(version=1))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()
