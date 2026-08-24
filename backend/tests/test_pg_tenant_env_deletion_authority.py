"""3H5 PG tenant+env deletion authority seam (SQLite-free by design)."""
from dataclasses import replace
from datetime import datetime, timezone

import pytest

from agent.intelligence.governance.deletion_ledger import DeletionRequest
from agent.intelligence.governance.pg_deletion_authority import (
    PgDeletionReceipt,
    PgTenantEnvDeletionAuthority,
    ScopedPgTarget,
    safe_pg_target_catalog,
)


def _request():
    return DeletionRequest(
        request_id="pg-delete-001", tenant_id="tenant-1", env="sim",
        scope="full", approval_ref="approval-001")


def _receipt(command):
    return PgDeletionReceipt(
        verdict="completed", request_id=command.request_id,
        request_fingerprint=command.request_fingerprint,
        idempotency_key=command.idempotency_key, table_name=command.table_name,
        tenant_id=command.tenant_id, env=command.env,
        authority_id="pg-delete-authority-v1",
        verified_at=datetime(2026, 8, 24, tzinfo=timezone.utc), deleted_count=2,
        readback_count=0)


@pytest.mark.asyncio
async def test_current_pg_targets_without_env_fail_closed_before_executor():
    calls = []

    async def executor(command):
        calls.append(command)
        return _receipt(command)

    targets, gaps = safe_pg_target_catalog()
    assert targets == ()
    assert {gap.table_name for gap in gaps} == {"run_events", "messages", "memory_items"}
    assert all(gap.code == "missing_env_column" for gap in gaps)

    result = await PgTenantEnvDeletionAuthority(executor).execute(_request())
    assert result.status == "partial" and result.retryable is True
    assert result.receipts == ()
    assert result.gaps == gaps
    assert calls == []


@pytest.mark.asyncio
async def test_injected_executor_requires_scoped_execute_and_zero_readback_receipt():
    calls = []
    safe = ScopedPgTarget(table_name="safe_events", tenant_column="tenant_id", env_column="env")

    async def executor(command):
        calls.append(command)
        return _receipt(command)

    authority = PgTenantEnvDeletionAuthority(executor, catalog=lambda: ((safe,), ()))
    request = _request()
    first = await authority.execute(request)
    replay = await authority.execute(request)

    assert first.status == "completed" and first.retryable is False
    assert replay == first
    assert len(calls) == 2  # executor owns durable deduplication
    assert calls[0] == calls[1]
    assert calls[0].tenant_id == request.tenant_id and calls[0].env == request.env
    assert calls[0].request_fingerprint == request.fingerprint
    assert first.receipts[0].readback_count == 0


@pytest.mark.asyncio
async def test_mismatched_or_untrusted_executor_receipt_is_partial_and_secret_free():
    safe = ScopedPgTarget(table_name="safe_events", tenant_column="tenant_id", env_column="env")

    async def executor(command):
        return replace(_receipt(command), tenant_id="other-tenant")

    result = await PgTenantEnvDeletionAuthority(executor, catalog=lambda: ((safe,), ())).execute(
        _request())
    assert result.status == "partial" and result.retryable is True
    assert result.receipts == ()
    assert result.failure_codes == ("receipt_untrusted",)
    assert "other-tenant" not in repr(result)


@pytest.mark.asyncio
async def test_executor_exception_and_unknown_catalog_fail_closed_without_leaking_detail():
    async def failing_executor(command):
        raise RuntimeError("Bearer live-secret")

    safe = ScopedPgTarget(table_name="safe_events", tenant_column="tenant_id", env_column="env")
    failed = await PgTenantEnvDeletionAuthority(
        failing_executor, catalog=lambda: ((safe,), ())).execute(_request())
    assert failed.status == "partial" and failed.failure_codes == ("executor_unavailable",)
    assert "secret" not in repr(failed).lower()

    unknown = await PgTenantEnvDeletionAuthority(
        failing_executor, catalog=lambda: ((object(),), ())).execute(_request())
    assert unknown.status == "partial" and unknown.failure_codes == ("catalog_untrusted",)
