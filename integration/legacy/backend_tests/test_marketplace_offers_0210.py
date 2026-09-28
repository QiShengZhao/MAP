from __future__ import annotations

import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260912_0210_marketplace_offer_identity_fields.py"
)


def _migration():
    spec = importlib.util.spec_from_file_location("marketplace_offer_0210", MIGRATION_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _run(connection, callback):
    with Operations.context(MigrationContext.configure(connection)):
        callback()


def _create_legacy_offer_table(connection):
    connection.execute(text(
        """
        CREATE TABLE marketplace_offers (
            id VARCHAR(36) PRIMARY KEY,
            tenant_id VARCHAR(36) NOT NULL,
            catalog_product_id VARCHAR(36) NOT NULL,
            seller_tenant_id VARCHAR(36) NOT NULL,
            product_id VARCHAR(36) NOT NULL,
            variant_id VARCHAR(36) NOT NULL DEFAULT '',
            condition VARCHAR(16) NOT NULL DEFAULT 'new',
            identity_hash VARCHAR(64) NOT NULL,
            source_snapshot JSON NOT NULL DEFAULT '{}',
            active BOOLEAN NOT NULL DEFAULT TRUE
        )
        """
    ))
    connection.execute(text(
        "INSERT INTO marketplace_offers (id, tenant_id, catalog_product_id, "
        "seller_tenant_id, product_id, identity_hash) "
        "VALUES ('offer-1', 'platform', 'master', 'seller', 'sku-1', :hash)"
    ), {"hash": "0" * 64})


def test_0210_sqlite_backfills_legacy_semantics_and_round_trips(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/offers.db")
    migration = _migration()
    with engine.begin() as connection:
        _create_legacy_offer_table(connection)
        _run(connection, migration.upgrade)
        row = connection.execute(text(
            "SELECT match_basis, match_evidence, version FROM marketplace_offers"
        )).one()
        assert row[0] == ""
        assert row[1] in ({}, "{}")
        assert row[2] == 1
        columns = {item["name"]: item for item in inspect(connection).get_columns("marketplace_offers")}
        assert columns["match_basis"]["nullable"] is False
        assert columns["match_evidence"]["nullable"] is False
        assert columns["version"]["nullable"] is False
        _run(connection, migration.downgrade)
        remaining = {item["name"] for item in inspect(connection).get_columns("marketplace_offers")}
        assert {"match_basis", "match_evidence", "version"}.isdisjoint(remaining)
    engine.dispose()


def test_0210_sqlite_existing_mismatch_fails_closed(tmp_path):
    engine = create_engine(f"sqlite:///{tmp_path}/offers-mismatch.db")
    migration = _migration()
    with engine.begin() as connection:
        _create_legacy_offer_table(connection)
        connection.execute(text("ALTER TABLE marketplace_offers ADD COLUMN version VARCHAR(16) NOT NULL DEFAULT '1'"))
        with pytest.raises(RuntimeError, match="version definition mismatch"):
            _run(connection, migration.upgrade)
    engine.dispose()


@pytest.mark.skipif(not os.environ.get("CATALOG_SEARCH_TEST_URL"), reason="requires isolated PostgreSQL")
def test_0210_postgres_upgrade_downgrade_and_preexisting_negative():
    url = os.environ["CATALOG_SEARCH_TEST_URL"]
    engine = create_engine(url)
    migration = _migration()
    schema = f"offers_0210_{uuid4().hex}"
    with engine.connect() as connection:
        transaction = connection.begin()
        try:
            connection.execute(text(f'CREATE SCHEMA "{schema}"'))
            connection.execute(text(f'SET LOCAL search_path TO "{schema}", public'))
            _create_legacy_offer_table(connection)
            _run(connection, migration.upgrade)
            assert connection.execute(text(
                "SELECT match_basis, match_evidence, version FROM marketplace_offers"
            )).one() == ("", {}, 1)
            _run(connection, migration.downgrade)

            connection.execute(text("DROP TABLE marketplace_offers"))
            _create_legacy_offer_table(connection)
            connection.execute(text(
                "ALTER TABLE marketplace_offers ADD COLUMN version VARCHAR(16) NOT NULL DEFAULT '1'"
            ))
            with pytest.raises(RuntimeError, match="version definition mismatch"):
                _run(connection, migration.upgrade)
        finally:
            transaction.rollback()
    engine.dispose()
