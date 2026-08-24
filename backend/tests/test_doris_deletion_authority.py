"""3H5 Doris deletion authority seam: local fake executor contract only."""
from datetime import datetime, timezone

import pytest

from agent.intelligence.governance import doris_deletion as doris


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


def _request(**overrides):
    value = dict(
        request_id="delete-request-1", tenant_id="tenant-a", env="sim",
        authority_tenant_id="tenant-a", authority_version="governance-v1",
        requested_at=NOW, ledger_request_fingerprint="a" * 64,
    )
    value.update(overrides)
    return doris.DorisDeletionRequest(**value)


class _Executor:
    def __init__(self, *, delete_overrides=None, readback_overrides=None, boom=False):
        self.delete_overrides = delete_overrides or {}
        self.readback_overrides = readback_overrides or {}
        self.boom = boom
        self.calls = []

    async def delete_tenant_env(self, *, table, tenant_id, env, request_id,
                                authority_version, ledger_request_fingerprint):
        self.calls.append(("delete", table, tenant_id, env, request_id, authority_version,
                           ledger_request_fingerprint))
        if self.boom:
            raise RuntimeError("password=must-not-leak")
        return {
            "table": table, "tenant_id": tenant_id, "env": env,
            "request_id": request_id, "authority_version": authority_version,
            "ledger_request_fingerprint": ledger_request_fingerprint,
            "deleted": 2, "completed_at": NOW,
            **self.delete_overrides,
        }

    async def readback_count(self, *, table, tenant_id, env, request_id,
                             authority_version, ledger_request_fingerprint):
        self.calls.append(("readback", table, tenant_id, env, request_id, authority_version,
                           ledger_request_fingerprint))
        return {
            "table": table, "tenant_id": tenant_id, "env": env,
            "request_id": request_id, "authority_version": authority_version,
            "ledger_request_fingerprint": ledger_request_fingerprint,
            "remaining": 0, "checked_at": NOW,
            **self.readback_overrides,
        }


def _authority(monkeypatch, executor):
    # The deployed static catalog has dimension tables without env.  Unit tests
    # remove that recorded schema gap only to exercise the injected seam.
    monkeypatch.setattr(doris, "DORIS_ENV_SCHEMA_GAPS", ())
    monkeypatch.setattr(doris, "DORIS_FIXED_ALLOWLIST", ("fact_agent_runs",))
    monkeypatch.setattr(doris, "DORIS_EXECUTABLE_ALLOWLIST", ("fact_agent_runs",))
    return doris.DorisDeletionAuthority(executor=executor)


@pytest.mark.asyncio
async def test_current_fixed_catalog_fails_closed_before_executor_for_env_schema_gap():
    executor = _Executor()
    result = await doris.DorisDeletionAuthority(executor=executor).execute(_request())

    assert result.status == "partial"
    assert result.retryable is True
    assert result.error_code == "env_schema_gap"
    assert result.table_receipts == ()
    assert executor.calls == []


@pytest.mark.asyncio
async def test_fixed_allowlist_binds_tenant_env_request_and_requires_zero_readback(
        monkeypatch):
    executor = _Executor()
    authority = _authority(monkeypatch, executor)

    result = await authority.execute(_request())

    assert result.status == "completed"
    assert result.retryable is False
    assert result.error_code is None
    assert result.table_receipts[0].table == "fact_agent_runs"
    assert result.table_receipts[0].deleted == 2
    assert result.table_receipts[0].remaining == 0
    assert result.table_receipts[0].tenant_id == "tenant-a"
    assert result.table_receipts[0].env == "sim"
    assert result.table_receipts[0].request_id == "delete-request-1"
    assert result.table_receipts[0].authority_version == "governance-v1"
    assert result.ledger_request_fingerprint == "a" * 64
    assert result.table_receipts[0].ledger_request_fingerprint == "a" * 64
    assert result.table_receipts[0].completed_at == NOW
    assert result.completed_at == NOW
    assert executor.calls == [
        ("delete", "fact_agent_runs", "tenant-a", "sim", "delete-request-1", "governance-v1", "a" * 64),
        ("readback", "fact_agent_runs", "tenant-a", "sim", "delete-request-1", "governance-v1", "a" * 64),
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_overrides, readback_overrides, code", [
    ({}, {"remaining": 1}, "readback_not_empty"),
    ({}, {"remaining": True}, "readback_receipt_invalid"),
    ({}, {"checked_at": datetime(2026, 8, 24, 12)}, "readback_receipt_invalid"),
    ({"extra": "no"}, {}, "delete_receipt_malformed"),
    ({"deleted": True}, {}, "delete_receipt_invalid"),
    ({"tenant_id": "tenant-b"}, {}, "delete_receipt_scope_conflict"),
    ({"ledger_request_fingerprint": "b" * 64}, {}, "delete_receipt_scope_conflict"),
    ({"completed_at": datetime(2026, 8, 24, 12)}, {}, "delete_receipt_invalid"),
    ({}, {"request_id": "other-request"}, "readback_receipt_scope_conflict"),
    ({}, {"ledger_request_fingerprint": "b" * 64}, "readback_receipt_scope_conflict"),
])
async def test_malformed_extra_bool_or_nonzero_readback_fail_closed(
        monkeypatch, delete_overrides, readback_overrides, code):
    executor = _Executor(delete_overrides=delete_overrides,
                         readback_overrides=readback_overrides)
    authority = _authority(monkeypatch, executor)

    result = await authority.execute(_request())

    assert result.status == "partial"
    assert result.retryable is True
    assert result.error_code == code
    assert "password" not in str(result)


