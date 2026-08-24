"""3H5 strict authority-result -> durable deletion-ledger bridge."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from agent.intelligence.governance.deletion_ledger import (
    DeletionLedgerError, DeletionRequest, DeletionRequestLedger,
)
from agent.intelligence.governance.deletion_ledger_bridge import (
    DeletionLedgerBridge, DeletionLedgerBridgeError,
)
from agent.intelligence.governance import doris_deletion as doris
from agent.intelligence.governance import raw_lake_deletion as raw
from agent.intelligence.governance.pg_deletion_authority import (
    PgDeletionReceipt, PgTenantEnvDeletionAuthority, ScopedPgTarget,
)
from agent.intelligence.dataset.deletion_execution import (
    DatasetDeletionExecutionAuthority, DatasetDeletionExecutionRequest,
)
from app.domain.dataset_deletion_governance_models import (
    DatasetPublishedObjectInventory, DatasetVersionDeletionGovernance,
)
from app.domain.dataset_models import Dataset, DatasetVersion
from app.domain.deletion_ledger_models import DeletionLayerRecord, DeletionRequestRecord


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


def _request() -> DeletionRequest:
    return DeletionRequest(
        request_id="bridge-request-1", tenant_id="tenant-1", env="sim",
        scope="full", approval_ref="approval-1")


async def _pg_completed(request: DeletionRequest, *, deleted: int = 2):
    safe = ScopedPgTarget(table_name="safe_events", tenant_column="tenant_id", env_column="env")

    async def executor(command):
        return PgDeletionReceipt(
            verdict="completed", request_id=command.request_id,
            request_fingerprint=command.request_fingerprint,
            idempotency_key=command.idempotency_key, table_name=command.table_name,
            tenant_id=command.tenant_id, env=command.env,
            authority_id="pg-authority-v1", verified_at=NOW,
            deleted_count=deleted, readback_count=0)

    result = await PgTenantEnvDeletionAuthority(
        executor, catalog=lambda: ((safe,), ())).execute(request)
    assert result.status == "completed"
    return result


class _RawExecutor:
    async def delete_prefix(self, **scope):
        return {
            "bucket": scope["bucket"], "prefix": scope["prefix"],
            "tenant_id": scope["tenant_id"], "env": scope["env"],
            "request_id": scope["request_id"],
            "ledger_request_fingerprint": scope["ledger_request_fingerprint"],
            "approval_authority": scope["approval_authority"],
            "approval_version": scope["approval_version"],
            "deleted": 3, "completed_at": NOW,
        }

    async def readback_prefix(self, **scope):
        return {
            "bucket": scope["bucket"], "prefix": scope["prefix"],
            "tenant_id": scope["tenant_id"], "env": scope["env"],
            "request_id": scope["request_id"],
            "ledger_request_fingerprint": scope["ledger_request_fingerprint"],
            "approval_authority": scope["approval_authority"],
            "approval_version": scope["approval_version"],
            "remaining": 0, "checked_at": NOW,
        }


async def _raw_completed(request: DeletionRequest, *, ledger_fingerprint: str | None = None):
    raw_request = raw.RawLakeDeletionRequest(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        approval_tenant_id=request.tenant_id, approval_authority="privacy-review",
        approval_version="v1", approved_at=NOW,
        ledger_request_fingerprint=ledger_fingerprint or request.fingerprint)
    result = await raw.RawLakeDeletionAuthority(executor=_RawExecutor()).execute(raw_request)
    assert result.status == "completed"
    return result


class _DorisExecutor:
    async def delete_tenant_env(self, **scope):
        return {
            "table": scope["table"], "tenant_id": scope["tenant_id"],
            "env": scope["env"], "request_id": scope["request_id"],
            "authority_version": scope["authority_version"],
            "ledger_request_fingerprint": scope["ledger_request_fingerprint"],
            "deleted": 4, "completed_at": NOW,
        }

    async def readback_count(self, **scope):
        return {
            "table": scope["table"], "tenant_id": scope["tenant_id"],
            "env": scope["env"], "request_id": scope["request_id"],
            "authority_version": scope["authority_version"],
            "ledger_request_fingerprint": scope["ledger_request_fingerprint"],
            "remaining": 0, "checked_at": NOW,
        }


async def _doris_completed(request: DeletionRequest, monkeypatch, *, ledger_fingerprint: str | None = None):
    # Test evidence only: the real authority is used, but the deployed schema
    # gap is temporarily removed to exercise its injected executor seam.
    monkeypatch.setattr(doris, "DORIS_ENV_SCHEMA_GAPS", ())
    doris_request = doris.DorisDeletionRequest(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        authority_tenant_id=request.tenant_id, authority_version="doris-v1",
        requested_at=NOW, ledger_request_fingerprint=ledger_fingerprint or request.fingerprint)
    result = await doris.DorisDeletionAuthority(executor=_DorisExecutor()).execute(doris_request)
    assert result.status == "completed"
    return result


class _DatasetStorage:
    async def delete_object(self, **scope):
        return {**scope, "deleted": 1, "completed_at": NOW}

    async def readback_object(self, **scope):
        return {**scope, "absent": True, "checked_at": NOW}


async def _dataset_completed(session, request: DeletionRequest, *, ledger_fingerprint: str | None = None):
    dataset = Dataset(tenant_id=request.tenant_id, name="bridge-dataset", dataset_type="sft",
                      status="approved", policy={}, retention="90d")
    session.add(dataset)
    await session.flush()
    version = DatasetVersion(
        dataset_id=dataset.id, tenant_id=request.tenant_id, version=1, env=request.env,
        manifest_uri="dataset://bridge-manifest", manifest_hash="a" * 64, sample_count=0,
        quality_score=1.0, status="frozen", is_frozen=True, policy_snapshot={}, lineage={})
    session.add(version)
    await session.flush()
    session.add(DatasetVersionDeletionGovernance(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=request.tenant_id,
        env=request.env, version=1, legal_hold=False,
        retention_until=NOW - timedelta(days=1), references_clear=True,
        authority="dataset-governance", authority_version="v1", assessed_at=NOW))
    session.add(DatasetPublishedObjectInventory(
        dataset_version_id=version.id, dataset_id=dataset.id, tenant_id=request.tenant_id,
        env=request.env, version=1, bucket="map-datasets",
        object_key=f"datasets/{request.tenant_id}/{request.env}/{dataset.id}/v1.parquet",
        content_sha256="b" * 64))
    await session.flush()
    execution_request = DatasetDeletionExecutionRequest(
        request_id=request.request_id,
        ledger_request_fingerprint=ledger_fingerprint or request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, dataset_id=dataset.id,
        dataset_version_id=version.id, version=1)
    result = await DatasetDeletionExecutionAuthority(
        session, storage_executor=_DatasetStorage(), clock=lambda: NOW).execute(execution_request)
    assert result.status == "completed"
    return result


@pytest.mark.asyncio
async def test_real_authority_completed_results_bridge_each_exact_layer(db_session, monkeypatch):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))
    pg_result = await _pg_completed(request)
    lake_result = await _raw_completed(request)
    doris_result = await _doris_completed(request, monkeypatch)
    dataset_result = await _dataset_completed(db_session, request)

    pg = await bridge.record_pg(request, pg_result)
    lake = await bridge.record_lake(request, lake_result)
    doris_view = await bridge.record_doris(request, doris_result)
    view = await bridge.record_dataset(request, dataset_result)

    assert pg.layers["pg"].state == "completed"
    assert lake.layers["lake"].state == "completed"
    assert doris_view.layers["doris"].state == "completed"
    assert doris_view.status == "partial" and doris_view.retryable is True
    assert view.status == "completed" and view.retryable is False
    assert {view.layers[layer].state for layer in ("pg", "lake", "doris", "dataset")} == {"completed"}
    assert lake_result.fingerprint != request.fingerprint
    assert lake_result.ledger_request_fingerprint == request.fingerprint
    assert doris_result.fingerprint != request.fingerprint
    assert doris_result.ledger_request_fingerprint == request.fingerprint
    assert dataset_result.ledger_request_fingerprint == request.fingerprint


@pytest.mark.asyncio
async def test_same_real_pg_result_replays_but_changed_summary_conflicts(db_session):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))
    first = await bridge.record_pg(request, await _pg_completed(request))
    replay = await bridge.record_pg(request, await _pg_completed(request))
    assert replay == first
    with pytest.raises(DeletionLedgerError, match="immutable"):
        await bridge.record_pg(request, await _pg_completed(request, deleted=9))


@pytest.mark.asyncio
async def test_real_cross_correlation_mismatch_never_records(db_session, monkeypatch):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))
    mismatched = "b" * 64
    lake_result = await _raw_completed(request, ledger_fingerprint=mismatched)
    doris_result = await _doris_completed(request, monkeypatch, ledger_fingerprint=mismatched)
    for method, result in ((bridge.record_lake, lake_result), (bridge.record_doris, doris_result)):
        with pytest.raises(DeletionLedgerBridgeError, match="correlation"):
            await method(request, result)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_dataset_partial_forged_cross_scope_or_missing_object_never_records(db_session):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))
    partial_request = DatasetDeletionExecutionRequest(
        request_id=request.request_id, ledger_request_fingerprint=request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, dataset_id="dataset-partial",
        dataset_version_id="version-partial", version=1)
    partial = await DatasetDeletionExecutionAuthority(
        db_session, storage_executor=None, clock=lambda: NOW).execute(partial_request)
    assert partial.status == "partial"
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_dataset(request, partial)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None

    cross_scope = await _dataset_completed(
        db_session, request, ledger_fingerprint="b" * 64)

    with pytest.raises(DeletionLedgerBridgeError, match="correlation"):
        await bridge.record_dataset(request, cross_scope)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None

    # The following two distinct real completed results use separate persisted
    # Dataset governance/inventory rows; neither malformed result may seed the
    # request ledger.
    forged = await _dataset_completed(db_session, request)
    object.__setattr__(forged.object_receipt, "tenant_id", "other-tenant")
    with pytest.raises(DeletionLedgerBridgeError, match="scope"):
        await bridge.record_dataset(request, forged)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None

    missing = await _dataset_completed(db_session, request)
    object.__setattr__(missing, "object_receipt", None)
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_dataset(request, missing)
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_dataset(request, {"status": "completed"})
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_dataset_boolean_like_retryable_or_version_never_records(db_session):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))
    retryable_forged = await _dataset_completed(db_session, request)
    object.__setattr__(retryable_forged, "retryable", 0)
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_dataset(request, retryable_forged)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None

    version_forged = await _dataset_completed(db_session, request)
    object.__setattr__(version_forged.object_receipt, "version", True)
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_dataset(request, version_forged)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_partial_missing_or_forged_results_never_record(db_session):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))

    async def unavailable_executor(command):
        raise AssertionError("current PG schema gap must preempt executor")

    partial = await PgTenantEnvDeletionAuthority(unavailable_executor).execute(request)
    for result in (partial, {"status": "completed"}, object()):
        with pytest.raises(DeletionLedgerBridgeError):
            await bridge.record_pg(request, result)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_extra_attribute_on_real_dataclass_never_records(db_session):
    request = _request()
    result = await _pg_completed(request)
    object.__setattr__(result, "raw_executor_payload", "must-not-persist")
    with pytest.raises(DeletionLedgerBridgeError):
        await DeletionLedgerBridge(DeletionRequestLedger(db_session)).record_pg(request, result)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_forged_pg_idempotency_key_never_records(db_session):
    request = _request()
    result = await _pg_completed(request)
    object.__setattr__(result.receipts[0], "idempotency_key", "a" * 64)

    with pytest.raises(DeletionLedgerBridgeError):
        await DeletionLedgerBridge(DeletionRequestLedger(db_session)).record_pg(request, result)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_missing_fixed_doris_table_never_records(db_session, monkeypatch):
    request = _request()
    result = await _doris_completed(request, monkeypatch)
    incomplete = replace(result, table_receipts=result.table_receipts[:-1])

    with pytest.raises(DeletionLedgerBridgeError, match="incomplete"):
        await DeletionLedgerBridge(DeletionRequestLedger(db_session)).record_doris(request, incomplete)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_current_pg_and_doris_schema_gap_results_cannot_be_bridged(db_session):
    request = _request()
    bridge = DeletionLedgerBridge(DeletionRequestLedger(db_session))

    async def pg_executor(command):  # pragma: no cover - gaps must preempt it
        raise AssertionError("PG executor must not run")

    pg_result = await PgTenantEnvDeletionAuthority(pg_executor).execute(request)
    assert pg_result.status == "partial" and pg_result.receipts == ()
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_pg(request, pg_result)

    doris_request = doris.DorisDeletionRequest(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        authority_tenant_id=request.tenant_id, authority_version="doris-v1",
        requested_at=NOW, ledger_request_fingerprint=request.fingerprint)
    doris_result = await doris.DorisDeletionAuthority(executor=_DorisExecutor()).execute(doris_request)
    assert doris_result.status == "partial" and doris_result.table_receipts == ()
    with pytest.raises(DeletionLedgerBridgeError):
        await bridge.record_doris(request, doris_result)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None
