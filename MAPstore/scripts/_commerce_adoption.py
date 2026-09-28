"""Owner-local, fail-closed PostgreSQL historical adoption protocol.

This module is deliberately private to its application. Inspect/verify use
read-only repeatable-read transactions. Adoption never repairs business schema,
copies rows, creates roles or runs historical migration code. External evidence
is an operator attestation, not proof of a production backup or source freeze.
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import (CheckConstraint, ForeignKeyConstraint, MetaData,
                        PrimaryKeyConstraint, UniqueConstraint, create_engine, inspect, text)
from sqlalchemy.dialects import postgresql
from sqlalchemy.engine import make_url
from sqlalchemy.schema import CreateIndex
from sqlalchemy.types import NullType

# SHA256 of canonical {filename: sha256(file bytes)} over the complete archived
# ancestor chain, including the head. No archived Python is imported/executed.
LEGACY_SNAPSHOTS = {
    "0214": "9599307ea0118b4960d99a856f5c52c5492b7cb6a05d647f28ff6b9cfa51c6c1",
    "0215": "bf947336b69d731426d0b50697f6b4603e72dcde3d92037c51a9144cfc1f1fde",
}
_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]{0,62}$")
_SHA = re.compile(r"^[0-9a-f]{64}$")
_DATA_PRIVILEGES = ("SELECT", "INSERT", "UPDATE", "DELETE")
_ALL_PRIVILEGES = (*_DATA_PRIVILEGES, "TRUNCATE", "REFERENCES", "TRIGGER")


def digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":"),
                                     ensure_ascii=False).encode()).hexdigest()


def file_digest(path) -> str:
    value = Path(path)
    if not value.is_absolute() or not value.is_file() or value.is_symlink():
        raise ValueError("backup artifact must be an existing absolute regular file")
    hashed = hashlib.sha256()
    with value.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            hashed.update(block)
    return hashed.hexdigest()


def quoted(value) -> str:
    if not _IDENTIFIER.fullmatch(value):
        raise ValueError("unsafe database identifier")
    return '"' + value + '"'


def _sql(value) -> str | None:
    """Normalize only deparser whitespace and harmless implicit text casts.

    Preserve boolean grouping and operator order. Any remaining expression
    difference requires an exact, individually reviewed manifest exception.
    """
    if value is None:
        return None
    value = str(value).strip()
    # Quoted identifiers are case-sensitive too. Keep token boundaries: removing
    # all spaces used to equate "active OR disabled" with "activeordisabled".
    tokens = re.split(r"""('(?:[^']|'')*'|"(?:[^"]|"")*")""", value)
    for index in range(0, len(tokens), 2):
        part = tokens[index].lower()
        part = re.sub(r"::(?:text|character varying)(?![\w(\[])", "", part)
        # An identifier wrapper is harmless; function argument parentheses are
        # not. In particular lower(value) must not become lowervalue.
        part = re.sub(r'(?<![\w"])\(([a-z_][a-z0-9_]*|[+-]?\d+(?:\.\d+)?)\)', r"\1", part)
        part = re.sub(r"\s+", " ", part)
        tokens[index] = re.sub(r"\s*([(),=<>:+*/\[\]])\s*", r"\1", part)
    result = "".join(tokens).strip()
    # Strip enclosing parentheses only if they enclose the entire expression.
    while result.startswith("(") and result.endswith(")"):
        depth = 0
        quote = None
        encloses = True
        index = 0
        while index < len(result) - 1:
            char = result[index]
            if char in {"'", '"'}:
                if quote == char and index + 1 < len(result) and result[index + 1] == char:
                    index += 2
                    continue
                if quote is None:
                    quote = char
                elif quote == char:
                    quote = None
            if quote is None:
                depth += (char == "(") - (char == ")")
                if depth == 0:
                    encloses = False
                    break
            index += 1
        if not encloses:
            break
        result = result[1:-1].strip()
    return _boolean_sql(result)


def _boolean_sql(value):
    """Canonicalize only boolean identities, without executing/parsing in PG.

    Keep atoms opaque (including function calls, literals and quoted names).
    AND/OR are associative in SQL's three-valued logic; NOT distributes over
    them. Do not erase mixed grouping, reorder operands or fold unknown SQL.
    """
    tokens = re.findall(r"""'(?:[^']|'')*'|"(?:[^"]|"")*"|[a-z_][\w$]*|"""
                        r"\d+(?:\.\d+)?|::|<>|!=|<=|>=|[^\s]", value)
    if any(token in {"case", "between", "select"} for token in tokens):
        return value

    def enclosing(items):
        if not items or items[0] != "(" or items[-1] != ")":
            return False
        depth = 0
        for position, token in enumerate(items):
            depth += (token == "(") - (token == ")")
            if depth == 0 and position < len(items) - 1:
                return False
        return depth == 0

    def literal_arrays(items):
        # pg_dump reparses varchar[] -> text[] coercions as per-element text
        # casts. Canonicalize only homogeneous string-literal TEXT arrays, not
        # function/column/enum arrays or length-limited varchar coercions.
        items = list(items)
        position = 0
        while position + 1 < len(items):
            if items[position:position + 2] != ["array", "["]:
                position += 1
                continue
            end = position + 2
            while end < len(items) and items[end] != "]":
                end += 1
            if end == len(items):
                break
            segments, start = [], position + 2
            for offset in range(start, end + 1):
                if offset == end or items[offset] == ",":
                    element = items[start:offset]
                    while enclosing(element):
                        element = element[1:-1]
                    segments.append(element)
                    start = offset + 1
            if not all(len(element) == 1 and re.fullmatch(r"'(?:[^']|'')*'", element[0])
                       for element in segments):
                position = end + 1
                continue
            first, stop = position, end + 1
            if (first > 0 and items[first - 1] == "(" and stop < len(items)
                    and items[stop] == ")"
                    and (first < 2 or not re.fullmatch(r"[a-z_][\w$]*", items[first - 2]))):
                first -= 1
                stop += 1
            if items[stop:stop + 4] == ["::", "text", "[", "]"]:
                stop += 4
            replacement = ["array", "["]
            for element in segments:
                if len(replacement) > 2:
                    replacement.append(",")
                replacement.extend(element)
            replacement.append("]")
            items[first:stop] = replacement
            position = first + len(replacement)
        return items

    def combine(operator, children):
        flat = []
        for child in children:
            flat.extend(child[1:] if child[0] == operator else [child])
        return (operator, *flat) if len(flat) > 1 else flat[0]

    def negate(node):
        if node[0] == "not":
            return node[1]
        if node[0] in {"and", "or"}:
            return combine("or" if node[0] == "and" else "and",
                           [negate(child) for child in node[1:]])
        return ("not", node)

    def parse(items):
        while enclosing(items):
            items = items[1:-1]
        for operator in ("or", "and"):
            depth, starts, pieces = 0, 0, []
            for position, token in enumerate(items):
                depth += (token in {"(", "["}) - (token in {")", "]"})
                if depth == 0 and token == operator:
                    pieces.append(items[starts:position])
                    starts = position + 1
            if pieces and all(pieces) and items[starts:]:
                return combine(operator, [parse(piece) for piece in [*pieces, items[starts:]]])
        if items[:1] == ["not"] and len(items) > 1:
            return negate(parse(items[1:]))
        depth = 0
        for position, token in enumerate(items):
            depth += (token in {"(", "["}) - (token in {")", "]"})
            if depth == 0 and token in {"=", "<>", "!="}:
                left, right = items[:position], items[position + 1:]
                if left and right:
                    if right in (["true"], ["false"]):
                        node = parse(left)
                        return negate(node) if (right == ["false"]) == (token == "=") else node
                    if token in {"<>", "!="}:
                        if right[:1] == ["all"]:
                            right = ["any", *right[1:]]
                        elif right[:1] == ["any"]:
                            right = ["all", *right[1:]]
                        return negate(("atom", tuple(literal_arrays([*left, "=", *right]))))
        return ("atom", tuple(literal_arrays(items)))

    def render(node):
        if node[0] == "atom":
            result = ""
            for token in node[1]:
                if result and re.search(r'[\w$"]$', result) and re.match(r'[\w$"]', token):
                    result += " "
                result += token
            return result
        if node[0] == "not":
            return "not(" + render(node[1]) + ")"
        return "(" + (" " + node[0] + " ").join(render(child) for child in node[1:]) + ")"

    return render(parse(tokens))


