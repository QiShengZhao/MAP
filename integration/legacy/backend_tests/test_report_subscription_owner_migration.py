"""Idempotent, non-destructive transfer from legacy Shop Support to Thor."""

from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy import create_engine, func, select


ROOT = Path(__file__).resolve().parents[3]


def _prepare_database(path: Path):
    from thor.domain.report_models import ReportSubscription

    engine = create_engine(f"sqlite:///{path}")
    ReportSubscription.__table__.create(engine, checkfirst=True)
    return engine


@pytest.mark.asyncio
async def test_copy_is_idempotent_and_preserves_the_legacy_source(tmp_path):
    from thor.domain.report_models import ReportSubscription
    from thor.scripts.migrate_report_subscriptions import migrate

    source_path, target_path = tmp_path / "legacy-support.db", tmp_path / "thor-platform.db"
    source, target = _prepare_database(source_path), _prepare_database(target_path)
    row = ReportSubscription(
        id="sub-1", tenant_id="tenant-1", user_id="user-1",
        report_type="merchant_daily", channel="email", schedule="daily",
        parameters={"recipient": "owner@example.test"}, enabled=True,
        idempotency_key="request-1", last_sent_at=datetime(2026, 9, 1),
        created_at=datetime(2026, 8, 1), updated_at=datetime(2026, 8, 2),
    )
    with source.begin() as conn:
        conn.execute(ReportSubscription.__table__.insert().values(
            **{column.name: getattr(row, column.name)
               for column in ReportSubscription.__table__.columns}))
    source.dispose()
    target.dispose()

    source_url = f"sqlite+aiosqlite:///{source_path}"
    target_url = f"sqlite+aiosqlite:///{target_path}"
    first = await migrate(source_url, target_url, mode="copy")
    second = await migrate(source_url, target_url, mode="copy")
    verified = await migrate(source_url, target_url, mode="verify")

    assert first["copied"] == 1
    assert second["copied"] == 0
    assert verified["matched"] == 1
    source, target = _prepare_database(source_path), _prepare_database(target_path)
    with source.connect() as conn:
        assert conn.scalar(select(func.count()).select_from(
            ReportSubscription.__table__)) == 1
    with target.connect() as conn:
        copied = conn.execute(select(ReportSubscription.__table__)).mappings().one()
        assert copied["parameters"] == {"recipient": "owner@example.test"}
    source.dispose()
    target.dispose()


@pytest.mark.asyncio
async def test_copy_rejects_same_id_with_divergent_payload(tmp_path):
    from thor.domain.report_models import ReportSubscription
    from thor.scripts.migrate_report_subscriptions import MigrationError, migrate

    source_path, target_path = tmp_path / "source.db", tmp_path / "target.db"
    source, target = _prepare_database(source_path), _prepare_database(target_path)
    for engine, recipient in ((source, "old@example.test"), (target, "new@example.test")):
        with engine.begin() as conn:
            conn.execute(ReportSubscription.__table__.insert().values(
                id="same-id", tenant_id="tenant-1", user_id="user-1",
                report_type="merchant_daily", channel="email", schedule="daily",
                parameters={"recipient": recipient}, enabled=True,
                idempotency_key="request-1", created_at=datetime(2026, 8, 1),
                updated_at=datetime(2026, 8, 1)))
    source.dispose()
    target.dispose()

    with pytest.raises(MigrationError, match="divergent rows"):
        await migrate(f"sqlite+aiosqlite:///{source_path}",
                      f"sqlite+aiosqlite:///{target_path}", mode="copy")


@pytest.mark.asyncio
async def test_copy_refuses_identical_physical_database(tmp_path):
    from thor.scripts.migrate_report_subscriptions import MigrationError, migrate

    path = tmp_path / "same.db"
    engine = _prepare_database(path)
    engine.dispose()
    url = f"sqlite+aiosqlite:///{path}"
    with pytest.raises(MigrationError, match="same physical database"):
        await migrate(url, url, mode="copy")
