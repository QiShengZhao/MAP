"""Reflected, read-only legacy adoption into Commerce's identity database."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import importlib
import json
from pathlib import Path
import getpass
import os
import subprocess
import sys
import tempfile

import pytest
from sqlalchemy import (Boolean, Column, DateTime, JSON, MetaData, String,
                        Table, event, insert, select, text)
from sqlalchemy.ext.asyncio import create_async_engine

from MAPstore.identity import models
from MAPstore.identity.passwords import hash_password, verify_password


NOW = datetime(2026, 9, 27, 10, tzinfo=timezone.utc)
ROOT = Path(__file__).resolve().parents[2]
PG_BIN = Path(os.environ.get("APP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))


@pytest.fixture
async def migration_databases(tmp_path):
    source = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'legacy.db'}")
    target = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'commerce.db'}")
    metadata = MetaData()
    tenants = Table("tenants", metadata,
                    Column("id", String, primary_key=True), Column("name", String),
                    Column("slug", String), Column("commerce_kind", String),
                    Column("plan", String), Column("settings", JSON),
                    Column("created_at", DateTime(timezone=True)))
    users = Table("users", metadata,
                  Column("id", String, primary_key=True), Column("email", String),
                  Column("phone", String), Column("password_hash", String),
                  Column("display_name", String), Column("is_platform_admin", Boolean),
                  Column("disabled_at", DateTime(timezone=True)),
                  Column("created_at", DateTime(timezone=True)))
    members = Table("tenant_members", metadata,
                    Column("id", String, primary_key=True), Column("tenant_id", String),
                    Column("user_id", String), Column("role", String))
    oauth = Table("oauth_identities", metadata,
                  Column("id", String, primary_key=True), Column("provider", String),
                  Column("provider_user_id", String), Column("user_id", String),
                  Column("email", String), Column("created_at", DateTime(timezone=True)),
                  Column("access_token", String), Column("refresh_token", String))
    shops = Table("seller_shops", metadata,
                  Column("id", String, primary_key=True), Column("tenant_id", String))
    sessions = Table("auth_sessions", metadata,
                     Column("id", String, primary_key=True), Column("refresh_token", String))
    revoked = Table("revoked_tokens", metadata,
                    Column("jti", String, primary_key=True), Column("token", String))
    password = hash_password("SourcePassword123!")
    async with source.begin() as db:
        await db.run_sync(metadata.create_all)
        await db.execute(insert(tenants), [
            dict(id=tenant_id, name=tenant_id, slug=tenant_id,
                 commerce_kind=kind, plan="free", created_at=NOW,
                 settings={"api_secret": "source-tenant-secret"})
            for tenant_id, kind in [("self", "self_operated"), ("seller", "merchant"),
                                    ("thor-only", "merchant")]])
        await db.execute(insert(users), [
            dict(id=user_id, email=f"{user_id}@example.com", phone=None,
                 password_hash=password if user_id != "oauth-user" else None,
                 display_name=user_id, is_platform_admin=user_id == "legacy-admin",
                 disabled_at=NOW if user_id == "disabled" else None, created_at=NOW)
            for user_id in ["operator", "legacy-admin", "disabled", "oauth-user", "thor-user"]])
        await db.execute(insert(members), [
            dict(id="m-self", tenant_id="self", user_id="operator", role="owner"),
            dict(id="m-seller", tenant_id="seller", user_id="legacy-admin", role="admin"),
            dict(id="m-disabled", tenant_id="seller", user_id="disabled", role="viewer"),
            dict(id="m-oauth", tenant_id="seller", user_id="oauth-user", role="member"),
            dict(id="m-thor", tenant_id="thor-only", user_id="thor-user", role="owner"),
            dict(id="m-mixed", tenant_id="thor-only", user_id="operator", role="admin")])
        await db.execute(insert(oauth), dict(
            id="oauth-1", provider="github", provider_user_id="12345", user_id="oauth-user",
            email="oauth-user@example.com", created_at=NOW,
            access_token="source-oauth-secret", refresh_token="source-refresh-secret"))
        await db.execute(insert(shops), dict(id="shop-1", tenant_id="seller"))
        await db.execute(insert(sessions), dict(id="session-1", refresh_token="source-session-secret"))
        await db.execute(insert(revoked), dict(jti="source-jti", token="source-revocation-secret"))
    async with target.begin() as db:
        await db.run_sync(models.Base.metadata.create_all)
    manifest = dict(version=1, tenant_ids=["self", "seller"],
                    seller_tenant_ids=["seller"], commerce_admin_user_ids=["operator"],
                    tenant_kinds={"self": "self_operated", "seller": "merchant"})
    yield source, target, manifest, metadata, password
    await source.dispose()
    await target.dispose()


def _migration():
    assert (ROOT / "MAPstore/identity/migrate.py").is_file(), (
        "Commerce identity needs its own reflected inspect/copy/verify migration")
    return importlib.import_module("MAPstore.identity.migrate")


async def _reconcile(module, source, target, manifest):
    receipt = await module.migrate_identity(source, target, manifest, mode="inspect")
    reconciled = deepcopy(manifest)
    reconciled["reconciliation"] = {
        "source_fingerprint": receipt["source_fingerprint"],
        "manifest_fingerprint": receipt["manifest_fingerprint"],
    }
    return reconciled, receipt


async def _target_rows(target, name):
    async with target.connect() as db:
        return [dict(row) for row in (await db.execute(
            select(models.Base.metadata.tables[name]))).mappings()]


async def test_inspect_and_dry_run_have_no_writes_or_credential_values(migration_databases):
    source, target, manifest, _metadata, password = migration_databases
    module = _migration()
    statements = []
    event.listen(source.sync_engine, "before_cursor_execute",
                 lambda _c, _cursor, statement, *_args: statements.append(statement))
    manifest, inspection = await _reconcile(module, source, target, manifest)
    receipt = await module.migrate_identity(source, target, manifest, mode="copy")
    assert inspection["counts"] == {
        "tenants": 2, "users": 4, "tenant_members": 4, "oauth_identities": 1}
    assert receipt["dry_run"] is True
    assert receipt["inserted_counts"] == dict.fromkeys(inspection["counts"], 0)
    assert await _target_rows(target, "users") == []
    rendered = json.dumps([inspection, receipt])
    for forbidden in [password, "source-tenant-secret", "source-oauth-secret",
                      "source-refresh-secret", "source-session-secret", "source-revocation-secret",
                      "password_hash", "access_token", "refresh_token", "api_secret"]:
        assert forbidden not in rendered
    assert not any(statement.lstrip().upper().startswith(
        ("INSERT", "UPDATE", "DELETE", "CREATE", "DROP", "ALTER")) for statement in statements)
    credential_queries = [statement for statement in statements
                          if statement.lstrip().upper().startswith("SELECT")
                          and "FROM oauth_identities" in statement]
    assert credential_queries
    assert all("access_token" not in statement and "refresh_token" not in statement
               for statement in credential_queries)


async def test_copy_preserves_ids_status_roles_and_only_explicit_commerce_admins(migration_databases):
    source, target, manifest, _metadata, password = migration_databases
    module = _migration()
    source_file = Path(source.url.database)
    before = source_file.read_bytes()
    manifest, _inspection = await _reconcile(module, source, target, manifest)
    receipt = await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    assert receipt["verified"] is True
    assert receipt["inserted_counts"] == receipt["counts"]
    assert source_file.read_bytes() == before
    users = {row["id"]: row for row in await _target_rows(target, "users")}
    assert set(users) == {"operator", "legacy-admin", "disabled", "oauth-user"}
    assert users["operator"]["is_commerce_admin"] is True
    assert users["legacy-admin"]["is_commerce_admin"] is False
    assert users["disabled"]["disabled_at"] is not None
    assert users["operator"]["password_hash"] == password
    assert verify_password("SourcePassword123!", users["operator"]["password_hash"])
    assert users["oauth-user"]["password_hash"] is None
    members = {row["id"]: row for row in await _target_rows(target, "tenant_members")}
    assert {key: row["role"] for key, row in members.items()} == {
        "m-self": "owner", "m-seller": "admin", "m-disabled": "viewer", "m-oauth": "member"}
    assert {row["tenant_id"] for row in members.values()} == {"self", "seller"}
    tenants = await _target_rows(target, "tenants")
    assert all(row["settings"] == {} for row in tenants)
    assert (await _target_rows(target, "oauth_identities"))[0]["id"] == "oauth-1"
    assert await _target_rows(target, "auth_sessions") == []
    assert await _target_rows(target, "revoked_tokens") == []
    repeated = await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    assert repeated["inserted_counts"] == dict.fromkeys(receipt["counts"], 0)
    verified = await module.migrate_identity(source, target, manifest, mode="verify")
    assert verified["verified"] is True


async def test_copy_requires_reconciliation_and_verify_rejects_missing_rows(migration_databases):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    with pytest.raises(module.IdentityMigrationError, match="reconciliation"):
        await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    manifest, _ = await _reconcile(module, source, target, manifest)
    with pytest.raises(module.IdentityMigrationError, match="missing"):
        await module.migrate_identity(source, target, manifest, mode="verify")
    assert await _target_rows(target, "users") == []


@pytest.mark.parametrize("mutation, reason", [
    ("UPDATE users SET password_hash='plaintext-secret' WHERE id='operator'", "password"),
    ("UPDATE oauth_identities SET provider='unreviewed' WHERE id='oauth-1'", "OAuth"),
    ("UPDATE oauth_identities SET provider_user_id=' ' WHERE id='oauth-1'", "OAuth"),
    ("DELETE FROM users WHERE id='legacy-admin'", "orphan"),
    ("UPDATE tenants SET commerce_kind=NULL WHERE id='seller'", "ambiguous"),
    ("UPDATE tenants SET commerce_kind='self_operated' WHERE id='seller'", "kind"),
    ("UPDATE users SET email='OPERATOR@example.com' WHERE id='disabled'", "ambiguous"),
    ("UPDATE tenant_members SET user_id='legacy-admin' WHERE id='m-disabled'", "ambiguous"),
])
async def test_invalid_scoped_source_fails_closed(migration_databases, mutation, reason):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    async with source.begin() as db:
        await db.execute(text(mutation))
    with pytest.raises(module.IdentityMigrationError, match=reason):
        await module.migrate_identity(source, target, manifest, mode="inspect")
    assert await _target_rows(target, "tenants") == []


async def test_out_of_scope_bad_credentials_are_never_selected(migration_databases):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    async with source.begin() as db:
        await db.execute(text("UPDATE users SET password_hash='bad' WHERE id='thor-user'"))
    manifest, _ = await _reconcile(module, source, target, manifest)
    await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    assert "thor-user" not in {row["id"] for row in await _target_rows(target, "users")}


@pytest.mark.parametrize("change, reason", [
    ({"seller_tenant_ids": ["thor-only"]}, "seller"),
    ({"seller_tenant_ids": []}, "seller"),
    ({"commerce_admin_user_ids": ["thor-user"]}, "admin"),
    ({"tenant_ids": ["self", "seller", "missing"],
      "tenant_kinds": {"self": "self_operated", "seller": "merchant", "missing": "merchant"}}, "missing"),
    ({"tenant_ids": ["seller", "seller"]}, "duplicate"),
])
async def test_manifest_cannot_expand_or_omit_reconciled_scope(migration_databases, change, reason):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    manifest.update(change)
    with pytest.raises(module.IdentityMigrationError, match=reason):
        await module.migrate_identity(source, target, manifest, mode="inspect")


@pytest.mark.parametrize("mutation", [
    "UPDATE users SET display_name='changed' WHERE id='operator'",
    "UPDATE users SET disabled_at=NULL WHERE id='disabled'",
    "UPDATE tenant_members SET role='owner' WHERE id='m-disabled'",
])
async def test_stale_reconciliation_is_rejected_before_target_writes(migration_databases, mutation):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    manifest, _ = await _reconcile(module, source, target, manifest)
    async with source.begin() as db:
        await db.execute(text(mutation))
    with pytest.raises(module.IdentityMigrationError, match="stale"):
        await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    assert await _target_rows(target, "users") == []


async def test_changed_admin_allowlist_requires_new_reconciliation(migration_databases):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    manifest, _ = await _reconcile(module, source, target, manifest)
    manifest["commerce_admin_user_ids"] = ["legacy-admin"]
    with pytest.raises(module.IdentityMigrationError, match="stale"):
        await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)


@pytest.mark.parametrize("conflict", ["same_id", "email", "slug", "orphan", "oauth_subject"])
async def test_target_conflicts_are_atomic_and_never_overwritten(migration_databases, conflict):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    manifest, _ = await _reconcile(module, source, target, manifest)
    async with target.begin() as db:
        if conflict == "slug":
            await db.execute(insert(models.Tenant), dict(
                id="other", name="Other", slug="seller", commerce_kind="merchant",
                plan="free", settings={}, created_at=NOW))
        elif conflict == "orphan":
            await db.execute(insert(models.TenantMember), dict(
                id="bad", user_id="missing", tenant_id="missing", role="owner"))
        else:
            await db.execute(insert(models.User), dict(
                id="operator" if conflict == "same_id" else "other",
                email="operator@example.com" if conflict == "email" else "other@example.com",
                display_name="Conflicting", is_commerce_admin=False, created_at=NOW))
            if conflict == "oauth_subject":
                await db.execute(insert(models.OAuthIdentity), dict(
                    id="other-oauth", provider="github", provider_user_id="12345",
                    user_id="other", email="", created_at=NOW))
    before = await _target_rows(target, "users")
    with pytest.raises(module.IdentityMigrationError, match="conflict|orphan"):
        await module.migrate_identity(source, target, manifest, mode="copy", dry_run=False)
    assert await _target_rows(target, "users") == before
    assert {row["id"] for row in await _target_rows(target, "tenants")} <= {"other"}


async def test_target_source_alias_is_rejected(migration_databases):
    source, _target, manifest, _metadata, _password = migration_databases
    module = _migration()
    with pytest.raises(module.IdentityMigrationError, match="distinct"):
        await module.migrate_identity(source, source, manifest, mode="copy", dry_run=False)


async def test_sqlite_uri_alias_of_source_is_rejected(migration_databases):
    source, _target, manifest, _metadata, _password = migration_databases
    module = _migration()
    alias = create_async_engine(f"sqlite+aiosqlite:///file:{source.url.database}?uri=true")
    try:
        with pytest.raises(module.IdentityMigrationError, match="distinct"):
            await module.migrate_identity(source, alias, manifest, mode="inspect")
    finally:
        await alias.dispose()


def test_cli_requires_explicit_source_and_never_falls_back_to_environment(monkeypatch):
    _migration()
    monkeypatch.setenv("DATABASE_URL", "postgresql+asyncpg://live.invalid/legacy")
    result = subprocess.run(
        [sys.executable, "-m", "MAPstore.identity.migrate", "copy", "--apply"],
        cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "--source-url" in result.stderr
    assert "live.invalid" not in result.stderr + result.stdout


async def test_malformed_source_timestamp_is_rejected_without_disclosing_values(migration_databases):
    source, target, manifest, _metadata, _password = migration_databases
    module = _migration()
    async with source.begin() as db:
        await db.execute(text("UPDATE users SET disabled_at='sensitive-invalid-value' WHERE id='disabled'"))
    with pytest.raises(module.IdentityMigrationError) as failure:
        await module.migrate_identity(source, target, manifest, mode="inspect")
    assert "sensitive-invalid-value" not in str(failure.value)


def test_cli_rejects_duplicate_manifest_keys_without_exposing_manifest(tmp_path):
    _migration()
    manifest = tmp_path / "ambiguous.json"
    manifest.write_text('{"version":1,"version":1,"secret":"never-print-this"}', encoding="utf-8")
    result = subprocess.run([
        sys.executable, "-m", "MAPstore.identity.migrate", "inspect",
        "--source-url", "sqlite+aiosqlite:///:memory:",
        "--target-url", "sqlite+aiosqlite:///:memory:", "--manifest", str(manifest)],
        cwd=ROOT, capture_output=True, text=True)
    assert result.returncode != 0
    assert "duplicate" in result.stderr.lower()
    assert "never-print-this" not in result.stderr + result.stdout


async def test_isolated_postgresql_copy_verify_and_atomic_admin_audit(migration_databases, monkeypatch):
    """Fresh local cluster only; no caller-provided/live PostgreSQL URL is used."""
    binaries = PG_BIN
    assert (binaries / "initdb").is_file(), "native PostgreSQL is required for identity copy; set APP_TEST_PG_BIN"
    source_sqlite, _target_sqlite, manifest, metadata, _password = migration_databases
    module = _migration()
    with tempfile.TemporaryDirectory(prefix="commerce-identity-pg-", dir="/private/tmp") as directory:
        task_dir = Path(directory)
        data_dir = task_dir / "data"
        user = getpass.getuser()
        port = "55497"
        def pg(command, *arguments):
            result = subprocess.run([str(binaries / command), *arguments],
                                    capture_output=True, text=True, check=False)
            assert result.returncode == 0, result.stdout + result.stderr
            return result
        pg("initdb", "-D", str(data_dir), "--auth=trust", "--encoding=UTF8", "--no-locale")
        pg("pg_ctl", "-D", str(data_dir), "-l", str(task_dir / "server.log"),
           "-o", f"-F -h '' -k {directory} -p {port}", "-w", "start")
        source = target = None
        try:
            for name in ("identity_source", "identity_target"):
                pg("psql", "-h", directory, "-p", port, "-U", user, "-d", "postgres",
                   "-v", "ON_ERROR_STOP=1", "-c", f"CREATE DATABASE {name}")
            source = create_async_engine(f"postgresql+asyncpg://{user}@/identity_source?host={directory}&port={port}")
            target_url = f"postgresql+asyncpg://{user}@/identity_target?host={directory}&port={port}"
            target = create_async_engine(target_url)
            async with source.begin() as db:
                await db.run_sync(metadata.create_all)
                async with source_sqlite.connect() as sqlite:
                    for table in metadata.sorted_tables:
                        rows = [dict(row) for row in (await sqlite.execute(select(table))).mappings()]
                        for row in rows:
                            for key, value in row.items():
                                if isinstance(value, datetime) and value.tzinfo is None:
                                    row[key] = value.replace(tzinfo=timezone.utc)
                        if rows:
                            await db.execute(insert(table), rows)
            env = os.environ.copy()
            env["COMMERCE_IDENTITY_DATABASE_URL"] = target_url
            migration = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "MAPstore/identity/alembic.ini", "upgrade", "head"],
                cwd=ROOT, env=env, capture_output=True, text=True)
            assert migration.returncode == 0, migration.stdout + migration.stderr
            drift = subprocess.run(
                [sys.executable, "-m", "alembic", "-c", "MAPstore/identity/alembic.ini", "check"],
                cwd=ROOT, env=env, capture_output=True, text=True)
            assert drift.returncode == 0, drift.stdout + drift.stderr
            reconciled, _receipt = await _reconcile(module, source, target, manifest)
            statements = []
            event.listen(source.sync_engine, "before_cursor_execute",
                         lambda _c, _cursor, statement, *_args: statements.append(statement))
            copied = await module.migrate_identity(source, target, reconciled, mode="copy", dry_run=False)
            assert copied["verified"] is True
            assert (await module.migrate_identity(source, target, reconciled, mode="verify"))["verified"] is True
            assert any("SET TRANSACTION READ ONLY" in query for query in statements)
            alias = create_async_engine(source.url)
            try:
                with pytest.raises(module.IdentityMigrationError, match="distinct"):
                    await module.migrate_identity(source, alias, manifest, mode="inspect")
            finally:
                await alias.dispose()

            import httpx
            from sqlalchemy.ext.asyncio import async_sessionmaker
            from MAPstore.identity.app import create_app
            from MAPstore.identity.tokens import issue_access
            from MAPstore.identity.audit import IdentityAdminAudit
            monkeypatch.setenv("COMMERCE_JWT_KEYS", '{"pg-test":"commerce-pg-access-signing-key-32-bytes"}')
            monkeypatch.setenv("COMMERCE_JWT_ACTIVE_KID", "pg-test")
            factory = async_sessionmaker(target, expire_on_commit=False)
            token = issue_access("operator", "self", "owner", commerce_admin=True)
            app = create_app(factory)
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                        base_url="http://identity.test") as client:
                headers = {"Authorization": "Bearer " + token}
                response = await client.post("/v1/platform/users/legacy-admin/disable", headers=headers)
                assert response.status_code == 200, response.text
                async with factory() as db:
                    assert (await db.get(models.User, "legacy-admin")).disabled_at is not None
                    entries = (await db.scalars(select(IdentityAdminAudit))).all()
                    assert len(entries) == 1 and entries[0].actor_user_id == "operator"
                async with target.begin() as db:
                    await db.execute(text("CREATE FUNCTION reject_identity_audit() RETURNS trigger LANGUAGE plpgsql "
                                          "AS $$ BEGIN RAISE EXCEPTION 'audit unavailable'; END; $$"))
                    await db.execute(text("CREATE TRIGGER reject_identity_audit BEFORE INSERT ON identity_admin_audit "
                                          "FOR EACH ROW EXECUTE FUNCTION reject_identity_audit()"))
                failed = await client.post("/v1/platform/users/legacy-admin/enable", headers=headers)
                assert failed.status_code == 503, failed.text
                async with factory() as db:
                    assert (await db.get(models.User, "legacy-admin")).disabled_at is not None
                    assert len((await db.scalars(select(IdentityAdminAudit))).all()) == 1
        finally:
            if source is not None:
                await source.dispose()
            if target is not None:
                await target.dispose()
            pg("pg_ctl", "-D", str(data_dir), "-m", "immediate", "-w", "stop")
