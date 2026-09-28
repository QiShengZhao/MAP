"""Add durable Agent delegation state to Run."""

from __future__ import annotations

import re
from typing import NamedTuple, Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0214"
down_revision: Union[str, None] = "0213"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None

RUN_TABLE = "runs"
MARKER = "agent_delegation_runtime_0214_objects"
MODE_CHECK = "ck_runs_execution_mode"
RUNSTATUS = "runstatus"
OLD_RUN_STATUSES = (
    "queued",
    "running",
    "awaiting_approval",
    "paused",
    "completed",
    "failed",
    "cancelled",
)
NEW_RUN_STATUSES = (
    "queued",
    "running",
    "awaiting_approval",
    "paused",
    "waiting_children",
    "completed",
    "failed",
    "cancelled",
)
DELEGATION_COLUMNS = (
    "dispatch_generation",
    "execution_mode",
    "input_payload",
    "output_payload",
)


class PostgresRunStatusTarget(NamedTuple):
    table_schema: str
    table_name: str
    table_oid: int
    type_schema: str
    type_name: str
    type_oid: int
    labels: tuple[str, ...]


def _table_exists(bind, table: str, schema: str | None = None) -> bool:
    return sa.inspect(bind).has_table(table, schema=schema)


def _columns(bind, schema: str | None = None) -> dict[str, dict]:
    return {
        column["name"]: column
        for column in sa.inspect(bind).get_columns(RUN_TABLE, schema=schema)
    }


def _checks(bind, schema: str | None = None) -> list[tuple[str, str]]:
    return [
        (str(check.get("name") or ""), str(check.get("sqltext") or ""))
        for check in sa.inspect(bind).get_check_constraints(
            RUN_TABLE, schema=schema)
    ]


def _strip_outer_parentheses(value: str) -> str:
    normalized = value.strip()
    while normalized.startswith("(") and normalized.endswith(")"):
        depth = 0
        quote = False
        wraps_expression = True
        index = 0
        while index < len(normalized):
            character = normalized[index]
            if character == "'":
                if quote and index + 1 < len(normalized) \
                        and normalized[index + 1] == "'":
                    index += 2
                    continue
                quote = not quote
            elif not quote:
                if character == "(":
                    depth += 1
                elif character == ")":
                    depth -= 1
                    if depth == 0 and index != len(normalized) - 1:
                        wraps_expression = False
                        break
            index += 1
        if not wraps_expression or depth != 0 or quote:
            break
        normalized = normalized[1:-1].strip()
    return normalized


def _scalar_default_is_exact(
        value, expected: str, *, quoted: bool,
        allowed_casts: tuple[str, ...]) -> bool:
    expression = _strip_outer_parentheses(str(value or "").strip())
    cast_pattern = "|".join(
        re.escape(cast).replace(r"\ ", r"\s+")
        for cast in allowed_casts
    )
    cast_match = re.fullmatch(
        rf"(?P<literal>.+?)\s*::\s*(?P<cast>(?i:{cast_pattern}))",
        expression,
    )
    if cast_match is not None:
        expression = _strip_outer_parentheses(
            cast_match.group("literal"))
    elif "::" in expression:
        return False
    else:
        expression = _strip_outer_parentheses(expression)

    if not quoted:
        return expression == expected
    literal_match = re.fullmatch(r"'(?P<value>(?:''|[^'])*)'", expression)
    return (
        literal_match is not None
        and literal_match.group("value").replace("''", "'") == expected
    )


def _is_empty_json_object_default(value) -> bool:
    normalized = _strip_outer_parentheses(str(value or "").strip())
    if "::" in normalized:
        expression, cast = normalized.rsplit("::", 1)
        if re.sub(r"\s+", "", cast.lower()) != "json":
            return False
        normalized = _strip_outer_parentheses(expression)
    if (len(normalized) >= 2
            and normalized.startswith("'")
            and normalized.endswith("'")):
        normalized = normalized[1:-1].replace("''", "'")
    return normalized == "{}"


def _physical_type(column_type, dialect=None) -> str:
    rendered = (column_type.compile(dialect=dialect)
                if dialect is not None else str(column_type))
    return re.sub(r"\s+", "", rendered).upper()


