import importlib
import importlib.util
from pathlib import Path

from alembic.migration import MigrationContext
from alembic.operations import Operations
import pytest
import sqlalchemy as sa
from sqlalchemy import create_engine, inspect
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError


MIGRATION_PATH = (
    Path(__file__).resolve().parents[3]
    / "integration/legacy/thor_alembic_versions/20260922_0214_agent_delegation_runtime.py"
)
OLD_RUN_STATUSES = (
    "queued", "running", "awaiting_approval", "paused",
    "completed", "failed", "cancelled",
)
PREDECESSOR_COLUMNS = {
    "id", "tenant_id", "status", "status_reason", "agent_config",
    "error", "usage", "trace_id",
}


def _migration():
    assert MIGRATION_PATH.is_file(), (
        "durable Agent delegation migration 0214 must be present in the "
        "Alembic chain"
    )
    spec = importlib.util.spec_from_file_location(
        "agent_delegation_runtime_0214", MIGRATION_PATH)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _seed_0213_runs(conn) -> None:
    conn.exec_driver_sql("""
        CREATE TABLE runs (
            id VARCHAR(36) PRIMARY KEY,
            tenant_id VARCHAR(36) NOT NULL DEFAULT '',
            status VARCHAR(32) NOT NULL DEFAULT 'queued',
            status_reason TEXT NOT NULL DEFAULT '',
            agent_config JSON NOT NULL DEFAULT '{}',
            error TEXT NOT NULL DEFAULT '',
            usage JSON NOT NULL DEFAULT '{}',
            trace_id VARCHAR(64) NOT NULL DEFAULT ''
        )
    """)


def _normalized_default(value) -> str:
    return (str(value or "").strip().lower()
            .replace("(", "").replace(")", "").strip("'\""))


def test_run_orm_exposes_agent_delegation_state_contract() -> None:
    models = importlib.import_module("thor.domain.models")

    assert hasattr(models, "RunExecutionMode")
    assert [(item.name, item.value) for item in models.RunExecutionMode] == [
        ("interactive", "interactive"),
        ("delegation", "delegation"),
    ]
    assert [item.value for item in models.RunStatus] == [
        "queued", "running", "awaiting_approval", "paused",
        "waiting_children", "completed", "failed", "cancelled",
    ]
    assert _migration().NEW_RUN_STATUSES == (
        "queued", "running", "awaiting_approval", "paused",
        "waiting_children", "completed", "failed", "cancelled",
    )

    columns = models.Run.__table__.c
    dispatch_generation = columns.dispatch_generation
    assert isinstance(dispatch_generation.type, sa.Integer)
    assert dispatch_generation.nullable is False
    assert dispatch_generation.default.arg == 0
    assert _normalized_default(dispatch_generation.server_default.arg) == "0"

    execution_mode = columns.execution_mode
    assert isinstance(execution_mode.type, sa.Enum)
    assert execution_mode.type.enums == ["interactive", "delegation"]
    assert execution_mode.nullable is False
    assert execution_mode.default.arg == models.RunExecutionMode.interactive
    assert _normalized_default(execution_mode.server_default.arg).strip("'\"") == "interactive"

    for name in ("input_payload", "output_payload"):
        column = columns[name]
        assert isinstance(column.type, sa.JSON)
        assert column.nullable is False
        assert column.default.arg(None) == {}
        assert _normalized_default(column.server_default.arg).strip("'\"") == "{}"