def _type(column) -> str:
    if isinstance(column.type, NullType):
        # Unrecognized installed types are evidence, not compilable runtime
        # types. Never let reflection force a cast/typinput to identify them.
        return "<unrecognized installed type>"
    value = column.type.compile(dialect=postgresql.dialect()).lower()
    if getattr(column.type, "native_enum", False) and column.type.schema == "public":
        value = value.removeprefix("public.")
    value = value.replace("character varying", "varchar").replace("double precision", "float")
    return re.sub(r"\s+", "", value)


@dataclass
class Contract:
    owner: str
    metadata: MetaData
    target_revision: str
    runtime_roles: tuple[str, ...]
    archival_schemas: tuple[str, ...] = ()
    policies: dict = field(default_factory=dict)
    role_tables: dict = field(default_factory=dict)
    required_extensions: tuple[str, ...] = ()
    required_triggers: dict = field(default_factory=dict)

    def __post_init__(self):
        quoted(self.owner)
        if not self.metadata.tables or not self.runtime_roles:
            raise ValueError("non-empty runtime metadata and runtime roles required")
        if len(self.target_revision) > 32:
            raise ValueError("target revision exceeds Alembic version width")
        for name, table in self.metadata.tables.items():
            quoted(name)
            if table.schema not in {None, "public"}:
                raise ValueError("runtime owner tables must be in public")
        for role in self.runtime_roles:
            quoted(role)

    def expected_policies(self):
        tenant_expression = (
            "(tenant_id = current_setting('app.tenant_id', true)) OR "
            "(current_setting('app.is_service', true) = 'true')")
        result = {}
        for name, table in self.metadata.tables.items():
            result[name] = {}
            if "tenant_id" in table.c:
                result[name]["tenant_isolation"] = {
                    "permissive": True, "roles": ["public"], "command": "ALL",
                    "using": tenant_expression, "check": tenant_expression}
        for name, policies in self.policies.items():
            result[name] = {key: dict(value) for key, value in policies.items()}
        return result

    def grants(self):
        result = {role: {name: list(_DATA_PRIVILEGES) for name in self.metadata.tables}
                  for role in self.runtime_roles}
        for role, names in self.role_tables.items():
            result[role] = {name: list(privileges) for name, privileges in names.items()}
        return result


def owner_metadata(metadata, names):
    """Clone effective PostgreSQL owner DDL, omitting cross-owner foreign keys."""
    result = MetaData()
    owned = set(names)
    if not owned or not owned <= set(metadata.tables):
        raise ValueError("runtime owner registry has missing model metadata")
    for name in sorted(owned):
        original = metadata.tables[name]
        cloned = original.to_metadata(result)
        # SQLAlchemy to_metadata does not copy ddl_if. Match the exact source
        # definition (names can intentionally repeat across dialect variants).
        for source in original.constraints:
            condition = source._ddl_if
            if condition is None:
                continue
            matches = [item for item in cloned.constraints
                       if type(item) is type(source) and item.name == source.name
                       and (str(item.sqltext) == str(source.sqltext)
                            if isinstance(source, CheckConstraint)
                            else list(item.columns.keys()) == list(source.columns.keys()))]
            if len(matches) != 1:
                raise ValueError("ambiguous conditional runtime constraint")
            matches[0].ddl_if(condition.dialect, condition.callable_, condition.state)
        for source in original.indexes:
            condition = source._ddl_if
            if condition is None:
                continue
            matches = [item for item in cloned.indexes if item.name == source.name]
            if len(matches) != 1:
                raise ValueError("ambiguous conditional runtime index")
            matches[0].ddl_if(condition.dialect, condition.callable_, condition.state)
    dialect = postgresql.dialect()
    compiler = dialect.ddl_compiler(dialect, None)
    for table in result.tables.values():
        for constraint in list(table.constraints):
            cross_owner = isinstance(constraint, ForeignKeyConstraint) and any(
                    element.target_fullname.rsplit(".", 1)[0].split(".")[-1] not in owned
                    for element in constraint.elements)
            if cross_owner or not constraint._should_create_for_compiler(compiler):
                table.constraints.remove(constraint)
                if isinstance(constraint, ForeignKeyConstraint):
                    for element in constraint.elements:
                        table.foreign_keys.discard(element)
                        element.parent.foreign_keys.discard(element)
        for index in list(table.indexes):
            if index._ddl_if is not None and not index._ddl_if._should_execute(
                    CreateIndex(index), index, None, compiler=compiler):
                table.indexes.remove(index)
    return result


