"""3H5 local four-layer coordinator: durable ordering and fail-closed replay."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from agent.intelligence.dataset.deletion_execution import (
    DatasetDeletionExecutionReceipt, DatasetDeletionExecutionRequest,
    DatasetObjectDeletionReceipt,
)
from agent.intelligence.governance.deletion_coordinator import (
    DeletionCoordinatorError, FourLayerDeletionCoordinator, FourLayerDeletionRequest,
)
from agent.intelligence.governance.deletion_ledger import (
    DeletionLedgerError, DeletionRequest, DeletionRequestLedger,
)
from agent.intelligence.governance.doris_deletion import (
    DORIS_FIXED_ALLOWLIST, DorisDeletionReceipt, DorisDeletionRequest,
    DorisTableDeletionReceipt,
)
from agent.intelligence.governance.pg_deletion_authority import (
    PgDeletionAuthorityResult, PgDeletionReceipt,
)
from agent.intelligence.governance.raw_lake_deletion import (
    RAW_BUCKET, RAW_LAKE_PREFIX_TEMPLATES, RawLakeDeletionReceipt,
    RawLakeDeletionRequest, RawLakePrefixReceipt,
)
from app.domain.deletion_ledger_models import DeletionLayerRecord, DeletionRequestRecord


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


def _root(*, approval_ref: str = "approval-1") -> DeletionRequest:
    return DeletionRequest(
        request_id="coordinator-request-1", tenant_id="tenant-1", env="sim",
        scope="full", approval_ref=approval_ref)


def _pg_key(request: DeletionRequest, table: str) -> str:
    return hashlib.sha256(json.dumps({
        "request_fingerprint": request.fingerprint, "table_name": table,
        "tenant_id": request.tenant_id, "env": request.env,
    }, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _pg_completed(request: DeletionRequest) -> PgDeletionAuthorityResult:
    receipt = PgDeletionReceipt(
        verdict="completed", request_id=request.request_id,
        request_fingerprint=request.fingerprint,
        idempotency_key=_pg_key(request, "safe_events"), table_name="safe_events",
        tenant_id=request.tenant_id, env=request.env, authority_id="pg-v1",
        verified_at=NOW, deleted_count=2, readback_count=0)
    return PgDeletionAuthorityResult(
        request_id=request.request_id, request_fingerprint=request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, status="completed",
        receipts=(receipt,), gaps=(), failure_codes=())


def _raw_request(request: DeletionRequest) -> RawLakeDeletionRequest:
    return RawLakeDeletionRequest(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        approval_tenant_id=request.tenant_id, approval_authority="privacy-review",
        approval_version="v1", approved_at=NOW,
        ledger_request_fingerprint=request.fingerprint)


def _raw_completed(request: DeletionRequest) -> RawLakeDeletionReceipt:
    source = _raw_request(request)
    receipts = tuple(RawLakePrefixReceipt(
        bucket=RAW_BUCKET, prefix=template.format(env=request.env, tenant_id=request.tenant_id),
        tenant_id=request.tenant_id, env=request.env, request_id=request.request_id,
        ledger_request_fingerprint=request.fingerprint,
        approval_authority=source.approval_authority,
        approval_version=source.approval_version, deleted=3, remaining=0,
        completed_at=NOW) for template in RAW_LAKE_PREFIX_TEMPLATES)
    return RawLakeDeletionReceipt(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        approval_authority=source.approval_authority, approval_version=source.approval_version,
        ledger_request_fingerprint=request.fingerprint, fingerprint="a" * 64,
        status="completed", retryable=False, prefix_receipts=receipts,
        completed_at=NOW)


def _doris_request(request: DeletionRequest) -> DorisDeletionRequest:
    return DorisDeletionRequest(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        authority_tenant_id=request.tenant_id, authority_version="doris-v1",
        requested_at=NOW, ledger_request_fingerprint=request.fingerprint)


def _doris_completed(request: DeletionRequest) -> DorisDeletionReceipt:
    source = _doris_request(request)
    receipts = tuple(DorisTableDeletionReceipt(
        table=table, tenant_id=request.tenant_id, env=request.env,
        request_id=request.request_id, authority_version=source.authority_version,
        ledger_request_fingerprint=request.fingerprint, deleted=4, remaining=0,
        completed_at=NOW) for table in DORIS_FIXED_ALLOWLIST)
    return DorisDeletionReceipt(
        request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
        authority_version=source.authority_version, fingerprint="b" * 64,
        ledger_request_fingerprint=request.fingerprint, status="completed", retryable=False,
        table_receipts=receipts, completed_at=NOW)


def _dataset_request(request: DeletionRequest) -> DatasetDeletionExecutionRequest:
    return DatasetDeletionExecutionRequest(
        request_id=request.request_id, ledger_request_fingerprint=request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, dataset_id="dataset-1",
        dataset_version_id="version-1", version=1)


def _dataset_completed(request: DeletionRequest) -> DatasetDeletionExecutionReceipt:
    source = _dataset_request(request)
    object_receipt = DatasetObjectDeletionReceipt(
        bucket="map-datasets",
        object_key=f"datasets/{request.tenant_id}/{request.env}/{source.dataset_id}/v1.parquet",
        tenant_id=request.tenant_id, env=request.env, dataset_id=source.dataset_id,
        dataset_version_id=source.dataset_version_id, version=source.version,
        request_id=request.request_id, ledger_request_fingerprint=request.fingerprint,
        authority="dataset-governance", authority_version="v1", deleted=1, absent=True,
        completed_at=NOW, checked_at=NOW)
    return DatasetDeletionExecutionReceipt(
        request_id=request.request_id, ledger_request_fingerprint=request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, dataset_id=source.dataset_id,
        dataset_version_id=source.dataset_version_id, version=source.version,
        fingerprint=source.fingerprint, status="completed", retryable=False,
        metadata_deleted=True, dataset_deleted=True, object_receipt=object_receipt,
        completed_at=NOW)


def _plan(request: DeletionRequest) -> FourLayerDeletionRequest:
    return FourLayerDeletionRequest(
        request=request, raw_lake=_raw_request(request), doris=_doris_request(request),
        dataset=_dataset_request(request))


class _Authority:
    def __init__(self, result, calls: list[str], name: str) -> None:
        self.result, self.calls, self.name = result, calls, name

    async def execute(self, request):
        self.calls.append(self.name)
        if isinstance(self.result, BaseException):
            raise self.result
        return self.result


def _coordinator(session, request: DeletionRequest, calls: list[str], *, pg_result=None):
    return FourLayerDeletionCoordinator(
        ledger=DeletionRequestLedger(session),
        pg_authority=_Authority(pg_result or _pg_completed(request), calls, "pg"),
        raw_lake_authority=_Authority(_raw_completed(request), calls, "lake"),
        doris_authority=_Authority(_doris_completed(request), calls, "doris"),
        dataset_authority=_Authority(_dataset_completed(request), calls, "dataset"),
    )


@pytest.mark.asyncio
async def test_runs_all_layers_in_order_then_restart_replay_runs_none(db_session):
    request, calls = _root(), []
    coordinator = _coordinator(db_session, request, calls)

    result = await coordinator.execute(_plan(request))
    replay = await coordinator.execute(_plan(request))

    assert result.status == "completed" and result.retryable is False
    assert replay.status == "completed" and replay.failed_layer is None
    assert calls == ["pg", "lake", "doris", "dataset"]
    rows = list((await db_session.scalars(select(DeletionLayerRecord))).all())
    assert {row.layer for row in rows} == {"pg", "lake", "doris", "dataset"}
    assert {row.state for row in rows} == {"completed"}


@pytest.mark.asyncio
async def test_partial_stops_at_current_layer_then_fresh_coordinator_resumes(db_session):
    request, first_calls = _root(), []
    partial = PgDeletionAuthorityResult(
        request_id=request.request_id, request_fingerprint=request.fingerprint,
        tenant_id=request.tenant_id, env=request.env, status="partial",
        receipts=(), gaps=(), failure_codes=("catalog_untrusted",))
    first = await _coordinator(
        db_session, request, first_calls, pg_result=partial).execute(_plan(request))

    second_calls: list[str] = []
    resumed = await _coordinator(db_session, request, second_calls).execute(_plan(request))

    assert first.status == "failed" and first.failed_layer == "pg"
    assert first_calls == ["pg"]
    assert resumed.status == "completed" and resumed.retryable is False
    assert second_calls == ["pg", "lake", "doris", "dataset"]


@pytest.mark.asyncio
async def test_scope_conflict_or_root_payload_mutation_fails_loud_before_execution(db_session):
    request, calls = _root(), []
    coordinator = _coordinator(db_session, request, calls)
    bad = _plan(request)
    object.__setattr__(bad.raw_lake, "tenant_id", "tenant-2")

    with pytest.raises(DeletionCoordinatorError):
        await coordinator.execute(bad)
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert calls == []

    await coordinator.execute(_plan(request))
    changed = _root(approval_ref="approval-2")
    with pytest.raises(DeletionLedgerError, match="immutable"):
        await coordinator.execute(_plan(changed))
    assert calls == ["pg", "lake", "doris", "dataset"]


@pytest.mark.asyncio
async def test_executor_error_is_secret_free_failed_state_and_never_advances(db_session):
    request, calls = _root(), []
    coordinator = _coordinator(
        db_session, request, calls, pg_result=RuntimeError("Bearer secret-value"))

    result = await coordinator.execute(_plan(request))

    assert result.status == "failed" and result.failed_layer == "pg"
    assert calls == ["pg"]
    row = await db_session.scalar(select(DeletionLayerRecord).where(
        DeletionLayerRecord.layer == "pg"))
    assert row is not None and row.state == "failed"
    assert "secret" not in row.receipt_id.lower()
    assert "secret" not in row.summary_sha256.lower()
