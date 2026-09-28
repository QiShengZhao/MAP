"""Archive Commerce authority on a private PostgreSQL socket, never live DBs."""
from datetime import datetime, timezone
from importlib.util import module_from_spec, spec_from_file_location
from pathlib import Path
import os
import subprocess
import tempfile
from uuid import uuid4

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.engine import URL


THOR = Path(__file__).resolve().parents[1]
PG_BIN = Path(os.environ.get("APP_TEST_PG_BIN", "/opt/homebrew/opt/postgresql@15/bin"))
RUNTIME = "authority_fixture_runtime"
COLUMN_READER = "authority_fixture_column_reader"


def revision(filename):
    path = THOR / "alembic/versions" / filename
    assert path.is_file(), "The Commerce authority archive migration must exist"
    spec = spec_from_file_location("authority_" + path.stem, path)
    module = module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def archive_revision():
    return revision("20260928_thor_0002_archive_commerce_authority.py")


def test_authority_retirement_is_a_new_revision():
    migration = archive_revision()
    assert migration.revision == "thor_0002"
    assert migration.down_revision == "thor_0001"


@pytest.fixture(scope="module")
def private_pg():
    assert (PG_BIN / "initdb").is_file(), "native PostgreSQL is required for archive safety; set APP_TEST_PG_BIN"
    directory = Path(tempfile.mkdtemp(prefix="thor-authority-", dir="/private/tmp"))
    subprocess.run([str(PG_BIN / "initdb"), "-D", str(directory / "data"),
                    "-U", "authority_fixture_admin", "-A", "trust", "--no-locale", "-E", "UTF8"],
                   check=True, capture_output=True, text=True)
    # No TCP listener; a new socket directory and port cannot contact the
    # parent cluster on 55442 or the adoption agent's cluster on 55443.
    subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "data"),
                    "-l", str(directory / "postgres.log"), "-o",
                    f"-h '' -p 55446 -k {directory} -c max_locks_per_transaction=512",
                    "-w", "start"], check=True, capture_output=True, text=True)
    url = URL.create("postgresql+psycopg2", username="authority_fixture_admin",
                     database="postgres", query={"host": str(directory), "port": "55446"})
    admin = create_engine(url, isolation_level="AUTOCOMMIT")
    try:
        with admin.connect() as connection:
            connection.execute(text(f"CREATE ROLE {RUNTIME} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
            connection.execute(text(f"CREATE ROLE {COLUMN_READER} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
        yield url, admin
    finally:
        admin.dispose()
        subprocess.run([str(PG_BIN / "pg_ctl"), "-D", str(directory / "data"),
                        "-m", "immediate", "-w", "stop"],
                       check=True, capture_output=True, text=True)
        # Preserve the isolated cluster/logs for diagnosis; no recursive delete.


@pytest.fixture
def pg_engine(private_pg):
    url, admin = private_pg
    name = "thor_authority_" + uuid4().hex
    with admin.connect() as connection:
        connection.execute(text(f'CREATE DATABASE "{name}"'))
    engine = create_engine(url.set(database=name))
    try:
        yield engine
    finally:
        engine.dispose()


def seed_baseline(engine, monkeypatch):
    baseline = revision("20260927_thor_0001_baseline.py")
    with engine.begin() as connection:
        monkeypatch.setattr(baseline, "op", Operations(MigrationContext.configure(connection)))
        baseline.upgrade()
        now = datetime.now(timezone.utc)
        connection.execute(baseline.Base.metadata.tables["tenants"].insert(), [
            {"id": "merchant-1", "name": "Merchant", "slug": "merchant-one",
             "commerce_kind": "merchant", "plan": "free", "settings": {}, "created_at": now},
            {"id": "self-1", "name": "Self store", "slug": "platform",
             "commerce_kind": "self_operated", "plan": "enterprise", "settings": {}, "created_at": now},
        ])
        connection.execute(baseline.Base.metadata.tables["seller_shops"].insert(), {
            "id": "shop-1", "tenant_id": "self-1", "store_name": "Legacy shop",
            "store_slug": "legacy-shop", "store_logo": "/legacy.png",
            "names": {"en": "Legacy shop", "zh": "历史店铺"},
            "description": "Preserve this legacy data", "status": "active",
            "commission_rate_bps": 31, "contact_email": "legacy@example.test",
            "created_at": now, "updated_at": now,
        })
        connection.execute(text(f"GRANT USAGE ON SCHEMA public TO {RUNTIME}"))
        connection.execute(text(f"GRANT ALL ON public.seller_shops TO {RUNTIME}"))
        # Exercise both preserved ownership and global default table grants.
        connection.execute(text(f"ALTER TABLE public.seller_shops OWNER TO {RUNTIME}"))
        connection.execute(text(f"GRANT SELECT (contact_email) ON public.seller_shops TO {COLUMN_READER}, PUBLIC"))
        connection.execute(text(f"ALTER DEFAULT PRIVILEGES GRANT SELECT ON TABLES TO {RUNTIME}"))


def test_archive_preserves_rows_and_revokes_runtime_authority(pg_engine, monkeypatch):
    migration = archive_revision()
    seed_baseline(pg_engine, monkeypatch)
    with pg_engine.begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        migration.upgrade()
        inspector = inspect(connection)
        assert "seller_shops" not in inspector.get_table_names(schema="public")
        assert set(inspector.get_table_names(schema="legacy_commerce")) == {
            "seller_shops", "tenant_commerce_kinds"}
        assert "commerce_kind" not in {c["name"] for c in inspector.get_columns("tenants", schema="public")}
        assert "ck_tenants_commerce_kind" not in {c["name"] for c in inspector.get_check_constraints("tenants", schema="public")}
        assert "ix_tenants_commerce_kind" not in {i["name"] for i in inspector.get_indexes("tenants", schema="public")}
        assert connection.execute(text("SELECT tenant_id, commerce_kind FROM legacy_commerce.tenant_commerce_kinds ORDER BY tenant_id")).all() == [
            ("merchant-1", "merchant"), ("self-1", "self_operated")]
        shop = connection.execute(text("SELECT * FROM legacy_commerce.seller_shops")).mappings().one()
        assert shop["id"] == "shop-1"
        assert shop["names"] == {"en": "Legacy shop", "zh": "历史店铺"}
        assert shop["commission_rate_bps"] == 31
        for table in ("seller_shops", "tenant_commerce_kinds"):
            assert not connection.scalar(text("SELECT has_table_privilege(:role, :table, 'SELECT')"),
                                         {"role": RUNTIME, "table": "legacy_commerce." + table})
        assert not connection.scalar(text("SELECT has_schema_privilege(:role, 'legacy_commerce', 'USAGE')"), {"role": RUNTIME})
        for role in (RUNTIME, COLUMN_READER):
            assert not connection.scalar(text("SELECT has_column_privilege(:role, 'legacy_commerce.seller_shops', 'contact_email', 'SELECT')"), {"role": role})
        assert connection.scalar(text("SELECT pg_get_userbyid(relowner) FROM pg_class WHERE oid = 'legacy_commerce.seller_shops'::regclass")) == "authority_fixture_admin"
    with pg_engine.connect() as connection:
        connection.execute(text(f"SET ROLE {RUNTIME}"))
        with pytest.raises(ProgrammingError, match="permission denied for schema legacy_commerce"):
            connection.execute(text("SELECT * FROM legacy_commerce.seller_shops"))


def test_archive_conflicts_leave_active_data_untouched(pg_engine, monkeypatch):
    migration = archive_revision()
    seed_baseline(pg_engine, monkeypatch)
    with pg_engine.begin() as connection:
        connection.execute(text("CREATE SCHEMA legacy_commerce"))
        connection.execute(text("CREATE TABLE legacy_commerce.keep_me (id integer)"))
        connection.execute(text("INSERT INTO legacy_commerce.keep_me VALUES (19)"))
    with pytest.raises(RuntimeError, match="archive.*conflict"):
        with pg_engine.begin() as connection:
            monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
            migration.upgrade()
    with pg_engine.connect() as connection:
        assert connection.scalar(text("SELECT count(*) FROM public.seller_shops")) == 1
        assert connection.scalar(text("SELECT commerce_kind FROM public.tenants WHERE id='self-1'")) == "self_operated"
        assert connection.scalar(text("SELECT id FROM legacy_commerce.keep_me")) == 19


def test_late_failure_rolls_back_schema_data_and_grants(pg_engine, monkeypatch):
    migration = archive_revision()
    seed_baseline(pg_engine, monkeypatch)
    with pytest.raises(RuntimeError, match="injected failure"):
        with pg_engine.begin() as connection:
            operations = Operations(MigrationContext.configure(connection))
            real_drop = operations.drop_column

            def fail_after_drop(*args, **kwargs):
                real_drop(*args, **kwargs)
                raise RuntimeError("injected failure")

            monkeypatch.setattr(operations, "drop_column", fail_after_drop)
            monkeypatch.setattr(migration, "op", operations)
            migration.upgrade()
    with pg_engine.connect() as connection:
        assert not inspect(connection).has_schema("legacy_commerce")
        assert connection.scalar(text("SELECT count(*) FROM public.seller_shops")) == 1
        assert connection.scalar(text("SELECT commerce_kind FROM public.tenants WHERE id='self-1'")) == "self_operated"
        assert connection.scalar(text("SELECT has_table_privilege(:role, 'public.seller_shops', 'SELECT')"), {"role": RUNTIME})


def test_fresh_alembic_upgrade_works_after_runtime_model_removal(pg_engine, monkeypatch):
    archive_revision()
    monkeypatch.setenv("DATABASE_URL", pg_engine.url.render_as_string(hide_password=False))
    config = Config(str(THOR / "alembic.ini"))
    config.set_main_option("script_location", str(THOR / "alembic"))
    command.upgrade(config, "thor_0002")
    with pg_engine.connect() as connection:
        assert connection.scalar(text("SELECT version_num FROM alembic_version")) == "thor_0002"
        assert "seller_shops" not in inspect(connection).get_table_names(schema="public")
        assert connection.scalar(text("SELECT count(*) FROM legacy_commerce.seller_shops")) == 0
        assert "commerce_kind" not in {c["name"] for c in inspect(connection).get_columns("tenants")}
        assert "version_operation_outbox" in inspect(connection).get_table_names()


def test_archive_requires_transaction(pg_engine, monkeypatch):
    migration = archive_revision()
    with pg_engine.connect() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError, match="transaction"):
            migration.upgrade()


def test_archive_refuses_runtime_inheritance_of_migration_owner(pg_engine, monkeypatch):
    migration = archive_revision()
    seed_baseline(pg_engine, monkeypatch)
    with pg_engine.begin() as connection:
        connection.execute(text(f"GRANT authority_fixture_admin TO {RUNTIME}"))
    try:
        with pytest.raises(RuntimeError, match="isolated migration role"):
            with pg_engine.begin() as connection:
                monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
                migration.upgrade()
        with pg_engine.connect() as connection:
            assert not inspect(connection).has_schema("legacy_commerce")
            assert connection.scalar(text("SELECT count(*) FROM public.seller_shops")) == 1
    finally:
        with pg_engine.begin() as connection:
            connection.execute(text(f"REVOKE authority_fixture_admin FROM {RUNTIME}"))


def test_archive_refuses_unsupported_database(monkeypatch):
    migration = archive_revision()
    with create_engine("sqlite:///:memory:").begin() as connection:
        monkeypatch.setattr(migration, "op", Operations(MigrationContext.configure(connection)))
        with pytest.raises(RuntimeError, match="PostgreSQL"):
            migration.upgrade()


def test_archive_downgrade_refuses_to_restore_commerce_authority():
    with pytest.raises(RuntimeError, match="restore"):
        archive_revision().downgrade()