def test_0214_sqlite_adds_defaults_constraints_and_round_trips() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0213_runs(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()

                columns = {
                    column["name"]: column
                    for column in inspect(conn).get_columns("runs")
                }
                assert {"dispatch_generation", "execution_mode",
                        "input_payload", "output_payload"} <= set(columns)
                assert isinstance(columns["dispatch_generation"]["type"], sa.Integer)
                assert columns["dispatch_generation"]["nullable"] is False
                assert _normalized_default(
                    columns["dispatch_generation"]["default"]) == "0"
                for name in ("execution_mode", "input_payload", "output_payload"):
                    assert columns[name]["nullable"] is False
                assert _normalized_default(
                    columns["execution_mode"]["default"]).strip("'\"") == "interactive"
                for name in ("input_payload", "output_payload"):
                    assert _normalized_default(
                        columns[name]["default"]).strip("'\"") == "{}"

                checks = {
                    check["name"]: check["sqltext"]
                    for check in inspect(conn).get_check_constraints("runs")
                }
                assert "ck_runs_execution_mode" in checks
                assert "interactive" in checks["ck_runs_execution_mode"]
                assert "delegation" in checks["ck_runs_execution_mode"]

                conn.exec_driver_sql("INSERT INTO runs (id) VALUES ('defaulted')")
                row = conn.exec_driver_sql(
                    "SELECT dispatch_generation, execution_mode, "
                    "input_payload, output_payload FROM runs "
                    "WHERE id = 'defaulted'"
                ).one()
                assert tuple(row) == (0, "interactive", "{}", "{}")
                with pytest.raises(IntegrityError):
                    conn.exec_driver_sql(
                        "INSERT INTO runs (id, execution_mode) "
                        "VALUES ('invalid-mode', 'batch')")

                migration.downgrade()
                assert {
                    column["name"] for column in inspect(conn).get_columns("runs")
                } == PREDECESSOR_COLUMNS
                assert not inspect(conn).has_table(
                    "agent_delegation_runtime_0214_objects")
    finally:
        engine.dispose()


def test_0214_sqlite_downgrade_preserves_all_predecessor_rows() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0213_runs(conn)
            for index, status in enumerate(OLD_RUN_STATUSES):
                conn.exec_driver_sql(
                    "INSERT INTO runs ("
                    "id, tenant_id, status, status_reason, agent_config, "
                    "error, usage, trace_id) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        f"run-{index}", f"tenant-{index}", status,
                        f"reason-{status}", f'{{"agent": {index}}}',
                        f"error-{index}", f'{{"tokens": {index}}}',
                        f"trace-{index}",
                    ),
                )
            before = conn.exec_driver_sql(
                "SELECT id, tenant_id, status, status_reason, agent_config, "
                "error, usage, trace_id FROM runs ORDER BY id").all()

            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                migration.downgrade()

            after = conn.exec_driver_sql(
                "SELECT id, tenant_id, status, status_reason, agent_config, "
                "error, usage, trace_id FROM runs ORDER BY id").all()
            assert after == before
            assert {row[2] for row in after} == set(OLD_RUN_STATUSES)
    finally:
        engine.dispose()


def test_0214_sqlite_downgrade_rejects_waiting_children_rows() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0213_runs(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                conn.exec_driver_sql(
                    "INSERT INTO runs (id, status) "
                    "VALUES ('waiting', 'waiting_children')")

                with pytest.raises(RuntimeError, match="waiting_children"):
                    migration.downgrade()

                assert "execution_mode" in {
                    column["name"] for column in inspect(conn).get_columns("runs")
                }
                conn.exec_driver_sql(
                    "UPDATE runs SET status = 'queued' WHERE id = 'waiting'")
                migration.downgrade()
                assert "execution_mode" not in {
                    column["name"] for column in inspect(conn).get_columns("runs")
                }
    finally:
        engine.dispose()


@pytest.mark.parametrize("column_ddl", [
    "dispatch_generation TEXT NOT NULL DEFAULT '0'",
    "dispatch_generation INTEGER DEFAULT 0",
    "dispatch_generation INTEGER NOT NULL",
    "execution_mode VARCHAR(11) NOT NULL DEFAULT 'batch'",
    "input_payload JSON DEFAULT '{}'",
    "output_payload TEXT NOT NULL DEFAULT '{}'",
])
def test_0214_rejects_incompatible_preexisting_columns(column_ddl: str) -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(
                "CREATE TABLE runs (id VARCHAR(36) PRIMARY KEY, "
                "status VARCHAR(32) NOT NULL DEFAULT 'queued', "
                f"{column_ddl})")
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="incompatible"):
                    _migration().upgrade()
    finally:
        engine.dispose()


@pytest.mark.parametrize(("name", "column_type", "default"), [
    ("dispatch_generation", sa.BigInteger(), "0"),
    ("dispatch_generation", sa.SmallInteger(), "0"),
    ("execution_mode", sa.CHAR(11), "'interactive'"),
    ("input_payload", postgresql.JSONB(), "'{}'::jsonb"),
    ("output_payload", postgresql.JSONB(), "'{}'::jsonb"),
])
def test_0214_rejects_non_exact_physical_column_types(
        name: str, column_type: sa.types.TypeEngine, default: str) -> None:
    with pytest.raises(RuntimeError, match=name):
        _migration()._validate_column(name, {
            "nullable": False,
            "type": column_type,
            "default": default,
        })


@pytest.mark.parametrize(("name", "column_type", "default"), [
    ("dispatch_generation", postgresql.INTEGER(), "0"),
    ("dispatch_generation", postgresql.INTEGER(), "((0)::INTEGER)"),
    ("execution_mode", postgresql.VARCHAR(11), "'interactive'::character varying"),
    ("execution_mode", postgresql.VARCHAR(11),
     "(('interactive')::CHARACTER VARYING)"),
    ("input_payload", postgresql.JSON(), "'{}'::json"),
    ("output_payload", postgresql.JSON(), "('{}'::json)"),
])
def test_0214_accepts_exact_postgresql_reflected_column_types(
        name: str, column_type: sa.types.TypeEngine, default: str) -> None:
    _migration()._validate_column(name, {
        "nullable": False,
        "type": column_type,
        "default": default,
    })


