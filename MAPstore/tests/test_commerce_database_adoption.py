"""Commerce adoption gates on real, isolated PostgreSQL test rows."""
from __future__ import annotations

import copy
import importlib
import importlib.util
import json
import os
import subprocess
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import CheckConstraint, Column, Index, MetaData, String, Table, create_engine, inspect, text
from sqlalchemy.engine import URL

from MAPstore.tests.adoption_pg_fixture import PG_BIN, database, pg_cluster


MODULE = "MAPstore.scripts.commerce_adopt"
EXPRESSION_OWNER = "support"


def adoption():
    assert importlib.util.find_spec(MODULE) is not None, "explicit historical adoption tooling is missing"
    return importlib.import_module(MODULE)


@pytest.fixture(scope="module")
def expression_cluster():
    """Separate TCP-ready PG16 fixture; do not alter the shared native/review fixtures."""
    cid = subprocess.check_output([
        "docker", "run", "--pull=never", "--rm", "--detach",
        "--name", "adoption-expression-" + uuid.uuid4().hex,
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust",
        "--env", "POSTGRES_USER=adoption_fixture_admin",
        "--publish", "127.0.0.1::5432", "--tmpfs", "/var/lib/postgresql/data:rw",
        "postgres:16", "-c", "max_locks_per_transaction=512",
    ], text=True).strip()
    try:
        deadline = time.monotonic() + 45
        while subprocess.run([
                "docker", "exec", cid, "pg_isready", "-q", "-h", "127.0.0.1",
                "-U", "adoption_fixture_admin", "-d", "postgres"],
                capture_output=True, timeout=5).returncode:
            assert time.monotonic() < deadline, "isolated PostgreSQL 16 did not become ready"
            time.sleep(0.1)
        binding = json.loads(subprocess.check_output(["docker", "inspect", cid], text=True))[0][
            "NetworkSettings"]["Ports"]["5432/tcp"][0]
        assert binding["HostIp"] == "127.0.0.1" and int(binding["HostPort"]) != 55442
        yield {"id": cid, "url": URL.create(
            "postgresql+psycopg2", username="adoption_fixture_admin",
            host="127.0.0.1", port=int(binding["HostPort"]), database="postgres")}
    finally:
        subprocess.run(["docker", "stop", cid], check=True, capture_output=True)


@pytest.fixture
def expression_database(request):
    """Fresh owner-local database; leave the existing PG_BIN fixtures untouched."""
    cluster = request.getfixturevalue(
        "expression_cluster" if os.getenv("DB_ADOPTION_REVIEW_DOCKER") == "1" else "pg_cluster")
    create = review_docker_database if os.getenv("DB_ADOPTION_REVIEW_DOCKER") == "1" else database
    url = create(cluster, "expression_" + uuid.uuid4().hex)
    from sqlalchemy import Boolean, Computed, Integer, JSON, func
    metadata = MetaData()
    sample = Table(
        "adoption_sample", metadata,
        Column("id", String(36), primary_key=True),
        Column("tenant_id", String(36), nullable=False),
        Column("value", String(80), nullable=False, server_default=text("'stable'")),
        Column("enabled", Boolean, nullable=False, server_default=text("false")),
        Column("details", JSON, nullable=False, server_default=text("'{}'::json")),
        Column("value_length", Integer, Computed("length(value)", persisted=True)),
        CheckConstraint("value <> ''", name="ck_sample_value"),
    )
    Index("ix_sample_lower", func.lower(sample.c.value))
    Index("ix_sample_partial", sample.c.value, postgresql_where=sample.c.enabled.is_(True))
    spec = adoption().Contract(
        owner=EXPRESSION_OWNER, metadata=metadata, target_revision="expression_frozen",
        runtime_roles=("expression_runtime",))
    engine = create_engine(url)
    with engine.begin() as conn:
        if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='expression_runtime')")):
            conn.exec_driver_sql("CREATE ROLE expression_runtime NOLOGIN NOSUPERUSER NOBYPASSRLS "
                                 "NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT")
        conn.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        metadata.create_all(conn)
        conn.exec_driver_sql("ALTER TABLE adoption_sample ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql("ALTER TABLE adoption_sample FORCE ROW LEVEL SECURITY")
        conn.exec_driver_sql("CREATE POLICY tenant_isolation ON adoption_sample USING "
                             "(tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true') "
                             "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true')")
        conn.exec_driver_sql("GRANT USAGE ON SCHEMA public TO expression_runtime")
        conn.exec_driver_sql("GRANT SELECT, INSERT, UPDATE, DELETE ON adoption_sample TO expression_runtime")
        conn.exec_driver_sql("INSERT INTO adoption_sample (id,tenant_id,value) VALUES ('fixture','tenant','stable')")
    try:
        yield url, engine, spec
    finally:
        engine.dispose()


EXPRESSION_ATTACKS = [
    ("ALTER TABLE adoption_sample ALTER COLUMN value SET DEFAULT attack_text()", "column_default"),
    ("ALTER TABLE adoption_sample DROP COLUMN value_length; "
     "ALTER TABLE adoption_sample ADD COLUMN value_length integer GENERATED ALWAYS AS (attack_integer()) STORED", "column_computed"),
    ("ALTER TABLE adoption_sample DROP CONSTRAINT ck_sample_value; "
     "ALTER TABLE adoption_sample ADD CONSTRAINT ck_sample_value CHECK (attack_bool())", "constraint_expression"),
    ("DROP INDEX ix_sample_lower; CREATE INDEX ix_sample_lower ON adoption_sample ((attack_text()))", "index_definition"),
    ("DROP INDEX ix_sample_partial; CREATE INDEX ix_sample_partial ON adoption_sample (value) WHERE attack_bool()", "index_definition"),
    ("ALTER POLICY tenant_isolation ON adoption_sample USING (attack_bool())", "policy_definition"),
    ("ALTER POLICY tenant_isolation ON adoption_sample WITH CHECK (attack_bool())", "policy_definition"),
    ("CREATE POLICY unexpected_allow ON adoption_sample USING (attack_bool())", "policy_definition"),
]


def _install_expression_attack(engine, sql):
    with engine.begin() as conn:
        for datatype, result in (("text", "'stable'"), ("boolean", "true"), ("integer", "0")):
            name = {"boolean": "bool"}.get(datatype, datatype)
            conn.exec_driver_sql(f"CREATE FUNCTION attack_{name}() RETURNS {datatype} "
                                 f"LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN RETURN {result}; END; $$")
        conn.exec_driver_sql(sql)
        for datatype in ("text", "boolean", "integer"):
            name = {"boolean": "bool"}.get(datatype, datatype)
            conn.exec_driver_sql(f"CREATE OR REPLACE FUNCTION attack_{name}() RETURNS {datatype} "
                                 "LANGUAGE plpgsql IMMUTABLE AS $$ BEGIN "
                                 "RAISE EXCEPTION 'INSTALLED_SQL_EXECUTED_MARKER'; END; $$")


@pytest.mark.parametrize("sql,issue_code", EXPRESSION_ATTACKS)
def test_inspect_does_not_execute_installed_immutable_sql(expression_database, sql, issue_code):
    url, engine, spec = expression_database
    assert adoption().inspect_database(url, contract=spec)["issues"] == []
    _install_expression_attack(engine, sql)
    # No catch-and-continue is allowed: inspection must return the mismatching
    # SQL as evidence, without ever evaluating the installed raising functions.
    report = adoption().inspect_database(url, contract=spec)
    assert any(issue["code"] == issue_code for issue in report["issues"]), report["issues"]
    assert "attack_" in json.dumps(report["issues"])


def test_trusted_deparser_does_not_plan_real_table_rls(expression_database):
    _url, engine, spec = expression_database
    _install_expression_attack(engine, "ALTER POLICY tenant_isolation ON adoption_sample USING (attack_bool())")
    with engine.begin() as conn:
        conn.exec_driver_sql("SET LOCAL ROLE expression_runtime")
        # The role cannot bypass FORCE RLS. Even trusted SELECT expressions
        # must use a safe record source, never the table's installed policies.
        described = adoption().protocol._describe(spec.metadata.tables["adoption_sample"], conn)
        assert described["columns"]["value"]["default"]


def test_untrusted_expression_api_is_non_executing_by_default(expression_database):
    _url, engine, spec = expression_database
    _install_expression_attack(engine, "ALTER TABLE adoption_sample ALTER COLUMN value SET DEFAULT attack_text()")
    with engine.begin() as conn:
        value = adoption().protocol._pg_expression(
            conn, spec.metadata.tables["adoption_sample"], "attack_text()", "JSON")
        assert "attack_text" in value


def test_non_executing_api_compares_typed_json_literal_defaults(expression_database):
    _url, engine, spec = expression_database
    with engine.connect() as conn:
        expression = adoption().protocol._pg_expression
        table = spec.metadata.tables["adoption_sample"]
        assert expression(conn, table, "'{}'", "JSON") == expression(
            conn, table, "'{}'::json", "JSON")
        assert expression(conn, table, "'[]'", "JSON") != expression(
            conn, table, "'{}'::json", "JSON")


def test_trusted_deparser_cannot_resolve_public_function_overloads(expression_database):
    _url, engine, spec = expression_database
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE FUNCTION public.lower(varchar) RETURNS text LANGUAGE plpgsql "
                             "IMMUTABLE AS $$ BEGIN RAISE EXCEPTION 'PUBLIC_OVERLOAD_EXECUTED_MARKER'; END; $$")
        conn.exec_driver_sql("CREATE FUNCTION public.current_setting(text,boolean) RETURNS text LANGUAGE plpgsql "
                             "IMMUTABLE AS $$ BEGIN RAISE EXCEPTION 'PUBLIC_OVERLOAD_EXECUTED_MARKER'; END; $$")
        conn.exec_driver_sql("SET LOCAL search_path = public, pg_catalog")
        described = adoption().protocol._describe(spec.metadata.tables["adoption_sample"], conn)
        assert described["indexes"]["ix_sample_lower"]["expressions"] == ["lower(value)"]
        expression = adoption().protocol._pg_expression(
            conn, spec.metadata.tables["adoption_sample"],
            "current_setting('app.tenant_id', true)", trusted=True)
        assert expression == "current_setting('app.tenant_id',true)"
        assert conn.scalar(text("SELECT pg_catalog.current_setting('search_path')")) == "public, pg_catalog"