def _pg_expression(conn, table, expression, cast=None, *, trusted=False):
    """Deparse frozen expectations only; installed SQL is never planned.

    Trust must be explicit at the frozen-metadata call site. A built-in typed
    record supplies columns without exposing the planner to the real table's
    policies, indexes or constraints, including IMMUTABLE functions in them.
    """
    if expression is None:
        return None
    raw = str(expression)
    if conn is None or not trusted:
        # Pure literal assignment normalization for the JSON default comparator.
        # Never cast/evaluate an installed function or any other expression.
        if cast and cast.lower() in {"json", "jsonb"} and re.fullmatch(r"'(?:[^']|'')*'", raw.strip()):
            raw += "::" + cast.lower()
        return _sql(raw)
    identifiers = set(re.findall(r"\b[a-z_][a-z0-9_]*\b", re.sub(
        r"'(?:[^']|'')*'", "", raw.lower())))
    enum_types = [column.type for column in table.c
                  if getattr(column.type, "native_enum", False)]
    for enum in enum_types:
        facts = _rows(conn, """
            SELECT n.nspname AS schema,t.typname AS name,t.typtype::text AS kind,
                   ARRAY(SELECT e.enumlabel FROM pg_catalog.pg_enum e
                         WHERE e.enumtypid=t.oid ORDER BY e.enumsortorder) AS labels
            FROM pg_catalog.pg_type t
            JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
            WHERE n.nspname='public' AND t.typname=:name
        """, {"name": enum.name})
        if (enum.schema not in {None, "public"} or not facts
                or facts[0] != {"schema": "public", "name": enum.name,
                                "kind": "e", "labels": list(enum.enums)}):
            # Do this before declarations, casts, EXPLAIN or even cache lookup.
            # A same-name domain/base type can invoke an unknown typinput while
            # merely parsing a frozen literal. _inspect records column_enum/
            # column_type differences and forbids hashing/certifying this DB.
            return _sql(raw)
    enums = {enum.name for enum in enum_types}
    def declaration_type(column):
        if getattr(column.type, "native_enum", False):
            return "public." + quoted(column.type.name)
        return column.type.compile(dialect=postgresql.dialect())
    declarations = [quoted(column.name) + " " + declaration_type(column)
                    for column in table.c if column.name in identifiers]
    if not declarations:
        declarations = ['"unused" boolean']
    cache = conn.info.setdefault("adoption_expression_cache", {})
    key = (raw, tuple(declarations), cast)
    if key not in cache:
        for enum in enums:
            raw = re.sub(r"::" + re.escape(enum) + r"\b", "::public." + quoted(enum), raw)
        value = "(" + raw + ")"
        # Assignment adds the column type to bare literals, but not to function
        # defaults. Ignore typmods as pg_get_expr does for stored defaults.
        if cast and re.fullmatch(r"'(?:[^']|'')*'|true|false|null|[+-]?\d+(?:\.\d+)?",
                                 raw.strip(), flags=re.IGNORECASE):
            datatype = re.sub(r"\(\s*\d+(?:\s*,\s*\d+)?\s*\)", "", cast)
            if datatype in enums:
                datatype = "public." + quoted(datatype)
            value = "CAST(" + value + " AS " + datatype + ")"
        previous_path = conn.scalar(text("SELECT pg_catalog.current_setting('search_path')"))
        conn.exec_driver_sql("SET LOCAL search_path = pg_catalog")
        try:
            plan = conn.exec_driver_sql(
                "EXPLAIN (VERBOSE, FORMAT JSON, COSTS OFF) SELECT " + value +
                " AS adoption_expression FROM pg_catalog.jsonb_to_record('{}'::jsonb)"
                " AS " + quoted(table.name) + "(" + ", ".join(declarations) + ")").scalar_one()
        finally:
            conn.execute(text("SELECT pg_catalog.set_config('search_path',:path,true)"),
                         {"path": previous_path})
        output = plan[0]["Plan"]["Output"][0]
        # The planner folds literal arrays; pg_get_expr intentionally retains
        # ARRAY constructors. Expand only simple trusted string-array constants,
        # preserving order, element case and the complete array type.
        def expand_array(match):
            values, datatype = match.groups()
            elements = values.split(",")
            if any(not re.fullmatch(r"[a-zA-Z0-9_]+", item) for item in elements):
                return match.group(0)
            if datatype == "name":
                return "ARRAY[" + ", ".join("'" + item + "'::name" for item in elements) + "]"
            return "(ARRAY[" + ", ".join("'" + item + "'" for item in elements) + "])::" + datatype + "[]"
        output = re.sub(r"'\{([^{}]*)\}'::(text|name)\[\]", expand_array, output)
        # PG's optimizer quotes numeric constants for these builtin casts,
        # whereas the catalog deparser emits the same exact numeric value.
        output = re.sub(r"'([+-]?\d+(?:\.\d+)?)'::(double precision|real|numeric)\b",
                        r"\1::\2", output)
        cache[key] = _sql(output)
    return cache[key]


def _describe(table, conn=None, *, trusted=True):
    columns = {}
    for column in table.c:
        default = (postgresql.dialect().ddl_compiler(postgresql.dialect(), None)
                   .get_column_default_string(column)
                   if column.computed is None and column.identity is None else None)
        columns[column.name] = {
            "type": _type(column), "nullable": bool(column.nullable),
            "default": _pg_expression(conn, table, default,
                                     column.type.compile(dialect=postgresql.dialect())
                                     if default is not None and not isinstance(column.type, NullType) else None,
                                     trusted=trusted),
            "computed": _pg_expression(conn, table, column.computed.sqltext, trusted=trusted) if column.computed is not None else None,
            "identity": ({k: getattr(column.identity, k) for k in
                          ("always", "start", "increment", "minvalue", "maxvalue", "cycle", "cache")}
                         if column.identity is not None else None),
        }
    constraints = []
    for item in table.constraints:
        if isinstance(item, PrimaryKeyConstraint):
            kind, content = "pk", list(item.columns.keys())
        elif isinstance(item, UniqueConstraint):
            kind, content = "unique", list(item.columns.keys())
        elif isinstance(item, ForeignKeyConstraint):
            kind, content = "fk", {
                "columns": list(item.columns.keys()),
                "references": [element.target_fullname.removeprefix("public.")
                               for element in item.elements],
                "ondelete": item.ondelete, "onupdate": item.onupdate,
                "deferrable": bool(item.deferrable), "initially": item.initially,
            }
        elif isinstance(item, CheckConstraint):
            kind, content = "check", _pg_expression(conn, table, item.sqltext, trusted=trusted)
        else:
            raise ValueError("unsupported runtime constraint type")
        if content:  # SQLAlchemy has an empty implicit PK on keyless tables.
            constraints.append({"kind": kind, "name": str(item.name) if item.name else None,
                                "content": content})
    indexes = {}
    for index in table.indexes:
        options = index.dialect_options["postgresql"]
        indexes[str(index.name)] = {
            "unique": bool(index.unique),
            "expressions": [_pg_expression(conn, table, expression.compile(dialect=postgresql.dialect(),
                            compile_kwargs={"literal_binds": True, "include_table": False}), trusted=trusted)
                            for expression in index.expressions],
            "using": options.get("using") or "btree",
            "where": _pg_expression(conn, table, options.get("where"), trusted=trusted),
            "include": list(options.get("include") or []),
            "ops": dict(options.get("ops") or {}),
        }
    return {"columns": columns, "constraints": sorted(constraints, key=digest),
            "indexes": indexes}


def _issue(issues, code, path, expected, actual):
    if expected != actual:
        issues.append({"code": code, "path": path, "expected": expected, "actual": actual})


