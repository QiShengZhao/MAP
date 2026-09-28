"""Regression coverage for the 0186 Order refund-evidence migration."""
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


def test_0186_adds_immutable_order_refund_receipts_to_0185_schema(
        tmp_path, monkeypatch):
    """An already-deployed Order database receives the evidence ledger."""
    db_path = tmp_path / "order-0185.db"
    monkeypatch.setenv("DATABASE_URL", f"sqlite+aiosqlite:///{db_path.as_posix()}")
    engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with engine.begin() as conn:
            conn.execute(text("""
                CREATE TABLE orders (
                    id VARCHAR(36) NOT NULL PRIMARY KEY
                )
            """))
            conn.execute(text("""
                CREATE TABLE alembic_version (
                    version_num VARCHAR(32) NOT NULL PRIMARY KEY
                )
            """))
            conn.execute(text("INSERT INTO alembic_version (version_num) "
                              "VALUES ('0185')"))

        command.upgrade(_config(db_path), "0186")
        inspector = inspect(engine)
        assert "payment_refund_receipts" in inspector.get_table_names()
        columns = {
            column["name"]
            for column in inspector.get_columns("payment_refund_receipts")
        }
        assert {
            "tenant_id", "provider", "provider_refund_id", "order_id",
            "order_no", "payment_ref", "amount_cents",
            "cumulative_refunded_cents", "currency", "idempotency_key",
            "status", "source", "provider_verified_at",
            "verified_webhook_event_id", "webhook_verified_at", "created_at",
        } <= columns
        unique_sets = {
            tuple(constraint["column_names"])
            for constraint in inspector.get_unique_constraints(
                "payment_refund_receipts")
        }
        assert ("provider", "provider_refund_id") in unique_sets
        assert ("provider", "idempotency_key") in unique_sets
        assert ("order_id", "cumulative_refunded_cents") in unique_sets
        index_names = {
            index["name"]
            for index in inspector.get_indexes("payment_refund_receipts")
        }
        assert {
            "ix_payment_refund_receipts_order_id",
            "ix_payment_refund_receipts_payment_ref",
            "ix_payment_refund_receipts_verified_at",
        } <= index_names

        command.downgrade(_config(db_path), "0185")
        assert "payment_refund_receipts" not in inspect(engine).get_table_names()
    finally:
        engine.dispose()