def test_inspect_does_not_plan_preserved_foreign_expression_indexes(expression_database):
    url, engine, spec = expression_database
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE legacy_unrelated (id integer)")
        conn.exec_driver_sql("INSERT INTO legacy_unrelated VALUES (1)")
    _install_expression_attack(
        engine, "CREATE INDEX ix_legacy_attack ON legacy_unrelated (id) WHERE attack_bool()")
    report = adoption().inspect_database(url, contract=spec)
    assert any(issue["code"] == "data_hash_untrusted_index" for issue in report["issues"])
    assert report["data"] == {}


def test_inspect_does_not_plan_untrusted_revision_table_index(expression_database):
    url, engine, spec = expression_database
    with engine.begin() as conn:
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num varchar(32))")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('0215')")
    _install_expression_attack(
        engine, "CREATE INDEX ix_history_attack ON alembic_version (version_num) WHERE attack_bool()")
    report = adoption().inspect_database(url, contract=spec)
    assert any(issue["code"] == "data_hash_untrusted_index" for issue in report["issues"])
    assert report["current_revisions"] == []


@pytest.mark.parametrize("damage", ["base", "domain", "labels", "namespace"])
def test_named_type_is_verified_before_trusted_deparse(expression_database, damage):
    from sqlalchemy import event
    from sqlalchemy.dialects.postgresql import ENUM
    from sqlalchemy.engine import Engine
    url, engine, spec = expression_database
    marker = "UNKNOWN_TYPE_INPUT_MARKER"
    frozen = ENUM(marker, "done", name="fixture_state")
    spec.metadata.tables["adoption_sample"].append_column(
        Column("fixture_state", frozen, server_default=text("'" + marker + "'")))
    with engine.begin() as conn:
        frozen.create(conn)
        conn.exec_driver_sql("ALTER TABLE adoption_sample ADD COLUMN fixture_state public.fixture_state "
                             "DEFAULT '" + marker + "'::public.fixture_state")
    assert adoption().inspect_database(url, contract=spec)["issues"] == []
    with engine.begin() as conn:
        if damage == "namespace":
            conn.exec_driver_sql("CREATE SCHEMA wrong_namespace")
            conn.exec_driver_sql("ALTER TYPE public.fixture_state SET SCHEMA wrong_namespace")
        else:
            conn.exec_driver_sql("ALTER TABLE adoption_sample DROP COLUMN fixture_state")
            conn.exec_driver_sql("DROP TYPE public.fixture_state")
            if damage == "base":
                # A user base type with builtin int4 input. Casting the frozen
                # enum label would invoke that unapproved input routine and
                # raise our marker, even during EXPLAIN (without ANALYZE).
                conn.exec_driver_sql("CREATE TYPE public.fixture_state")
                conn.exec_driver_sql("CREATE FUNCTION public.fixture_state_in(cstring) RETURNS public.fixture_state "
                                     "LANGUAGE internal IMMUTABLE STRICT AS 'int4in'")
                conn.exec_driver_sql("CREATE FUNCTION public.fixture_state_out(public.fixture_state) RETURNS cstring "
                                     "LANGUAGE internal IMMUTABLE STRICT AS 'int4out'")
                conn.exec_driver_sql("CREATE TYPE public.fixture_state ("
                                     "INPUT=public.fixture_state_in,OUTPUT=public.fixture_state_out,"
                                     "INTERNALLENGTH=4,PASSEDBYVALUE)")
            elif damage == "domain":
                conn.exec_driver_sql("CREATE DOMAIN public.fixture_state AS text")
            else:
                conn.exec_driver_sql("CREATE TYPE public.fixture_state AS ENUM ('" + marker + "','unapproved')")
            conn.exec_driver_sql("ALTER TABLE adoption_sample ADD COLUMN fixture_state public.fixture_state")
    planned = []
    def record_plan(_conn, _cursor, statement, _parameters, _context, _executemany):
        if statement.startswith("EXPLAIN"):
            planned.append(statement)
    event.listen(Engine, "before_cursor_execute", record_plan)
    try:
        report = adoption().inspect_database(url, contract=spec)
    finally:
        event.remove(Engine, "before_cursor_execute", record_plan)
    assert any(issue["code"] == "column_enum" for issue in report["issues"]), report["issues"]
    assert not any("fixture_state" in statement for statement in planned), planned
    assert report["data"] == {}