def _compare_table(issues, name, expected, actual):
    prefix = "public." + name
    _issue(issues, "column_set", prefix, sorted(expected["columns"]), sorted(actual["columns"]))
    for column, fields in expected["columns"].items():
        if column not in actual["columns"]:
            continue
        for key, value in fields.items():
            actual_value = actual["columns"][column][key]
            # A SQLAlchemy integer autoincrement PK compiles to SERIAL.
            # Compare every declared column attribute.
            _issue(issues, "column_" + key, prefix + "." + column, value, actual_value)
    for item in expected["constraints"]:
        matches = [candidate for candidate in actual["constraints"]
                   if candidate["kind"] == item["kind"]
                   and (candidate["name"] == item["name"] if item["name"]
                        else candidate["content"] == item["content"])]
        if not matches:
            _issue(issues, "constraint_missing", prefix + "." + (item["name"] or item["kind"]),
                   item, None)
        else:
            _issue(issues, "constraint_expression" if item["kind"] == "check" else "constraint_definition",
                   prefix + "." + (item["name"] or item["kind"]), item["content"], matches[0]["content"])
    for item in actual["constraints"]:
        if not any(candidate["kind"] == item["kind"] and
                   (candidate["name"] == item["name"] if candidate["name"]
                    else candidate["content"] == item["content"])
                   for candidate in expected["constraints"]):
            _issue(issues, "constraint_extra", prefix + "." + (item["name"] or item["kind"]),
                   None, item)
    _issue(issues, "index_set", prefix, sorted(expected["indexes"]), sorted(actual["indexes"]))
    for index, fields in expected["indexes"].items():
        if index in actual["indexes"]:
            _issue(issues, "index_definition", prefix + "." + index, fields, actual["indexes"][index])


def _rows(conn, statement, parameters=None):
    return [dict(row) for row in conn.execute(text(statement), parameters or {}).mappings()]


def _catalog(conn):
    schemas = _rows(conn, """
        SELECT nspname AS name, pg_get_userbyid(nspowner) AS owner, nspacl::text AS acl
        FROM pg_namespace WHERE nspname !~ '^pg_' AND nspname <> 'information_schema'
        ORDER BY nspname
    """)
    relations = _rows(conn, """
        SELECT n.nspname AS schema, c.relname AS name, c.relkind::text AS kind,
               pg_get_userbyid(c.relowner) AS owner, c.relacl::text AS acl,
               c.relrowsecurity AS rls, c.relforcerowsecurity AS force_rls,
               CASE WHEN c.relkind IN ('v','m') THEN pg_get_viewdef(c.oid, true) ELSE NULL END AS definition
        FROM pg_class c JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
          AND c.relkind IN ('r','p','v','m','S','f')
        ORDER BY n.nspname,c.relname
    """)
    columns = _rows(conn, """
        SELECT n.nspname AS schema,c.relname AS table,a.attname AS name,
               format_type(a.atttypid,a.atttypmod) AS type,a.attnotnull AS not_null,
               pg_get_expr(d.adbin,d.adrelid) AS default,a.attgenerated::text AS generated,
               a.attidentity::text AS identity,a.attcollation::regcollation::text AS collation,
               a.attacl::text AS acl
        FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        LEFT JOIN pg_attrdef d ON d.adrelid=a.attrelid AND d.adnum=a.attnum
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
          AND a.attnum>0 AND NOT a.attisdropped
          AND c.relkind IN ('r','p','v','m','f')
        ORDER BY n.nspname,c.relname,a.attnum
    """)
    constraints = _rows(conn, """
        SELECT n.nspname AS schema,c.relname AS table,k.conname AS name,
               pg_get_constraintdef(k.oid,true) AS definition,
               k.contype::text AS kind,pg_get_expr(k.conbin,k.conrelid) AS expression,
               CASE WHEN k.contype IN ('p','u','f') THEN ARRAY(
                   SELECT a.attname FROM unnest(k.conkey) WITH ORDINALITY key(attnum,position)
                   JOIN pg_attribute a ON a.attrelid=k.conrelid AND a.attnum=key.attnum
                   ORDER BY key.position) ELSE NULL END AS column_names,
               k.convalidated AS validated,k.condeferrable AS deferrable,k.condeferred AS deferred
        FROM pg_constraint k JOIN pg_class c ON c.oid=k.conrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        ORDER BY n.nspname,c.relname,k.conname
    """)
    indexes = _rows(conn, """
        SELECT n.nspname AS schema,t.relname AS table,c.relname AS name,
               pg_get_indexdef(i.indexrelid) AS definition,
               pg_get_expr(i.indexprs,i.indrelid) AS expressions,
               pg_get_expr(i.indpred,i.indrelid) AS predicate,
               i.indisvalid AS valid,i.indisready AS ready
        FROM pg_index i JOIN pg_class c ON c.oid=i.indexrelid
        JOIN pg_class t ON t.oid=i.indrelid JOIN pg_namespace n ON n.oid=c.relnamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        ORDER BY n.nspname,t.relname,c.relname
    """)
    policies = _rows(conn, """
        SELECT schemaname AS schema,tablename AS table,policyname AS name,
               permissive,roles,cmd AS command,qual AS using,with_check AS check
        FROM pg_policies WHERE schemaname !~ '^pg_' ORDER BY schemaname,tablename,policyname
    """)
    triggers = _rows(conn, """
        SELECT n.nspname AS schema,c.relname AS table,t.tgname AS name,
               t.tgenabled::text AS enabled,t.tgtype AS type,
               pg_get_expr(t.tgqual,t.tgrelid,true) AS "when",
               p.proname AS function_name,pn.nspname AS function_schema,
               p.prosecdef AS security_definer,btrim(p.prosrc) AS function_body,
               pg_get_triggerdef(t.oid,true) AS definition,
               pg_get_functiondef(t.tgfoid) AS function
        FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
        JOIN pg_namespace n ON n.oid=c.relnamespace
        JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace pn ON pn.oid=p.pronamespace
        WHERE NOT t.tgisinternal AND n.nspname !~ '^pg_'
        ORDER BY n.nspname,c.relname,t.tgname
    """)
    functions = _rows(conn, """
        SELECT n.nspname AS schema,p.proname||'('||pg_get_function_identity_arguments(p.oid)||')' AS name,
               pg_get_userbyid(p.proowner) AS owner,p.proacl::text AS acl,
               p.prosecdef AS security_definer,pg_get_functiondef(p.oid) AS definition
        FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
        WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
          AND p.prokind IN ('f','p') AND NOT EXISTS
          (SELECT 1 FROM pg_depend d WHERE d.classid='pg_proc'::regclass
           AND d.objid=p.oid AND d.deptype='e')
        ORDER BY n.nspname,p.proname,pg_get_function_identity_arguments(p.oid)
    """)
    enums = _rows(conn, """
        SELECT n.nspname AS schema,t.typname AS name,
               pg_get_userbyid(t.typowner) AS owner,t.typacl::text AS acl,
               ARRAY(SELECT e.enumlabel FROM pg_enum e WHERE e.enumtypid=t.oid
                     ORDER BY e.enumsortorder) AS labels
        FROM pg_type t JOIN pg_namespace n ON n.oid=t.typnamespace
        WHERE t.typtype='e' AND n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
        ORDER BY n.nspname,t.typname
    """)
    extensions = _rows(conn, "SELECT extname AS name,extversion AS version FROM pg_extension ORDER BY extname")
    database = _rows(conn, """
        SELECT pg_get_userbyid(datdba) AS owner,datacl::text AS acl
        FROM pg_database WHERE datname=current_database()
    """)
    return dict(schemas=schemas, relations=relations, columns=columns, constraints=constraints,
                indexes=indexes, policies=policies, triggers=triggers, functions=functions,
                enums=enums, extensions=extensions, database=database)


