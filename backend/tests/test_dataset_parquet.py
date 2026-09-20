"""Governed DatasetVersion -> map-datasets Parquet publisher tests."""
from __future__ import annotations

import hashlib
import io
import json
from datetime import datetime

import pyarrow.parquet as pq
import pytest
from sqlalchemy import select

from thor.intelligence.dataset.parquet import (
    GovernedParquetPublisher,
    ObjectStorageSampleContentResolver,
    SampleContentResolver,
    _factory_canonical,
    _safe_value,
    ParquetAuthorizationError,
    ParquetAuthorizationReceipt,
    ParquetFrozenError,
    ParquetScopeError,
    ParquetSerializationError,
    ParquetStorageError,
)
from thor.domain.dataset_models import Dataset, DatasetVersion, Sample, Split
from thor.domain.dataset_deletion_governance_models import DatasetPublishedObjectInventory


class FakeObjectStore:
    def __init__(self):
        self.objects = {}
        self.puts = []

    async def put(self, key, data, *, mime, bucket):
        self.puts.append((bucket, key, data, mime))
        self.objects[(bucket, key)] = data

    async def get(self, key, *, bucket):
        return self.objects[(bucket, key)]


class MemoryContentResolver(SampleContentResolver):
    def __init__(self, payloads):
        self.payloads = payloads
        self.calls = []

    async def resolve(self, sample, *, tenant_id, env):
        self.calls.append(sample.sample_id)
        assert tenant_id == "tenant-1" and env == "sim"
        return self.payloads[sample.sample_id]


def _payload(sample_id):
    payload = {
        "sample": sample_id, "input": "redacted training input",
        "accessToken": "must-not-appear",
    }
    return payload


def _payload_hash(payload):
    safe = _safe_value(payload)
    return hashlib.sha256(_factory_canonical(safe)).hexdigest()


async def _seed(db_session, *, status="frozen", is_frozen=True, policy=None, sample_count=2):
    dataset = Dataset(
        tenant_id="tenant-1", name="commerce", dataset_type="sft",
        description="governed", status="approved",
        policy=policy or {"consent": "shared_models", "accessToken": "do-not-export"},
        retention="90d", created_by="owner")
    db_session.add(dataset)
    await db_session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id="tenant-1", version=1, env="sim",
        manifest_uri="s3://map-datasets/manifest.json", manifest_hash="m" * 64,
        sample_count=sample_count, quality_score=0.9, status=status, is_frozen=is_frozen,
        policy_snapshot={"consent": "shared_models"},
        lineage={"source": "trajectory", "Authorization": "Bearer hidden"},
        created_by="owner", approved_by="reviewer", approved_at=datetime(2026, 8, 24),
        approval_reason="checked", proposal_ref="proposal-1", frozen_at=datetime(2026, 8, 24))
    db_session.add(version)
    await db_session.flush()
    train = Split(dataset_version_id=version.id, tenant_id="tenant-1", env="sim",
                  name="train", sample_count=1, manifest_uri="s3://split/train")
    evaluation = Split(dataset_version_id=version.id, tenant_id="tenant-1", env="sim",
                       name="eval", sample_count=1, manifest_uri="s3://split/eval")
    db_session.add_all([train, evaluation])
    await db_session.flush()
    db_session.add_all([
        Sample(sample_id="sample-a", tenant_id="tenant-1", source="trajectory",
               consent_scope="shared_models", trajectory_id="traj-a", dataset_id=dataset.id,
               dataset_version_id=version.id, split_id=train.id, env="sim",
               privacy_class="internal", redaction_version="pii-v1", label_source="human",
               quality_score=0.8, created_at=datetime(2026, 8, 24), retention="90d",
               content_uri="s3://payload/a", content_hash=_payload_hash(_payload("sample-a")),
               metadata_json={"payload": "never-export", "secret_ref": "vault://x"}),
        Sample(sample_id="sample-b", tenant_id="tenant-1", source="human_preference",
               consent_scope="shared_models", trajectory_id="traj-b", dataset_id=dataset.id,
               dataset_version_id=version.id, split_id=evaluation.id, env="sim",
               privacy_class="internal", redaction_version="pii-v1", label_source="human",
               quality_score=0.9, created_at=datetime(2026, 8, 24), retention="90d",
               content_uri="s3://payload/b", content_hash=_payload_hash(_payload("sample-b")),
               metadata_json={"payload": "never-export"}),
    ])
    await db_session.commit()
    return dataset, version


def _publisher(db_session, store, granted=True, ensurer=None, payloads=None):
    seen = []

    def authorize(request):
        seen.append(request)
        return ParquetAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version=request.version, actor_id=request.actor_id,
            object_key=request.object_key, row_count=request.row_count, content_hash=request.content_hash,
            operation=request.operation, allowed=granted, authority="dataset-policy",
            authority_version="v1", authorized_at="2026-08-24T12:00:00+00:00")

    resolver = MemoryContentResolver(payloads or {
        "sample-a": _payload("sample-a"), "sample-b": _payload("sample-b")
    })
    publisher = GovernedParquetPublisher(
        db_session, storage=store, bucket="map-datasets",
        bucket_ensurer=ensurer or (lambda _bucket: None), authorizer=authorize,
        content_resolver=resolver)
    return publisher, seen, resolver


