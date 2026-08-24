"""3H5 Dataset exact object-readback execution seam; fake storage only."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from agent.intelligence.dataset.deletion_execution import (
    DatasetDeletionExecutionAuthority,
    DatasetDeletionExecutionError,
    DatasetDeletionExecutionRequest,
    DatasetObjectStorageAdapter,
)
from agent.intelligence.governance.deletion_ledger import DeletionRequest
from app.domain.dataset_deletion_governance_models import (
    DatasetPublishedObjectInventory, DatasetVersionDeletionGovernance,
)
from app.domain.dataset_models import Dataset, DatasetVersion, Sample


NOW = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)


async def _seed(session):
    dataset = Dataset(tenant_id="tenant-data", name="delete-exact", dataset_type="sft",
                      status="approved", policy={}, retention="90d")
    session.add(dataset)
    await session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id=dataset.tenant_id, version=1, env="sim",
        manifest_uri="dataset://manifest", manifest_hash="a" * 64, sample_count=0,
        quality_score=1.0, status="frozen", is_frozen=True, policy_snapshot={}, lineage={})
    session.add(version)
    await session.flush()
    session.add(Sample(
        sample_id=f"sample-{version.id}", tenant_id=dataset.tenant_id, source="human",
        consent_scope="own_models", dataset_id=dataset.id, dataset_version_id=version.id,
        split_id="", env="sim", privacy_class="internal", redaction_version="v1",
        label_source="review", quality_score=1.0, retention="90d"))
    session.add(DatasetVersionDeletionGovernance(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=1, legal_hold=False,
        retention_until=NOW - timedelta(days=1), references_clear=True,
        authority="dataset-governance", authority_version="v1", assessed_at=NOW))
    session.add(DatasetPublishedObjectInventory(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=dataset.tenant_id,
        env="sim", version=1, bucket="map-datasets",
        object_key=f"datasets/{dataset.tenant_id}/sim/{dataset.id}/v1.parquet",
        content_sha256="b" * 64))
    await session.flush()
    return dataset, version


def _ledger_request(dataset):
    return DeletionRequest(request_id="dataset-delete-1", tenant_id=dataset.tenant_id,
                           env="sim", scope="full", approval_ref="approval-data-1")


def _request(dataset, version, ledger_request, **changes):
    value = dict(request_id=ledger_request.request_id,
                 ledger_request_fingerprint=ledger_request.fingerprint,
                 tenant_id=dataset.tenant_id, env="sim", dataset_id=dataset.id,
                 dataset_version_id=version.id, version=1)
    value.update(changes)
    return DatasetDeletionExecutionRequest(**value)


class _Storage:
    def __init__(self, *, remaining=False, receipt_overrides=None, readback_overrides=None):
        self.remaining = remaining
        self.receipt_overrides = receipt_overrides or {}
        self.readback_overrides = readback_overrides or {}
        self.calls = []

    async def delete_object(self, **scope):
        self.calls.append(("delete", scope))
        return {**scope, "deleted": 1, "completed_at": NOW, **self.receipt_overrides}

    async def readback_object(self, **scope):
        self.calls.append(("readback", scope))
        return {**scope, "absent": not self.remaining, "checked_at": NOW,
                **self.readback_overrides}


@pytest.mark.asyncio
async def test_object_readback_precedes_controlled_registry_metadata_delete(db_session):
    dataset, version = await _seed(db_session)
    ledger_request = _ledger_request(dataset)
    storage = _Storage()
    authority = DatasetDeletionExecutionAuthority(
        db_session, storage_executor=storage, clock=lambda: NOW)

    result = await authority.execute(_request(dataset, version, ledger_request))

    assert result.status == "completed" and result.retryable is False
    assert result.ledger_request_fingerprint == ledger_request.fingerprint
    assert result.object_receipt is not None and result.object_receipt.absent is True
    assert [kind for kind, _scope in storage.calls] == ["delete", "readback"]
    assert {scope["ledger_request_fingerprint"] for _kind, scope in storage.calls} == {
        ledger_request.fingerprint}
    assert await db_session.scalar(select(DatasetPublishedObjectInventory)) is None
    assert await db_session.scalar(select(DatasetVersionDeletionGovernance)) is None
    assert await db_session.scalar(select(DatasetVersion)) is None
    assert await db_session.scalar(select(Sample)) is None
    assert await db_session.scalar(select(Dataset)) is None


@pytest.mark.asyncio
async def test_nonempty_object_readback_is_retryable_and_never_deletes_metadata(db_session):
    dataset, version = await _seed(db_session)
    authority = DatasetDeletionExecutionAuthority(
        db_session, storage_executor=_Storage(remaining=True), clock=lambda: NOW)

    result = await authority.execute(_request(dataset, version, _ledger_request(dataset)))

    assert result.status == "partial" and result.retryable is True
    assert result.error_code == "object_readback_not_absent"
    assert result.metadata_deleted is False
    assert await db_session.scalar(select(DatasetPublishedObjectInventory)) is not None
    assert await db_session.scalar(select(DatasetVersionDeletionGovernance)) is not None
    assert await db_session.scalar(select(DatasetVersion)) is not None


@pytest.mark.asyncio
async def test_receipt_ledger_scope_mismatch_is_rejected_before_metadata_mutation(db_session):
    dataset, version = await _seed(db_session)
    ledger_request = _ledger_request(dataset)
    storage = _Storage(receipt_overrides={"ledger_request_fingerprint": "c" * 64})
    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=storage, clock=lambda: NOW,
    ).execute(_request(dataset, version, ledger_request))

    assert result.status == "partial" and result.error_code == "delete_receipt_scope_conflict"
    assert "c" * 64 not in repr(result)
    assert await db_session.scalar(select(DatasetVersion)) is not None


@pytest.mark.asyncio
async def test_completed_replay_is_stable_and_same_id_mutation_is_rejected(db_session):
    dataset, version = await _seed(db_session)
    ledger_request = _ledger_request(dataset)
    storage = _Storage()
    authority = DatasetDeletionExecutionAuthority(
        db_session, storage_executor=storage, clock=lambda: NOW)
    request = _request(dataset, version, ledger_request)

    completed = await authority.execute(request)
    assert await authority.execute(request) is completed
    assert len(storage.calls) == 2
    with pytest.raises(DatasetDeletionExecutionError, match="request_payload_conflict"):
        await authority.execute(_request(
            dataset, version, ledger_request, ledger_request_fingerprint="d" * 64))
    assert len(storage.calls) == 2


@pytest.mark.asyncio
async def test_missing_executor_is_honest_partial_without_registry_mutation(db_session):
    dataset, version = await _seed(db_session)
    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=None, clock=lambda: NOW,
    ).execute(_request(dataset, version, _ledger_request(dataset)))

    assert result.status == "partial" and result.error_code == "storage_not_configured"
    assert await db_session.scalar(select(DatasetPublishedObjectInventory)) is not None


@pytest.mark.asyncio
async def test_malformed_object_readback_receipt_is_secret_free_partial(db_session):
    dataset, version = await _seed(db_session)
    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=_Storage(readback_overrides={"extra": "secret=not-leaked"}),
        clock=lambda: NOW,
    ).execute(_request(dataset, version, _ledger_request(dataset)))

    assert result.status == "partial" and result.error_code == "readback_receipt_malformed"
    assert result.metadata_deleted is False and "not-leaked" not in repr(result)
    assert await db_session.scalar(select(DatasetPublishedObjectInventory)) is not None


@pytest.mark.asyncio
async def test_readback_before_delete_receipt_time_is_partial_without_metadata_delete(db_session):
    dataset, version = await _seed(db_session)
    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=_Storage(readback_overrides={"checked_at": NOW - timedelta(seconds=1)}),
        clock=lambda: NOW,
    ).execute(_request(dataset, version, _ledger_request(dataset)))
    assert result.status == "partial" and result.error_code == "readback_receipt_time_order"
    assert await db_session.scalar(select(DatasetVersion)) is not None


@pytest.mark.asyncio
async def test_concrete_storage_adapter_disabled_zero_calls_and_exact_scope(monkeypatch):
    calls = []
    async def forbidden(*args, **kwargs):
        calls.append((args, kwargs)); raise AssertionError("no endpoint call")
    from agent.intelligence.dataset import deletion_execution as execution
    monkeypatch.setattr(execution.object_storage, "delete", forbidden)
    monkeypatch.setattr(execution.object_storage, "exists", forbidden)
    scope = dict(bucket="map-datasets", object_key="datasets/tenant-data/sim/dataset-a/v1.parquet",
                 tenant_id="tenant-data", env="sim", dataset_id="dataset-a", dataset_version_id="version-a",
                 version=1, request_id="request-a", ledger_request_fingerprint="a" * 64,
                 authority="dataset-governance", authority_version="v1")
    adapter = DatasetObjectStorageAdapter(execution_enabled=False, clock=lambda: NOW,
                                         authority="dataset-governance", authority_version="v1")
    with pytest.raises(DatasetDeletionExecutionError, match="storage_execution_disabled"):
        await adapter.delete_object(**scope)
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("present, expected_deleted", [(False, 0), (True, 1)])
async def test_concrete_storage_adapter_exact_presence_controls_delete_count(
        monkeypatch, present, expected_deleted):
    from agent.intelligence.dataset import deletion_execution as execution
    calls = []
    async def exists(key, *, bucket):
        calls.append(("head", key, bucket)); return present if len(calls) == 1 else False
    async def delete(key, bucket=None):
        calls.append(("delete", key, bucket))
    monkeypatch.setattr(execution.object_storage, "exists", exists)
    monkeypatch.setattr(execution.object_storage, "delete", delete)
    scope = dict(bucket="map-datasets", object_key="datasets/tenant-data/sim/dataset-a/v1.parquet",
                 tenant_id="tenant-data", env="sim", dataset_id="dataset-a", dataset_version_id="version-a",
                 version=1, request_id="request-a", ledger_request_fingerprint="a" * 64,
                 authority="dataset-governance", authority_version="v1")
    adapter = DatasetObjectStorageAdapter(execution_enabled=True, clock=lambda: NOW,
                                         authority="dataset-governance", authority_version="v1")
    deleted = await adapter.delete_object(**scope)
    readback = await adapter.readback_object(**scope)
    assert deleted["deleted"] == expected_deleted and readback["absent"] is True
    assert [call[0] for call in calls] == (["head", "head"] if not present else ["head", "delete", "head"])


@pytest.mark.asyncio
async def test_concrete_storage_adapter_permission_error_never_means_absent(monkeypatch):
    from agent.intelligence.dataset import deletion_execution as execution
    async def denied(key, *, bucket):
        raise PermissionError("access-key=not-leaked")
    monkeypatch.setattr(execution.object_storage, "exists", denied)
    scope = dict(bucket="map-datasets", object_key="datasets/tenant-data/sim/dataset-a/v1.parquet",
                 tenant_id="tenant-data", env="sim", dataset_id="dataset-a", dataset_version_id="version-a",
                 version=1, request_id="request-a", ledger_request_fingerprint="a" * 64,
                 authority="dataset-governance", authority_version="v1")
    adapter = DatasetObjectStorageAdapter(execution_enabled=True, clock=lambda: NOW,
                                         authority="dataset-governance", authority_version="v1")
    with pytest.raises(DatasetDeletionExecutionError, match="storage_delete_failed") as error:
        await adapter.delete_object(**scope)
    assert "not-leaked" not in str(error.value)


@pytest.mark.asyncio
async def test_registry_transaction_failure_after_object_absence_never_reports_completed(
        db_session, monkeypatch):
    dataset, version = await _seed(db_session)
    original_delete = db_session.delete

    async def fail_governance_delete(instance):
        if isinstance(instance, DatasetVersionDeletionGovernance):
            raise RuntimeError("credential=must-not-leak")
        return await original_delete(instance)

    monkeypatch.setattr(db_session, "delete", fail_governance_delete)
    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=_Storage(), clock=lambda: NOW,
    ).execute(_request(dataset, version, _ledger_request(dataset)))

    assert result.status == "partial" and result.retryable is True
    assert result.error_code == "metadata_delete_failed"
    assert result.metadata_deleted is False and result.completed_at is None
    assert "must-not-leak" not in repr(result)
    assert await db_session.scalar(select(DatasetPublishedObjectInventory)) is not None
    assert await db_session.scalar(select(DatasetVersionDeletionGovernance)) is not None


@pytest.mark.asyncio
async def test_dataset_parent_is_retained_while_any_tenant_version_remains(db_session):
    dataset, version = await _seed(db_session)
    db_session.add(DatasetVersion(
        dataset_id=dataset.id, tenant_id=dataset.tenant_id, version=2, env="prod",
        manifest_uri="dataset://other", manifest_hash="d" * 64, sample_count=0,
        quality_score=1.0, status="approved", is_frozen=False, policy_snapshot={}, lineage={}))
    await db_session.flush()

    result = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=_Storage(), clock=lambda: NOW,
    ).execute(_request(dataset, version, _ledger_request(dataset)))

    assert result.status == "completed" and result.metadata_deleted is True
    assert result.dataset_deleted is False
    assert await db_session.scalar(select(Dataset).where(Dataset.id == dataset.id)) is not None