def _roles(conn, contract, catalog, issues):
    facts = {}
    grants = contract.grants()
    owned_enums = {column.type.name for table in contract.metadata.tables.values()
                   for column in table.c if isinstance(column.type, postgresql.ENUM)
                   or getattr(column.type, "native_enum", False)}
    for role in contract.runtime_roles:
        rows = _rows(conn, """
            SELECT rolname,rolsuper,rolbypassrls,rolcreatedb,rolcreaterole,rolreplication,rolinherit,rolcanlogin
            FROM pg_roles WHERE rolname=:role
        """, {"role": role})
        if not rows:
            _issue(issues, "role_missing", role, "safe runtime role", None)
            continue
        flags = rows[0]
        unsafe = [key for key in ("rolsuper", "rolbypassrls", "rolcreatedb",
                  "rolcreaterole", "rolreplication", "rolinherit") if flags[key]]
        _issue(issues, "role_flags", role, [], unsafe)
        members = _rows(conn, """
            SELECT parent.rolname AS role,m.admin_option
            FROM pg_auth_members m JOIN pg_roles child ON child.oid=m.member
            JOIN pg_roles parent ON parent.oid=m.roleid WHERE child.rolname=:role
            ORDER BY parent.rolname
        """, {"role": role})
        _issue(issues, "role_memberships", role, [], members)
        privileges = {}
        for schema in catalog["schemas"]:
            create = conn.scalar(text("SELECT has_schema_privilege(:r,:s,'CREATE')"), {"r": role, "s": schema["name"]})
            _issue(issues, "role_schema_create", role + "." + schema["name"], False, create)
            if schema["name"] == "public" or schema["name"] in contract.archival_schemas:
                usage = conn.scalar(text("SELECT has_schema_privilege(:r,:s,'USAGE')"), {"r": role, "s": schema["name"]})
                _issue(issues, "role_public_usage" if schema["name"] == "public" else "role_archive_usage",
                       role + "." + schema["name"], schema["name"] == "public", usage)
        create = conn.scalar(text("SELECT has_database_privilege(:r,current_database(),'CREATE')"), {"r": role})
        _issue(issues, "role_database_create", role, False, create)
        for relation in catalog["relations"]:
            if relation["kind"] == "S":
                allowed = []
                actual = [p for p in ("USAGE", "SELECT", "UPDATE") if conn.scalar(text(
                    "SELECT has_sequence_privilege(:r,:t,:p)"),
                    {"r": role, "t": quoted(relation["schema"]) + "." + quoted(relation["name"]), "p": p})]
                # Owned serial sequences may have data-plane grants only.
                if relation["schema"] == "public":
                    dependency = conn.scalar(text("""
                        SELECT c.relname FROM pg_depend d JOIN pg_class c ON c.oid=d.refobjid
                        WHERE d.objid=to_regclass(:t) AND d.deptype IN ('a','i')
                    """), {"t": quoted(relation["schema"]) + "." + quoted(relation["name"])})
                    if dependency in grants[role]:
                        allowed = list(("USAGE", "SELECT", "UPDATE"))
            else:
                allowed = grants[role].get(relation["name"], []) if relation["schema"] == "public" else []
                actual = [p for p in _ALL_PRIVILEGES if conn.scalar(text(
                    "SELECT has_table_privilege(:r,:t,:p)"),
                    {"r": role, "t": quoted(relation["schema"]) + "." + quoted(relation["name"]), "p": p})]
            path = relation["schema"] + "." + relation["name"]
            privileges[path] = actual
            _issue(issues, "role_table_grants", role + "." + path, sorted(allowed), sorted(actual))
            _issue(issues, "role_table_owner", role + "." + path, False, relation["owner"] == role)
        # Table privileges do not include column-only grants (including PUBLIC
        # grants). Check effective column access on every owner/foreign/archive
        # object without reading any business or archived rows.
        column_grants = _rows(conn, """
            SELECT n.nspname AS schema,c.relname AS table,a.attname AS name,
                   ARRAY(SELECT p.privilege
                         FROM unnest(ARRAY['SELECT','INSERT','UPDATE','REFERENCES']) p(privilege)
                         WHERE has_column_privilege(:role,c.oid,a.attnum,p.privilege)) AS privileges
            FROM pg_attribute a JOIN pg_class c ON c.oid=a.attrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND a.attnum>0 AND NOT a.attisdropped AND c.relkind IN ('r','p','v','m','f')
            ORDER BY n.nspname,c.relname,a.attnum
        """, {"role": role})
        for column in column_grants:
            allowed = grants[role].get(column["table"], []) if column["schema"] == "public" else []
            allowed = [p for p in ("SELECT", "INSERT", "UPDATE", "REFERENCES") if p in allowed]
            _issue(issues, "role_column_grants",
                   role + "." + column["schema"] + "." + column["table"] + "." + column["name"],
                   sorted(allowed), sorted(column["privileges"]))
        # SECURITY DEFINER can bypass both ownership boundaries and forced RLS.
        # Effective EXECUTE includes PUBLIC and inherited access. Inspect even
        # extension functions; never invoke a function to test accessibility.
        definers = _rows(conn, """
            SELECT n.nspname AS schema,
                   p.proname||'('||pg_get_function_identity_arguments(p.oid)||')' AS name
            FROM pg_proc p JOIN pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname !~ '^pg_' AND n.nspname <> 'information_schema'
              AND p.prokind IN ('f','p') AND p.prosecdef
              AND has_function_privilege(:role,p.oid,'EXECUTE')
            ORDER BY n.nspname,p.proname,pg_get_function_identity_arguments(p.oid)
        """, {"role": role})
        _issue(issues, "role_security_definer_execute", role, [], definers)
        enum_grants = {}
        for enum in catalog["enums"]:
            path = enum["schema"] + "." + enum["name"]
            actual = [p for p in ("USAGE", "USAGE WITH GRANT OPTION") if conn.scalar(text(
                "SELECT has_type_privilege(:r,:t,:p)"),
                {"r": role, "t": quoted(enum["schema"]) + "." + quoted(enum["name"]), "p": p})]
            allowed = enum["schema"] == "public" and enum["name"] in owned_enums
            _issue(issues, "role_enum_usage", role + "." + path, allowed, "USAGE" in actual)
            _issue(issues, "role_enum_grant_option", role + "." + path,
                   False, "USAGE WITH GRANT OPTION" in actual)
            _issue(issues, "role_enum_owner", role + "." + path, False, enum["owner"] == role)
            enum_grants[path] = actual
        facts[role] = dict(flags=flags, memberships=members, effective_grants=privileges,
                           effective_column_grants=column_grants,
                           executable_security_definers=definers, effective_enum_grants=enum_grants)
    return facts


