"""The deployed thor_0001 definition must survive runtime ownership changes."""
import ast
import hashlib
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, create_mock_engine, inspect


REVISION = (Path(__file__).resolve().parents[1] / "alembic/versions"
            / "20260927_thor_0001_baseline.py")


def load_baseline():
    spec = spec_from_file_location("thor_frozen_authority_baseline", REVISION)
    baseline = module_from_spec(spec)
    spec.loader.exec_module(baseline)
    return baseline


def test_baseline_has_no_runtime_schema_imports():
    tree = ast.parse(REVISION.read_text())
    imports = [node.module or "" for node in ast.walk(tree)
               if isinstance(node, ast.ImportFrom)]
    assert not any(name.startswith("thor.") for name in imports)


def test_frozen_schema_preserves_original_digest_and_postgres_ddl():
    baseline = load_baseline()
    assert baseline.revision == "thor_0001"
    assert baseline.down_revision is None
    assert baseline._schema_digest() == (
        "7879dd8eb7fa2fb09c6dadb3f7894f5f1297c0606d1c398b73456a60c8cf3770")
    assert len(baseline.Base.metadata.tables) == 108
    statements = []
    engine = create_mock_engine("postgresql://", lambda sql, *a, **kw:
                               statements.append(str(sql.compile(dialect=engine.dialect))))
    baseline.Base.metadata.create_all(engine, checkfirst=False)
    # Constraint/index sets have no order. Column order is covered by the old
    # metadata digest; normalize clause order for complete DDL comparison.
    normalize = lambda sql: "\n".join(sorted(
        line.strip().rstrip(",") for line in sql.splitlines() if line.strip()))
    assert hashlib.sha256("\n".join(sorted(map(normalize, statements))).encode()).hexdigest() == (
        "a5f1aa42a3f7f1cb49ebad2e70c80803c87aa4b0e554569eb77ab425f906cc5a")
    assert hashlib.sha256(baseline.RLS_SQL.encode()).hexdigest() == (
        "7914712f180debf13f8e064dfb24eb86bf52fa1ce86106252733fa314c2c7c62")


def test_fresh_baseline_survives_changed_runtime_metadata(monkeypatch):
    baseline = load_baseline()
    from thor.core.db_base import Base
    from thor.domain import models

    # Simulate a newly registered runtime table without editing shared models.
    from sqlalchemy import Column, Integer, Table
    runtime_table = Table("runtime_only_probe", Base.metadata,
                          Column("id", Integer, primary_key=True))
    try:
        engine = create_engine("sqlite:///:memory:")
        with engine.begin() as connection:
            monkeypatch.setattr(baseline, "op", Operations(MigrationContext.configure(connection)))
            baseline.upgrade()
            inspector = inspect(connection)
            tables = set(inspector.get_table_names())
            assert len(tables) == 108
            assert "seller_shops" in tables
            assert "runtime_only_probe" not in tables
            assert "commerce_kind" in {c["name"] for c in inspector.get_columns("tenants")}
    finally:
        Base.metadata.remove(runtime_table)
