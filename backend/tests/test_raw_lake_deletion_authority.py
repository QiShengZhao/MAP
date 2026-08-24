"""3H5 Raw Lake deletion seam: fake executor contract only, never S3."""
from datetime import datetime, timezone

import pytest

from agent.intelligence.governance.deletion_ledger import DeletionRequest
from agent.intelligence.governance import raw_lake_deletion as raw


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)


def _request(**overrides):
    value = dict(
        request_id="raw-delete-1", tenant_id="tenant-a", env="sim",
        approval_tenant_id="tenant-a", approval_authority="privacy-review",
        approval_version="v1", approved_at=NOW,
        ledger_request_fingerprint="a" * 64,
    )
    value.update(overrides)
    return raw.RawLakeDeletionRequest(**value)


class _Executor:
    def __init__(self, *, delete_overrides=None, readback_overrides=None, boom=False):
        self.delete_overrides = delete_overrides or {}
        self.readback_overrides = readback_overrides or {}
        self.boom = boom
        self.calls = []

    async def delete_prefix(self, *, bucket, prefix, tenant_id, env, request_id,
                            ledger_request_fingerprint, approval_authority, approval_version):
        self.calls.append(("delete", bucket, prefix, tenant_id, env, request_id,
                           ledger_request_fingerprint, approval_authority, approval_version))
        if self.boom:
            raise RuntimeError("secret=must-not-leak")
        return {
            "bucket": bucket, "prefix": prefix, "tenant_id": tenant_id, "env": env,
            "request_id": request_id, "ledger_request_fingerprint": ledger_request_fingerprint,
            "approval_authority": approval_authority,
            "approval_version": approval_version, "deleted": 3, "completed_at": NOW,
            **self.delete_overrides,
        }

    async def readback_prefix(self, *, bucket, prefix, tenant_id, env, request_id,
                              ledger_request_fingerprint, approval_authority, approval_version):
        self.calls.append(("readback", bucket, prefix, tenant_id, env, request_id,
                           ledger_request_fingerprint, approval_authority, approval_version))
        return {
            "bucket": bucket, "prefix": prefix, "tenant_id": tenant_id, "env": env,
            "request_id": request_id, "ledger_request_fingerprint": ledger_request_fingerprint,
            "approval_authority": approval_authority,
            "approval_version": approval_version, "remaining": 0, "checked_at": NOW,
            **self.readback_overrides,
        }


@pytest.mark.asyncio
async def test_no_executor_is_not_executed_partial_without_storage_calls():
    result = await raw.RawLakeDeletionAuthority().execute(_request())

    assert result.status == "partial"
    assert result.retryable is True
    assert result.error_code == "storage_not_configured"
    assert result.prefix_receipts == ()


@pytest.mark.asyncio
async def test_fixed_raw_prefixes_bind_approved_scope_and_require_zero_readback():
    executor = _Executor()
    result = await raw.RawLakeDeletionAuthority(executor=executor).execute(_request())

    assert result.status == "completed"
    assert result.retryable is False
    assert {item.prefix for item in result.prefix_receipts} == {
        "events/sim/tenant-a/", "trajectories/sim/tenant-a/"}
    assert all(item.bucket == "map-raw" and item.deleted == 3 and item.remaining == 0
               for item in result.prefix_receipts)
    assert all(item.completed_at == NOW for item in result.prefix_receipts)
    assert result.completed_at == NOW
    assert {call[2] for call in executor.calls} == {
        "events/sim/tenant-a/", "trajectories/sim/tenant-a/"}
    assert all(call[1] == "map-raw" and call[3:] == (
        "tenant-a", "sim", "raw-delete-1", "a" * 64, "privacy-review", "v1")
               for call in executor.calls)