def _inspect(conn, contract, *, hash_data=True):
    if conn.dialect.name != "postgresql":
        raise ValueError("historical adoption requires PostgreSQL")
    # Fail instead of hashing only the rows visible under RLS.
    conn.exec_driver_sql("SET LOCAL row_security = off")
    # Pin builtin function/operator resolution and qualify installed public
    # functions in catalog deparses. A malicious public overload is not the
    # frozen builtin even when it has the same unqualified spelling.
    conn.exec_driver_sql("SET LOCAL search_path = pg_catalog")
    conn.exec_driver_sql("SET LOCAL constraint_exclusion = off")
    identity = _rows(conn, """
        SELECT current_database() AS database,
               (SELECT oid::bigint FROM pg_database WHERE datname=current_database()) AS database_oid,
               inet_server_addr()::text AS host,inet_server_port() AS port,
               (SELECT system_identifier::text FROM pg_control_system()) AS cluster
    """)[0]
    catalog = _catalog(conn)
    issues = []
    schemas = {item["name"] for item in catalog["schemas"]}
    _issue(issues, "unknown_schema", "database",
           [], sorted(schemas - {"public", *contract.archival_schemas}))
    public_tables = {item["name"] for item in catalog["relations"]
                     if item["schema"] == "public" and item["kind"] in {"r", "p"}}
    owned = set(contract.metadata.tables)
    present = sorted(public_tables & owned)
    reflected = MetaData()
    if present:
        reflected.reflect(conn, schema="public", only=present, resolve_fks=False)
    runtime = {}
    for name in sorted(owned):
        table = contract.metadata.tables[name]
        comparable = name in public_tables and set(table.c.keys()) <= set(reflected.tables["public." + name].c.keys())
        runtime[name] = _describe(table, conn if comparable else None)
        if name not in public_tables:
            _issue(issues, "missing_table", "public." + name, runtime[name], None)
        else:
            # Reflection is installed, untrusted SQL. Compile/catalog-normalize
            # it without feeding any expression to the PostgreSQL planner.
            actual = _describe(reflected.tables["public." + name], trusted=False)
            # SQLAlchemy reflects checks with pretty-printing (removing
            # boolean parentheses). Compare the non-pretty catalog deparse,
            # not a second planner pass or a grouping-erasing normalizer.
            checks = {item["name"]: item["expression"] for item in catalog["constraints"]
                      if item["schema"] == "public" and item["table"] == name and item["kind"] == "c"}
            for constraint in actual["constraints"]:
                if constraint["kind"] == "check" and constraint["name"] in checks:
                    constraint["content"] = _sql(checks[constraint["name"]])
            for index_name, expected_index in runtime[name]["indexes"].items():
                if index_name not in actual["indexes"]:
                    continue
                operator_classes = _rows(conn, """
                    SELECT a.attname AS column,op.opcname AS operator,op.opcdefault AS is_default
                    FROM pg_index i
                    CROSS JOIN LATERAL unnest(i.indkey::smallint[],i.indclass::oid[]) AS key(attnum,opclass)
                    JOIN pg_opclass op ON op.oid=key.opclass
                    JOIN pg_attribute a ON a.attrelid=i.indrelid AND a.attnum=key.attnum
                    WHERE i.indexrelid=to_regclass(:index)
                """, {"index": "public." + quoted(index_name)})
                actual["indexes"][index_name]["ops"] = {
                    item["column"]: item["operator"] for item in operator_classes
                    if item["column"] in expected_index["ops"] or not item["is_default"]}
            _compare_table(issues, name, runtime[name], actual)
    for item in catalog["constraints"]:
        if item["schema"] == "public" and item["table"] in owned:
            if item["kind"] in {"p", "u", "f"}:
                types = {"p": PrimaryKeyConstraint, "u": UniqueConstraint, "f": ForeignKeyConstraint}
                matching = [constraint for constraint in contract.metadata.tables[item["table"]].constraints
                            if isinstance(constraint, types[item["kind"]])
                            and list(constraint.columns.keys()) == item["column_names"]
                            and (not constraint.name or constraint.name == item["name"])]
                if matching:
                    expected = [bool(matching[0].deferrable), matching[0].initially == "DEFERRED"]
                    _issue(issues, "constraint_timing", item["table"] + "." + item["name"],
                           expected, [item["deferrable"], item["deferred"]])
            if item["kind"] == "c" and item["table"] in present:
                item["expression"] = _sql(item["expression"])
                item["definition"] = "CHECK (" + item["expression"] + ")"
            _issue(issues, "constraint_unvalidated", item["table"] + "." + item["name"], True, item["validated"])
    for item in catalog["indexes"]:
        if item["schema"] == "public" and item["table"] in owned:
            if item["predicate"] is not None and item["table"] in present:
                item["predicate"] = _sql(item["predicate"])
                item["definition"] = item["definition"].split(" WHERE ", 1)[0] + " WHERE " + item["predicate"]
            _issue(issues, "index_invalid", item["table"] + "." + item["name"],
                   [True, True], [item["valid"], item["ready"]])
    expected_policies = contract.expected_policies()
    for name in sorted(present):
        table = contract.metadata.tables[name]
        for policy in expected_policies[name].values():
            policy["using"] = _pg_expression(conn, table, policy["using"], trusted=True)
            policy["check"] = _pg_expression(conn, table, policy["check"], trusted=True)
        relation = next(item for item in catalog["relations"] if item["schema"] == "public" and item["name"] == name)
        policies = {item["name"]: {
            "permissive": item["permissive"] == "PERMISSIVE", "roles": sorted(item["roles"]),
            "command": item["command"], "using": _sql(item["using"]),
            "check": _sql(item["check"])}
            for item in catalog["policies"] if item["schema"] == "public" and item["table"] == name}
        protected = bool(expected_policies[name])
        _issue(issues, "rls_flags", "public." + name, [protected, protected],
               [relation["rls"], relation["force_rls"]])
        _issue(issues, "policy_definition", "public." + name, expected_policies[name], policies)
        expected_triggers = contract.required_triggers.get(name, {})
        actual_triggers = {item["name"]: item for item in catalog["triggers"]
                           if item["schema"] == "public" and item["table"] == name}
        for trigger in actual_triggers.values():
            trigger["function_body"] = trigger["function_body"].strip()
        _issue(issues, "trigger_set", name, sorted(expected_triggers), sorted(actual_triggers))
        for trigger, spec in expected_triggers.items():
            actual = actual_triggers.get(trigger, {})
            # No predicate is allowed unless explicitly part of the contract.
            # WHEN(false) otherwise leaves a fully enabled but inert guard.
            expected = {"when": None, **spec}
            _issue(issues, "trigger_definition", name + "." + trigger, expected,
                   {key: actual.get(key) for key in expected})
    for name, table in contract.metadata.tables.items():
        for column in table.c:
            if isinstance(column.type, postgresql.ENUM) or getattr(column.type, "native_enum", False):
                actual = next((item["labels"] for item in catalog["enums"]
                               if item["schema"] == "public" and item["name"] == column.type.name), None)
                _issue(issues, "column_enum", name + "." + column.name, list(column.type.enums), actual)
    for extension in contract.required_extensions:
        _issue(issues, "extension_missing", extension, True,
               any(item["name"] == extension for item in catalog["extensions"]))
    roles = _roles(conn, contract, catalog, issues)
    catalog["roles"] = roles
    for index in catalog["indexes"]:
        if index["schema"] == "public" and index["table"] not in owned and (
                index["expressions"] is not None or index["predicate"] is not None):
            _issue(issues, "data_hash_untrusted_index", index["table"] + "." + index["name"],
                   None, {"expressions": index["expressions"], "predicate": index["predicate"]})
    unsafe_expression = any(issue["code"] in {
        "column_default", "column_computed", "column_type", "column_enum", "column_set",
        "constraint_expression",
        "constraint_extra", "index_definition", "index_set", "policy_definition",
        "data_hash_untrusted_index",
    } for issue in issues)
    data = {}
    # Archival schemas are inventoried above, never SELECTed for row data.
    for relation in catalog["relations"]:
        # Even a row-hash SELECT can make the planner evaluate an installed
        # partial/expression index. Never scan a rejected schema to obtain a
        # digest that could later certify it through an expression exception.
        if not hash_data or unsafe_expression or relation["schema"] != "public":
            continue
        name = relation["name"]
        qualified = '"public".' + quoted(name)
        if relation["kind"] in {"r", "p"}:
            hashed, count = hashlib.sha256(), 0
            result = conn.execution_options(stream_results=True).exec_driver_sql(
                f"SELECT to_jsonb(t)::text AS row_data FROM {qualified} AS t "
                'ORDER BY to_jsonb(t)::text COLLATE "C"')
            for row in result:
                value = row[0].encode()
                hashed.update(len(value).to_bytes(8, "big"))
                hashed.update(value)
                count += 1
            result.close()
            conn.execution_options(stream_results=False)
            data[name] = {"rows": count, "sha256": hashed.hexdigest()}
        elif relation["kind"] == "S":
            data[name] = dict(conn.exec_driver_sql(f"SELECT last_value,is_called FROM {qualified}").mappings().one())
    preserved = []
    for relation in catalog["relations"]:
        if relation["schema"] != "public" or relation["name"] not in owned | {"alembic_version"}:
            preserved.append(relation["kind"] + ":" + relation["schema"] + "." + relation["name"])
    for schema in sorted(schemas - {"public"}):
        preserved.append("schema:" + schema)
    for function in catalog["functions"]:
        preserved.append("function:" + function["schema"] + "." + function["name"])
    history = []
    if "alembic_version" in public_tables and not unsafe_expression:
        history = sorted(conn.exec_driver_sql('SELECT version_num FROM public.alembic_version').scalars())
    contract_digest = digest(dict(runtime=runtime, policies=expected_policies, grants=contract.grants(),
                                  triggers=contract.required_triggers, extensions=contract.required_extensions,
                                  archive_schemas=contract.archival_schemas, target_revision=contract.target_revision))
    schema_digest, data_digest = digest(catalog), digest(data)
    return {"format_version": 1, "owner": contract.owner, "target_revision": contract.target_revision,
            "identity": identity, "current_revisions": history,
            "schema_digest": schema_digest, "data_digest": data_digest,
            "contract_digest": contract_digest,
            "reconciliation_digest": digest({"schema": schema_digest, "data": data_digest}),
            "preserved_objects": sorted(preserved), "archival_data_read": False,
            "data": data, "schema": catalog, "issues": sorted(issues, key=digest)}


