"""3C6-3: make L-X and human-confirmation invariants database-enforced.

The RSI engine guard remains useful for early feedback, but it cannot protect a
direct SQL client.  PostgreSQL CHECK/trigger constraints below are therefore
the authoritative boundary.  SQLite/dev keeps the equivalent ORM early-fail
guard from ``app.infra.lx_storage_guard``.
"""
import re
from typing import Sequence, Union
from uuid import uuid4

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

revision: str = "0126"
down_revision: Union[str, None] = "0125"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LX_VALUES = (
    "guardrails", "approval_rules", "budget_thresholds", "risk_dsl",
    "eval_gate_threshold", "level_table", "pacing_rules", "guard_metrics",
    "reward_spec",
)
_TABLE = "optimization_candidates"
_NOT_LX = "ck_optimization_candidate_not_lx"
_HUMAN_AUDIT = "ck_optimization_candidate_human_audit"
_FUNCTION = "reject_applied_audit_rewrite"
_TRIGGER = "optimization_candidate_audit_immutable"
_MARKER = "lx_storage_guard_0126_objects"
_TRIGGER_BODY = """
BEGIN
  IF OLD.applied AND (
    NEW.human_confirmed_by IS DISTINCT FROM OLD.human_confirmed_by OR
    NEW.human_confirmed_at IS DISTINCT FROM OLD.human_confirmed_at OR
    NEW.human_confirmed_role IS DISTINCT FROM OLD.human_confirmed_role OR
    NEW.apply_audit IS DISTINCT FROM OLD.apply_audit
  ) THEN
    RAISE EXCEPTION 'human_confirmed audit chain is immutable after apply';
  END IF;
  RETURN NEW;
END;
"""


def _quote_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _schema(bind) -> str:
    value = bind.execute(text("SELECT current_schema()")).scalar_one_or_none()
    if not value:
        raise RuntimeError("0126 cannot determine the active PostgreSQL schema")
    return str(value)


def _qualified(schema: str, name: str) -> str:
    return f"{_quote_ident(schema)}.{_quote_ident(name)}"


def _mark(bind, key: str) -> None:
    bind.execute(text(
        f"INSERT INTO {_quote_ident(_MARKER)} (object_key) VALUES (:key) "
        "ON CONFLICT (object_key) DO NOTHING"), {"key": key})


def _marked(bind, key: str) -> bool:
    return bool(bind.execute(text(
        f"SELECT 1 FROM {_quote_ident(_MARKER)} WHERE object_key = :key"),
        {"key": key}).first())


def _ensure_marker(bind) -> None:
    marker = inspect(bind)
    if not marker.has_table(_MARKER):
        op.create_table(_MARKER, sa.Column("object_key", sa.String(128), primary_key=True))
        _mark(bind, "__marker_table_created__")
        return
    columns = {item["name"] for item in marker.get_columns(_MARKER)}
    primary_key = {
        item["name"] for item in marker.get_pk_constraint(_MARKER).get("constrained_columns", [])
    }
    if columns != {"object_key"} or primary_key != {"object_key"}:
        raise RuntimeError("0126 ownership marker definition mismatch")
    if not _marked(bind, "__marker_table_created__"):
        _mark(bind, "preexisting:marker_table")


def _normalize_sql(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower())


def _constraint(bind, schema: str, name: str):
    return bind.execute(text(
        "SELECT c.contype, c.convalidated, "
        "pg_get_expr(c.conbin, c.conrelid, true) AS expression "
        "FROM pg_constraint c "
        "WHERE c.conrelid = to_regclass(:table_name) AND c.conname = :name"),
        {"table_name": f"{schema}.{_TABLE}", "name": name}).mappings().first()


