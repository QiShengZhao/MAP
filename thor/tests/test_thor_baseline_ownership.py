"""A fresh Thor baseline contains only Thor ORM and rejects silent adoption."""
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

import pytest
from sqlalchemy import create_engine, inspect, text


REVISION = (Path(__file__).resolve().parents[1] / "alembic/versions"
            / "20260927_thor_0001_baseline.py")
spec = spec_from_file_location("thor_fresh_baseline", REVISION)
baseline = module_from_spec(spec)
spec.loader.exec_module(baseline)


def test_fresh_baseline_creates_frozen_thor_tables(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        monkeypatch.setattr(baseline.op, "get_bind", lambda: connection)
        assert baseline._schema_digest() == baseline.EXPECTED_SCHEMA_DIGEST
        baseline.upgrade()
        tables = set(inspect(connection).get_table_names())
        assert tables == set(baseline.Base.metadata.tables)
        assert "version_operation_outbox" in tables
        assert "erp_outbox_events" not in tables
        with pytest.raises(RuntimeError, match="empty database"):
            baseline.upgrade()


def test_fresh_baseline_refuses_legacy_database(monkeypatch):
    engine = create_engine("sqlite:///:memory:")
    with engine.begin() as connection:
        connection.execute(text("CREATE TABLE legacy_commerce (id integer)"))
        monkeypatch.setattr(baseline.op, "get_bind", lambda: connection)
        with pytest.raises(RuntimeError, match="legacy adoption"):
            baseline.upgrade()
        assert inspect(connection).get_table_names() == ["legacy_commerce"]