async def test_publish_reads_back_real_parquet_with_governance_columns(db_session):
    dataset, version = await _seed(db_session)
    store = FakeObjectStore()
    ensured = []
    publisher, seen, resolver = _publisher(db_session, store, ensurer=lambda bucket: ensured.append(bucket))

    result = await publisher.publish(
        tenant_id="tenant-1", env="sim", dataset_id=dataset.id, version=1, actor_id="reviewer")
    body = await store.get(result.object_key, bucket="map-datasets")
    table = pq.read_table(io.BytesIO(body))

    assert result.object_key == f"datasets/tenant-1/sim/{dataset.id}/v1.parquet"
    assert result.content_hash == hashlib.sha256(body).hexdigest()
    assert result.row_count == 2
    assert ensured == ["map-datasets"]
    assert [row["sample_id"] for row in table.to_pylist()] == ["sample-a", "sample-b"]
    assert {"tenant_id", "env", "consent_scope", "privacy_class", "redaction_version",
            "content_hash", "split", "version_lineage_json", "payload_json"}.issubset(table.column_names)
    payload_rows = [json.loads(row["payload_json"]) for row in table.to_pylist()]
    assert [row["sample"] for row in payload_rows] == ["sample-a", "sample-b"]
    assert all("must-not-appear" not in json.dumps(row) for row in payload_rows)
    assert "payload" not in table.column_names
    text = body.decode("latin1")
    assert "never-export" not in text
    assert "do-not-export" not in text
    assert "must-not-appear" not in text
    assert len(seen[0].content_hash) == 64
    assert result.source_content_hash == seen[0].content_hash
    assert result.authorization_request_id == seen[0].request_id
    assert seen[0].operation == "dataset.parquet.publish"
    assert "must-not-appear" not in repr(seen[0])
    assert resolver.calls == ["sample-a", "sample-b"]
    assert seen[0].tenant_id == "tenant-1" and seen[0].env == "sim"


async def test_repeated_publish_has_stable_key_bytes_and_hash(db_session):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    first = await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                                    version=1, actor_id="reviewer")
    first_body = store.objects[("map-datasets", first.object_key)]
    second = await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                                     version=1, actor_id="reviewer")
    second_body = store.objects[("map-datasets", second.object_key)]
    assert first.object_key == second.object_key
    assert first.content_hash == second.content_hash
    assert first_body == second_body
    # A replay with the same byte hash is idempotent: exact persisted inventory
    # prevents a second physical put for the same frozen version.
    assert len(store.puts) == 1
    inventory = await db_session.scalar(select(DatasetPublishedObjectInventory).where(
        DatasetPublishedObjectInventory.dataset_version_id == _version.id))
    assert inventory is not None
    assert (inventory.bucket, inventory.object_key, inventory.content_sha256) == (
        first.bucket, first.object_key, first.content_hash)


async def test_inventory_db_failure_after_put_never_returns_publish_complete(db_session):
    dataset, version = await _seed(db_session)

    class ConflictAfterPutStore(FakeObjectStore):
        async def put(self, key, data, *, mime, bucket):
            await super().put(key, data, mime=mime, bucket=bucket)
            db_session.add(DatasetPublishedObjectInventory(
                dataset_version_id=version.id, dataset_id=dataset.id, tenant_id="tenant-1",
                env="sim", version=1, bucket=bucket,
                object_key=f"datasets/tenant-1/sim/{dataset.id}/unexpected.parquet",
                content_sha256="b" * 64))

    store = ConflictAfterPutStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    with pytest.raises(ParquetStorageError, match="inventory recording failed"):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    # The physical put may now be an orphan, but the API returned no result and
    # no exact matching inventory authority was recorded.
    assert len(store.puts) == 1


async def test_tampered_object_fails_readback_before_inventory_receipt(db_session):
    dataset, version = await _seed(db_session)

    class TamperingStore(FakeObjectStore):
        async def put(self, key, data, *, mime, bucket):
            await super().put(key, data, mime=mime, bucket=bucket)
            self.objects[(bucket, key)] = data + b"tampered"

    store = TamperingStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    with pytest.raises(ParquetStorageError, match="readback failed"):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert len(store.puts) == 1
    assert await db_session.scalar(select(DatasetPublishedObjectInventory).where(
        DatasetPublishedObjectInventory.dataset_version_id == version.id)) is None


@pytest.mark.parametrize("kwargs", [
    {"tenant_id": "other-tenant", "env": "sim"},
    {"tenant_id": "tenant-1", "env": "prod"},
])
async def test_scope_mismatch_fails_before_object_store_write(db_session, kwargs):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    with pytest.raises(ParquetScopeError):
        await publisher.publish(dataset_id=dataset.id, version=1, actor_id="reviewer", **kwargs)
    assert store.puts == []