def _canonical_check(bind, schema: str, condition: str) -> str:
    target_type = bind.execute(text(
        "SELECT format_type(a.atttypid, a.atttypmod) "
        "FROM pg_attribute a "
        "WHERE a.attrelid = to_regclass(:table_name) "
        "AND a.attname = 'target' AND NOT a.attisdropped"),
        {"table_name": f"{schema}.{_TABLE}"}).scalar_one_or_none()
    if not target_type or not re.fullmatch(r"[A-Za-z0-9_(), ]+", str(target_type)):
        raise RuntimeError("0126 target column type cannot be safely canonicalized")
    temp_name = f"__map_0126_check_{uuid4().hex}"
    temp_ident = _quote_ident(temp_name)
    try:
        bind.execute(text(
            f"CREATE TEMP TABLE {temp_ident} (target {target_type}) ON COMMIT DROP"))
        bind.execute(text(
            f"ALTER TABLE {temp_ident} ADD CONSTRAINT {_quote_ident(temp_name + '_c')} "
            f"CHECK ({condition})"))
        canonical = bind.execute(text(
            "SELECT pg_get_expr(c.conbin, c.conrelid, true) "
            "FROM pg_constraint c "
            f"WHERE c.conrelid = '{temp_name}'::regclass AND c.conname = :name"),
            {"name": temp_name + "_c"}).scalar_one_or_none()
        if not canonical:
            raise RuntimeError("0126 could not canonicalize the expected CHECK")
        return _normalize_sql(str(canonical))
    finally:
        bind.execute(text(f"DROP TABLE IF EXISTS {temp_ident}"))


def _ensure_check(bind, schema: str, name: str, condition: str) -> None:
    current = _constraint(bind, schema, name)
    marker_created = f"check:{name}"
    marker_preexisting = f"preexisting:check:{name}"
    if current:
        if current["contype"] != "c" or not current["convalidated"]:
            raise RuntimeError(f"0126 existing constraint {name} is not a validated CHECK")
        if _normalize_sql(str(current["expression"])) != _canonical_check(bind, schema, condition):
            raise RuntimeError(f"0126 existing CHECK definition mismatch: {name}")
        if not _marked(bind, marker_created) and not _marked(bind, marker_preexisting):
            _mark(bind, marker_preexisting)
        return
    table = _qualified(schema, _TABLE)
    op.execute(text(
        f"ALTER TABLE {table} ADD CONSTRAINT {_quote_ident(name)} CHECK ({condition})"))
    _mark(bind, marker_created)


def _function(bind, schema: str):
    return bind.execute(text(
        "SELECT p.oid, p.prosrc, l.lanname, "
        "format_type(p.prorettype, NULL) AS return_type "
        "FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "JOIN pg_language l ON l.oid = p.prolang "
        "WHERE n.nspname = :schema AND p.proname = :name AND p.pronargs = 0"),
        {"schema": schema, "name": _FUNCTION}).mappings().first()


def _ensure_function(bind, schema: str) -> None:
    current = _function(bind, schema)
    marker_created = f"function:{_FUNCTION}"
    marker_preexisting = f"preexisting:function:{_FUNCTION}"
    if current:
        if (current["lanname"] != "plpgsql" or current["return_type"] != "trigger" or
                _normalize_sql(str(current["prosrc"])) != _normalize_sql(_TRIGGER_BODY)):
            raise RuntimeError("0126 existing trigger function definition mismatch")
        if not _marked(bind, marker_created) and not _marked(bind, marker_preexisting):
            _mark(bind, marker_preexisting)
        return
    function = _qualified(schema, _FUNCTION)
    op.execute(text(
        f"CREATE FUNCTION {function}() RETURNS trigger LANGUAGE plpgsql AS $$\n"
        f"{_TRIGGER_BODY}\n$$"))
    _mark(bind, marker_created)


def _trigger(bind, schema: str):
    return bind.execute(text(
        "SELECT t.tgenabled, t.tgtype, t.tgfoid, t.tgqual IS NULL AS no_when "
        "FROM pg_trigger t "
        "WHERE t.tgrelid = to_regclass(:table_name) AND t.tgname = :name "
        "AND NOT t.tgisinternal"),
        {"table_name": f"{schema}.{_TABLE}", "name": _TRIGGER}).mappings().first()


def _function_oid(bind, schema: str):
    return bind.execute(text(
        "SELECT p.oid FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
        "WHERE n.nspname = :schema AND p.proname = :name AND p.pronargs = 0"),
        {"schema": schema, "name": _FUNCTION}).scalar_one_or_none()


def _ensure_trigger(bind, schema: str) -> None:
    current = _trigger(bind, schema)
    function_oid = _function_oid(bind, schema)
    if function_oid is None:
        raise RuntimeError("0126 trigger function is missing before trigger validation")
    marker_created = f"trigger:{_TRIGGER}"
    marker_preexisting = f"preexisting:trigger:{_TRIGGER}"
    if current:
        if (current["tgenabled"] != "O" or current["tgtype"] != 19 or
                current["tgfoid"] != function_oid or not current["no_when"]):
            raise RuntimeError("0126 existing trigger definition mismatch")
        if not _marked(bind, marker_created) and not _marked(bind, marker_preexisting):
            _mark(bind, marker_preexisting)
        return
    table = _qualified(schema, _TABLE)
    function = _qualified(schema, _FUNCTION)
    op.execute(text(
        f"CREATE TRIGGER {_quote_ident(_TRIGGER)} BEFORE UPDATE ON {table} "
        f"FOR EACH ROW EXECUTE FUNCTION {function}()"))
    _mark(bind, marker_created)