@pytest.mark.parametrize("left,right", [
    ('CURRENT_USER', '"CURRENT_USER"'),
    ('active OR disabled', 'activeordisabled'),
    ("value = 'Published'", "value = 'published'"),
    ("a AND (b OR c)", "(a AND b) OR c"),
    ("value <> ANY(ARRAY['a','b'])", "NOT(value = ANY(ARRAY['a','b']))"),
    ("lower(value)", "lowervalue"),
    ("value::text[]", "value[]"),
])
def test_catalog_normalization_preserves_distinct_sql_semantics(left, right):
    assert adoption().protocol._sql(left) != adoption().protocol._sql(right)


@pytest.mark.parametrize("owner,revision", [
    ("catalog", "commerce_catalog_0001"), ("catalog", "commerce_catalog_0002"),
    ("support", "commerce_support_0001"),
    ("order", "commerce_order_0001"), ("order", "commerce_order_0002"),
    ("erp", "commerce_erp_0001"),
])
def test_safe_deparser_accepts_complete_frozen_owner_contract(request, tmp_path, owner, revision):
    docker = os.getenv("DB_ADOPTION_REVIEW_DOCKER") == "1"
    cluster = request.getfixturevalue("expression_cluster" if docker else "pg_cluster")
    url = (review_docker_database if docker else database)(
        cluster, "frozen_" + owner + "_" + uuid.uuid4().hex)
    spec = adoption().load_contract(owner, revision=revision)
    prepare_runtime(url, spec)
    report = adoption().inspect_database(url, contract=spec)
    assert report["issues"] == [], json.dumps(report["issues"], indent=2)
    assert report["data"]["legacy_unrelated"]["rows"] == 1
    restored_url, dump = _restore_expression_database(cluster, url, tmp_path, docker)
    restored_report = adoption().inspect_database(restored_url, contract=spec)
    assert restored_report["schema_digest"] == report["schema_digest"], {
        key: {"source": report["schema"][key], "restored": restored_report["schema"][key]}
        for key in report["schema"] if report["schema"][key] != restored_report["schema"][key]}
    assert restored_report["data_digest"] == report["data_digest"]
    documents = evidence(adoption(), restored_report, report, dump)
    certificate = adoption().verify_database(restored_url, *documents, contract=spec)
    result = adoption().adopt_database(restored_url, *documents, certificate, contract=spec)
    assert result["revision"] == revision



def _restore_expression_database(cluster, url, tmp_path, docker):
    from sqlalchemy.engine import make_url
    source = make_url(url)
    name = "restored_expression_" + uuid.uuid4().hex
    target = (review_docker_database if docker else database)(cluster, name)
    if docker:
        backup = subprocess.run(["docker", "exec", cluster["id"], "pg_dump",
                                 "-U", "adoption_fixture_admin", "-Fc", source.database],
                                check=True, capture_output=True)
        subprocess.run(["docker", "exec", "-i", cluster["id"], "pg_restore",
                        "-U", "adoption_fixture_admin", "--exit-on-error", "-d", name],
                       input=backup.stdout, check=True, capture_output=True)
    else:
        backup = subprocess.run([str(PG_BIN / "pg_dump"), "-Fc", "--dbname",
                                 source.set(drivername="postgresql").render_as_string(hide_password=False)],
                                check=True, capture_output=True)
        subprocess.run([str(PG_BIN / "pg_restore"), "--exit-on-error", "--dbname",
                        make_url(target).set(drivername="postgresql").render_as_string(hide_password=False)],
                       input=backup.stdout, check=True, capture_output=True)
    dump = tmp_path / (name + ".dump")
    dump.write_bytes(backup.stdout)
    return target, dump


def test_explicit_adoption_entrypoint_exists():
    adoption()


def test_owner_metadata_preserves_postgresql_conditional_ddl():
    from sqlalchemy.dialects import postgresql
    from sqlalchemy.schema import CreateIndex, CreateTable
    from MAPstore.scripts import _commerce_adoption as protocol

    metadata = MetaData()
    sample = Table("conditional_sample", metadata,
                   Column("value", String(80)),
                   CheckConstraint("instr(value, '@') = 0", name="ck_value").ddl_if(dialect="sqlite"),
                   CheckConstraint("strpos(value, '@') = 0", name="ck_value").ddl_if(dialect="postgresql"))
    Index("ix_sqlite_only", sample.c.value).ddl_if(dialect="sqlite")
    Index("ix_postgresql_only", sample.c.value).ddl_if(
        dialect="postgresql",
        callable_=lambda ddl, target, bind, **kw: isinstance(ddl, CreateIndex) and kw["state"] == "fixture",
        state="fixture")
    cloned = protocol.owner_metadata(metadata, {sample.name}).tables[sample.name]
    ddl = str(CreateTable(cloned).compile(dialect=postgresql.dialect()))
    assert "instr(" not in ddl
    assert ddl.count("CONSTRAINT ck_value") == 1
    described = protocol._describe(cloned)
    assert [item["content"] for item in described["constraints"]] == ["strpos(value,'@')=0"]
    assert set(described["indexes"]) == {"ix_postgresql_only"}
    assert len([item for item in sample.constraints if isinstance(item, CheckConstraint)]) == 2
    assert next(item for item in cloned.constraints if isinstance(item, CheckConstraint))._ddl_if.dialect == "postgresql"


def test_pg_cluster_is_unix_only(pg_cluster):
    url = database(pg_cluster, "socket_transport")
    with create_engine(url).connect() as conn:
        assert conn.scalar(text("SHOW listen_addresses")) == ""
        assert conn.scalar(text("SELECT inet_server_addr()")) is None
        assert conn.scalar(text("SHOW unix_socket_directories")) == str(pg_cluster)


def test_migration_target_accepts_only_explicit_unix_socket_directory():
    from MAPstore.scripts.commerce_migrate import resolve_migration_target
    url = "postgresql+asyncpg://fixture@/catalog?host=/private/tmp/fixture_socket&port=55443"
    env = {"COMMERCE_MIGRATION_DOMAIN": "catalog", "CATALOG_DATABASE_ADMIN_URL": url}
    assert resolve_migration_target(env).url == url
    for host in ("", "relative_socket", "localhost"):
        env["CATALOG_DATABASE_ADMIN_URL"] = url.replace("/private/tmp/fixture_socket", host)
        with pytest.raises(ValueError):
            resolve_migration_target(env)


def contract(owner):
    module = adoption()
    metadata = MetaData()
    sample = Table("adoption_sample", metadata,
                   Column("id", String(36), primary_key=True),
                   Column("tenant_id", String(36), nullable=False),
                   Column("value", String(80), nullable=False),
                   CheckConstraint("value <> ''", name="ck_sample_value"))
    Index("ix_sample_tenant", sample.c.tenant_id)
    return module.Contract(owner=owner, metadata=metadata,
                           target_revision="commerce_support_0001",
                           runtime_roles=("support_runtime",))