@pytest.mark.asyncio
async def test_missing_delete_or_readback_receipt_fields_fail_closed(monkeypatch):
    class _MissingDelete(_Executor):
        async def delete_tenant_env(self, **kwargs):
            value = await super().delete_tenant_env(**kwargs)
            del value["completed_at"]
            return value

    class _MissingReadback(_Executor):
        async def readback_count(self, **kwargs):
            value = await super().readback_count(**kwargs)
            del value["checked_at"]
            return value

    for executor, code in [
        (_MissingDelete(), "delete_receipt_malformed"),
        (_MissingReadback(), "readback_malformed"),
    ]:
        result = await _authority(monkeypatch, executor).execute(_request())
        assert result.status == "partial"
        assert result.error_code == code


@pytest.mark.asyncio
async def test_executor_exception_is_secret_free_retryable_partial(monkeypatch):
    executor = _Executor(boom=True)
    authority = _authority(monkeypatch, executor)

    result = await authority.execute(_request())

    assert result.status == "partial"
    assert result.retryable is True
    assert result.error_code == "executor_failed"
    assert "must-not-leak" not in str(result)
    # A partial result is deliberately not cached as completed; the same
    # request may retry after the dependency recovers.
    executor.boom = False
    retried = await authority.execute(_request())
    assert retried.status == "completed"
    assert len(executor.calls) == 3


@pytest.mark.asyncio
async def test_same_request_replays_stable_receipt_and_conflict_is_rejected_before_executor(
        monkeypatch):
    executor = _Executor()
    authority = _authority(monkeypatch, executor)
    first = await authority.execute(_request())
    replay = await authority.execute(_request())

    assert replay is first
    assert len(executor.calls) == 2
    with pytest.raises(doris.DorisDeletionError, match="request_payload_conflict"):
        await authority.execute(_request(env="prod"))
    assert len(executor.calls) == 2


def test_request_rejects_cross_tenant_scope_unaware_time_and_invalid_ids():
    with pytest.raises(doris.DorisDeletionError, match="tenant_scope_conflict"):
        _request(authority_tenant_id="tenant-b")
    with pytest.raises(doris.DorisDeletionError, match="requested_at_timezone_required"):
        _request(requested_at=datetime(2026, 8, 24, 12))
    with pytest.raises(doris.DorisDeletionError, match="env_invalid"):
        _request(env="staging")
    with pytest.raises(doris.DorisDeletionError, match="request_id_required"):
        _request(request_id="")
    for field in ("request_id", "tenant_id", "authority_version"):
        with pytest.raises(doris.DorisDeletionError, match=f"{field}_invalid"):
            _request(**{field: "https://user:password@example.invalid"})
        with pytest.raises(doris.DorisDeletionError, match=f"{field}_invalid"):
            _request(**{field: "x" * 129})
    for invalid in ("A" * 64, "a" * 63, "not-a-fingerprint"):
        with pytest.raises(doris.DorisDeletionError,
                           match="ledger_request_fingerprint_invalid"):
            _request(ledger_request_fingerprint=invalid)