async def test_draft_or_unfrozen_version_fails_before_write(db_session):
    dataset, _version = await _seed(db_session, status="approved", is_frozen=False)
    store = FakeObjectStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    with pytest.raises(ParquetFrozenError):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert store.puts == []


async def test_authorization_is_explicit_scoped_and_denial_writes_nothing(db_session):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    publisher, seen, resolver = _publisher(db_session, store, granted=False)
    with pytest.raises(ParquetAuthorizationError):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert len(seen) == 1
    assert seen[0].object_key.startswith("datasets/tenant-1/sim/")
    assert seen[0].row_count == 2
    assert resolver.calls == []
    assert store.puts == []


@pytest.mark.parametrize("mutation", ["wrong-actor", "bad-hash", "malformed"])
async def test_invalid_authorization_receipt_fails_before_payload_or_write(db_session, mutation):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    resolver = MemoryContentResolver({"sample-a": _payload("sample-a"), "sample-b": _payload("sample-b")})

    def authorize(request):
        if mutation == "malformed":
            return True
        return ParquetAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
            dataset_id=request.dataset_id, version=request.version,
            actor_id="other" if mutation == "wrong-actor" else request.actor_id,
            object_key=request.object_key, row_count=request.row_count,
            content_hash="a" * 64 if mutation == "bad-hash" else request.content_hash,
            operation=request.operation, allowed=True, authority="dataset-policy",
            authority_version="v1", authorized_at="2026-08-24T12:00:00+00:00")

    publisher = GovernedParquetPublisher(
        db_session, storage=store, bucket="map-datasets", bucket_ensurer=lambda _bucket: None,
        authorizer=authorize, content_resolver=resolver)
    with pytest.raises(ParquetAuthorizationError):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer", request_id="request-parquet-1")
    assert resolver.calls == [] and store.puts == []


async def test_serialization_failure_is_after_auth_but_before_target_write(db_session, monkeypatch):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    publisher, seen, resolver = _publisher(db_session, store)
    monkeypatch.setattr(GovernedParquetPublisher, "_serialize",
                        staticmethod(lambda _rows: (_ for _ in ()).throw(
                            ParquetSerializationError("serialization failed"))))
    with pytest.raises(ParquetSerializationError):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert len(seen) == 1
    assert resolver.calls == ["sample-a", "sample-b"]
    assert store.puts == []


async def test_payload_hash_mismatch_fails_before_authorizer_and_write(db_session):
    dataset, _version = await _seed(db_session)
    store = FakeObjectStore()
    publisher, seen, resolver = _publisher(db_session, store, payloads={
        "sample-a": {"sample": "sample-a", "tampered": True},
        "sample-b": _payload("sample-b"),
    })
    with pytest.raises(ParquetSerializationError, match="hash mismatch"):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert len(seen) == 1
    assert resolver.calls == ["sample-a"]
    assert store.puts == []


@pytest.mark.parametrize("uri", [
    "s3://raw/tenant-1/sim/sample.json?token=credential",
    "s3://other/tenant-1/sim/sample.json",
    "s3://raw/tenant-1/prod/sample.json",
    "https://raw/tenant-1/sim/sample.json",
    "s3://user:password@raw/tenant-1/sim/sample.json",
])
async def test_object_storage_content_resolver_rejects_uri_scope_or_credentials(uri):
    store = FakeObjectStore()
    resolver = ObjectStorageSampleContentResolver(
        store, allowed_buckets={"raw"},
        prefix_factory=lambda tenant, env: f"{tenant}/{env}/")
    sample = Sample(sample_id="s", content_uri=uri)
    with pytest.raises(ParquetScopeError):
        await resolver.resolve(sample, tenant_id="tenant-1", env="sim")
    assert store.puts == []


async def test_object_storage_content_resolver_reads_only_allowed_prefix():
    store = FakeObjectStore()
    store.objects[("raw", "tenant-1/sim/sample.json")] = b'{"answer":"ok"}'
    resolver = ObjectStorageSampleContentResolver(
        store, allowed_buckets={"raw"},
        prefix_factory=lambda tenant, env: f"{tenant}/{env}/")
    sample = Sample(sample_id="s", content_uri="s3://raw/tenant-1/sim/sample.json")
    assert await resolver.resolve(sample, tenant_id="tenant-1", env="sim") == {"answer": "ok"}


def test_object_storage_content_resolver_defaults_to_raw_lake_bucket():
    from thor.data import lake
    resolver = ObjectStorageSampleContentResolver(
        FakeObjectStore(), prefix_factory=lambda tenant, env: f"{tenant}/{env}/")
    assert resolver.allowed_buckets == {lake.RAW_BUCKET}


async def test_wrong_sample_count_fails_closed(db_session):
    dataset, _version = await _seed(db_session, sample_count=99)
    store = FakeObjectStore()
    publisher, _seen, _resolver = _publisher(db_session, store)
    with pytest.raises(ParquetScopeError):
        await publisher.publish(tenant_id="tenant-1", env="sim", dataset_id=dataset.id,
                               version=1, actor_id="reviewer")
    assert store.puts == []