def prepare(url, spec):
    with create_engine(url).begin() as conn:
        role = spec.runtime_roles[0]
        if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:r)"), {"r": role}):
            conn.exec_driver_sql(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT')
        conn.exec_driver_sql(f'ALTER ROLE "{role}" NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT')
        conn.exec_driver_sql(f'REVOKE CREATE ON SCHEMA public FROM "{role}"')
        conn.exec_driver_sql('REVOKE CREATE ON SCHEMA public FROM PUBLIC')
        spec.metadata.create_all(conn)
        conn.exec_driver_sql("ALTER TABLE adoption_sample ENABLE ROW LEVEL SECURITY")
        conn.exec_driver_sql("ALTER TABLE adoption_sample FORCE ROW LEVEL SECURITY")
        conn.exec_driver_sql("CREATE POLICY tenant_isolation ON adoption_sample USING "
                             "(tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true') "
                             "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true')")
        conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO "{role}"')
        conn.exec_driver_sql(f'GRANT SELECT, INSERT, UPDATE, DELETE ON adoption_sample TO "{role}"')
        conn.exec_driver_sql("INSERT INTO adoption_sample VALUES ('fixture-row', 'fixture-tenant', 'fixture-only')")
        conn.exec_driver_sql("CREATE TABLE legacy_unrelated (id integer PRIMARY KEY, note text)")
        conn.exec_driver_sql("INSERT INTO legacy_unrelated VALUES (7, 'preserve fixture history')")
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('0215')")


def evidence(module, report, source, dump):
    now = datetime.now(timezone.utc)
    common = {"format_version": 1, "owner": report["owner"], "operator": "fixture-operator",
              "created_at": now.isoformat(), "expires_at": (now + timedelta(hours=1)).isoformat()}
    manifest = {"format_version": 1, "owner": report["owner"], "target_revision": report["target_revision"],
                "legacy_source": {"revision": "0215", "snapshot_sha256": module.LEGACY_SNAPSHOTS["0215"]},
                "current_revisions": ["0215"], "reconciliation_digest": report["reconciliation_digest"],
                "preserved_objects": report["preserved_objects"], "exceptions": [],
                "reviewed_by": "fixture-operator"}
    backup = {**common, "receipt_id": "fixture-backup", "source_identity": source["identity"],
              "artifact_path": str(dump), "artifact_sha256": module.file_digest(dump),
              "source_reconciliation_digest": source["reconciliation_digest"],
              "legacy_source": manifest["legacy_source"]}
    restore = {**common, "receipt_id": "fixture-restore", "backup_receipt_digest": module.digest(backup),
               "artifact_sha256": backup["artifact_sha256"], "target_identity": report["identity"],
               "restored_from_digest": source["reconciliation_digest"],
               "reconciliation_digest": report["reconciliation_digest"],
               "reconciliation_evidence_sha256": module.digest({"fixture": "pg_dump/pg_restore and exact row hashes"})}
    freeze = {**common, "receipt_id": "fixture-freeze", "state": "frozen",
              "source_identity": source["identity"], "target_identity": report["identity"],
              "source_reconciliation_digest": source["reconciliation_digest"],
              "reconciliation_digest": report["reconciliation_digest"],
              "evidence_sha256": module.digest({"fixture": "no app process; only test admin"})}
    return manifest, backup, restore, freeze


@pytest.fixture
def restored(request):
    module = adoption()
    owner = "support"
    spec = contract(owner)
    suffix = request.node.name.replace("[", "_").replace("]", "_").replace("-", "_")[-45:]
    docker = os.environ.get("DB_ADOPTION_REVIEW_DOCKER") == "1"
    if docker:
        # SQL parametrizations contain spaces/quotes and are not identifiers.
        # Keep the production identifier gate strict; use a stable test ID.
        suffix = "fixture_" + module.digest(request.node.nodeid)[:32]
    pg_cluster = request.getfixturevalue("review_docker_cluster" if docker else "pg_cluster")
    create_database = review_docker_database if docker else database
    source_url = create_database(pg_cluster, "source_" + suffix)
    target_url = create_database(pg_cluster, "target_" + suffix)
    prepare(source_url, spec)
    source = module.inspect_database(source_url, contract=spec)
    if docker:
        dump = pg_cluster["directory"] / (suffix + ".dump")
        backup = subprocess.run(["docker", "exec", pg_cluster["id"], "pg_dump",
                                 "-U", "adoption_fixture_admin", "-Fc",
                                 source["identity"]["database"]], check=True, capture_output=True)
        dump.write_bytes(backup.stdout)
        subprocess.run(["docker", "exec", "-i", pg_cluster["id"], "pg_restore",
                        "-U", "adoption_fixture_admin", "--exit-on-error",
                        "-d", "target_" + suffix], input=backup.stdout, check=True, capture_output=True)
    else:
        dump = pg_cluster / (suffix + ".dump")
        subprocess.run([str(PG_BIN / "pg_dump"), "-h", str(pg_cluster), "-p", "55443",
                        "-U", "adoption_fixture_admin", "-Fc", "-f", str(dump),
                        source["identity"]["database"]], check=True, capture_output=True)
        subprocess.run([str(PG_BIN / "pg_restore"), "-h", str(pg_cluster), "-p", "55443",
                        "-U", "adoption_fixture_admin", "--exit-on-error",
                        "-d", "target_" + suffix, str(dump)], check=True, capture_output=True)
    report = module.inspect_database(target_url, contract=spec)
    assert source["data_digest"] == report["data_digest"]
    assert source["schema_digest"] == report["schema_digest"]
    return module, target_url, spec, report, evidence(module, report, source, dump)


@pytest.fixture(scope="module")
def review_docker_cluster(tmp_path_factory):
    """Explicit cached PostgreSQL 16 fixture; no native or live fallback."""
    token = uuid.uuid4().hex
    directory = tmp_path_factory.mktemp("adoption-review-docker")
    image = subprocess.check_output(
        ["docker", "image", "inspect", "postgres:16", "--format", "{{.Id}}"], text=True).strip()
    container = subprocess.check_output([
        "docker", "run", "--pull=never", "--detach", "--name", "adoption-review-" + token,
        "--label", "map.adoption-review=" + token,
        "--env", "POSTGRES_HOST_AUTH_METHOD=trust", "--env", "POSTGRES_USER=adoption_fixture_admin",
        "--env", "POSTGRES_DB=postgres", "--publish", "127.0.0.1::5432",
        image, "-c", "max_locks_per_transaction=512"], text=True).strip()
    try:
        deadline = time.monotonic() + 45
        while subprocess.run(["docker", "exec", container, "pg_isready", "-q", "-h", "127.0.0.1",
                              "-U", "adoption_fixture_admin", "-d", "postgres"],
                             capture_output=True, timeout=5).returncode:
            assert time.monotonic() < deadline, "Docker PostgreSQL 16 did not become ready"
            time.sleep(0.1)
        binding = subprocess.check_output(
            ["docker", "port", container, "5432/tcp"], text=True).strip()
        assert binding.startswith("127.0.0.1:") and "\n" not in binding, binding
        url = URL.create("postgresql+psycopg2", username="adoption_fixture_admin",
                         host="127.0.0.1", port=int(binding.rsplit(":", 1)[1]), database="postgres")
        engine = create_engine(url)
        try:
            with engine.connect() as conn:
                version = conn.scalar(text("SHOW server_version"))
                assert version.startswith("16."), version
        finally:
            engine.dispose()
        (directory / "fixture.json").write_text(json.dumps({
            "container": container, "image": image, "binding": binding, "server_version": version}))
        yield {"id": container, "directory": directory, "url": url}
    finally:
        logs = subprocess.run(["docker", "logs", container], capture_output=True)
        (directory / "postgres.log").write_bytes(logs.stdout + logs.stderr)
        # Delete only the exact container created by this fixture, with an
        # ownership-token check. Never discover cleanup targets by name/glob.
        label = subprocess.check_output([
            "docker", "inspect", container, "--format",
            '{{index .Config.Labels "map.adoption-review"}}'], text=True).strip()
        assert label == token, "refuse cleanup of an unowned container"
        subprocess.run(["docker", "rm", "--force", "--volumes", container],
                       check=True, capture_output=True)


def review_docker_database(cluster, name):
    engine = create_engine(cluster["url"], isolation_level="AUTOCOMMIT")
    try:
        with engine.connect() as conn:
            conn.exec_driver_sql("CREATE DATABASE " + adoption().protocol.quoted(name))
    finally:
        engine.dispose()
    return cluster["url"].set(database=name).render_as_string()


def test_empty_database_inspects_but_cannot_be_adopted(pg_cluster):
    module = adoption()
    spec = contract("support")
    url = database(pg_cluster, "empty_adoption")
    report = module.inspect_database(url, contract=spec)
    assert report["current_revisions"] == []
    assert any(issue["code"] == "missing_table" for issue in report["issues"])
    with pytest.raises(ValueError, match="empty|missing|receipt"):
        module.adopt_database(url, {}, {}, {}, {}, {}, contract=spec)
    with create_engine(url).connect() as conn:
        assert inspect(conn).get_table_names() == []


def test_inspect_verify_do_not_write_and_adopt_preserves_rows_and_history(restored, tmp_path):
    module, url, spec, report, documents = restored
    assert report["issues"] == []
    manifest, backup, restore, freeze = documents
    certificate = module.verify_database(url, manifest, backup, restore, freeze, contract=spec)
    assert certificate["reconciliation_digest"] == report["reconciliation_digest"]
    assert module.inspect_database(url, contract=spec)["reconciliation_digest"] == report["reconciliation_digest"]
    result = module.adopt_database(url, manifest, backup, restore, freeze, certificate, contract=spec)
    with create_engine(url).connect() as conn:
        assert conn.scalar(text("SELECT value FROM adoption_sample")) == "fixture-only"
        assert conn.scalar(text("SELECT note FROM legacy_unrelated")) == "preserve fixture history"
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == spec.target_revision
        assert conn.scalar(text(f'SELECT version_num FROM "{result["legacy_history_table"]}"')) == "0215"
        audit = conn.execute(text(f'SELECT evidence FROM "{result["audit_table"]}"')).scalar_one()
        assert audit["original_revisions"] == ["0215"]
        assert audit["restore_receipt"] == restore
        assert "legacy_unrelated" in audit["inspection"]["data"]
    # Use the real Alembic revision driver after adoption, not a manual stamp.
    from alembic import command
    from alembic.config import Config
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "adopted.py").write_text(
        f"revision={spec.target_revision!r}\ndown_revision=None\n"
        "def upgrade():\n    pass\n")
    next_revision = spec.target_revision + "_next"
    (versions / "next.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        f"revision={next_revision!r}\ndown_revision={spec.target_revision!r}\n"
        "def upgrade():\n"
        "    op.add_column('adoption_sample', sa.Column('next_upgrade', sa.String(30)))\n")
    (tmp_path / "env.py").write_text(
        "from alembic import context\n"
        "context.configure(connection=context.config.attributes['connection'])\n"
        "with context.begin_transaction():\n    context.run_migrations()\n")
    cfg = Config()
    cfg.set_main_option("script_location", str(tmp_path))
    with create_engine(url).begin() as conn:
        cfg.attributes["connection"] = conn
        command.upgrade(cfg, "head")
    with create_engine(url).connect() as conn:
        assert "next_upgrade" in {c["name"] for c in inspect(conn).get_columns("adoption_sample")}
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == next_revision
        assert conn.scalar(text("SELECT count(*) FROM legacy_unrelated")) == 1