def _check_condition() -> str:
    values = ", ".join("'%s'" % value for value in _LX_VALUES)
    return f"lower(btrim(target)) NOT IN ({values})"


def _human_condition() -> str:
    return (
        "NOT applied OR ("
        "btrim(human_confirmed_by) <> '' AND "
        "btrim(human_confirmed_at) <> '' AND "
        "btrim(human_confirmed_role) <> '' AND "
        "apply_audit IS NOT NULL AND "
        "(apply_audit::jsonb->'human_confirmation'->>'confirmed_by') = human_confirmed_by AND "
        "(apply_audit::jsonb->'human_confirmation'->>'confirmed_at') = human_confirmed_at AND "
        "(apply_audit::jsonb->'human_confirmation'->>'actor_role') = human_confirmed_role AND "
        "(apply_audit::jsonb->'gate'->>'approved')::boolean = true)"
    )


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(_TABLE):
        return
    schema = _schema(bind)
    _ensure_marker(bind)
    _ensure_check(bind, schema, _NOT_LX, _check_condition())
    _ensure_check(bind, schema, _HUMAN_AUDIT, _human_condition())
    _ensure_function(bind, schema)
    _ensure_trigger(bind, schema)


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(_TABLE):
        return
    if not inspect(bind).has_table(_MARKER):
        raise RuntimeError("0126 ownership marker is missing; refusing downgrade")
    marker_keys = set(bind.execute(text(
        f"SELECT object_key FROM {_quote_ident(_MARKER)}")).scalars().all())
    if any(str(key).startswith("preexisting:") for key in marker_keys):
        raise RuntimeError("0126 ownership is ambiguous; refusing downgrade")

    schema = _schema(bind)
    for name, condition in ((_NOT_LX, _check_condition()), (_HUMAN_AUDIT, _human_condition())):
        if f"check:{name}" in marker_keys:
            current = _constraint(bind, schema, name)
            if (not current or current["contype"] != "c" or not current["convalidated"] or
                    _normalize_sql(str(current["expression"])) != _canonical_check(bind, schema, condition)):
                raise RuntimeError(f"0126 CHECK {name} changed; refusing downgrade")
    if f"function:{_FUNCTION}" in marker_keys:
        current = _function(bind, schema)
        if (not current or current["lanname"] != "plpgsql" or current["return_type"] != "trigger" or
                _normalize_sql(str(current["prosrc"])) != _normalize_sql(_TRIGGER_BODY)):
            raise RuntimeError("0126 trigger function changed; refusing downgrade")
    if f"trigger:{_TRIGGER}" in marker_keys:
        current = _trigger(bind, schema)
        function_oid = _function_oid(bind, schema)
        if (not current or function_oid is None or current["tgenabled"] != "O" or
                current["tgtype"] != 19 or current["tgfoid"] != function_oid or
                not current["no_when"]):
            raise RuntimeError("0126 trigger changed; refusing downgrade")

    table = _qualified(schema, _TABLE)
    if f"trigger:{_TRIGGER}" in marker_keys:
        op.execute(text(
            f"DROP TRIGGER {_quote_ident(_TRIGGER)} ON {table}"))
    if f"function:{_FUNCTION}" in marker_keys:
        used_elsewhere = bind.execute(text(
            "SELECT 1 FROM pg_trigger WHERE tgfoid = :function_oid AND NOT tgisinternal"),
            {"function_oid": _function_oid(bind, schema)}).first()
        if used_elsewhere:
            raise RuntimeError("0126 trigger function is shared; refusing downgrade")
        op.execute(text(
            f"DROP FUNCTION {_qualified(schema, _FUNCTION)}()"))
    for name in (_HUMAN_AUDIT, _NOT_LX):
        if f"check:{name}" in marker_keys:
            op.execute(text(
                f"ALTER TABLE {table} DROP CONSTRAINT {_quote_ident(name)}"))
    if "__marker_table_created__" in marker_keys:
        op.drop_table(_MARKER)