def _validate_column(name: str, column: dict, dialect=None) -> None:
    valid = not bool(column.get("nullable"))
    physical_type = _physical_type(column["type"], dialect)
    if name == "dispatch_generation":
        default_is_zero = _scalar_default_is_exact(
            column.get("default"), "0", quoted=False,
            allowed_casts=("integer",))
        if getattr(dialect, "name", None) == "sqlite":
            default_is_zero = default_is_zero or _scalar_default_is_exact(
                column.get("default"), "0", quoted=True,
                allowed_casts=("integer",))
        valid = (
            valid
            and physical_type == "INTEGER"
            and default_is_zero
        )
    elif name == "execution_mode":
        valid = (
            valid
            and physical_type == "VARCHAR(11)"
            and _scalar_default_is_exact(
                column.get("default"), "interactive", quoted=True,
                allowed_casts=("character varying",))
        )
    else:
        valid = (
            valid
            and physical_type == "JSON"
            and _is_empty_json_object_default(column.get("default"))
        )
    if not valid:
        raise RuntimeError(f"0214 existing runs.{name} is incompatible")


def _mode_literals_are_exact(serialized: str) -> bool:
    literals = serialized.split(",")
    if len(literals) != 2:
        return False
    values = []
    for literal in literals:
        match = re.fullmatch(
            r"'([^']*)'(?:::(?:text|charactervarying|varchar))*",
            literal,
        )
        if match is None:
            return False
        values.append(match.group(1))
    return set(values) == {"interactive", "delegation"}


def _compact_mode_constraint(sqltext: str) -> str | None:
    compact = []
    in_literal = False
    index = 0
    while index < len(sqltext):
        character = sqltext[index]
        if character == "'":
            compact.append(character)
            if (in_literal and index + 1 < len(sqltext)
                    and sqltext[index + 1] == "'"):
                compact.append("'")
                index += 2
                continue
            in_literal = not in_literal
        elif in_literal:
            compact.append(character)
        elif not character.isspace() and character not in {'(', ')', '"'}:
            compact.append(character.lower())
        index += 1
    return None if in_literal else "".join(compact)


def _mode_constraint_is_exact(sqltext: str) -> bool:
    compact = _compact_mode_constraint(sqltext)
    if compact is None:
        return False
    sqlite_form = re.fullmatch(
        r"execution_mode(?:::(?:text|charactervarying|varchar))*"
        r"in(?P<values>.+)",
        compact,
    )
    if sqlite_form is not None:
        return _mode_literals_are_exact(sqlite_form.group("values"))

    postgres_form = re.fullmatch(
        r"execution_mode(?:::(?:text|charactervarying|varchar))*"
        r"=anyarray\[(?P<values>[^\]]+)\]"
        r"(?:::(?:text|charactervarying|varchar)\[\])*",
        compact,
    )
    return (postgres_form is not None
            and _mode_literals_are_exact(postgres_form.group("values")))


def _validate_mode_constraint(sqltext: str) -> None:
    if not _mode_constraint_is_exact(sqltext):
        raise RuntimeError(
            "0214 existing execution mode constraint is incompatible")


def _preflight_existing_objects(bind, schema: str | None = None) -> None:
    columns = _columns(bind, schema)
    for name in DELEGATION_COLUMNS:
        if name in columns:
            _validate_column(name, columns[name], bind.dialect)

    checks = _checks(bind, schema)
    mode_checks = [
        check for check in checks if "execution_mode" in check[1].lower()
    ]
    canonical_checks = [check for check in checks if check[0] == MODE_CHECK]
    if not mode_checks and not canonical_checks:
        return
    if (len(mode_checks) != 1
            or len(canonical_checks) != 1
            or mode_checks[0] != canonical_checks[0]):
        raise RuntimeError(
            "0214 existing execution mode constraint is ambiguous")
    _validate_mode_constraint(mode_checks[0][1])


def _qualified_pg_name(schema: str, name: str) -> str:
    quote = lambda value: '"' + value.replace('"', '""') + '"'
    return f"{quote(schema)}.{quote(name)}"