@pytest.mark.parametrize("damage", ["missing_receipt", "expired", "digest", "unknown_revision", "artifact", "source_not_frozen", "unverified", "manifest_source"])
def test_invalid_evidence_refuses_without_stamp_or_ddl(restored, damage):
    module, url, spec, report, documents = restored
    manifest, backup, restore, freeze = copy.deepcopy(documents)
    certificate = module.verify_database(url, manifest, backup, restore, freeze, contract=spec)
    if damage == "missing_receipt":
        backup = {}
    elif damage == "expired":
        restore["expires_at"] = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()
    elif damage == "digest":
        manifest["reconciliation_digest"] = "0" * 64
    elif damage == "unknown_revision":
        with create_engine(url).begin() as conn:
            conn.exec_driver_sql("UPDATE alembic_version SET version_num='unknown_legacy'")
    elif damage == "artifact":
        backup["artifact_sha256"] = "0" * 64
    elif damage == "source_not_frozen":
        freeze["state"] = "running"
    elif damage == "unverified":
        certificate = {}
    elif damage == "manifest_source":
        manifest["legacy_source"]["snapshot_sha256"] = "0" * 64
    before = module.inspect_database(url, contract=spec)
    with pytest.raises(ValueError):
        module.adopt_database(url, manifest, backup, restore, freeze, certificate, contract=spec)
    after = module.inspect_database(url, contract=spec)
    assert after["schema_digest"] == before["schema_digest"]
    assert after["data_digest"] == before["data_digest"]


@pytest.mark.parametrize("sql, expected", [
    ("ALTER TABLE adoption_sample ALTER COLUMN value TYPE varchar(100)", "column"),
    ("ALTER TABLE adoption_sample ALTER COLUMN value DROP NOT NULL", "column"),
    ("ALTER TABLE adoption_sample DROP CONSTRAINT ck_sample_value", "constraint"),
    ("DROP INDEX ix_sample_tenant", "index"),
    ("ALTER TABLE adoption_sample NO FORCE ROW LEVEL SECURITY", "rls"),
    ("DROP POLICY tenant_isolation ON adoption_sample; CREATE POLICY tenant_isolation ON adoption_sample USING (true) WITH CHECK (true)", "policy"),
    ("GRANT CREATE ON SCHEMA public TO __RUNTIME__", "role"),
    ("ALTER ROLE __RUNTIME__ BYPASSRLS", "role"),
])
def test_strict_runtime_reconciliation_catches_schema_and_security_damage(restored, sql, expected):
    module, url, spec, report, documents = restored
    manifest, backup, restore, freeze = documents
    certificate = module.verify_database(url, manifest, backup, restore, freeze, contract=spec)
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(sql.replace("__RUNTIME__", spec.runtime_roles[0]))
    issues = module.inspect_database(url, contract=spec)["issues"]
    assert any(expected in issue["code"] for issue in issues), issues
    with pytest.raises(ValueError):
        module.adopt_database(url, manifest, backup, restore, freeze, certificate, contract=spec)


