"""Real PostgreSQL checks for Support policy compatibility and fail-closed RLS."""

import os
import uuid

import pytest
from sqlalchemy import create_engine, text

from MAPstore.services.shop_support.schema import _ensure_policy


def _pg_url():
    return (os.environ.get("T17_MIGRATION_DATABASE_URL") or
            os.environ.get("COMMERCE_RECEIPT_TEST_URL"))


@pytest.fixture
def support_policy_pg():
    raw = _pg_url()
    if not raw:
        pytest.skip("explicit disposable PostgreSQL URL is required")
    if "127.0.0.1" not in raw and "localhost" not in raw:
        raise ValueError("Support RLS policy test only accepts local PostgreSQL")
    admin_engine = create_engine(raw.replace("+asyncpg", "+psycopg2"))
    schema = "t17_support_policy_" + uuid.uuid4().hex
    with admin_engine.begin() as conn:
        conn.execute(text(f'CREATE SCHEMA "{schema}"'))
    engine = create_engine(
        raw.replace("+asyncpg", "+psycopg2"),
        connect_args={"options": f'-csearch_path="{schema}",public'},
    )
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE support_tickets (id text primary key, tenant_id text not null, seller_tenant_id text not null)"))
        conn.execute(text("CREATE TABLE support_messages (id text primary key, tenant_id text not null, ticket_id text not null)"))
        conn.execute(text("CREATE TABLE support_messages_other (ticket_id text not null)"))
    try:
        yield engine, schema
    finally:
        with admin_engine.begin() as conn:
            conn.execute(text(f'DROP SCHEMA "{schema}" CASCADE'))
        engine.dispose()
        admin_engine.dispose()


def _legacy_policy(conn):
    conn.execute(text(
        "CREATE POLICY tenant_isolation ON support_messages "
        "USING (((tenant_id)::text = (current_setting('app.tenant_id', true))::text) "
        "OR current_setting('app.is_service', true) = 'true') "
        "WITH CHECK (((tenant_id)::text = (current_setting('app.tenant_id', true))::text) "
        "OR current_setting('app.is_service', true) = 'true')"
    ))


def test_postgres_deparse_casts_are_equivalent_but_replaced_with_dual_scope(support_policy_pg):
    engine, _ = support_policy_pg
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE support_messages ENABLE ROW LEVEL SECURITY"))
        conn.execute(text("ALTER TABLE support_messages FORCE ROW LEVEL SECURITY"))
        _legacy_policy(conn)
        _ensure_policy(
            conn,
            "support_messages",
            "EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_id AND "
            "(t.tenant_id = current_setting('app.tenant_id', true) OR "
            "t.seller_tenant_id = current_setting('app.tenant_id', true)))",
            "tenant_id = current_setting('app.tenant_id', true)",
        )
        _ensure_policy(
            conn,
            "support_messages",
            "EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_id AND "
            "(t.tenant_id = current_setting('app.tenant_id', true) OR "
            "t.seller_tenant_id = current_setting('app.tenant_id', true)))",
            "tenant_id = current_setting('app.tenant_id', true)",
        )
        row = conn.execute(text(
            "SELECT qual, with_check FROM pg_policies "
            "WHERE schemaname = current_schema() AND tablename = 'support_messages'"
        )).one()
        assert "EXISTS" in row.qual
        assert "EXISTS" in row.with_check


@pytest.mark.parametrize("condition", [
    "tenant_id = current_setting('app.tenant_id', true) OR true",
    "tenant_id = 'attacker-tenant'",
])
def test_postgres_wrong_support_policy_definition_fails_closed(support_policy_pg, condition):
    engine, _ = support_policy_pg
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE support_messages ENABLE ROW LEVEL SECURITY"))
        conn.execute(text("ALTER TABLE support_messages FORCE ROW LEVEL SECURITY"))
        conn.execute(text(
            "CREATE POLICY tenant_isolation ON support_messages "
            f"USING ({condition}) WITH CHECK ({condition})"
        ))
        with pytest.raises(ValueError, match="definition mismatch"):
            _ensure_policy(
                conn,
                "support_messages",
                "EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_id AND "
                "(t.tenant_id = current_setting('app.tenant_id', true) OR "
                "t.seller_tenant_id = current_setting('app.tenant_id', true)))",
                "tenant_id = current_setting('app.tenant_id', true)",
            )


def test_postgres_wrong_outer_table_qualifier_fails_closed(support_policy_pg):
    engine, _ = support_policy_pg
    with engine.begin() as conn:
        conn.execute(text("ALTER TABLE support_messages ENABLE ROW LEVEL SECURITY"))
        conn.execute(text("ALTER TABLE support_messages FORCE ROW LEVEL SECURITY"))
        wrong = (
            "EXISTS (SELECT 1 FROM support_tickets t, support_messages_other wrong "
            "WHERE t.id = wrong.ticket_id AND "
            "(t.tenant_id = current_setting('app.tenant_id', true) OR "
            "t.seller_tenant_id = current_setting('app.tenant_id', true)))"
        )
        condition = f"{wrong} OR current_setting('app.is_service', true) = 'true'"
        conn.execute(text(
            "CREATE POLICY tenant_isolation ON support_messages "
            f"USING ({condition}) WITH CHECK ({condition})"
        ))
        with pytest.raises(ValueError, match="definition mismatch"):
            _ensure_policy(
                conn,
                "support_messages",
                "EXISTS (SELECT 1 FROM support_tickets t WHERE t.id = ticket_id AND "
                "(t.tenant_id = current_setting('app.tenant_id', true) OR "
                "t.seller_tenant_id = current_setting('app.tenant_id', true)))",
                "tenant_id = current_setting('app.tenant_id', true)",
            )