def _engine(url):
    parsed = make_url(url)
    socket_host = parsed.query.get("host")
    explicit_socket = (isinstance(socket_host, str)
                       and Path(socket_host).is_absolute() and "," not in socket_host)
    if (parsed.get_backend_name() != "postgresql"
            or not (parsed.host or explicit_socket) or not parsed.database):
        raise ValueError("explicit dedicated PostgreSQL admin URL required")
    if parsed.drivername == "postgresql+asyncpg":
        parsed = parsed.set(drivername="postgresql+psycopg2")
        query = dict(parsed.query)
        if query.get("ssl") == "require":
            query["sslmode"] = query.pop("ssl")
            parsed = parsed.set(query=query)
    return create_engine(parsed, pool_pre_ping=True)


def inspect_database(url, *, contract):
    engine = _engine(url)
    try:
        with engine.connect().execution_options(isolation_level="REPEATABLE READ") as conn:
            with conn.begin():
                conn.exec_driver_sql("SET TRANSACTION READ ONLY")
                return _inspect(conn, contract)
    finally:
        engine.dispose()


def _time(value):
    try:
        result = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if result.tzinfo is None:
            raise ValueError("timezone required")
        return result
    except (ValueError, TypeError) as exc:
        raise ValueError("receipt requires an ISO8601 timestamp with timezone") from exc


def _receipt(value, owner, now):
    required = ("format_version", "owner", "receipt_id", "operator", "created_at", "expires_at")
    if not isinstance(value, dict) or any(not value.get(key) for key in required):
        raise ValueError("missing explicit operator receipt fields")
    if value["format_version"] != 1 or value["owner"] != owner:
        raise ValueError("receipt format or owner mismatch")
    created, expires = _time(value["created_at"]), _time(value["expires_at"])
    if created > now or expires <= now or expires <= created or now - created > timedelta(hours=24):
        raise ValueError("stale, expired or future receipt")
    return expires


def _require_sha(value, label):
    if not isinstance(value, str) or not _SHA.fullmatch(value):
        raise ValueError(label + " must be a SHA256 digest")


def _physical_identity(value):
    """Endpoint and database names are mutable labels, not physical identity."""
    if not isinstance(value, dict):
        return None
    cluster, database_oid = value.get("cluster"), value.get("database_oid")
    if (not isinstance(cluster, str) or not re.fullmatch(r"[0-9]+", cluster)
            or int(cluster) <= 0 or type(database_oid) is not int or database_oid <= 0):
        return None
    return int(cluster), database_oid


