"""Release security gates on an isolated, cached Docker PostgreSQL 16 fixture.

No existing database URL is read. The module creates and stops its own container;
its random localhost port must never be the parent's native fixture port 55442.
"""
from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from uuid import uuid4

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.core.audit_storage import AUDIT_TABLES
from MAPstore.core.owned_schema import owner_scoped_rls_issues
from MAPstore.scripts import catalog_support_schema_release as catalog_release
from MAPstore.scripts import commerce_schema_release as commerce_release
from MAPstore.scripts import product_types_schema_release as product_release
from MAPstore.scripts.commerce_migrate import (
    MigrationTarget, _config_for, _preflight_upgrade,
)


@pytest.fixture(scope="module")
def docker_pg16():
    name = "commerce-policy-tests-" + uuid4().hex
    cid = subprocess.check_output([
        "docker", "run", "--pull=never", "--rm", "--name", name, "-d",
        "-e", "POSTGRES_USER=policy_fixture_admin",
        "-e", "POSTGRES_PASSWORD=fixture-only-password",
        "-p", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:rw",
        "postgres:16", "-c", "max_locks_per_transaction=512",
    ], text=True).strip()
    try:
        details = json.loads(subprocess.check_output(["docker", "inspect", cid], text=True))[0]
        assert details["Name"] == "/" + name
        assert details["Mounts"] == []
        binding = details["NetworkSettings"]["Ports"]["5432/tcp"][0]
        assert binding["HostIp"] == "127.0.0.1"
        assert int(binding["HostPort"]) != 55442
        for _ in range(300):
            ready = subprocess.run([
                "docker", "exec", cid, "pg_isready", "-h", "127.0.0.1",
                "-U", "policy_fixture_admin",
            ], capture_output=True, timeout=5)
            if ready.returncode == 0:
                break
            time.sleep(0.1)
        else:
            pytest.fail("isolated PostgreSQL 16 fixture did not become ready")
        url = URL.create(
            "postgresql+psycopg2", username="policy_fixture_admin",
            password="fixture-only-password", host="127.0.0.1",
            port=int(binding["HostPort"]), database="postgres",
        )
        admin = create_engine(url, isolation_level="AUTOCOMMIT")
        try:
            with admin.connect() as conn:
                for role in ("catalog_runtime", "catalog_platform_mapping_runtime",
                             "support_runtime", "order_runtime", "erp_runtime"):
                    conn.exec_driver_sql(
                        f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS '
                        "NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT")
            yield url, admin
        finally:
            admin.dispose()
    finally:
        subprocess.run(["docker", "stop", cid], check=True, capture_output=True)


