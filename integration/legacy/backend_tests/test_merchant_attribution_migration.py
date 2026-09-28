"""Execute the attribution migration against disposable PostgreSQL state."""
import importlib.util
import os
from pathlib import Path
import uuid

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import inspect, text
from sqlalchemy.ext.asyncio import create_async_engine


@pytest.mark.asyncio
async def test_attribution_upgrade_preserves_unattributable_history():
    url = os.environ.get("MERCHANT_BEHAVIOR_RLS_TEST_URL")
    if not url:
        pytest.skip("requires isolated PostgreSQL database")
    engine = create_async_engine(url.replace("postgresql+psycopg://", "postgresql+asyncpg://"))
    path = Path(__file__).resolve().parents[3] / "integration/legacy/thor_alembic_versions/20260910_0198_merchant_analytics_attribution.py"
    spec = importlib.util.spec_from_file_location("merchant_attribution_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert migration.revision == "0198" and migration.down_revision == "0197"
    schema = "migration_" + uuid.uuid4().hex
    try:
        async with engine.connect() as connection:
            transaction = await connection.begin()
            try:
                await connection.execute(text(f"CREATE SCHEMA {schema}"))
                await connection.execute(text(f"SET LOCAL search_path TO {schema}"))
                await connection.execute(text("""
                    CREATE TABLE analytics_events (
                        id text PRIMARY KEY, tenant_id text NOT NULL, env text,
                        source text, event text, consent text, occurred_at timestamp
                    )
                """))
                await connection.execute(text("""
                    INSERT INTO analytics_events VALUES
                    ('historical', 'platform', 'prod', 'shopfront',
                     'product_view', 'granted', CURRENT_TIMESTAMP)
                """))

                def upgrade(sync_connection):
                    migration.op = Operations(MigrationContext.configure(sync_connection))
                    migration.upgrade()
                    migration.upgrade()
                    indexes = inspect(sync_connection).get_indexes("analytics_events")
                    matching = [item for item in indexes if item["name"] == "ix_analytics_events_seller_funnel_window"]
                    assert len(matching) == 1
                    assert matching[0]["column_names"] == [
                        "seller_tenant_id", "env", "source", "event", "consent", "occurred_at",
                    ]

                await connection.run_sync(upgrade)
                rows = (await connection.execute(text(
                    "SELECT id, tenant_id, seller_tenant_id FROM analytics_events"
                ))).all()
                assert rows == [("historical", "platform", None)]
            finally:
                await transaction.rollback()
    finally:
        await engine.dispose()