def test_deferred_primary_key_is_a_constraint_mismatch(restored):
    module, url, spec, _, _ = restored
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("ALTER TABLE adoption_sample DROP CONSTRAINT adoption_sample_pkey")
        conn.exec_driver_sql("ALTER TABLE adoption_sample ADD PRIMARY KEY (id) DEFERRABLE INITIALLY DEFERRED")
    report = module.inspect_database(url, contract=spec)
    assert any(issue["code"] == "constraint_timing" for issue in report["issues"])


def test_changed_data_with_same_row_count_invalidates_verification(restored):
    module, url, spec, before, documents = restored
    certificate = module.verify_database(url, *documents, contract=spec)
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("UPDATE adoption_sample SET value='changed fixture'")
    after = module.inspect_database(url, contract=spec)
    assert before["data"]["adoption_sample"]["rows"] == after["data"]["adoption_sample"]["rows"]
    assert before["data_digest"] != after["data_digest"]
    with pytest.raises(ValueError, match="reconciliation|stale"):
        module.adopt_database(url, *documents, certificate, contract=spec)
    assert module.inspect_database(url, contract=spec)["schema_digest"] == after["schema_digest"]


def prepare_runtime(url, spec):
    module = adoption()
    from MAPstore.services.shop_catalog import schema_security
    from MAPstore.backend.domain.receipt_storage_guards import apply_receipt_hardening_sync

    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("REVOKE CREATE ON SCHEMA public FROM PUBLIC")
        for role in spec.runtime_roles:
            if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname=:r)"), {"r": role}):
                conn.exec_driver_sql(f'CREATE ROLE "{role}" LOGIN NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT')
            conn.exec_driver_sql(f'ALTER ROLE "{role}" NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE NOREPLICATION NOINHERIT')
        for extension in spec.required_extensions:
            conn.exec_driver_sql(f'CREATE EXTENSION "{extension}"')
        spec.metadata.create_all(conn)
        for name, table in spec.metadata.tables.items():
            if "tenant_id" in table.c:
                conn.exec_driver_sql(f'ALTER TABLE "{name}" ENABLE ROW LEVEL SECURITY')
                conn.exec_driver_sql(f'ALTER TABLE "{name}" FORCE ROW LEVEL SECURITY')
                conn.exec_driver_sql(f'CREATE POLICY tenant_isolation ON "{name}" USING '
                                    "(tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true') "
                                    "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) OR current_setting('app.is_service', true) = 'true')")
        if spec.owner == "catalog":
            schema_security.apply_public_catalog_upgrade(conn)
            schema_security.apply_category_mapping_security(conn)
        if spec.owner in ("order", "erp"):
            apply_receipt_hardening_sync(conn, spec.owner)
        from MAPstore.core.audit_storage import AUDIT_TABLES
        for table in AUDIT_TABLES.get(spec.owner, ()):
            if table not in spec.metadata.tables:
                continue
            trigger = table + "_immutable"
            expected = spec.required_triggers[table][trigger]
            conn.exec_driver_sql(f'CREATE FUNCTION "{trigger}"() RETURNS trigger LANGUAGE plpgsql AS $$'
                                 + expected["function_body"] + "$$")
            conn.exec_driver_sql(f'CREATE TRIGGER "{trigger}" BEFORE UPDATE OR DELETE ON "{table}" '
                                 f'FOR EACH ROW EXECUTE FUNCTION "{trigger}"()')
        for role, tables in spec.grants().items():
            conn.exec_driver_sql(f'GRANT USAGE ON SCHEMA public TO "{role}"')
            for name, privileges in tables.items():
                conn.exec_driver_sql(f'GRANT {", ".join(privileges)} ON "{name}" TO "{role}"')
            if role == spec.owner + "_runtime":
                conn.exec_driver_sql(f'GRANT USAGE, SELECT, UPDATE ON ALL SEQUENCES IN SCHEMA public TO "{role}"')
        conn.exec_driver_sql("CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)")
        conn.exec_driver_sql("INSERT INTO alembic_version VALUES ('0215')")
        conn.exec_driver_sql("CREATE TABLE legacy_unrelated (id integer PRIMARY KEY, note text)")
        conn.exec_driver_sql("INSERT INTO legacy_unrelated VALUES (1, 'only fixture data')")


@pytest.mark.parametrize("owner", ["catalog", "support", "order", "erp"])
def test_full_runtime_owner_restored_fixture_adoption(pg_cluster, owner):
    module = adoption()
    spec = module.load_contract(owner)
    source_url = database(pg_cluster, owner + "_runtime_source")
    url = database(pg_cluster, owner + "_runtime_restored")
    prepare_runtime(source_url, spec)
    source = module.inspect_database(source_url, contract=spec)
    assert source["issues"] == [], json.dumps(source["issues"], indent=2)
    dump = pg_cluster / (owner + "_runtime.dump")
    subprocess.run([str(PG_BIN / "pg_dump"), "-h", str(pg_cluster), "-p", "55443",
                    "-U", "adoption_fixture_admin", "-Fc", "-f", str(dump),
                    source["identity"]["database"]], check=True, capture_output=True)
    subprocess.run([str(PG_BIN / "pg_restore"), "-h", str(pg_cluster), "-p", "55443",
                    "-U", "adoption_fixture_admin", "--exit-on-error",
                    "-d", owner + "_runtime_restored", str(dump)], check=True, capture_output=True)
    report = module.inspect_database(url, contract=spec)
    assert report["schema"] == source["schema"], {
        key: ([{"source": left, "restored": right}
               for left, right in zip(source["schema"][key], report["schema"][key]) if left != right]
              if isinstance(source["schema"][key], list) else report["schema"][key])
        for key in source["schema"] if source["schema"][key] != report["schema"][key]}
    assert report["reconciliation_digest"] == source["reconciliation_digest"]
    documents = evidence(module, report, source, dump)
    certificate = module.verify_database(url, *documents, contract=spec)
    result = module.adopt_database(url, *documents, certificate, contract=spec)
    with create_engine(url).connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == spec.target_revision
        assert conn.scalar(text("SELECT count(*) FROM legacy_unrelated")) == 1


def test_initial_revision_snapshot_is_independent_of_later_runtime_tables():
    from MAPstore.scripts import commerce_revision_schema
    from MAPstore.scripts.commerce_migrate import _config_for
    metadata = commerce_revision_schema.revision_metadata(_config_for("catalog"), "commerce_catalog_0001")
    assert not ({"seller_shops", "seller_shop_events", "catalog_management_audits"} & set(metadata.tables))
    assert "products" in metadata.tables
    assert "search_vector" in metadata.tables["products"].c
    assert metadata.tables["products"].c.search_vector.computed.persisted
    assert "marketplace_public_read" in metadata.info["policies"]["products"]
    assert "pg_trgm" in metadata.info["extensions"]


def test_unknown_sql_in_historical_owner_snapshot_fails_closed(tmp_path):
    from alembic.config import Config
    from MAPstore.scripts.commerce_revision_schema import revision_metadata
    versions = tmp_path / "versions"
    versions.mkdir()
    (versions / "unknown.py").write_text(
        "from alembic import op\nimport sqlalchemy as sa\n"
        "revision='fixture_unknown'\ndown_revision=None\n"
        "def upgrade():\n    op.create_table('sample', sa.Column('id', sa.String(36), primary_key=True))\n"
        "    op.execute('DROP TABLE sample')\n")
    cfg = Config()
    cfg.set_main_option("script_location", str(tmp_path))
    with pytest.raises(ValueError, match="unsupported|unknown"):
        revision_metadata(cfg, "fixture_unknown")