@pytest.fixture
def owner_database(docker_pg16):
    url, admin = docker_pg16
    engines = []

    def create(owner="support", revision=None, *, empty=False):
        name = "policy_" + uuid4().hex
        with admin.connect() as conn:
            conn.exec_driver_sql(f'CREATE DATABASE "{name}"')
        engine = create_engine(url.set(database=name))
        engines.append(engine)
        target = MigrationTarget(owner, engine.url.set(drivername="postgresql+asyncpg").render_as_string(hide_password=False))
        if empty:
            with engine.begin() as conn:
                conn.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            return engine, target
        scripts = ScriptDirectory.from_config(_config_for(owner))
        revision = revision or scripts.get_current_head()
        chain = list(reversed(list(scripts.iterate_revisions(revision, "base"))))
        with engine.begin() as conn:
            conn.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
            ops = Operations(MigrationContext.configure(conn))
            for entry in chain:
                module = entry.module
                original = module.op
                try:
                    module.op = ops
                    module.upgrade()
                finally:
                    module.op = original
            if owner in {"order", "erp"}:
                from MAPstore.backend.domain.receipt_storage_guards import apply_receipt_hardening_sync
                apply_receipt_hardening_sync(conn, owner)
            conn.exec_driver_sql(
                "CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
            conn.execute(text("INSERT INTO alembic_version VALUES (:v)"), {"v": revision})
            from MAPstore.scripts.commerce_revision_schema import revision_metadata
            metadata = revision_metadata(_config_for(owner), revision)
            role = owner + "_runtime"
            conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO "{role}"')
            for table in metadata.tables:
                privileges = ("SELECT" if owner == "catalog" and table == "platform_category_mappings"
                              else "SELECT, INSERT" if table in AUDIT_TABLES.get(owner, ())
                              else "SELECT, INSERT, UPDATE, DELETE")
                conn.exec_driver_sql(f'GRANT {privileges} ON "{table}" TO "{role}"')
            conn.exec_driver_sql(
                f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
            if owner == "catalog":
                conn.exec_driver_sql('GRANT USAGE ON SCHEMA public TO catalog_platform_mapping_runtime')
                conn.exec_driver_sql(
                    'GRANT SELECT, INSERT, UPDATE, DELETE ON platform_category_mappings '
                    'TO catalog_platform_mapping_runtime')
        return engine, target

    try:
        yield create
    finally:
        for engine in engines:
            engine.dispose()
        with admin.connect() as conn:
            for role in ("catalog_runtime", "catalog_platform_mapping_runtime",
                         "support_runtime", "order_runtime", "erp_runtime"):
                conn.exec_driver_sql(f'ALTER ROLE "{role}" NOSUPERUSER NOBYPASSRLS')


async def _catalog_verify(target):
    engine = create_async_engine(target.url)
    try:
        async with engine.connect() as conn:
            return await catalog_release._verify(conn, target.domain)
    finally:
        await engine.dispose()


_TENANT = "tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true'"
_POLICY_DAMAGE = [
    "ALTER POLICY tenant_isolation ON support_tickets USING (true)",
    "ALTER POLICY tenant_isolation ON support_tickets WITH CHECK (true)",
    "ALTER POLICY tenant_isolation ON support_tickets TO support_runtime",
    "DROP POLICY tenant_isolation ON support_tickets; CREATE POLICY tenant_isolation ON support_tickets FOR SELECT USING (" + _TENANT + ")",
    "DROP POLICY tenant_isolation ON support_tickets; CREATE POLICY tenant_isolation ON support_tickets AS RESTRICTIVE USING (" + _TENANT + ") WITH CHECK (" + _TENANT + ")",
    "CREATE POLICY unexpected_allow ON support_tickets USING (true) WITH CHECK (true)",
    "CREATE POLICY unexpected_restrict ON support_tickets AS RESTRICTIVE USING (true)",
    "ALTER TABLE support_tickets NO FORCE ROW LEVEL SECURITY",
]


@pytest.mark.parametrize("damage", _POLICY_DAMAGE)
def test_head_preflight_and_verify_only_reject_exact_policy_damage(owner_database, damage):
    engine, target = owner_database()
    asyncio.run(_preflight_upgrade(target, _config_for(target.domain)))
    assert asyncio.run(_catalog_verify(target)) == []
    with engine.begin() as conn:
        conn.exec_driver_sql(damage)
    with pytest.raises(ValueError, match="security|RLS|policy"):
        asyncio.run(_preflight_upgrade(target, _config_for(target.domain)))
    assert asyncio.run(_catalog_verify(target))


@pytest.mark.parametrize("owner,revision", [
    ("support", "commerce_support_0001"),
    ("catalog", "commerce_catalog_0001"),
    ("catalog", "commerce_catalog_0002"),
    ("order", "commerce_order_0001"),
    ("order", "commerce_order_0002"),
    ("erp", "commerce_erp_0001"),
])
@pytest.mark.parametrize("flag", ["SUPERUSER", "BYPASSRLS"])
def test_preflight_rejects_elevated_runtime_at_every_current_revision(owner_database, owner, revision, flag):
    engine, target = owner_database(owner, revision)
    asyncio.run(_preflight_upgrade(target, _config_for(owner)))
    with engine.begin() as conn:
        conn.exec_driver_sql(f'ALTER ROLE "{owner}_runtime" {flag}')
    with pytest.raises(ValueError, match="runtime|role|security|reconciliation"):
        asyncio.run(_preflight_upgrade(target, _config_for(owner)))


@pytest.mark.parametrize("owner,role", [
    ("support", "support_runtime"), ("catalog", "catalog_runtime"),
    ("catalog", "catalog_platform_mapping_runtime"),
])
@pytest.mark.parametrize("flag", ["SUPERUSER", "BYPASSRLS"])
def test_independent_catalog_support_verify_rejects_elevated_runtime(owner_database, owner, role, flag):
    engine, target = owner_database(owner)
    assert asyncio.run(_catalog_verify(target)) == []
    with engine.begin() as conn:
        conn.exec_driver_sql(f'ALTER ROLE "{role}" {flag}')
    issues = asyncio.run(_catalog_verify(target))
    assert any(role in issue and ("role" in issue or "runtime" in issue) for issue in issues), issues


@pytest.mark.parametrize("table,policy", [
    ("products", "marketplace_public_read"),
    ("platform_category_mappings", "platform_mapping_write"),
])
def test_catalog_special_policy_expressions_are_not_name_only(owner_database, table, policy):
    engine, target = owner_database("catalog")
    with engine.begin() as conn:
        conn.exec_driver_sql(f'ALTER POLICY "{policy}" ON "{table}" USING (true)')
    with pytest.raises(ValueError, match="security|policy|RLS"):
        asyncio.run(_preflight_upgrade(target, _config_for("catalog")))
    assert asyncio.run(_catalog_verify(target))


@pytest.mark.parametrize("owner", ["catalog", "support", "order", "erp"])
def test_apply_rejects_unknown_policy_before_any_mutation(owner_database, owner):
    engine, target = owner_database(owner)
    table = {"catalog": "products", "support": "support_tickets",
             "order": "orders", "erp": "erp_inventory"}[owner]
    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE POLICY unexpected_allow ON "{table}" USING (true)')
    statements = []
    from sqlalchemy import event

    async def apply():
        if owner in {"catalog", "support"}:
            e = create_async_engine(target.url)
            event.listen(e.sync_engine, "before_cursor_execute",
                         lambda _c, _cursor, sql, *_args: statements.append(sql))
            try:
                async with e.begin() as conn:
                    with pytest.raises(catalog_release.SchemaReleaseError, match="policy|RLS|security"):
                        await catalog_release._bootstrap(conn, owner)
            finally:
                await e.dispose()
        else:
            e = create_async_engine(target.url)
            event.listen(e.sync_engine, "before_cursor_execute",
                         lambda _c, _cursor, sql, *_args: statements.append(sql))
            original = commerce_release.create_async_engine
            try:
                commerce_release.create_async_engine = lambda _url: e
                with pytest.raises(commerce_release.CommerceSchemaReleaseError, match="policy|RLS|security"):
                    await commerce_release.apply_target(commerce_release.ReleaseTarget(owner, target.url))
            finally:
                commerce_release.create_async_engine = original
                await e.dispose()

    asyncio.run(apply())
    mutations = [sql for sql in statements if sql.lstrip().upper().startswith(
        ("CREATE ", "ALTER ", "DROP ", "GRANT ", "REVOKE ", "INSERT ", "UPDATE ", "DELETE "))]
    assert mutations == []
    with engine.connect() as conn:
        assert conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_policies WHERE tablename=:t AND policyname='unexpected_allow')"), {"t": table})


def test_owner_scoped_helper_rejects_permissive_side_door(owner_database):
    engine, target = owner_database()
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE POLICY unexpected_allow ON support_tickets USING (true)")

    async def check():
        e = create_async_engine(target.url)
        try:
            async with e.connect() as conn:
                return await owner_scoped_rls_issues(conn, ("support_tickets",))
        finally:
            await e.dispose()

    assert asyncio.run(check())


@pytest.mark.parametrize("owner", ["catalog", "order", "erp"])
@pytest.mark.parametrize("apply", [False, True])
def test_product_type_release_verifies_healthy_exact_policy_contract(owner_database, owner, apply):
    _engine, target = owner_database(owner)

    async def check():
        engine = create_async_engine(target.url)
        try:
            async with engine.begin() as conn:
                return await product_release.migrate(conn, owner, apply=apply)
        finally:
            await engine.dispose()

    assert asyncio.run(check())["verified"] is True


@pytest.mark.parametrize("owner", ["catalog", "order", "erp"])
def test_product_type_apply_rejects_unknown_policy_before_any_mutation(owner_database, owner):
    engine, target = owner_database(owner)
    table = next(iter(product_release.COLUMNS[owner]))
    with engine.begin() as conn:
        conn.exec_driver_sql(f'CREATE POLICY unexpected_allow ON "{table}" USING (true)')
    statements = []

    async def apply():
        from sqlalchemy import event
        e = create_async_engine(target.url)
        event.listen(e.sync_engine, "before_cursor_execute",
                     lambda _c, _cursor, sql, *_args: statements.append(sql))
        try:
            async with e.begin() as conn:
                with pytest.raises(ValueError, match="policy|RLS|security"):
                    await product_release.migrate(conn, owner, apply=True)
        finally:
            await e.dispose()

    asyncio.run(apply())
    assert not [sql for sql in statements if sql.lstrip().upper().startswith(
        ("CREATE ", "ALTER ", "DROP ", "GRANT ", "REVOKE ", "INSERT ", "UPDATE ", "DELETE "))]


@pytest.mark.parametrize("owners,module", [
    (("catalog", "support"), "MAPstore.scripts.catalog_support_schema_release"),
    (("order", "erp"), "MAPstore.scripts.commerce_schema_release"),
])
def test_real_release_cli_apply_and_independent_verify_pair(owner_database, owners, module):
    # Start empty: exercise the actual isolated Alembic children, full owner
    # hardening runner, and its independent read-only CLI, not a mocked helper.
    targets = [owner_database(owner, empty=True)[1] for owner in owners]
    env = {key: value for key, value in os.environ.items()
           if "DATABASE" not in key and key not in {
               "DB_ALLOW_SHARED_FALLBACK", "COMMERCE_MIGRATION_DOMAIN"}}
    env.update({target.domain.upper() + "_DATABASE_ADMIN_URL": target.url
                for target in targets})
    env["DB_ALLOW_SHARED_FALLBACK"] = "false"
    root = str(Path(__file__).resolve().parents[2])
    for command in (
            [sys.executable, "-m", "MAPstore.scripts.commerce_release",
             "apply-and-verify", "--owners", *owners],
            [sys.executable, "-m", module, "verify"]):
        result = subprocess.run(command, cwd=root, env=env, text=True,
                                capture_output=True, timeout=45)
        assert result.returncode == 0, result.stdout + result.stderr
    for target in targets:
        asyncio.run(_preflight_upgrade(target, _config_for(target.domain)))


@pytest.mark.parametrize("owner,role", [
    ("support", "support_runtime"), ("catalog", "catalog_runtime"),
    ("catalog", "catalog_platform_mapping_runtime"),
])
def test_missing_runtime_identity_blocks_verify_only(owner_database, docker_pg16, owner, role):
    _engine, target = owner_database(owner)
    renamed = "missing_role_" + uuid4().hex
    _url, admin = docker_pg16
    with admin.connect() as conn:
        conn.exec_driver_sql(f'ALTER ROLE "{role}" RENAME TO "{renamed}"')
    try:
        issues = asyncio.run(_catalog_verify(target))
        assert f"missing runtime role {role}" in issues
    finally:
        with admin.connect() as conn:
            conn.exec_driver_sql(f'ALTER ROLE "{renamed}" RENAME TO "{role}"')


def test_policy_verifier_never_plans_untrusted_installed_expression(owner_database):
    engine, target = owner_database()
    with engine.begin() as conn:
        conn.exec_driver_sql("""CREATE FUNCTION policy_tripwire() RETURNS boolean
            LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN
                RAISE EXCEPTION 'untrusted policy was evaluated'; END; $$""")
        conn.exec_driver_sql(
            "ALTER POLICY tenant_isolation ON support_tickets USING (policy_tripwire())")

    async def verify():
        e = create_async_engine(target.url)
        try:
            async with e.begin() as conn:
                # This role cannot bypass FORCE RLS; planning the real table
                # would evaluate the IMMUTABLE tripwire at plan time.
                await conn.execute(text("SET LOCAL ROLE support_runtime"))
                return await owner_scoped_rls_issues(conn, ("support_tickets",))
        finally:
            await e.dispose()

    issues = asyncio.run(verify())
    assert any("policy definition differs" in issue for issue in issues)
