"""Static contract for the manual existing-volume role cutover."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "backend/deploy/upgrade-shop-db-runtime-role.sql"
BOOTSTRAP = ROOT / "backend/deploy/bootstrap-shop-db-admin.sql"
ENV_EXAMPLE = ROOT / ".env.example"


def test_shop_role_upgrade_is_manual_and_ordered():
    sql = SCRIPT.read_text(encoding="utf-8")
    assert "ON_ERROR_STOP" in sql
    assert "session_user = :'admin_role'" in sql
    assert "SET ROLE" not in sql
    assert "oid = 10" in sql
    assert "runtime_password" in sql
    assert "_bootstrap" in sql
    assert sql.count("runtime_role' || '_bootstrap") >= 5
    assert "ALTER DATABASE %I OWNER TO %I" in sql
    assert "REASSIGN OWNED" not in sql
    assert "ALTER SCHEMA" in sql
    assert "ALTER TABLE" in sql
    assert "ALTER SEQUENCE" in sql
    assert "ALTER FUNCTION" in sql
    assert "ALTER TYPE" in sql
    # Ownership/grants must happen before the final runtime downgrade.
    assert sql.index("ALTER DATABASE %I OWNER TO %I") < sql.index(
        "ALTER ROLE %I NOSUPERUSER")
    assert "NOBYPASSRLS" in sql
    assert "tenant_isolation" in sql
    assert "DROP ROLE" not in sql
    assert "DROP DATABASE" not in sql
    assert "1 / 0" not in sql
    assert "\\gset" in sql

    # psql variables must be supplied as format() arguments, not embedded in
    # the dollar-quoted DO body (psql does not interpolate them there).
    generated = sql.split("SELECT format($fmt$", 1)[1].split("$fmt$,", 1)[0]
    assert ":'runtime_role'" not in generated
    assert ":'admin_role'" not in generated
    assert "\\gexec" in sql


def test_bootstrap_script_is_separate_and_does_not_demote_runtime():
    sql = BOOTSTRAP.read_text(encoding="utf-8")
    assert "CREATE ROLE" in sql
    assert "ALTER DATABASE %I OWNER TO %I" in sql
    assert "ALTER ROLE %I SUPERUSER" in sql
    assert "NOBYPASSRLS" not in sql
    assert "NOSUPERUSER" not in sql
    assert "1 / 0" not in sql
    assert "\\gset" in sql
    assert "upgrade-shop-db-runtime-role.sql" in sql


def test_admin_url_names_match_split_migration_lookup():
    env = ENV_EXAMPLE.read_text(encoding="utf-8")
    for domain in ("CATALOG", "ORDER", "SUPPORT", "ERP"):
        assert f"{domain}_DATABASE_ADMIN_URL=" in env
        assert f"{domain}_DB_ADMIN_PASSWORD=" in env


def test_shop_role_upgrade_psql_smoke_when_explicit_ephemeral_db():
    """Run the real psql script only when a disposable DB is supplied.

    CI/local Docker can set ``SHOP_ROLE_UPGRADE_TEST_URL`` to a temporary
    database. Normal test runs skip this mutation-capable check deliberately.
    """
    url = os.getenv("SHOP_ROLE_UPGRADE_TEST_URL")
    psql = shutil.which("psql")
    if not url or not psql:
        pytest.skip("set SHOP_ROLE_UPGRADE_TEST_URL and install psql for integration smoke")
    result = subprocess.run(
        [psql, "--no-psqlrc", url,
         "-v", "ON_ERROR_STOP=1",
         "-v", "db_name=shop_catalog",
         "-v", "admin_role=catalog_admin",
         "-v", "runtime_role=catalog_runtime",
         "-v", "admin_password=catalog_admin_smoke",
         "-f", str(SCRIPT)],
        capture_output=True, text=True, check=False,
    )
    assert result.returncode == 0, result.stderr or result.stdout