@pytest.mark.parametrize("owner", ["catalog", "order"])
def test_runtime_audit_contract_requires_immutable_trigger_and_safe_grants(owner):
    from MAPstore.core.audit_storage import AUDIT_TABLES
    spec = adoption().load_contract(owner)
    for table in AUDIT_TABLES[owner]:
        assert set(spec.grants()[owner + "_runtime"][table]) == {"SELECT", "INSERT"}
        trigger = spec.required_triggers[table][table + "_immutable"]
        assert trigger["type"] == 27
        assert trigger["function_body"] == "BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END;"


def test_baseline_renderer_excludes_later_authority_tables():
    from MAPstore.scripts.commerce_migration_baselines import render_baselines
    rendered = render_baselines()
    for name in ("seller_shops", "seller_shop_events", "catalog_management_audits"):
        assert "op.create_table('" + name + "'" not in rendered["catalog"]
    assert "op.create_table('order_management_audits'" not in rendered["order"]


@pytest.mark.parametrize("owner", ["catalog", "order"])
def test_known_prior_revision_is_verified_before_real_next_upgrade(request, tmp_path, monkeypatch, owner):
    import asyncio
    import os
    from alembic import command
    from alembic.config import Config
    from MAPstore.scripts.commerce_migrate import MigrationTarget, _config_for, _preflight_upgrade

    module = adoption()
    docker = os.environ.get("DB_ADOPTION_REVIEW_DOCKER") == "1"
    pg_cluster = request.getfixturevalue("review_docker_cluster" if docker else "pg_cluster")
    root = Path(__file__).resolve().parents[2]
    versions = tmp_path / "versions"
    versions.mkdir()
    initial = "commerce_" + owner + "_0001"
    head = "commerce_" + owner + "_0002"
    original = root / ("MAPstore/migrations/" + owner + "/versions/" + initial + "_initial.py")
    (versions / original.name).write_text(original.read_text())
    later = root / ("MAPstore/migrations/" + owner + "/versions/" + head + "_authority_audit.py")
    (versions / later.name).write_text(later.read_text())
    (tmp_path / "env.py").write_text((root / "MAPstore/migrations/env.py").read_text())
    cfg = Config()
    cfg.set_main_option("script_location", str(tmp_path))
    cfg.set_main_option("version_locations", str(versions))
    spec = module.load_contract(owner, revision=initial, config=cfg)
    url = (review_docker_database if docker else database)(
        pg_cluster, "known_" + owner + "_prior_revision")
    prepare_runtime(url, spec)
    with create_engine(url).begin() as conn:
        conn.execute(text("UPDATE alembic_version SET version_num=:revision"), {"revision": initial})
    target = MigrationTarget(owner, url.replace("+psycopg2", "+asyncpg"))
    asyncio.run(_preflight_upgrade(target, cfg))
    # Real drift on an old known revision still blocks without DDL.
    table, column = ("products", "category_id") if owner == "catalog" else ("checkout_sagas", "order_no")
    original_width = spec.metadata.tables[table].c[column].type.length
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE varchar(512)')
    with pytest.raises(ValueError, match="schema|reconciliation"):
        asyncio.run(_preflight_upgrade(target, cfg))
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'ALTER TABLE "{table}" ALTER COLUMN "{column}" TYPE varchar({original_width})')
    asyncio.run(_preflight_upgrade(target, cfg))
    for key in tuple(os.environ):
        if "DATABASE" in key and "URL" in key:
            monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("COMMERCE_MIGRATION_DOMAIN", owner)
    monkeypatch.setenv(owner.upper() + "_DATABASE_ADMIN_URL", target.url)
    command.upgrade(cfg, "head")
    with create_engine(url).connect() as conn:
        assert conn.scalar(text("SELECT version_num FROM alembic_version")) == head
        assert inspect(conn).has_table(owner + "_management_audits")
    # A failed post-upgrade grant step must remain repairable at head.
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'GRANT UPDATE ON "{owner}_management_audits" TO "{owner}_runtime"')
    asyncio.run(_preflight_upgrade(target, cfg))
    # JSON default comparison must stay enabled, not be skipped to avoid PG's
    # missing json equality operator.
    from sqlalchemy import JSON
    from sqlalchemy.dialects import postgresql
    latest = module.load_contract(owner)
    default_column = next(column for table in latest.metadata.tables.values()
                          for column in table.c
                          if isinstance(column.type, JSON) and column.server_default is not None)
    default_table = default_column.table.name
    default_name = default_column.name
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'ALTER TABLE "{default_table}" ALTER COLUMN "{default_name}" '
                             'SET DEFAULT \'{"fixture_drift": true}\'::json')
    with pytest.raises(ValueError, match="schema|metadata|default"):
        asyncio.run(_preflight_upgrade(target, cfg))
    dialect = postgresql.dialect()
    original_default = dialect.ddl_compiler(dialect, None).get_column_default_string(default_column)
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'ALTER TABLE "{default_table}" ALTER COLUMN "{default_name}" '
                             'SET DEFAULT ' + original_default)
    asyncio.run(_preflight_upgrade(target, cfg))
    # A damaged head trigger still fails before another upgrade attempt.
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'ALTER TABLE "{owner}_management_audits" DISABLE TRIGGER "{owner}_management_audits_immutable"')
    with pytest.raises(ValueError, match="immutable|security"):
        asyncio.run(_preflight_upgrade(target, cfg))


def review_documents(report, documents):
    result = copy.deepcopy(documents)
    result[0]["reconciliation_digest"] = report["reconciliation_digest"]
    result[0]["preserved_objects"] = report["preserved_objects"]
    result[2]["reconciliation_digest"] = report["reconciliation_digest"]
    result[3]["reconciliation_digest"] = report["reconciliation_digest"]
    return result


def review_security_refuses_without_ddl(module, url, spec, documents, code):
    before = module.inspect_database(url, contract=spec)
    assert any(issue["code"] == code for issue in before["issues"]), before["issues"]
    current = review_documents(before, documents)
    with pytest.raises(ValueError, match="schema/security"):
        module.verify_database(url, *current, contract=spec)
    with pytest.raises(ValueError, match="schema/security"):
        module.adopt_database(url, *current, {"fixture": "untrusted certificate"}, contract=spec)
    after = module.inspect_database(url, contract=spec)
    assert after["schema_digest"] == before["schema_digest"]
    assert after["data_digest"] == before["data_digest"]


@pytest.mark.parametrize("condition", ["false", "true"])
def test_review_trigger_when_cannot_weaken_required_immutability(restored, condition):
    module, url, spec, _, documents = restored
    body = "BEGIN RAISE EXCEPTION 'fixture immutable audit'; END;"
    trigger = "sample_immutable"
    spec.required_triggers = {"adoption_sample": {trigger: {
        "enabled": "O", "type": 27, "function_name": trigger,
        "function_schema": "public", "security_definer": False, "function_body": body}}}
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql(f'CREATE FUNCTION "{trigger}"() RETURNS trigger LANGUAGE plpgsql AS $$' + body + "$$")
        conn.exec_driver_sql(f'CREATE TRIGGER "{trigger}" BEFORE UPDATE OR DELETE ON adoption_sample '
                             f'FOR EACH ROW WHEN ({condition}) EXECUTE FUNCTION "{trigger}"()')
    review_security_refuses_without_ddl(module, url, spec, documents, "trigger_definition")