@pytest.mark.parametrize(("name", "column_type", "default"), [
    (
        "execution_mode",
        postgresql.VARCHAR(11),
        "('interactive')::character varying || 'x'::text",
    ),
    (
        "dispatch_generation",
        postgresql.INTEGER(),
        "(0)::integer + 1",
    ),
    (
        "dispatch_generation",
        postgresql.INTEGER(),
        "0::integer trailing_token",
    ),
    (
        "execution_mode",
        postgresql.VARCHAR(11),
        "'interactive'::character varying /* trailing comment */",
    ),
    (
        "execution_mode",
        postgresql.VARCHAR(11),
        "'Interactive'::character varying",
    ),
])
def test_0214_rejects_scalar_defaults_with_trailing_expression_tokens(
        name: str, column_type: sa.types.TypeEngine, default: str) -> None:
    with pytest.raises(RuntimeError, match=name):
        _migration()._validate_column(name, {
            "nullable": False,
            "type": column_type,
            "default": default,
        })


def test_0214_rejects_ambiguous_execution_mode_constraint() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    execution_mode VARCHAR(11) NOT NULL DEFAULT 'interactive',
                    CONSTRAINT ck_runs_execution_mode
                        CHECK (execution_mode IN ('interactive', 'batch'))
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="execution mode constraint"):
                    _migration().upgrade()
    finally:
        engine.dispose()


def test_0214_rejects_semantically_wrong_preexisting_mode_constraint() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    execution_mode VARCHAR(11) NOT NULL DEFAULT 'interactive',
                    CONSTRAINT ck_runs_execution_mode CHECK (execution_mode = 'interactive' OR 'delegation' = 'delegation')
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="execution mode constraint"):
                    _migration().upgrade()
    finally:
        engine.dispose()


def test_0214_rejects_additional_execution_mode_constraint() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    execution_mode VARCHAR(11) NOT NULL DEFAULT 'interactive',
                    CONSTRAINT ck_runs_execution_mode CHECK (execution_mode IN ('interactive', 'delegation')),
                    CONSTRAINT ck_runs_execution_mode_interactive_only CHECK (execution_mode = 'interactive')
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="ambiguous"):
                    _migration().upgrade()
    finally:
        engine.dispose()


def test_0214_rejects_non_lowercase_execution_mode_literals() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    execution_mode VARCHAR(11) NOT NULL DEFAULT 'interactive',
                    CONSTRAINT ck_runs_execution_mode CHECK (execution_mode IN ('Interactive', 'DELEGATION'))
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match="execution mode constraint"):
                    _migration().upgrade()
    finally:
        engine.dispose()


@pytest.mark.parametrize("sqltext", [
    "execution_mode IN ('interactive', 'delegation')",
    "((execution_mode)::text = ANY ((ARRAY["
    "'interactive'::character varying, "
    "'delegation'::character varying])::text[]))",
])
def test_0214_accepts_exact_mode_constraint_inspector_forms(
        sqltext: str) -> None:
    _migration()._validate_mode_constraint(sqltext)