def _qualified_relation(bind, schema: str | None, name: str) -> str:
    if bind.dialect.name == "postgresql":
        if not schema:
            raise RuntimeError("0214 PostgreSQL schema identity is missing")
        return _qualified_pg_name(schema, name)
    return bind.dialect.identifier_preparer.quote_identifier(name)


def _quoted_op_name(bind, name: str | None):
    if name is None or bind.dialect.name != "postgresql":
        return name
    return sa.sql.elements.quoted_name(name, quote=True)


def _mark(bind, key: str, schema: str | None = None) -> None:
    marker = _qualified_relation(bind, schema, MARKER)
    bind.execute(
        sa.text(
            f"INSERT INTO {marker} (object_key) VALUES (:key) "
            "ON CONFLICT (object_key) DO NOTHING"),
        {"key": key},
    )


def _marked(bind, key: str, schema: str | None = None) -> bool:
    marker = _qualified_relation(bind, schema, MARKER)
    return bool(bind.execute(sa.text(
        f"SELECT 1 FROM {marker} WHERE object_key = :key"),
        {"key": key}).first())


def _has_preexisting_objects(bind, schema: str | None = None) -> bool:
    marker = _qualified_relation(bind, schema, MARKER)
    return bool(bind.execute(sa.text(
        f"SELECT 1 FROM {marker} "
        "WHERE object_key LIKE 'preexisting:%' LIMIT 1")).first())


def _ownership_state(
        bind, object_key: str, schema: str | None = None) -> tuple[bool, bool]:
    owned = _marked(bind, object_key, schema)
    preexisting = _marked(bind, f"preexisting:{object_key}", schema)
    if owned and preexisting:
        raise RuntimeError(
            f"0214 contradictory ownership records for {object_key}")
    return owned, preexisting


def _record_existing_object(
        bind, object_key: str, schema: str | None = None) -> None:
    owned, preexisting = _ownership_state(bind, object_key, schema)
    if not owned and not preexisting:
        _mark(bind, f"preexisting:{object_key}", schema)


def _assert_unclaimed_object(
        bind, object_key: str, schema: str | None = None) -> None:
    owned, preexisting = _ownership_state(bind, object_key, schema)
    if owned or preexisting:
        raise RuntimeError(
            f"0214 ownership record contradicts missing {object_key}")


def _preflight_postgres_runstatus(bind) -> PostgresRunStatusTarget:
    rows = bind.execute(sa.text("""
        SELECT run_namespace.nspname AS table_schema,
               run_relation.relname AS table_name,
               run_relation.oid AS table_oid,
               type_namespace.nspname AS type_schema,
               status_type.typname AS type_name,
               status_type.oid AS type_oid,
               status_type.typtype AS type_kind
        FROM pg_catalog.pg_class AS run_relation
        JOIN pg_catalog.pg_namespace AS run_namespace
          ON run_namespace.oid = run_relation.relnamespace
        JOIN pg_catalog.pg_attribute AS status_attribute
          ON status_attribute.attrelid = run_relation.oid
         AND status_attribute.attname = :status_column
         AND status_attribute.attnum > 0
         AND NOT status_attribute.attisdropped
        JOIN pg_catalog.pg_type AS status_type
          ON status_type.oid = status_attribute.atttypid
        JOIN pg_catalog.pg_namespace AS type_namespace
          ON type_namespace.oid = status_type.typnamespace
        WHERE run_namespace.nspname = pg_catalog.current_schema()
          AND run_relation.relname = :table_name
          AND run_relation.relkind IN ('r', 'p')
    """), {
        "status_column": "status",
        "table_name": RUN_TABLE,
    }).mappings().all()
    if len(rows) != 1:
        raise RuntimeError(
            "0214 PostgreSQL runs.status identity is missing or ambiguous")
    row = rows[0]
    table_schema = str(row["table_schema"])
    if table_schema == "pg_temp" or table_schema.startswith("pg_temp_"):
        raise RuntimeError("0214 refuses a pg_temp runs.status target")
    if (str(row["table_name"]) != RUN_TABLE
            or str(row["type_schema"]) != table_schema
            or str(row["type_name"]) != RUNSTATUS
            or str(row["type_kind"]) != "e"):
        raise RuntimeError(
            "0214 PostgreSQL runs.status is not bound to the expected enum")

    type_oid = int(row["type_oid"])
    labels = tuple(str(value) for value in bind.execute(sa.text("""
        SELECT enum_value.enumlabel
        FROM pg_catalog.pg_enum AS enum_value
        WHERE enum_value.enumtypid = :type_oid
        ORDER BY enum_value.enumsortorder
    """), {"type_oid": type_oid}).scalars().all())
    if labels not in {OLD_RUN_STATUSES, NEW_RUN_STATUSES}:
        raise RuntimeError(
            "0214 runstatus enum is missing or incompatible; refusing upgrade")
    return PostgresRunStatusTarget(
        table_schema=table_schema,
        table_name=str(row["table_name"]),
        table_oid=int(row["table_oid"]),
        type_schema=str(row["type_schema"]),
        type_name=str(row["type_name"]),
        type_oid=type_oid,
        labels=labels,
    )