def _certify(report, manifest, backup, restore, freeze, now):
    if not isinstance(manifest, dict) or manifest.get("format_version") != 1:
        raise ValueError("missing explicit adoption manifest")
    if manifest.get("owner") != report["owner"] or not manifest.get("reviewed_by"):
        raise ValueError("manifest owner and reviewer required")
    if manifest.get("target_revision") != report["target_revision"]:
        raise ValueError("manifest target must be the current owner migration head")
    legacy = manifest.get("legacy_source", {})
    if legacy.get("revision") not in LEGACY_SNAPSHOTS or legacy.get("snapshot_sha256") != LEGACY_SNAPSHOTS.get(legacy.get("revision")):
        raise ValueError("unknown legacy revision or source snapshot")
    history = report["current_revisions"]
    if history not in ([], [legacy["revision"]]) or history != manifest.get("current_revisions"):
        raise ValueError("unknown or mismatched current database revision")
    if not report["data"]:
        if report["issues"]:
            raise ValueError("runtime schema/security reconciliation failed: untrusted expressions prevent data hashing")
        raise ValueError("empty database must use the normal owner baseline")
    if manifest.get("preserved_objects") != report["preserved_objects"]:
        raise ValueError("exact manifest of preserved legacy objects required")
    if manifest.get("reconciliation_digest") != report["reconciliation_digest"]:
        raise ValueError("stale schema/data reconciliation digest")
    exceptions = manifest.get("exceptions", [])
    if not isinstance(exceptions, list):
        raise ValueError("manifest exceptions must be an explicit list")
    waived = set()
    allowed = {"column_default", "column_computed", "constraint_expression"}
    for exception in exceptions:
        if (exception.get("issue", {}).get("code") not in allowed
                or not exception.get("reason") or not exception.get("reviewed_by")
                or exception["issue"] not in report["issues"]
                or exception["issue"].get("actual") is None
                or exception["issue"].get("expected") is None):
            raise ValueError("invalid or stale exact expression exception")
        waived.add(digest(exception["issue"]))
    issues = [issue for issue in report["issues"] if digest(issue) not in waived]
    if issues:
        raise ValueError("runtime schema/security reconciliation failed: " + json.dumps(issues[:12], sort_keys=True))
    expirations = [_receipt(value, report["owner"], now) for value in (backup, restore, freeze)]
    if backup.get("legacy_source") != legacy:
        raise ValueError("backup source snapshot mismatch")
    source = backup.get("source_identity")
    if (not isinstance(source, dict) or set(source) != set(report["identity"])
            or _physical_identity(source) is None
            or _physical_identity(source) == _physical_identity(report["identity"])):
        raise ValueError("restore must identify a separate source physical database")
    artifact_digest = backup.get("artifact_sha256")
    _require_sha(artifact_digest, "backup artifact")
    if file_digest(backup.get("artifact_path", "")) != artifact_digest:
        raise ValueError("backup artifact digest mismatch")
    source_digest = backup.get("source_reconciliation_digest")
    _require_sha(source_digest, "backup source reconciliation")
    if (restore.get("backup_receipt_digest") != digest(backup)
            or restore.get("artifact_sha256") != artifact_digest
            or restore.get("target_identity") != report["identity"]
            or restore.get("restored_from_digest") != source_digest
            or restore.get("reconciliation_digest") != report["reconciliation_digest"]
            or _time(restore["created_at"]) < _time(backup["created_at"])):
        raise ValueError("restore receipt does not reconcile backup and current target")
    _require_sha(restore.get("reconciliation_evidence_sha256"), "restore reconciliation evidence")
    if (freeze.get("state") != "frozen" or freeze.get("source_identity") != source
            or freeze.get("target_identity") != report["identity"]
            or freeze.get("source_reconciliation_digest") != source_digest
            or freeze.get("reconciliation_digest") != report["reconciliation_digest"]
            or _time(freeze["created_at"]) < _time(restore["created_at"])):
        raise ValueError("current source and target write-freeze receipt required")
    _require_sha(freeze.get("evidence_sha256"), "write-freeze evidence")
    return {"format_version": 1, "owner": report["owner"],
            "identity": report["identity"], "target_revision": report["target_revision"],
            "reconciliation_digest": report["reconciliation_digest"],
            "contract_digest": report["contract_digest"],
            "manifest_digest": digest(manifest),
            "receipt_digests": [digest(value) for value in (backup, restore, freeze)],
            "verified_at": now.isoformat(),
            "expires_at": min(*expirations, now + timedelta(hours=1)).isoformat()}


def verify_database(url, manifest, backup, restore, freeze, *, contract):
    report = inspect_database(url, contract=contract)
    return _certify(report, manifest, backup, restore, freeze, datetime.now(timezone.utc))


def _check_certificate(certificate, fresh, now):
    if not isinstance(certificate, dict) or not certificate:
        raise ValueError("missing separate verification certificate")
    if (_time(certificate.get("expires_at")) <= now
            or _time(certificate.get("verified_at")) > now
            or now - _time(certificate.get("verified_at")) > timedelta(hours=1)):
        raise ValueError("stale verification certificate")
    for key in fresh.keys() - {"verified_at", "expires_at"}:
        if certificate.get(key) != fresh[key]:
            raise ValueError("verification certificate is stale or bound to different evidence")


def adopt_database(url, manifest, backup, restore, freeze, certificate, *, contract):
    # Check required input shapes before opening a write-capable transaction.
    now = datetime.now(timezone.utc)
    for value in (backup, restore, freeze):
        _receipt(value, contract.owner, now)
    if not manifest or not certificate:
        raise ValueError("manifest and verification certificate required before adoption")
    engine = _engine(url)
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("SET LOCAL lock_timeout = '5s'")
            conn.exec_driver_sql("SET LOCAL statement_timeout = '15min'")
            # Cooperating adoption processes serialize. No mutation before all gates.
            conn.execute(text("SELECT pg_advisory_xact_lock(hashtext(:key))"),
                         {"key": contract.owner + ".database_adoption"})
            relations = _catalog(conn)["relations"]
            for relation in relations:
                if relation["kind"] in {"r", "p"}:
                    conn.exec_driver_sql("LOCK TABLE " + quoted(relation["schema"]) + "." +
                                         quoted(relation["name"]) + " IN ACCESS EXCLUSIVE MODE")
            report = _inspect(conn, contract)
            fresh = _certify(report, manifest, backup, restore, freeze, now)
            _check_certificate(certificate, fresh, now)
            audit_table = contract.owner + "_database_adoption_audit"
            history_table = contract.owner + "_legacy_alembic_" + digest(certificate)[:12]
            existing = {relation["name"] for relation in relations if relation["schema"] == "public"}
            if audit_table in existing or history_table in existing:
                raise ValueError("adoption audit/history target already exists")
            # All DDL is transactional and occurs after schema, role and receipt gates.
            conn.exec_driver_sql(f"CREATE TABLE public.{quoted(audit_table)} "
                                 "(id varchar(64) PRIMARY KEY, adopted_at timestamptz NOT NULL, evidence jsonb NOT NULL)")
            evidence = {"manifest": manifest, "backup_receipt": backup, "restore_receipt": restore,
                        "freeze_receipt": freeze, "verification": certificate,
                        "original_revisions": report["current_revisions"], "inspection": report}
            conn.execute(text(f"INSERT INTO public.{quoted(audit_table)} VALUES "
                              "(:id, :at, CAST(:evidence AS jsonb))"),
                         {"id": digest(certificate), "at": now, "evidence": json.dumps(evidence, sort_keys=True)})
            legacy_history = None
            if "alembic_version" in existing:
                conn.exec_driver_sql(f"ALTER TABLE public.alembic_version RENAME TO {quoted(history_table)}")
                legacy_history = history_table
            conn.exec_driver_sql("CREATE TABLE public.alembic_version (version_num varchar(32) NOT NULL, "
                                 f"CONSTRAINT {quoted(contract.owner + '_adopted_version_pk')} PRIMARY KEY (version_num))")
            conn.execute(text("INSERT INTO public.alembic_version VALUES (:revision)"),
                         {"revision": contract.target_revision})
            for name in (audit_table, legacy_history, "alembic_version"):
                if name:
                    for role in ("PUBLIC", *contract.runtime_roles):
                        role_sql = "PUBLIC" if role == "PUBLIC" else quoted(role)
                        conn.exec_driver_sql(f"REVOKE ALL ON public.{quoted(name)} FROM {role_sql}")
            return {"owner": contract.owner, "revision": contract.target_revision,
                    "audit_table": audit_table, "legacy_history_table": legacy_history,
                    "reconciliation_digest": report["reconciliation_digest"]}
    finally:
        engine.dispose()