@pytest.mark.parametrize("column_name", ["input_payload", "output_payload"])
def test_0214_rejects_json_string_payload_default(column_name: str) -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql(f"""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    {column_name} JSON NOT NULL DEFAULT '"{{}}"'
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                with pytest.raises(RuntimeError, match=column_name):
                    _migration().upgrade()
    finally:
        engine.dispose()


@pytest.mark.parametrize("default", ["'{}'", "'{}'::json", "('{}'::json)"])
def test_0214_accepts_empty_object_payload_defaults(default: str) -> None:
    _migration()._validate_column("input_payload", {
        "nullable": False,
        "type": sa.JSON(),
        "default": default,
    })


def test_0214_upgrade_reentry_preserves_owned_markers_and_downgrades() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0213_runs(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                migration.upgrade()

                markers = set(conn.exec_driver_sql(
                    "SELECT object_key FROM "
                    "agent_delegation_runtime_0214_objects").scalars())
                assert not {
                    marker for marker in markers
                    if marker.startswith("preexisting:")
                }
                migration.downgrade()

            assert {
                column["name"] for column in inspect(conn).get_columns("runs")
            } == PREDECESSOR_COLUMNS
    finally:
        engine.dispose()


def test_0214_upgrade_reentry_rejects_contradictory_ownership() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            _seed_0213_runs(conn)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                conn.exec_driver_sql(
                    "INSERT INTO agent_delegation_runtime_0214_objects "
                    "(object_key) VALUES ("
                    "'preexisting:column:runs.execution_mode')")
                with pytest.raises(RuntimeError, match="contradictory"):
                    migration.upgrade()
    finally:
        engine.dispose()


class _FakeResult:
    def __init__(self, *, mappings=(), scalars=()):
        self._mappings = list(mappings)
        self._scalars = list(scalars)

    def mappings(self):
        return self

    def scalars(self):
        return self

    def all(self):
        return self._mappings or self._scalars

    def first(self):
        values = self._mappings or self._scalars
        return values[0] if values else None


class _FakePostgresBind:
    dialect = postgresql.dialect()

    def __init__(self, target):
        self.target = target
        self.label_lookup_params = None

    def execute(self, statement, params=None):
        sqltext = str(statement)
        if "FROM pg_catalog.pg_class AS run_relation" in sqltext:
            return _FakeResult(mappings=[self.target])
        if "pg_enum" in sqltext or "FROM pg_type AS enum_type" in sqltext:
            self.label_lookup_params = params
            return _FakeResult(scalars=OLD_RUN_STATUSES)
        return _FakeResult()


def _postgres_target(**overrides):
    target = {
        "table_schema": "target_schema",
        "table_name": "runs",
        "table_oid": 4100,
        "type_schema": "target_schema",
        "type_name": "runstatus",
        "type_oid": 4201,
        "type_kind": "e",
    }
    target.update(overrides)
    return target


@pytest.mark.parametrize("target", [
    _postgres_target(type_schema="shadow_schema"),
    _postgres_target(type_name="varchar", type_kind="b"),
])
def test_0214_postgresql_rejects_status_not_bound_to_expected_enum(target) -> None:
    with pytest.raises(RuntimeError, match="runs.status"):
        _migration()._preflight_postgres_runstatus(
            _FakePostgresBind(target))


def test_0214_postgresql_uses_bound_type_oid_and_qualified_ddl(
        monkeypatch) -> None:
    migration = _migration()
    bind = _FakePostgresBind(_postgres_target())
    target = migration._preflight_postgres_runstatus(bind)
    statements = []
    monkeypatch.setattr(
        migration.op, "execute", lambda statement: statements.append(str(statement)))

    migration._add_postgres_waiting_status(bind, target)

    assert bind.label_lookup_params == {"type_oid": 4201}
    assert statements == [
        'ALTER TYPE "target_schema"."runstatus" '
        "ADD VALUE 'waiting_children' AFTER 'paused'",
    ]


def test_0214_postgresql_downgrade_ddl_is_quoted_and_qualified(
        monkeypatch) -> None:
    migration = _migration()
    target = migration.PostgresRunStatusTarget(
        table_schema="target_schema",
        table_name="runs",
        table_oid=4100,
        type_schema="target_schema",
        type_name="runstatus",
        type_oid=4201,
        labels=migration.NEW_RUN_STATUSES,
    )
    statements = []
    monkeypatch.setattr(
        migration.op, "execute", lambda statement: statements.append(str(statement)))

    migration._replace_postgres_runstatus(_FakePostgresBind({}), target)

    assert statements == [
        'ALTER TYPE "target_schema"."runstatus" '
        'RENAME TO "runstatus_0214"',
        'CREATE TYPE "target_schema"."runstatus" AS ENUM '
        "('queued', 'running', 'awaiting_approval', 'paused', "
        "'completed', 'failed', 'cancelled')",
        'ALTER TABLE "target_schema"."runs" ALTER COLUMN "status" '
        'TYPE "target_schema"."runstatus" USING '
        '"status"::text::"target_schema"."runstatus"',
        'DROP TYPE "target_schema"."runstatus_0214"',
    ]


def test_0214_exact_preexisting_successor_shape_is_not_owned_on_downgrade() -> None:
    engine = create_engine("sqlite://")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("""
                CREATE TABLE runs (
                    id VARCHAR(36) PRIMARY KEY,
                    status VARCHAR(32) NOT NULL DEFAULT 'queued',
                    dispatch_generation INTEGER NOT NULL DEFAULT 0,
                    execution_mode VARCHAR(11) NOT NULL DEFAULT 'interactive',
                    input_payload JSON NOT NULL DEFAULT '{}',
                    output_payload JSON NOT NULL DEFAULT '{}',
                    CONSTRAINT ck_runs_execution_mode CHECK (
                        execution_mode IN ('interactive', 'delegation'))
                )
            """)
            with Operations.context(MigrationContext.configure(conn)):
                migration = _migration()
                migration.upgrade()
                with pytest.raises(RuntimeError, match="predate"):
                    migration.downgrade()
            assert "execution_mode" in {
                column["name"] for column in inspect(conn).get_columns("runs")
            }
    finally:
        engine.dispose()
