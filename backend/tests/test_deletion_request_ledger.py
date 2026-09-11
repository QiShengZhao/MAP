"""3H5 durable four-layer deletion request authority (SQLite only)."""
from dataclasses import replace
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.intelligence.governance.deletion_ledger import (
    DeletionLayerReceipt,
    DeletionLedgerError,
    DeletionRequest,
    DeletionRequestLedger,
)
from thor.domain.deletion_ledger_models import DeletionLayerRecord, DeletionRequestRecord
from thor_platform.db_bindings import PLATFORM


def _request(**overrides):
    value = {
        "request_id": "delete-001", "tenant_id": "tenant-1", "env": "sim",
        "scope": "full", "approval_ref": "approval-001",
    }
    value.update(overrides)
    return DeletionRequest(**value)


def _receipt(layer, request, *, state="completed", receipt_id=None):
    return DeletionLayerReceipt(
        layer=layer, state=state, receipt_id=receipt_id or f"{layer}-receipt-1",
        summary_sha256="a" * 64,
        request_id=request.request_id,
        tenant_id=request.tenant_id,
        env=request.env,
        request_fingerprint=request.fingerprint,
    )


def test_0150_migration_upgrades_a_stamped_isolated_sqlite_database(tmp_path, monkeypatch):
    """0150 is independently executable; no current-model create_all shortcut."""
    db_path = tmp_path / "ledger-0150.db"
    backend_root = Path(__file__).resolve().parents[2] / "thor"
    config = Config(str(backend_root / "alembic.ini"))
    config.set_main_option("script_location", str(backend_root / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")

    command.stamp(config, "0149")
    command.upgrade(config, "0150")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        tables = set(inspect(engine).get_table_names())
    finally:
        engine.dispose()
    assert {"deletion_request_ledger", "deletion_layer_ledger"} <= tables


@pytest.mark.asyncio
async def test_request_is_durable_cross_session_idempotent_and_immutable(db_engines):
    factory = async_sessionmaker(db_engines[PLATFORM], expire_on_commit=False)
    request = _request()
    async with factory() as first:
        view = await DeletionRequestLedger(first).schedule(request)
        await first.commit()
    assert view.status == "pending" and view.retryable is True
    assert set(view.layers) == {"pg", "lake", "doris", "dataset"}

    async with factory() as second:
        replay = await DeletionRequestLedger(second).schedule(request)
        assert replay == view
        with pytest.raises(DeletionLedgerError, match="immutable"):
            await DeletionRequestLedger(second).schedule(
                _request(approval_ref="approval-mutated"))
        row = await second.scalar(select(DeletionRequestRecord).where(
            DeletionRequestRecord.request_id == request.request_id))
        assert row.fingerprint == request.fingerprint and not hasattr(row, "payload")


@pytest.mark.asyncio
async def test_four_layers_are_required_and_failures_stay_retryable(db_session):
    ledger = DeletionRequestLedger(db_session)
    request = _request()
    await ledger.schedule(request)
    for layer in ("pg", "lake", "doris"):
        view = await ledger.record(request, _receipt(layer, request))
        assert view.status == "partial" and view.retryable is True
    failed = await ledger.record(request, _receipt("dataset", request, state="failed"))
    assert failed.status == "failed" and failed.retryable is True
    completed = await ledger.record(
        request, _receipt("dataset", request, receipt_id="dataset-retry"))
    assert completed.status == "completed" and completed.retryable is False
    assert all(layer.state == "completed" for layer in completed.layers.values())


@pytest.mark.asyncio
async def test_same_id_mutation_is_rejected_before_layer_state_can_change(db_session):
    ledger = DeletionRequestLedger(db_session)
    request = _request()
    await ledger.schedule(request)
    partial = await ledger.record(request, _receipt("pg", request))
    assert partial.layers["dataset"].state == "pending"

    with pytest.raises(DeletionLedgerError, match="scope does not match"):
        await ledger.record(
            _request(tenant_id="other-tenant"), _receipt("dataset", request))

    replay = await ledger.schedule(request)
    assert replay.status == "partial"
    assert replay.layers["pg"].state == "completed"
    assert replay.layers["dataset"].state == "pending"


@pytest.mark.asyncio
@pytest.mark.parametrize("field,value", [
    ("request_id", "delete-other"),
    ("tenant_id", "other-tenant"),
    ("env", "prod"),
    ("request_fingerprint", "b" * 64),
])
async def test_receipt_must_bind_exact_request_scope_before_mutation(
        db_session, field, value):
    ledger = DeletionRequestLedger(db_session)
    request = _request()
    await ledger.schedule(request)
    receipt = replace(_receipt("pg", request), **{field: value})

    with pytest.raises(DeletionLedgerError, match="scope does not match"):
        await ledger.record(request, receipt)

    replay = await ledger.schedule(request)
    assert replay.status == "pending"
    assert replay.layers["pg"].state == "pending"


@pytest.mark.asyncio
async def test_mismatched_receipt_cannot_bootstrap_a_new_request(db_session):
    request = _request()
    receipt = replace(_receipt("pg", request), tenant_id="other-tenant")

    with pytest.raises(DeletionLedgerError, match="scope does not match"):
        await DeletionRequestLedger(db_session).record(request, receipt)

    assert await db_session.scalar(select(DeletionRequestRecord)) is None
    assert await db_session.scalar(select(DeletionLayerRecord)) is None


@pytest.mark.asyncio
async def test_unknown_extra_and_secret_shaped_inputs_fail_before_any_mutation(db_session):
    ledger = DeletionRequestLedger(db_session)
    with pytest.raises(DeletionLedgerError):
        await ledger.schedule({"request_id": "bad"})
    with pytest.raises(DeletionLedgerError):
        await ledger.schedule(_request(approval_ref="Bearer raw-secret"))
    with pytest.raises(DeletionLedgerError):
        await ledger.schedule(_request(approval_ref="approver@domain"))
    with pytest.raises(DeletionLedgerError):
        _receipt("pg", _request(), receipt_id="receipt\\opaque")
    with pytest.raises(TypeError):
        DeletionRequest(**{**_request().__dict__, "unexpected": True})
    assert await db_session.scalar(select(DeletionRequestRecord)) is None