@pytest.mark.parametrize("alias", ["tcp", "socket", "renamed"])
def test_review_same_physical_source_refuses_endpoint_or_name_alias(restored, alias):
    module, url, spec, report, documents = restored
    certificate = module.verify_database(url, *documents, contract=spec)
    manifest, backup, restore, freeze = copy.deepcopy(documents)
    source = dict(report["identity"])
    if alias == "tcp":
        source.update(host="127.0.0.1", port=55443)
    elif alias == "socket":
        source.update(host="/private/tmp/fixture_alias", port=55443)
    else:
        source["database"] += "_renamed"
    backup["source_identity"] = source
    restore["backup_receipt_digest"] = module.digest(backup)
    freeze["source_identity"] = source
    with pytest.raises(ValueError, match="separate source|physical"):
        module.verify_database(url, manifest, backup, restore, freeze, contract=spec)
    with pytest.raises(ValueError, match="separate source|physical"):
        module.adopt_database(url, manifest, backup, restore, freeze, certificate, contract=spec)
    assert module.inspect_database(url, contract=spec)["reconciliation_digest"] == report["reconciliation_digest"]


@pytest.mark.parametrize("archived,public_grant", [(False, False), (False, True), (True, False), (True, True)])
def test_review_foreign_and_archive_column_grants_are_rejected(restored, archived, public_grant):
    module, url, spec, _, documents = restored
    table = "public.legacy_unrelated"
    with create_engine(url).begin() as conn:
        if archived:
            spec.archival_schemas = ("legacy_commerce",)
            conn.exec_driver_sql("CREATE SCHEMA legacy_commerce")
            conn.exec_driver_sql("CREATE TABLE legacy_commerce.legacy_unrelated (note text)")
            table = "legacy_commerce.legacy_unrelated"
        principal = "PUBLIC" if public_grant else spec.runtime_roles[0]
        conn.exec_driver_sql(f'GRANT SELECT (note) ON {table} TO {principal}')
        assert not conn.scalar(text("SELECT has_table_privilege(:r,:t,'SELECT')"),
                               {"r": spec.runtime_roles[0], "t": table})
        assert conn.scalar(text("SELECT has_column_privilege(:r,:t,'note','SELECT')"),
                           {"r": spec.runtime_roles[0], "t": table})
    review_security_refuses_without_ddl(module, url, spec, documents, "role_column_grants")


@pytest.mark.parametrize("public_grant", [False, True])
def test_review_executable_security_definer_is_rejected(restored, public_grant):
    module, url, spec, _, documents = restored
    role = spec.runtime_roles[0]
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("CREATE FUNCTION public.fixture_read_secret() RETURNS text LANGUAGE sql "
                             "SECURITY DEFINER AS $$SELECT 'fixture-only'::text$$")
        conn.exec_driver_sql("REVOKE ALL ON FUNCTION public.fixture_read_secret() FROM PUBLIC")
        conn.exec_driver_sql("GRANT EXECUTE ON FUNCTION public.fixture_read_secret() TO "
                             + ("PUBLIC" if public_grant else role))
    review_security_refuses_without_ddl(module, url, spec, documents, "role_security_definer_execute")


def test_review_inaccessible_definer_and_invoker_functions_can_be_preserved(restored):
    module, url, spec, _, documents = restored
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("CREATE FUNCTION public.fixture_private_definer() RETURNS integer LANGUAGE sql "
                             "SECURITY DEFINER AS $$SELECT 1$$")
        conn.exec_driver_sql("REVOKE ALL ON FUNCTION public.fixture_private_definer() FROM PUBLIC")
        conn.exec_driver_sql("CREATE FUNCTION public.fixture_safe_invoker() RETURNS integer LANGUAGE sql "
                             "SECURITY INVOKER AS $$SELECT 1$$")
    report = module.inspect_database(url, contract=spec)
    assert report["issues"] == []
    module.verify_database(url, *review_documents(report, documents), contract=spec)


def review_enum_setup(module, url, spec):
    from sqlalchemy.dialects.postgresql import ENUM
    spec.metadata.tables["adoption_sample"].append_column(
        Column("fixture_state", ENUM("ready", "done", name="fixture_state"), nullable=True))
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("CREATE TYPE public.fixture_state AS ENUM ('ready', 'done')")
        conn.exec_driver_sql("ALTER TABLE adoption_sample ADD COLUMN fixture_state public.fixture_state")
    report = module.inspect_database(url, contract=spec)
    assert report["issues"] == [], report["issues"]
    return report


@pytest.mark.parametrize("damage,code", [
    ("owner", "role_enum_owner"), ("grant_option", "role_enum_grant_option"),
    ("usage", "role_enum_usage")])
def test_review_enum_owner_and_acl_are_bound_and_checked(restored, damage, code):
    module, url, spec, _, documents = restored
    before = review_enum_setup(module, url, spec)
    role = spec.runtime_roles[0]
    with create_engine(url).begin() as conn:
        if damage == "owner":
            conn.exec_driver_sql(f'ALTER TYPE public.fixture_state OWNER TO "{role}"')
        elif damage == "grant_option":
            conn.exec_driver_sql(f'GRANT USAGE ON TYPE public.fixture_state TO "{role}" WITH GRANT OPTION')
        else:
            conn.exec_driver_sql("REVOKE USAGE ON TYPE public.fixture_state FROM PUBLIC")
    after = module.inspect_database(url, contract=spec)
    assert after["schema_digest"] != before["schema_digest"]
    assert after["data_digest"] == before["data_digest"]
    review_security_refuses_without_ddl(module, url, spec, documents, code)


def test_review_safe_enum_acl_change_invalidates_existing_certificate(restored):
    module, url, spec, _, documents = restored
    before = review_enum_setup(module, url, spec)
    documents = review_documents(before, documents)
    certificate = module.verify_database(url, *documents, contract=spec)
    with create_engine(url).begin() as conn:
        if not conn.scalar(text("SELECT EXISTS(SELECT 1 FROM pg_roles WHERE rolname='fixture_enum_observer')")):
            conn.exec_driver_sql("CREATE ROLE fixture_enum_observer NOLOGIN NOSUPERUSER")
        conn.exec_driver_sql("GRANT USAGE ON TYPE public.fixture_state TO fixture_enum_observer")
    after = module.inspect_database(url, contract=spec)
    assert after["issues"] == []
    assert after["schema_digest"] != before["schema_digest"]
    with pytest.raises(ValueError, match="stale|reconciliation"):
        module.adopt_database(url, *documents, certificate, contract=spec)
    unchanged = module.inspect_database(url, contract=spec)
    assert unchanged["schema_digest"] == after["schema_digest"]
    assert unchanged["data_digest"] == after["data_digest"]


def test_review_runtime_requires_effective_public_schema_usage(restored):
    module, url, spec, _, documents = restored
    with create_engine(url).begin() as conn:
        conn.exec_driver_sql("REVOKE USAGE ON SCHEMA public FROM PUBLIC")
        conn.exec_driver_sql(f'REVOKE USAGE ON SCHEMA public FROM "{spec.runtime_roles[0]}"')
    review_security_refuses_without_ddl(module, url, spec, documents, "role_public_usage")
