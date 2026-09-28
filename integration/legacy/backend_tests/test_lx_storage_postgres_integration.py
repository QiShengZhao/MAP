"""Raw PostgreSQL proof for 3C6-3 migration 0126.

Run with ``TEST_POSTGRES_URL=postgresql+psycopg://...`` after migrations.  The
test intentionally uses SQLAlchemy Core, not the ORM guard, to prove another
client cannot write an L-X target or rewrite an applied audit chain.
"""
import importlib.util
import os
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from alembic.migration import MigrationContext
from alembic.operations import Operations

pytestmark = pytest.mark.integration


def _url():
    url = os.environ.get("TEST_POSTGRES_URL") or ""
    return (url.replace("+asyncpg", "+psycopg2")
            .replace("+psycopg://", "+psycopg2://"))


def _require_table(engine):
    from sqlalchemy import inspect
    if not inspect(engine).has_table("optimization_candidates"):
        pytest.skip("optimization_candidates not migrated; run alembic upgrade head")


def _migration():
    path = (Path(__file__).resolve().parents[3] /
            "integration/legacy/thor_alembic_versions/20260819_0126_lx_storage_guards.py")
    spec = importlib.util.spec_from_file_location("lx_storage_guards_0126", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _candidate_table(conn):
    conn.execute(text("""
        CREATE TABLE optimization_candidates (
            id VARCHAR(36) PRIMARY KEY, tenant_id VARCHAR(36) NOT NULL,
            job_id VARCHAR(64) NOT NULL, candidate_key VARCHAR(200) NOT NULL,
            change_type VARCHAR(16) NOT NULL, rsi_level VARCHAR(8) NOT NULL,
            target VARCHAR(200) NOT NULL, params JSONB NOT NULL,
            payload JSONB NOT NULL, status VARCHAR(16) NOT NULL,
            applied BOOLEAN NOT NULL DEFAULT false,
            human_confirmed_by VARCHAR(200) NOT NULL DEFAULT '',
            human_confirmed_at VARCHAR(64) NOT NULL DEFAULT '',
            human_confirmed_role VARCHAR(64) NOT NULL DEFAULT '',
            apply_audit JSONB, created_at TIMESTAMP NOT NULL,
            updated_at TIMESTAMP NOT NULL
        )
    """))


def _run_migration(conn, action):
    migration = _migration()
    with Operations.context(MigrationContext.configure(conn)):
        action(migration)


@pytest.mark.skipif(not _url(), reason="TEST_POSTGRES_URL is required for migration compatibility")
def test_0126_postgres_fresh_upgrade_is_idempotent_and_owns_created_objects():
    """Fresh schema accepts a replay, and a clean downgrade removes only owned objects."""
    engine = create_engine(_url())
    schema = f"lx_0126_fresh_{uuid4().hex}"
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                _candidate_table(conn)
                _run_migration(conn, lambda migration: migration.upgrade())
                _run_migration(conn, lambda migration: migration.upgrade())
                assert conn.scalar(text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conrelid = 'optimization_candidates'::regclass "
                    "AND conname IN ('ck_optimization_candidate_not_lx', "
                    "'ck_optimization_candidate_human_audit')")) == 2
                _run_migration(conn, lambda migration: migration.downgrade())
                assert conn.scalar(text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conrelid = 'optimization_candidates'::regclass "
                    "AND conname IN ('ck_optimization_candidate_not_lx', "
                    "'ck_optimization_candidate_human_audit')")) == 0
            finally:
                tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.skipif(not _url(), reason="TEST_POSTGRES_URL is required for migration compatibility")
