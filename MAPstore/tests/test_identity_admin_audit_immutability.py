"""Static Identity 0002 must protect audit history even with runtime table ALL."""
from datetime import datetime, timezone
import importlib.util
import os
from pathlib import Path
import subprocess
import sys
from unittest.mock import Mock

import pytest
import fakeredis.aioredis
import httpx
from sqlalchemy import insert, select, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from MAPstore.core.config import settings
from MAPstore.identity.audit import IdentityAdminAudit
from MAPstore.tests.test_commerce_identity_api import COMMERCE_KEY, identity_client
from MAPstore.tests.test_migration_physical_identity import isolated_physical_postgresql


ROOT = Path(__file__).resolve().parents[2]


def upgrade_identity(owner_url, *, offline=False):
    env = os.environ.copy()
    env["COMMERCE_IDENTITY_DATABASE_URL"] = owner_url
    command = [sys.executable, "-m", "alembic", "-c", "MAPstore/identity/alembic.ini",
               "upgrade", "head"]
    if offline:
        command.append("--sql")
    result = subprocess.run(command, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stdout + result.stderr
    return result.stdout


@pytest.fixture
async def audit_runtime(isolated_physical_postgresql):
    user, port, _directory = isolated_physical_postgresql
    owner_url = f"postgresql+asyncpg://{user}@127.0.0.1:{port}/physical_target"
    owner = create_async_engine(owner_url)
    upgrade_identity(owner_url)
    async with owner.begin() as db:
        await db.execute(text("CREATE ROLE identity_audit_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"))
        await db.execute(text("GRANT USAGE ON SCHEMA public TO identity_audit_runtime"))
        await db.execute(text("GRANT ALL ON TABLE identity_admin_audit TO identity_audit_runtime"))
    runtime = create_async_engine(f"postgresql+asyncpg://identity_audit_runtime@127.0.0.1:{port}/physical_target")
    try:
        yield owner, runtime
    finally:
        await runtime.dispose()
        await owner.dispose()


@pytest.fixture
async def constrained_audit_runtime(isolated_physical_postgresql):
    user, port, _directory = isolated_physical_postgresql
    owner_url = f"postgresql+asyncpg://{user}@127.0.0.1:{port}/physical_target"
    owner = create_async_engine(owner_url)
    async with owner.begin() as db:
        await db.execute(text("CREATE ROLE commerce_identity_runtime LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE"))
        await db.execute(text("GRANT USAGE ON SCHEMA public TO commerce_identity_runtime"))
        await db.execute(text("ALTER DEFAULT PRIVILEGES IN SCHEMA public GRANT ALL ON TABLES TO commerce_identity_runtime"))
    upgrade_identity(owner_url)
    runtime = create_async_engine(f"postgresql+asyncpg://commerce_identity_runtime@127.0.0.1:{port}/physical_target")
    try:
        yield owner, runtime
    finally:
        await runtime.dispose()
        await owner.dispose()


def audit_row(identifier):
    return dict(id=identifier, actor_user_id="manager", actor_tenant_id="manager-home",
                action="user.disable", resource_id="target-user", details={"disabled":True},
                created_at=datetime(2026, 9, 28, tzinfo=timezone.utc))


async def test_identity_audit_runtime_read_and_insert_remain_available(audit_runtime):
    _owner, runtime = audit_runtime
    async with runtime.begin() as db:
        await db.execute(insert(IdentityAdminAudit), audit_row("event-1"))
    async with runtime.connect() as db:
        rows = (await db.execute(select(IdentityAdminAudit.__table__))).mappings().all()
        assert len(rows) == 1 and rows[0]["id"] == "event-1"


@pytest.mark.parametrize("mutation", [
    "UPDATE identity_admin_audit SET action='tampered'",
    "DELETE FROM identity_admin_audit",
    "TRUNCATE identity_admin_audit",
    "UPDATE identity_admin_audit SET action='tampered' WHERE false",
    "DELETE FROM identity_admin_audit WHERE false",
])
async def test_identity_audit_runtime_all_cannot_mutate_history(audit_runtime, mutation):
    owner, runtime = audit_runtime
    async with runtime.begin() as db:
        await db.execute(insert(IdentityAdminAudit), audit_row("event-1"))
    with pytest.raises(DBAPIError, match="immutable Commerce identity audit"):
        async with runtime.begin() as db:
            await db.execute(text(mutation))
    async with owner.connect() as db:
        rows = (await db.execute(select(IdentityAdminAudit.__table__))).mappings().all()
        assert len(rows) == 1 and rows[0]["action"] == "user.disable"


async def test_identity_audit_exact_immutable_trigger_is_always_statement_scoped(audit_runtime):
    owner, _runtime = audit_runtime
    async with owner.connect() as db:
        triggers = (await db.execute(text(
            "SELECT trigger.tgname::text, trigger.tgtype, trigger.tgenabled::text, function.proname::text, "
            "pg_get_functiondef(function.oid) "
            "FROM pg_catalog.pg_trigger AS trigger "
            "JOIN pg_catalog.pg_proc AS function ON function.oid=trigger.tgfoid "
            "WHERE trigger.tgrelid='identity_admin_audit'::regclass AND NOT trigger.tgisinternal"
        ))).all()
    assert len(triggers) == 1
    name, event_mask, enabled, function, definition = triggers[0]
    assert name == function == "identity_admin_audit_immutable"
    assert event_mask == 2 | 8 | 16 | 32  # BEFORE, DELETE, UPDATE, TRUNCATE; no ROW bit.
    assert enabled == "A"
    assert "RAISE EXCEPTION 'immutable Commerce identity audit'" in definition


def test_identity_offline_migration_limits_only_preexisting_runtime_role():
    sql = upgrade_identity("postgresql+asyncpg://migration_fixture@127.0.0.1/identity_offline", offline=True)
    assert "rolname = 'commerce_identity_runtime'" in sql
    assert "REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER" in sql
    assert "ON TABLE identity_admin_audit FROM commerce_identity_runtime" in sql
    assert "GRANT SELECT, INSERT ON TABLE identity_admin_audit TO commerce_identity_runtime" in sql
    assert "CREATE ROLE" not in sql and "OWNER TO commerce_identity_runtime" not in sql


async def test_identity_migration_allows_absent_role_without_creating_it(audit_runtime):
    owner, _runtime = audit_runtime
    async with owner.connect() as db:
        assert await db.scalar(text(
            "SELECT count(*) FROM pg_catalog.pg_roles WHERE rolname = 'commerce_identity_runtime'"
        )) == 0


async def test_identity_migration_narrows_inherited_default_all_privileges(constrained_audit_runtime):
    owner, runtime = constrained_audit_runtime
    async with owner.connect() as db:
        privileges = (await db.execute(text(
            "SELECT privilege::text, has_table_privilege('commerce_identity_runtime', "
            "'identity_admin_audit', privilege) FROM unnest(ARRAY["
            "'SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE', 'REFERENCES', 'TRIGGER']) AS privilege"
        ))).all()
        assert dict(privileges) == {"SELECT":True, "INSERT":True, "UPDATE":False, "DELETE":False,
                                    "TRUNCATE":False, "REFERENCES":False, "TRIGGER":False}
        assert not await db.scalar(text(
            "SELECT pg_has_role('commerce_identity_runtime', relowner, 'MEMBER') "
            "FROM pg_catalog.pg_class WHERE oid='identity_admin_audit'::regclass"
        ))
    async with runtime.begin() as db:
        await db.execute(insert(IdentityAdminAudit), audit_row("restricted-event"))
    async with runtime.connect() as db:
        assert await db.scalar(select(IdentityAdminAudit.id)) == "restricted-event"


@pytest.mark.parametrize("mutation", ["UPDATE identity_admin_audit SET action='tampered'",
                                      "DELETE FROM identity_admin_audit", "TRUNCATE identity_admin_audit"])
async def test_identity_canonical_runtime_has_no_mutation_privilege(constrained_audit_runtime, mutation):
    _owner, runtime = constrained_audit_runtime
    with pytest.raises(DBAPIError, match="permission denied"):
        async with runtime.begin() as db:
            await db.execute(text(mutation))


async def test_identity_production_readiness_rejects_non_pg_runtime(identity_client, monkeypatch):
    client, _factory, _redis, _sent_emails = identity_client
    assert (await client.get("/readyz")).status_code == 200
    monkeypatch.setattr(settings, "ENV", "production")
    response = await client.get("/readyz")
    assert response.status_code == 503
    assert response.json() == {"detail":"identity dependency unavailable"}


@pytest.mark.parametrize("drift", [
    "GRANT UPDATE ON TABLE identity_admin_audit TO commerce_identity_runtime",
    "GRANT DELETE ON TABLE identity_admin_audit TO commerce_identity_runtime",
    "GRANT TRUNCATE ON TABLE identity_admin_audit TO commerce_identity_runtime",
    "GRANT UPDATE ON TABLE identity_admin_audit TO PUBLIC",
    "REVOKE SELECT ON TABLE identity_admin_audit FROM commerce_identity_runtime",
    "REVOKE INSERT ON TABLE identity_admin_audit FROM commerce_identity_runtime",
    "ALTER ROLE commerce_identity_runtime BYPASSRLS",
    "ALTER TABLE identity_admin_audit OWNER TO commerce_identity_runtime",
])
async def test_identity_production_readiness_effective_audit_privilege_gate(
        constrained_audit_runtime, monkeypatch, drift):
    from MAPstore.identity.app import create_app
    owner, runtime = constrained_audit_runtime
    monkeypatch.setattr(settings, "ENV", "test")
    monkeypatch.setattr(settings, "COMMERCE_OTP_PEPPER", COMMERCE_KEY)
    monkeypatch.setenv("COMMERCE_JWT_KEYS", '{"commerce-test":"' + COMMERCE_KEY + '"}')
    monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "commerce-test")
    redis = fakeredis.aioredis.FakeRedis(decode_responses=True)

    async def capture_email(*_args):
        pass

    app = create_app(async_sessionmaker(runtime, expire_on_commit=False),
                     redis_provider=lambda:redis, email_sender=capture_email)
    monkeypatch.setattr(settings, "ENV", "production")
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                    base_url="http://commerce-identity.test") as client:
            assert (await client.get("/readyz")).status_code == 200
            async with owner.begin() as db:
                await db.execute(text(drift))
            response = await client.get("/readyz")
            assert response.status_code == 503
            assert response.json() == {"detail":"identity dependency unavailable"}
    finally:
        await redis.aclose()


def test_identity_audit_downgrade_cannot_discard_history(monkeypatch):
    path = ROOT / "MAPstore/identity/alembic/versions/20260928_0002_identity_admin_audit.py"
    spec = importlib.util.spec_from_file_location("audit_0002_under_test", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    operations = Mock()
    monkeypatch.setattr(module, "op", operations)
    with pytest.raises(RuntimeError, match="verified backup"):
        module.downgrade()
    assert operations.mock_calls == []
