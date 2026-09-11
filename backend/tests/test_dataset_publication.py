"""3E FactoryResult -> frozen Registry -> Parquet publication contract."""
from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timezone

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.dataset_deletion_governance_models import DatasetPublishedObjectInventory
from thor.domain.dataset_publication_request_models import DatasetPublicationRequestRecord
from thor.domain.dataset_models import Dataset, DatasetVersion, Sample, Split
from thor.intelligence.dataset.factory import DatasetFactory, RawSample
from thor.intelligence.dataset.parquet import (
    GovernedParquetPublisher, ParquetAuthorizationReceipt, SampleContentResolver,
)
from thor.intelligence.dataset.publication import (
    DatasetBuildPublicationError, DatasetBuildPublicationRequest,
    DatasetBuildPublicationService,
)

_NOW = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)


class _Store:
    def __init__(self):
        self.objects = {}
        self.puts = []

    async def put(self, key, body, *, mime, bucket):
        self.puts.append((bucket, key, body, mime))
        self.objects[(bucket, key)] = body

    async def get(self, key, *, bucket):
        return self.objects[(bucket, key)]


class _Resolver(SampleContentResolver):
    def __init__(self, payloads):
        self.payloads = payloads

    async def resolve(self, sample, *, tenant_id, env):
        return self.payloads[sample.sample_id]


def test_publication_request_migration_is_reachable_and_platform_owned():
    from pathlib import Path

    from alembic.config import Config
    from alembic.script import ScriptDirectory
    from thor_platform.db_bindings import PLATFORM, TABLE_DB

    backend = Path(__file__).resolve().parents[2] / "thor"
    config = Config(str(backend / "alembic.ini"))
    config.set_main_option("script_location", str(backend / "alembic"))
    scripts = ScriptDirectory.from_config(config)
    heads = scripts.get_heads()
    assert len(heads) == 1
    lineage = {revision.revision for revision in
               scripts.iterate_revisions(heads[0], "base")}
    assert "0152" in lineage
    assert TABLE_DB["dataset_publication_requests"] == PLATFORM


async def _seed(session, *, with_split=True, mode="shared_training", dataset_type="sft",
                consent_scope="shared_models"):
    raw = (
        RawSample(sample_id="pub-a", tenant_id="tenant-publication", env="sim",
                  source="trajectory", consent_scope=consent_scope,
                  payload={"input": "a", "email": "a@example.test"}, pii_types=("email",),
                  trajectory_id="traj-a", quality_score=0.9, label_source="human",
                  retention="90d", created_at=_NOW),
        RawSample(sample_id="pub-b", tenant_id="tenant-publication", env="sim",
                  source="trajectory", consent_scope=consent_scope,
                  payload={"input": "b"}, trajectory_id="traj-b", quality_score=0.8,
                  label_source="human", retention="90d", created_at=_NOW),
    )
    factory = await DatasetFactory().build(
        tenant_id="tenant-publication", env="sim", dataset_name="publication-sft",
        dataset_type=dataset_type, mode=mode, samples=raw)
    dataset = Dataset(tenant_id="tenant-publication", name="publication-sft", dataset_type=dataset_type,
                      status="approved", policy={"consent": consent_scope}, retention="90d")
    session.add(dataset)
    await session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id=dataset.tenant_id, env="sim", version=1,
        manifest_uri="s3://metadata-manifests/publication-v1.json", manifest_hash=factory.manifest_hash,
        sample_count=len(factory.samples), quality_score=0.8, status="frozen", is_frozen=True,
        policy_snapshot={}, lineage={}, approved_by="reviewer", approved_at=_NOW.replace(tzinfo=None),
        approval_reason="approved", proposal_ref="proposal-publication",
        frozen_at=_NOW.replace(tzinfo=None))
    session.add(version)
    await session.flush()
    split = None
    if with_split:
        split = Split(dataset_version_id=version.id, tenant_id=dataset.tenant_id, env="sim",
                      name="train", sample_count=len(factory.samples), manifest_uri="")
        session.add(split)
        await session.flush()
    for prepared in factory.samples:
        session.add(Sample(
            sample_id=prepared.sample_id, tenant_id=dataset.tenant_id, source=prepared.source,
            consent_scope=prepared.consent_scope, trajectory_id=prepared.trajectory_id,
            dataset_id=dataset.id, dataset_version_id=version.id, split_id=split.id if split else "missing",
            env="sim", privacy_class=prepared.privacy_class,
            redaction_version=prepared.redaction_version, label_source=prepared.label_source,
            quality_score=prepared.quality_score, created_at=prepared.created_at.replace(tzinfo=None),
            retention=prepared.retention, content_hash=prepared.content_hash,
            metadata_json={"evaluation_status": prepared.evaluation_status}))
    await session.flush()
    return dataset, version, factory