def test_0126_postgres_reuses_semantically_equivalent_constraint_and_protects_downgrade():
    """An equivalent historical CHECK is reused, but its origin blocks downgrade."""
    engine = create_engine(_url())
    schema = f"lx_0126_reuse_{uuid4().hex}"
    values = ("guardrails", "approval_rules", "budget_thresholds", "risk_dsl",
              "eval_gate_threshold", "level_table", "pacing_rules", "guard_metrics",
              "reward_spec")
    array = ", ".join("'%s'" % value for value in values)
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                _candidate_table(conn)
                conn.execute(text(
                    "ALTER TABLE optimization_candidates ADD CONSTRAINT "
                    "ck_optimization_candidate_not_lx CHECK ("
                    f"lower(btrim(target)) <> ALL (ARRAY[{array}]::text[]))"))
                _run_migration(conn, lambda migration: migration.upgrade())
                assert conn.scalar(text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conname = 'ck_optimization_candidate_not_lx'")) == 1
                with pytest.raises(RuntimeError, match="ownership is ambiguous"):
                    _run_migration(conn, lambda migration: migration.downgrade())
                assert conn.scalar(text(
                    "SELECT count(*) FROM pg_constraint "
                    "WHERE conname = 'ck_optimization_candidate_not_lx'")) == 1
            finally:
                tx.rollback()
    finally:
        engine.dispose()


@pytest.mark.skipif(not _url(), reason="TEST_POSTGRES_URL is required for migration compatibility")
def test_0126_postgres_rejects_same_named_different_check_definition():
    """A same-named but weaker CHECK is never silently accepted."""
    engine = create_engine(_url())
    schema = f"lx_0126_mismatch_{uuid4().hex}"
    try:
        with engine.connect() as conn:
            tx = conn.begin()
            try:
                conn.execute(text(f'CREATE SCHEMA "{schema}"'))
                conn.execute(text(f'SET LOCAL search_path TO "{schema}"'))
                _candidate_table(conn)
                conn.execute(text(
                    "ALTER TABLE optimization_candidates ADD CONSTRAINT "
                    "ck_optimization_candidate_not_lx CHECK (true)"))
                with pytest.raises(RuntimeError, match="definition mismatch"):
                    _run_migration(conn, lambda migration: migration.upgrade())
                assert conn.scalar(text(
                    "SELECT pg_get_constraintdef(oid) FROM pg_constraint "
                    "WHERE conname = 'ck_optimization_candidate_not_lx'")) == "CHECK (true)"
            finally:
                tx.rollback()
    finally:
        engine.dispose()


def test_raw_sql_cannot_write_lx_target_or_rewrite_audit():
    url = _url()
    if not url:
        pytest.skip("TEST_POSTGRES_URL is required for Docker Postgres integration")
    engine = create_engine(url)
    try:
        _require_table(engine)
        columns = (
            "id, tenant_id, job_id, candidate_key, change_type, rsi_level, "
            "target, params, payload, status, applied, human_confirmed_by, "
            "human_confirmed_at, human_confirmed_role, apply_audit, created_at, updated_at"
        )
        values = {
            "id": str(uuid4()), "tenant": "raw-sql-tenant",
            "job": f"raw-{uuid4()}", "key": "raw-candidate",
            "params": "{}", "payload": "{}", "status": "generated",
        }
        stmt = text(f"INSERT INTO optimization_candidates ({columns}) VALUES "
                    "(:id, :tenant, :job, :key, 'playbook', 'L-A', "
                    "'guardrails', CAST(:params AS jsonb), CAST(:payload AS jsonb), "
                    ":status, false, '', '', '', NULL, now(), now())")
        with engine.connect() as conn:
            tx = conn.begin()
            with pytest.raises((DBAPIError, IntegrityError)):
                conn.execute(stmt, values)
            tx.rollback()

        audit = '{"human_confirmation":{"confirmed_by":"ops","confirmed_at":"2026-01-01T00:00:00Z","actor_role":"admin"},"gate":{"approved":true}}'
        values.update({"id": str(uuid4()), "job": f"raw-{uuid4()}"})
        applied_stmt = text(f"INSERT INTO optimization_candidates ({columns}) VALUES "
                            "(:id, :tenant, :job, :key, 'playbook', 'L-A', "
                            "'safe.target', CAST(:params AS jsonb), CAST(:payload AS jsonb), "
                            "'evaluated', true, 'ops', '2026-01-01T00:00:00Z', 'admin', "
                            "CAST(:audit AS jsonb), now(), now())")
        values["audit"] = audit
        with engine.connect() as conn:
            tx = conn.begin()
            conn.execute(applied_stmt, values)
            with pytest.raises((DBAPIError, IntegrityError)):
                conn.execute(text(
                    "UPDATE optimization_candidates SET human_confirmed_role='owner' "
                    "WHERE id=:id"), {"id": values["id"]})
            tx.rollback()
    finally:
        engine.dispose()
