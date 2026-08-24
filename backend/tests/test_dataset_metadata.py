"""3E0 metadata Diff/Export authority tests (isolated SQLite)."""

from datetime import datetime

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.intelligence.dataset.factory import DatasetFactory, DatasetRepository, RawSample
from agent.intelligence.dataset.metadata import (
    DatasetMetadataAuthorizationError, DatasetMetadataError,
    DatasetMetadataExportError, DatasetMetadataScopeError,
    DatasetMetadataService,
)
from app.domain.dataset_models import Dataset, DatasetVersion, Sample, Split


def _dataset(**changes):
    values = dict(
        tenant_id="tenant-1", name="commerce", dataset_type="sft",
        description="metadata only", status="approved",
        policy={"consent": "shared_models", "nested": {
            "accessToken": "policy-secret", "clientSecret": "client-secret",
        }, "notes": (
            "token=inline-secret password: inline-pass "
            "Authorization: Bearer inline-bearer"),
        }, retention="90d",
        created_by="owner-1")
    values.update(changes)
    return Dataset(**values)


def _version(dataset_id, *, version, env="sim", **changes):
    values = dict(
        dataset_id=dataset_id, tenant_id="tenant-1", version=version, env=env,
        manifest_uri=(
            f"https://cdn.example.com/commerce/{version}.json"
            f"?token=manifest-secret&X-Amz-Signature=signature-secret&keep=1"),
        manifest_hash=f"manifest-{version}", sample_count=1,
        quality_score=0.8, status="frozen", is_frozen=True,
        policy_snapshot={"consent": "shared_models"},
        lineage={"parent": "dataset-source", "version": version,
                 "Authorization": "Bearer lineage-secret"},
        created_by="owner-1", approved_by="reviewer-1",
        approved_at=datetime(2026, 8, 24), approval_reason="reviewed",
        proposal_ref=f"proposal-{version}", frozen_at=datetime(2026, 8, 24))
    values.update(changes)
    return DatasetVersion(**values)


def _split(version_id, name, count):
    return Split(
        dataset_version_id=version_id, tenant_id="tenant-1", env="sim",
        name=name, sample_count=count,
        manifest_uri=f"s3://datasets/splits/{version_id}/{name}.json")


def _sample(sample_id, version_id, split_id, *, source="trajectory", **changes):
    values = dict(
        sample_id=sample_id, tenant_id="tenant-1", source=source,
        consent_scope="shared_models", trajectory_id=f"trajectory-{sample_id}",
        dataset_id="DATASET", dataset_version_id=version_id, split_id=split_id,
        env="sim", privacy_class="internal", redaction_version="pii-v1",
        label_source="human", quality_score=0.8,
        created_at=datetime(2026, 8, 24), retention="90d",
        content_uri=(f"https://cdn.example.com/{sample_id}.json"
                     f"?accessToken=sample-secret&keep=ok"),
        content_hash=f"hash-{sample_id}",
        metadata_json={"payload": "must-not-export", "secret_ref": "vault://no"})
    values.update(changes)
    return Sample(**values)


async def _seed(db_session):
    dataset = _dataset()
    db_session.add(dataset)
    await db_session.flush()
    first = _version(dataset.id, version=1)
    second = _version(
        dataset.id, version=2, sample_count=2, quality_score=0.9,
        manifest_hash="manifest-2",
        policy_snapshot={"consent": "tenant_only"},
        lineage={"parent": "dataset-source-v2", "version": 2})
    db_session.add_all([first, second])
    await db_session.flush()
    first_train = _split(first.id, "train", 1)
    second_train = _split(second.id, "train", 1)
    second_eval = _split(second.id, "eval", 1)
    db_session.add_all([first_train, second_train, second_eval])
    await db_session.flush()
    db_session.add_all([
        _sample("s1", first.id, first_train.id, dataset_id=dataset.id),
        _sample("s2", second.id, second_train.id, dataset_id=dataset.id),
        _sample("s3", second.id, second_eval.id, dataset_id=dataset.id,
                source="human_preference"),
    ])
    await db_session.commit()
    return dataset, first, second