def _add_postgres_waiting_status(
        bind, target: PostgresRunStatusTarget) -> None:
    object_key = f"enum:{RUNSTATUS}.waiting_children"
    if target.labels == NEW_RUN_STATUSES:
        _record_existing_object(bind, object_key, target.table_schema)
        return
    _assert_unclaimed_object(bind, object_key, target.table_schema)
    qualified_type = _qualified_pg_name(
        target.type_schema, target.type_name)
    op.execute(sa.text(
        f"ALTER TYPE {qualified_type} ADD VALUE 'waiting_children' "
        "AFTER 'paused'"))
    _mark(bind, object_key, target.table_schema)


def upgrade() -> None:
    bind = op.get_bind()
    postgres_target = None
    schema = None
    if bind.dialect.name == "postgresql":
        postgres_target = _preflight_postgres_runstatus(bind)
        schema = postgres_target.table_schema
    elif not _table_exists(bind, RUN_TABLE):
        raise RuntimeError("0214 requires predecessor table runs")

    _preflight_existing_objects(bind, schema)
    op_schema = _quoted_op_name(bind, schema)
    run_table = _quoted_op_name(bind, RUN_TABLE)
    marker_table = _quoted_op_name(bind, MARKER)

    if _table_exists(bind, MARKER, schema):
        if not _marked(bind, "marker", schema):
            raise RuntimeError(
                "0214 ownership marker is ambiguous; refusing upgrade")
    else:
        op.create_table(
            marker_table,
            sa.Column("object_key", sa.String(128), primary_key=True),
            schema=op_schema)
        _mark(bind, "marker", schema)

    if postgres_target is not None:
        _add_postgres_waiting_status(bind, postgres_target)

    definitions = {
        "dispatch_generation": sa.Column(
            "dispatch_generation", sa.Integer(), nullable=False,
            server_default="0"),
        "execution_mode": sa.Column(
            "execution_mode",
            sa.Enum("interactive", "delegation", native_enum=False),
            nullable=False,
            server_default="interactive"),
        "input_payload": sa.Column(
            "input_payload", sa.JSON(), nullable=False, server_default="{}"),
        "output_payload": sa.Column(
            "output_payload", sa.JSON(), nullable=False, server_default="{}"),
    }
    columns = _columns(bind, schema)
    for name, definition in definitions.items():
        object_key = f"column:{RUN_TABLE}.{name}"
        if name in columns:
            _record_existing_object(bind, object_key, schema)
        else:
            _assert_unclaimed_object(bind, object_key, schema)
            op.add_column(run_table, definition, schema=op_schema)
            _mark(bind, object_key, schema)

    checks = _checks(bind, schema)
    if any(name == MODE_CHECK for name, _ in checks):
        _record_existing_object(
            bind, f"constraint:{MODE_CHECK}", schema)
    else:
        object_key = f"constraint:{MODE_CHECK}"
        _assert_unclaimed_object(bind, object_key, schema)
        with op.batch_alter_table(
                run_table, schema=op_schema) as batch:
            batch.create_check_constraint(
                MODE_CHECK,
                "execution_mode IN ('interactive', 'delegation')")
        _mark(bind, object_key, schema)