def _service(session, factory, store):
    publisher = GovernedParquetPublisher(
        session, storage=store, bucket="map-datasets", bucket_ensurer=lambda _bucket: None,
        authorizer=lambda request: ParquetAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version=request.version, actor_id=request.actor_id,
            object_key=request.object_key, row_count=request.row_count, content_hash=request.content_hash,
            operation=request.operation, allowed=True, authority="dataset-policy",
            authority_version="v1", authorized_at="2026-08-25T12:00:00+00:00"),
        content_resolver=_Resolver({item.sample_id: item.payload for item in factory.samples}))
    return DatasetBuildPublicationService(session, publisher=publisher, clock=lambda: _NOW)


def _request(dataset, factory, **changes):
    values = {"request_id": "publication-request-1", "tenant_id": dataset.tenant_id,
              "env": "sim", "dataset_id": dataset.id, "version": 1,
              "actor_id": "reviewer", "factory_result": factory}
    values.update(changes)
    return DatasetBuildPublicationRequest(**values)


@pytest.mark.asyncio
async def test_real_factory_result_frozen_registry_and_inventory_complete_one_receipt(db_session):
    dataset, version, factory = await _seed(db_session)
    store = _Store()
    service = _service(db_session, factory, store)
    request = _request(dataset, factory)

    first = await service.publish(request)
    second = await service.publish(request)

    assert first == second and first.completed is True
    assert first.dataset_version_id == version.id and first.manifest_hash == factory.manifest_hash
    assert first.training_eligible is True
    assert first.object_key == f"datasets/{dataset.tenant_id}/sim/{dataset.id}/v1.parquet"
    assert first.published_at == "2026-08-25T12:00:00+00:00"
    assert len(store.puts) == 1
    inventory = await db_session.scalar(select(DatasetPublishedObjectInventory).where(
        DatasetPublishedObjectInventory.dataset_version_id == version.id))
    assert inventory is not None and inventory.content_sha256 == first.content_sha256
    durable = await db_session.get(DatasetPublicationRequestRecord, request.request_id)
    assert durable is not None and durable.receipt_json is not None
    assert "a@example.test" not in durable.receipt_json and "email" not in durable.receipt_json


@pytest.mark.asyncio
async def test_forged_factory_result_or_same_request_mutation_fails_before_second_publish(db_session):
    dataset, _version, factory = await _seed(db_session)
    store = _Store()
    service = _service(db_session, factory, store)
    with pytest.raises(DatasetBuildPublicationError, match="registry identity"):
        await service.publish(_request(dataset, replace(factory, manifest_hash="a" * 64)))
    with pytest.raises(DatasetBuildPublicationError, match="factory result is invalid"):
        await service.publish(_request(dataset, replace(factory, manifests={})))
    assert store.puts == []

    receipt = await service.publish(_request(dataset, factory))
    with pytest.raises(DatasetBuildPublicationError, match="conflicts"):
        await service.publish(_request(dataset, factory, actor_id="other-reviewer"))
    assert receipt.completed is True and len(store.puts) == 1


@pytest.mark.asyncio
async def test_completed_request_replays_across_new_service_and_session_without_publisher(
        db_session, db_engine):
    """The request record, rather than one service's RAM, owns replay."""
    dataset, _version, factory = await _seed(db_session)
    store = _Store()
    request = _request(dataset, factory)
    first = await _service(db_session, factory, store).publish(request)
    await db_session.commit()

    class _NeverPublish:
        def __init__(self):
            self.calls = 0

        async def publish(self, **_kwargs):
            self.calls += 1
            raise AssertionError("durable replay must not invoke publisher")

    publisher = _NeverPublish()
    factory_session = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory_session() as replay_session:
        replay = DatasetBuildPublicationService(
            replay_session, publisher=publisher, clock=lambda: _NOW)
        assert await replay.publish(request) == first
        with pytest.raises(DatasetBuildPublicationError, match="conflicts"):
            await replay.publish(_request(dataset, factory, actor_id="other-reviewer"))
    assert publisher.calls == 0


@pytest.mark.asyncio
async def test_failed_publication_is_durable_partial_and_can_retry(db_session):
    dataset, _version, factory = await _seed(db_session)
    store = _Store()
    service = _service(db_session, factory, store)
    actual = service.publisher

    class _FailOnce:
        def __init__(self):
            self.calls = 0

        async def publish(self, **kwargs):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("publisher unavailable")
            return await actual.publish(**kwargs)

    flaky = _FailOnce()
    service.publisher = flaky
    request = _request(dataset, factory)
    with pytest.raises(DatasetBuildPublicationError, match="publication failed"):
        await service.publish(request)
    record = await db_session.get(DatasetPublicationRequestRecord, request.request_id)
    assert record is not None
    assert record.status == "partial" and record.receipt_json is None and record.completed_at is None

    receipt = await service.publish(request)
    assert receipt.completed is True and flaky.calls == 2 and len(store.puts) == 1


