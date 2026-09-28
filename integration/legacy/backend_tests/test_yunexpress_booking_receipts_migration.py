"""Regression coverage for the 0185 ERP booking-evidence migration.

The ordinary migration-chain test starts from current ``Base.metadata`` in
revision 0001, so it cannot prove that an already-deployed 0184 database gains
the new table/column.  This fixture deliberately creates the pre-0185 ERP
shape and upgrades only the new revision.
"""
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, inspect, text


ROOT = Path(__file__).resolve().parents[1]


def _config(db_path: Path) -> Config:
    config = Config(str(ROOT / "alembic.ini"))
    config.set_main_option("script_location", str(ROOT / "alembic"))
    config.set_main_option("sqlalchemy.url", f"sqlite:///{db_path.as_posix()}")
    return config


def test_0185_adds_receipt_table_and_order_shipment_dto_to_0184_schema(
    tmp_path, monkeypatch
):
    db_path = tmp_path / "erp-0184.db"
    # ``alembic/env.py`` obtains the runtime URL from DATABASE_URL rather than
    # the Config object's sqlalchemy.url.  Point that setting at this isolated
    # pre-0185 fixture so the command upgrades exactly this database.
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE erp_fulfillment_sagas (
                    id VARCHAR(36) NOT NULL PRIMARY KEY,
                    tenant_id VARCHAR(36) NOT NULL,
                    batch_id VARCHAR(36) NOT NULL,
                    order_id VARCHAR(64) NOT NULL,
                    operation_key VARCHAR(128) NOT NULL,
                    tracking_no VARCHAR(128) NOT NULL DEFAULT ''
                )
            """))
            conn.execute(text("""
                CREATE TABLE alembic_version (
                    version_num VARCHAR(32) NOT NULL PRIMARY KEY
                )
            """))
            conn.execute(text("INSERT INTO alembic_version (version_num) "
                              "VALUES ('0184')"))

        command.upgrade(_config(db_path), "0185")
        inspector = inspect(engine)
        assert "erp_yunexpress_booking_receipts" in inspector.get_table_names()
        assert "order_shipment_id" in {
            column["name"]
            for column in inspector.get_columns("erp_fulfillment_sagas")
        }
        receipt_columns = {
            column["name"]
            for column in inspector.get_columns("erp_yunexpress_booking_receipts")
        }
        assert {
            "tenant_id", "batch_id", "saga_id", "order_id", "provider",
            "service_code", "customer_order_no", "destination_country",
            "tracking_no", "payload_sha256", "provider_accepted_at", "status",
        } <= receipt_columns
        unique_sets = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(
                "erp_yunexpress_booking_receipts")
        }
        assert ("tenant_id", "saga_id") in unique_sets
        assert ("tenant_id", "batch_id", "order_id") in unique_sets
        assert ("tenant_id", "tracking_no") in unique_sets
    finally:
        engine.dispose()