def _assert_no_waiting_rows(bind, schema: str | None = None) -> None:
    runs = _qualified_relation(bind, schema, RUN_TABLE)
    status = bind.dialect.identifier_preparer.quote_identifier("status")
    waiting = bind.execute(sa.text(
        f"SELECT 1 FROM {runs} "
        f"WHERE {status} = 'waiting_children' LIMIT 1")).first()
    if waiting:
        raise RuntimeError(
            "0214 downgrade refused while runs.status is waiting_children")


def _replace_postgres_runstatus(
        bind, target: PostgresRunStatusTarget) -> None:
    if target.labels != NEW_RUN_STATUSES:
        raise RuntimeError(
            "0214 runstatus enum changed; refusing downgrade")
    renamed_type = f"{target.type_name}_0214"
    qualified_type = _qualified_pg_name(
        target.type_schema, target.type_name)
    qualified_renamed_type = _qualified_pg_name(
        target.type_schema, renamed_type)
    qualified_table = _qualified_pg_name(
        target.table_schema, target.table_name)
    quoted_renamed_type = '"' + renamed_type.replace('"', '""') + '"'
    quoted_status = '"status"'
    op.execute(sa.text(
        f"ALTER TYPE {qualified_type} RENAME TO {quoted_renamed_type}"))
    old_values = ", ".join(f"'{value}'" for value in OLD_RUN_STATUSES)
    op.execute(sa.text(
        f"CREATE TYPE {qualified_type} AS ENUM ({old_values})"))
    op.execute(sa.text(
        f"ALTER TABLE {qualified_table} ALTER COLUMN {quoted_status} "
        f"TYPE {qualified_type} USING "
        f"{quoted_status}::text::{qualified_type}"))
    op.execute(sa.text(f"DROP TYPE {qualified_renamed_type}"))


def downgrade() -> None:
    bind = op.get_bind()
    postgres_target = None
    schema = None
    if bind.dialect.name == "postgresql":
        postgres_target = _preflight_postgres_runstatus(bind)
        schema = postgres_target.table_schema
    op_schema = _quoted_op_name(bind, schema)
    run_table = _quoted_op_name(bind, RUN_TABLE)
    marker_table = _quoted_op_name(bind, MARKER)
    if (not _table_exists(bind, MARKER, schema)
            or not _marked(bind, "marker", schema)):
        raise RuntimeError(
            "0214 ownership marker is ambiguous; refusing downgrade")
    if not _table_exists(bind, RUN_TABLE, schema):
        raise RuntimeError("0214 runs table is missing; refusing downgrade")

    _assert_no_waiting_rows(bind, schema)
    _preflight_existing_objects(bind, schema)
    if _has_preexisting_objects(bind, schema):
        raise RuntimeError(
            "0214 Agent delegation objects predate this migration; "
            "refusing downgrade")

    if postgres_target is not None:
        if not _marked(
                bind, f"enum:{RUNSTATUS}.waiting_children", schema):
            raise RuntimeError(
                "0214 runstatus ownership is ambiguous; refusing downgrade")
        _replace_postgres_runstatus(bind, postgres_target)

    columns = _columns(bind, schema)
    for name in DELEGATION_COLUMNS:
        if (not _marked(bind, f"column:{RUN_TABLE}.{name}", schema)
                or name not in columns):
            raise RuntimeError(
                f"0214 column ownership is ambiguous for runs.{name}")
    checks = _checks(bind, schema)
    if (not _marked(bind, f"constraint:{MODE_CHECK}", schema)
            or not any(name == MODE_CHECK for name, _ in checks)):
        raise RuntimeError(
            "0214 execution mode constraint ownership is ambiguous")

    with op.batch_alter_table(run_table, schema=op_schema) as batch:
        batch.drop_constraint(MODE_CHECK, type_="check")
        for name in reversed(DELEGATION_COLUMNS):
            batch.drop_column(name)
    op.drop_table(marker_table, schema=op_schema)