@pytest.mark.asyncio
async def test_completed_durable_receipt_requires_exact_secret_free_schema(db_session):
    dataset, _version, factory = await _seed(db_session)
    store = _Store()
    service = _service(db_session, factory, store)
    receipt = await service.publish(_request(dataset, factory))
    record = await db_session.get(DatasetPublicationRequestRecord, receipt.request_id)
    assert record is not None
    pristine = receipt.as_dict()

    mutations = (
        {"extra_secret": "token=not-storable"},
        {"tenant_id": "other-tenant"},
        {"request_fingerprint": "z" * 64},
        {"dataset_version_id": "forged-version"},
        {"content_sha256": "a" * 64},
        {"training_eligible": 1},
        {"published_at": "not-an-aware-time"},
    )
    for mutation in mutations:
        payload = {**pristine, **mutation}
        record.receipt_json = json.dumps(payload, sort_keys=True)
        await db_session.flush()
        with pytest.raises(DatasetBuildPublicationError, match="durable receipt is invalid"):
            await service.publish(_request(dataset, factory))
    record.receipt_json = json.dumps(pristine, sort_keys=True)
    await db_session.flush()


@pytest.mark.asyncio
async def test_request_id_unique_constraint_is_enforced_by_sqlite(db_session):
    dataset, _version, factory = await _seed(db_session)
    request = _request(dataset, factory)
    fingerprint = DatasetBuildPublicationService._factory_fingerprint(request)
    db_session.add(DatasetPublicationRequestRecord(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        dataset_id=request.dataset_id, version=request.version, actor_id=request.actor_id,
        fingerprint=fingerprint, status="partial"))
    await db_session.flush()
    with pytest.raises(IntegrityError):
        async with db_session.begin_nested():
            db_session.add(DatasetPublicationRequestRecord(
                request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
                dataset_id=request.dataset_id, version=request.version, actor_id=request.actor_id,
                fingerprint=fingerprint, status="partial"))
            await db_session.flush()
    assert await db_session.get(DatasetPublicationRequestRecord, request.request_id) is not None


@pytest.mark.asyncio
async def test_incomplete_split_metadata_fails_closed_before_storage_write(db_session):
    dataset, _version, factory = await _seed(db_session, with_split=False)
    store = _Store()
    with pytest.raises(DatasetBuildPublicationError, match="splits are incomplete"):
        await _service(db_session, factory, store).publish(_request(dataset, factory))
    assert store.puts == []


@pytest.mark.asyncio
async def test_analysis_factory_result_publishes_but_receipt_remains_not_training_eligible(db_session):
    dataset, _version, factory = await _seed(
        db_session, mode="analysis", dataset_type="evaluation", consent_scope="absent")
    store = _Store()
    receipt = await _service(db_session, factory, store).publish(_request(dataset, factory))
    assert factory.training_eligible is False
    assert receipt.completed is True and receipt.training_eligible is False
    assert len(store.puts) == 1


@pytest.mark.asyncio
async def test_factory_evaluation_status_must_match_persisted_sample_metadata(db_session):
    dataset, version, factory = await _seed(db_session)
    row = await db_session.scalar(select(Sample).where(
        Sample.dataset_version_id == version.id, Sample.sample_id == factory.samples[0].sample_id))
    assert row is not None
    row.metadata_json = {"evaluation_status": "forged"}
    await db_session.flush()
    store = _Store()
    with pytest.raises(DatasetBuildPublicationError, match="samples are inconsistent"):
        await _service(db_session, factory, store).publish(_request(dataset, factory))
    assert store.puts == []


@pytest.mark.asyncio
async def test_put_then_inventory_failure_never_returns_completed_receipt(db_session):
    dataset, version, factory = await _seed(db_session)

    class _ConflictStore(_Store):
        async def put(self, key, body, *, mime, bucket):
            await super().put(key, body, mime=mime, bucket=bucket)
            db_session.add(DatasetPublishedObjectInventory(
                dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
                env="sim", version=1, bucket=bucket,
                object_key=f"datasets/{dataset.tenant_id}/sim/{dataset.id}/unexpected.parquet",
                content_sha256="b" * 64))

    store = _ConflictStore()
    with pytest.raises(DatasetBuildPublicationError, match="publication failed"):
        await _service(db_session, factory, store).publish(_request(dataset, factory))
    assert len(store.puts) == 1
