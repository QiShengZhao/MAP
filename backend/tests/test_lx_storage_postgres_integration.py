"""Raw PostgreSQL proof for 3C6-3 migration 0126.

Run with ``TEST_POSTGRES_URL=postgresql+psycopg://...`` after migrations.  The
test intentionally uses SQLAlchemy Core, not the ORM guard, to prove another
client cannot write an L-X target or rewrite an applied audit chain.
"""
import os
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError, IntegrityError

pytestmark = pytest.mark.integration


def _url():
    url = os.environ.get("TEST_POSTGRES_URL") or ""
    return url.replace("+asyncpg", "+psycopg2")


def _require_table(engine):
    from sqlalchemy import inspect
    if not inspect(engine).has_table("optimization_candidates"):
        pytest.skip("optimization_candidates not migrated; run alembic upgrade head")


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