async def test_read_is_scoped_and_contains_governance_metadata_not_payload(db_session):
    dataset, _first, _second = await _seed(db_session)
    service = DatasetMetadataService(db_session)
    view = await service.read(
        dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim")
    assert view.version["status"] == "frozen"
    assert view.version["policy_snapshot"]["consent"] == "shared_models"
    assert view.dataset["policy"]["nested"]["accessToken"] == "[REDACTED]"
    assert view.dataset["policy"]["nested"]["clientSecret"] == "[REDACTED]"
    assert view.version["lineage"]["Authorization"] == "[REDACTED]"
    assert view.splits[0]["name"] == "train"
    assert view.splits[0]["manifest_uri"] == (
        f"s3://datasets/splits/{view.splits[0]['dataset_version_id']}/train.json")
    assert view.samples[0]["redaction_version"] == "pii-v1"
    rendered = str(view.as_dict())
    assert "metadata_json" not in rendered
    assert "must-not-export" not in rendered
    assert "vault://no" not in rendered
    assert "manifest-secret" not in rendered
    assert "signature-secret" not in rendered
    assert "sample-secret" not in rendered
    assert "keep=1" in rendered and "keep=ok" in rendered
    with pytest.raises(DatasetMetadataScopeError):
        await service.read(dataset_id=dataset.id, version=1,
                           tenant_id="tenant-2", env="sim")
    with pytest.raises(DatasetMetadataScopeError):
        await service.read(dataset_id=dataset.id, version=1,
                           tenant_id="tenant-1", env="prod")


@pytest.mark.parametrize("dataset_id,version", [
    ("", 1), ("   ", 1), ("dataset-ignored", True), ("dataset-ignored", 0),
])
async def test_read_rejects_empty_dataset_or_non_positive_exact_integer_version(
        db_session, dataset_id, version):
    dataset, _first, _second = await _seed(db_session)
    service = DatasetMetadataService(db_session)
    with pytest.raises(DatasetMetadataScopeError):
        await service.read(
            dataset_id=dataset.id if dataset_id == "dataset-ignored" else dataset_id,
            version=version,
                           tenant_id="tenant-1", env="sim")


@pytest.mark.parametrize("wrong_child", [
    "split_tenant", "sample_dataset", "sample_tenant", "sample_env",
])
async def test_read_rejects_out_of_scope_children_instead_of_hiding_them(
        db_session, wrong_child):
    dataset, first, _second = await _seed(db_session)
    if wrong_child == "split_tenant":
        db_session.add(Split(
            dataset_version_id=first.id, tenant_id="tenant-other", env="sim",
            name="eval", sample_count=0, manifest_uri="s3://datasets/rogue/eval.json"))
    else:
        split = (await db_session.scalars(select(Split).where(
            Split.dataset_version_id == first.id))).all()[0]
        changes = {
            "sample_dataset": {"dataset_id": "dataset-other"},
            "sample_tenant": {"tenant_id": "tenant-other"},
            "sample_env": {"env": "prod"},
        }[wrong_child]
        db_session.add(_sample(
            f"rogue-{wrong_child}", first.id, split.id,
            **{"dataset_id": dataset.id, **changes}))
    await db_session.commit()

    with pytest.raises(DatasetMetadataScopeError, match="child scope"):
        await DatasetMetadataService(db_session).read(
            dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim")


async def test_read_exposes_synthetic_generation_time_without_prompt_or_metadata(
        db_session):
    dataset, first, _second = await _seed(db_session)
    split = (await db_session.scalars(select(Split).where(
        Split.dataset_version_id == first.id))).all()[0]
    generated_at = datetime(2026, 8, 25, 9, 30)
    db_session.add(_sample(
        "synthetic-1", first.id, split.id, dataset_id=dataset.id,
        source="synthetic", generator_model="generator-v1",
        generator_version="build-7", generation_prompt="raw prompt must not export",
        generation_time=generated_at,
        metadata_json={"payload": "never export", "token": "never export"}))
    await db_session.commit()

    view = await DatasetMetadataService(db_session).read(
        dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim")
    synthetic = next(sample for sample in view.samples
                     if sample["sample_id"] == "synthetic-1")
    assert (synthetic["generator_model"], synthetic["generator_version"],
            synthetic["generation_time"]) == (
                "generator-v1", "build-7", generated_at.isoformat())
    rendered = str(view.as_dict())
    assert "generation_prompt" not in rendered
    assert "raw prompt must not export" not in rendered
    assert "metadata_json" not in rendered
    assert "never export" not in rendered


async def test_diff_is_deterministic_and_summarizes_all_governance_dimensions(
        db_session):
    dataset, _first, _second = await _seed(db_session)
    service = DatasetMetadataService(db_session)
    first = await service.diff(
        dataset_id=dataset.id, from_version=1, to_version=2,
        tenant_id="tenant-1", env="sim")
    second = await service.diff(
        dataset_id=dataset.id, from_version=1, to_version=2,
        tenant_id="tenant-1", env="sim")
    assert first.as_dict() == second.as_dict()
    summary = first.summary
    assert set(summary) == {
        "manifest", "sample", "split", "quality", "policy",
        "retention", "lineage",
    }
    assert summary["sample"]["added"] == ["s2", "s3"]
    assert summary["sample"]["removed"] == ["s1"]
    assert summary["split"]["added"] == ["eval"]
    assert summary["quality"]["after_score"] == 0.9
    assert summary["policy"]["changed"] is True
    assert summary["lineage"]["changed"] is True
    rendered = str(first.as_dict())
    for secret in ("policy-secret", "client-secret", "lineage-secret",
                   "manifest-secret", "signature-secret", "sample-secret"):
        assert secret not in rendered


async def test_export_requires_frozen_version_and_explicit_scoped_authority(
        db_session):
    dataset, first, _second = await _seed(db_session)
    captured = []

    def authorize(request):
        captured.append(request)
        return request.tenant_id == "tenant-1" and request.env == "sim" \
            and request.dataset_id == dataset.id and request.version == 1 \
            and request.actor_id == "reviewer-1"

    service = DatasetMetadataService(db_session, export_authorizer=authorize)
    first_export = await service.export(
        dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim",
        actor_id="reviewer-1")
    second_export = await service.export(
        dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim",
        actor_id="reviewer-1")
    assert first_export.as_dict() == second_export.as_dict()
    assert first_export.checksum_algorithm == "sha256"
    assert len(first_export.checksum) == 64
    assert len(captured) == 2
    rendered = str(first_export.as_dict())
    assert "metadata_json" not in rendered
    assert "must-not-export" not in rendered
    assert "vault://no" not in rendered
    assert "policy-secret" not in rendered
    assert "inline-secret" not in rendered
    assert "inline-pass" not in rendered
    assert "inline-bearer" not in rendered
    assert "lineage-secret" not in rendered
    assert "manifest-secret" not in rendered
    assert "signature-secret" not in rendered
    assert "sample-secret" not in rendered
    assert "keep=1" in rendered and "keep=ok" in rendered

    # A draft can never be exported, even when an injected authority returns
    # True: authorization does not bypass the freeze boundary.
    draft = _version(dataset.id, version=3, status="draft", is_frozen=False,
                     sample_count=0)
    db_session.add(draft)
    await db_session.commit()
    with pytest.raises(DatasetMetadataExportError, match="frozen"):
        await service.export(dataset_id=dataset.id, version=3,
                             tenant_id="tenant-1", env="sim", actor_id="reviewer-1")


async def test_export_without_authority_or_with_wrong_authority_fails_closed(db_session):
    dataset, _first, _second = await _seed(db_session)
    with pytest.raises(DatasetMetadataAuthorizationError, match="authority"):
        await DatasetMetadataService(db_session).export(
            dataset_id=dataset.id, version=1, tenant_id="tenant-1", env="sim",
            actor_id="reviewer-1")
    service = DatasetMetadataService(db_session, export_authorizer=lambda _request: False)
    with pytest.raises(DatasetMetadataAuthorizationError, match="authorized"):
        await service.export(dataset_id=dataset.id, version=1,
                             tenant_id="tenant-1", env="sim", actor_id="reviewer-1")


async def test_factory_registry_freeze_metadata_read_and_export_are_governed(
        db_engine):
    sessions = async_sessionmaker(db_engine, expire_on_commit=False)
    raw_payload_secret = "factory-token-must-not-leak"
    result = await DatasetFactory().build(
        tenant_id="tenant-factory-metadata", env="sim",
        dataset_name="factory-metadata", dataset_type="sft", samples=[RawSample(
            sample_id="factory-sample-1", tenant_id="tenant-factory-metadata",
            env="sim", source="trajectory", consent_scope="shared_models",
            payload={"intent": "refund", "email": "alice@example.test",
                     "token": raw_payload_secret},
            pii_types=("email",), trajectory_id="trajectory-factory-1",
            quality_score=0.91, label_source="human", retention="90d",
            created_at=datetime(2026, 8, 24),
        )])
    manifest_uri = "s3://datasets/tenant-factory-metadata/sim/factory-metadata/v1/manifest.json"

    async with sessions() as session:
        draft = await DatasetRepository(session).persist_factory_result(
            tenant_id="tenant-factory-metadata", env="sim",
            dataset_name="factory-metadata", dataset_type="sft", version=1,
            manifest_uri=manifest_uri, result=result)
        assert (draft.status, draft.is_frozen, draft.manifest_hash) == (
            "draft", False, result.manifest_hash)

    draft_authorizer_calls = []
    async with sessions() as session:
        repository = DatasetRepository(session)
        draft_service = DatasetMetadataService(
            session, export_authorizer=lambda request: draft_authorizer_calls.append(request) or True)
        with pytest.raises(DatasetMetadataExportError, match="frozen"):
            await draft_service.export(
                dataset_id=draft.dataset_id, version=1,
                tenant_id="tenant-factory-metadata", env="sim",
                actor_id="reviewer-factory")
        assert draft_authorizer_calls == []
        approved = await repository.approve_version(
            draft.id, approved_by="reviewer-factory", reason="governance reviewed",
            proposal_ref="proposal-factory-metadata")
        frozen = await repository.freeze_version(approved.id)
        assert (frozen.status, frozen.is_frozen) == ("frozen", True)
        await session.commit()

    authorization_calls = []

    def authorize(request):
        authorization_calls.append(request)
        return (request.tenant_id, request.env, request.dataset_id,
                request.version, request.actor_id) == (
                    "tenant-factory-metadata", "sim", draft.dataset_id,
                    1, "reviewer-factory")

    async with sessions() as session:
        service = DatasetMetadataService(session, export_authorizer=authorize)
        first_view = await service.read(
            dataset_id=draft.dataset_id, version=1,
            tenant_id="tenant-factory-metadata", env="sim")
        second_view = await service.read(
            dataset_id=draft.dataset_id, version=1,
            tenant_id="tenant-factory-metadata", env="sim")
        first_export = await service.export(
            dataset_id=draft.dataset_id, version=1,
            tenant_id="tenant-factory-metadata", env="sim",
            actor_id="reviewer-factory")
        second_export = await service.export(
            dataset_id=draft.dataset_id, version=1,
            tenant_id="tenant-factory-metadata", env="sim",
            actor_id="reviewer-factory")

    # The four transactional registry tables are projected deterministically.
    assert first_view.as_dict() == second_view.as_dict()
    assert first_view.dataset["name"] == "factory-metadata"
    assert first_view.dataset["created_by"] == "dataset-factory"
    assert (first_view.version["status"], first_view.version["is_frozen"],
            first_view.version["manifest_hash"]) == ("frozen", True, result.manifest_hash)
    assert first_view.version["lineage"]["factory_manifest_hash"] == result.manifest_hash
    assert first_view.version["lineage"]["training_eligible"] is True
    assert [(split["name"], split["sample_count"], split["manifest_uri"])
            for split in first_view.splits] == [("train", 1, manifest_uri)]
    assert [(sample["sample_id"], sample["consent_scope"],
             sample["privacy_class"], sample["redaction_version"],
             sample["label_source"], sample["retention"], sample["content_hash"])
            for sample in first_view.samples] == [(
                "factory-sample-1", "shared_models",
                result.samples[0].privacy_class, "pii-v1",
                "human", "90d", result.samples[0].content_hash)]
    assert first_export.as_dict() == second_export.as_dict()
    assert first_export.manifest == first_view.as_dict()
    assert len(authorization_calls) == 2
    rendered = str(first_export.as_dict())
    assert "metadata_json" not in rendered
    assert "alice@example.test" not in rendered
    assert raw_payload_secret not in rendered


async def test_diff_rejects_same_version_and_cross_scope(db_session):
    dataset, _first, _second = await _seed(db_session)
    service = DatasetMetadataService(db_session)
    with pytest.raises(DatasetMetadataError, match="different versions"):
        await service.diff(dataset_id=dataset.id, from_version=1, to_version=1,
                           tenant_id="tenant-1", env="sim")
    with pytest.raises(DatasetMetadataScopeError):
        await service.diff(dataset_id=dataset.id, from_version=1, to_version=2,
                           tenant_id="tenant-2", env="sim")