@pytest.mark.asyncio
@pytest.mark.parametrize("delete_overrides, readback_overrides, code", [
    ({"completed_at": None}, {}, "delete_receipt_invalid"),
    ({"extra": "no"}, {}, "delete_receipt_malformed"),
    ({"tenant_id": "tenant-b"}, {}, "delete_receipt_scope_conflict"),
    ({"ledger_request_fingerprint": "b" * 64}, {}, "delete_receipt_scope_conflict"),
    ({"completed_at": datetime(2026, 8, 24, 12)}, {}, "delete_receipt_invalid"),
    ({"deleted": True}, {}, "delete_receipt_invalid"),
    ({}, {"remaining": True}, "readback_receipt_invalid"),
    ({}, {"checked_at": None}, "readback_receipt_invalid"),
    ({}, {"prefix": "events/sim/tenant-b/"}, "readback_receipt_scope_conflict"),
    ({}, {"ledger_request_fingerprint": "b" * 64}, "readback_receipt_scope_conflict"),
    ({}, {"checked_at": datetime(2026, 8, 24, 12)}, "readback_receipt_invalid"),
])
async def test_bad_scoped_or_naive_executor_receipt_is_secret_free_partial(
        delete_overrides, readback_overrides, code):
    result = await raw.RawLakeDeletionAuthority(
        executor=_Executor(delete_overrides=delete_overrides,
                           readback_overrides=readback_overrides)).execute(_request())

    assert result.status == "partial"
    assert result.retryable is True
    assert result.error_code == code
    assert result.completed_at is None
    assert "must-not-leak" not in str(result)


@pytest.mark.asyncio
async def test_exception_retry_and_success_replay_are_not_reexecuted():
    executor = _Executor(boom=True)
    authority = raw.RawLakeDeletionAuthority(executor=executor)
    failed = await authority.execute(_request())
    assert failed.status == "partial" and failed.error_code == "executor_failed"
    assert "must-not-leak" not in str(failed)

    executor.boom = False
    completed = await authority.execute(_request())
    replay = await authority.execute(_request())
    assert completed.status == "completed"
    assert replay is completed
    assert len(executor.calls) == 5  # failed first prefix, then two successful prefix pairs
    with pytest.raises(raw.RawLakeDeletionError, match="request_payload_conflict"):
        await authority.execute(_request(env="prod"))
    assert len(executor.calls) == 5


def test_request_rejects_cross_tenant_unaware_or_unsafe_approval_identity():
    with pytest.raises(raw.RawLakeDeletionError, match="approval_tenant_scope_conflict"):
        _request(approval_tenant_id="tenant-b")
    with pytest.raises(raw.RawLakeDeletionError, match="approved_at_timezone_required"):
        _request(approved_at=datetime(2026, 8, 24, 12))
    for field in ("request_id", "tenant_id", "approval_authority", "approval_version"):
        with pytest.raises(raw.RawLakeDeletionError, match=f"{field}_invalid"):
            _request(**{field: "https://user:password@example.invalid"})
    for invalid in ("A" * 64, "a" * 63, "not-a-fingerprint"):
        with pytest.raises(raw.RawLakeDeletionError,
                           match="ledger_request_fingerprint_invalid"):
            _request(ledger_request_fingerprint=invalid)


@pytest.mark.asyncio
async def test_real_deletion_request_fingerprint_binds_raw_layer_without_replacing_delivery_fingerprint():
    ledger_request = DeletionRequest(
        request_id="raw-delete-1", tenant_id="tenant-a", env="sim",
        scope="full", approval_ref="approval-raw-1")
    request = _request(ledger_request_fingerprint=ledger_request.fingerprint)

    result = await raw.RawLakeDeletionAuthority(executor=_Executor()).execute(request)

    assert result.status == "completed"
    assert result.ledger_request_fingerprint == ledger_request.fingerprint
    assert result.fingerprint != ledger_request.fingerprint
    assert {item.ledger_request_fingerprint for item in result.prefix_receipts} == {
        ledger_request.fingerprint}


def _storage_adapter(*, enabled, clock=lambda: NOW):
    return raw.RawLakeStorageExecutor(
        execution_enabled=enabled, clock=clock,
        authority="privacy-review", authority_version="v1")


@pytest.mark.asyncio
async def test_concrete_adapter_disabled_fails_closed_without_calling_lake(monkeypatch):
    calls = []

    async def forbidden(*args):
        calls.append(args)
        raise AssertionError("disabled adapter must not contact storage")

    monkeypatch.setattr(raw.lake, "list_prefix", forbidden)
    monkeypatch.setattr(raw.lake, "delete_prefix", forbidden)

    result = await raw.RawLakeDeletionAuthority(
        executor=_storage_adapter(enabled=False)).execute(_request())

    assert result.status == "partial"
    assert result.error_code == "storage_execution_disabled"
    assert calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("bad_key", [
    "events/sim/tenant-b/not-in-approved-scope.ndjson",
    "events/sim/tenant-a/credential=must-not-leak.ndjson",
    "events/sim/tenant-a/control\x00key.ndjson",
])
async def test_concrete_adapter_blocks_wrong_or_unsafe_inventory_before_delete(
        monkeypatch, bad_key):
    calls = []

    async def fake_list(bucket, prefix):
        calls.append(("list", bucket, prefix))
        return [bad_key]

    async def forbidden_delete(bucket, prefix):
        calls.append(("delete", bucket, prefix))
        raise AssertionError("wrong inventory must stop before delete")

    monkeypatch.setattr(raw.lake, "list_prefix", fake_list)
    monkeypatch.setattr(raw.lake, "delete_prefix", forbidden_delete)

    result = await raw.RawLakeDeletionAuthority(
        executor=_storage_adapter(enabled=True)).execute(_request())

    assert result.status == "partial"
    assert result.error_code == "inventory_scope_invalid"
    assert result.prefix_receipts == ()
    assert "must-not-leak" not in str(result)
    assert [call[0] for call in calls] == ["list"]


@pytest.mark.asyncio
async def test_concrete_adapter_rejects_delete_count_mismatch_without_readback(monkeypatch):
    calls = []

    async def fake_list(bucket, prefix):
        calls.append(("list", bucket, prefix))
        return [f"{prefix}object.ndjson"]

    async def fake_delete(bucket, prefix):
        calls.append(("delete", bucket, prefix))
        return 0

    monkeypatch.setattr(raw.lake, "list_prefix", fake_list)
    monkeypatch.setattr(raw.lake, "delete_prefix", fake_delete)

    result = await raw.RawLakeDeletionAuthority(
        executor=_storage_adapter(enabled=True)).execute(_request())

    assert result.status == "partial"
    assert result.error_code == "delete_count_mismatch"
    assert [call[0] for call in calls] == ["list", "delete"]


@pytest.mark.asyncio
async def test_concrete_adapter_requires_post_delete_empty_readback(monkeypatch):
    calls = []

    async def fake_list(bucket, prefix):
        calls.append(("list", bucket, prefix))
        return [f"{prefix}object.ndjson"]

    async def fake_delete(bucket, prefix):
        calls.append(("delete", bucket, prefix))
        return 1

    monkeypatch.setattr(raw.lake, "list_prefix", fake_list)
    monkeypatch.setattr(raw.lake, "delete_prefix", fake_delete)

    result = await raw.RawLakeDeletionAuthority(
        executor=_storage_adapter(enabled=True)).execute(_request())

    assert result.status == "partial"
    assert result.error_code == "readback_not_empty"
    assert [call[0] for call in calls] == ["list", "delete", "list"]


@pytest.mark.asyncio
async def test_concrete_adapter_uses_exact_inventory_delete_and_empty_readback(monkeypatch):
    objects = {
        "events/sim/tenant-a/": ["events/sim/tenant-a/a.ndjson"],
        "trajectories/sim/tenant-a/": ["trajectories/sim/tenant-a/a.parquet"],
    }
    calls = []

    async def fake_list(bucket, prefix):
        calls.append(("list", bucket, prefix))
        return list(objects[prefix])

    async def fake_delete(bucket, prefix):
        calls.append(("delete", bucket, prefix))
        count = len(objects[prefix])
        objects[prefix] = []
        return count

    monkeypatch.setattr(raw.lake, "list_prefix", fake_list)
    monkeypatch.setattr(raw.lake, "delete_prefix", fake_delete)

    result = await raw.RawLakeDeletionAuthority(
        executor=_storage_adapter(enabled=True)).execute(_request())

    assert result.status == "completed"
    assert result.completed_at == NOW
    assert [call[0] for call in calls] == [
        "list", "delete", "list", "list", "delete", "list"]
    assert {call[1] for call in calls} == {"map-raw"}
    assert {call[2] for call in calls} == set(objects)
