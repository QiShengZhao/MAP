"""Read frozen Commerce revision DDL into metadata without executing Python.

Only literal SQLAlchemy schema constructors and supported Alembic schema
operations are accepted. Dynamic/unknown migration bodies fail closed. Archived
mixed migrations are never imported; this reads only the selected active owner
history, and never connects to a database or emits DDL.
"""
from __future__ import annotations

import ast
from pathlib import Path
import re

import sqlalchemy as sa
from sqlalchemy.dialects import postgresql
from alembic.script import ScriptDirectory

_ALLOWED = {
    "Column", "String", "Text", "Integer", "BigInteger", "SmallInteger", "Boolean",
    "Float", "Numeric", "DateTime", "Date", "Time", "JSON", "Enum", "LargeBinary",
    "ForeignKeyConstraint", "PrimaryKeyConstraint", "UniqueConstraint",
    "CheckConstraint", "Computed", "Identity", "text", "ARRAY", "UUID", "JSONB",
    "TIMESTAMP", "VARCHAR", "TEXT", "INTEGER", "BIGINT", "BOOLEAN", "DOUBLE_PRECISION",
}


def _value(node):
    if isinstance(node, ast.Call):
        function = node.func
        if (isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name)
                and function.value.id == "op" and function.attr == "f"
                and len(node.args) == 1 and not node.keywords):
            return _value(node.args[0])
        if not (isinstance(function, ast.Attribute) and isinstance(function.value, ast.Name)
                and function.value.id in {"sa", "postgresql"} and function.attr in _ALLOWED):
            raise ValueError("revision schema contains an unsupported constructor")
        namespace = sa if function.value.id == "sa" else postgresql
        return getattr(namespace, function.attr)(
            *[_value(argument) for argument in node.args],
            **{keyword.arg: _value(keyword.value) for keyword in node.keywords})
    try:
        return ast.literal_eval(node)
    except (ValueError, TypeError) as exc:
        raise ValueError("revision schema must use literal frozen DDL") from exc



def _identifier(value):
    return value.strip('"')


def _group(value):
    """Read one SQL parenthesized expression, respecting quoted strings."""
    if not value.startswith("("):
        raise ValueError("unsupported frozen SQL expression")
    depth, in_string, index = 0, False, 0
    while index < len(value):
        char = value[index]
        if char == "'":
            if in_string and index + 1 < len(value) and value[index + 1] == "'":
                index += 2
                continue
            in_string = not in_string
        if not in_string:
            depth += (char == "(") - (char == ")")
            if depth == 0:
                return value[1:index], value[index + 1:].strip()
        index += 1
    raise ValueError("unbalanced frozen SQL expression")


def _schema_sql(metadata, sql):
    """Interpret supported literal DDL as expectations; never execute it."""
    sql = sql.strip().rstrip(";")
    name = r'("[a-z_][a-z0-9_]*"|[a-z_][a-z0-9_]*)'
    match = re.fullmatch(r"ALTER TABLE " + name + r" (ENABLE|FORCE) ROW LEVEL SECURITY", sql, re.I)
    if match:
        table = _identifier(match[1])
        if table not in metadata.tables:
            raise ValueError("unknown RLS table in frozen SQL")
        metadata.info.setdefault("rls", {}).setdefault(table, set()).add(match[2].upper())
        return
    match = re.match(r"CREATE POLICY " + name + r" ON " + name +
                     r"(?: FOR (ALL|SELECT|INSERT|UPDATE|DELETE))? USING\s*", sql, re.I)
    if match:
        policy, table, command = _identifier(match[1]), _identifier(match[2]), match[3] or "ALL"
        if table not in metadata.tables:
            raise ValueError("unknown policy table in frozen SQL")
        using, tail = _group(sql[match.end():])
        check = None
        if tail.upper().startswith("WITH CHECK"):
            check, tail = _group(tail[len("WITH CHECK"):].strip())
        if tail:
            raise ValueError("unsupported frozen policy qualifiers")
        metadata.info.setdefault("policies", {}).setdefault(table, {})[policy] = {
            "permissive": True, "roles": ["public"], "command": command.upper(),
            "using": using, "check": check}
        return
    match = re.fullmatch(r"CREATE EXTENSION(?: IF NOT EXISTS)? " + name, sql, re.I)
    if match:
        metadata.info.setdefault("extensions", []).append(_identifier(match[1]))
        return
    match = re.fullmatch(r"ALTER TABLE products ADD COLUMN search_vector tsvector\s+"
                         r"GENERATED ALWAYS AS\s*(\(.*\))\s*STORED", sql, re.I | re.S)
    if match:
        expression, tail = _group(match[1])
        if tail:
            raise ValueError("unsupported frozen generated column")
        metadata.tables["products"].append_column(sa.Column(
            "search_vector", postgresql.TSVECTOR(), sa.Computed(expression, persisted=True)))
        return
    match = re.fullmatch(r"CREATE INDEX " + name + r" ON " + name +
                         r" USING gin\s*\(\s*" + name + r"(?:\s+" + name + r")?\s*\)", sql, re.I)
    if match:
        index, table, column = (_identifier(match[number]) for number in (1, 2, 3))
        operator = _identifier(match[4]) if match[4] else None
        sa.Index(index, metadata.tables[table].c[column], postgresql_using="gin",
                 postgresql_ops={column: operator} if operator else {})
        return
    match = re.fullmatch(r"CREATE(?: OR REPLACE)? FUNCTION " + name +
                         r"\(\) RETURNS trigger LANGUAGE plpgsql AS \$\$(.*?)\$\$", sql, re.I | re.S)
    if match:
        metadata.info.setdefault("functions", {})[_identifier(match[1])] = match[2].strip()
        return
    match = re.fullmatch(r"CREATE TRIGGER " + name +
                         r" BEFORE (?:UPDATE OR DELETE|DELETE OR UPDATE) ON " + name +
                         r" FOR EACH ROW EXECUTE FUNCTION " + name + r"\(\)", sql, re.I)
    if match:
        trigger, table, function = (_identifier(match[number]) for number in (1, 2, 3))
        body = metadata.info.get("functions", {}).get(function)
        if table not in metadata.tables or body is None:
            raise ValueError("unknown frozen trigger target/function")
        metadata.info.setdefault("triggers", {}).setdefault(table, {})[trigger] = {
            "enabled": "O", "type": 27, "function_name": function, "function_schema": "public",
            "security_definer": False, "function_body": body}
        return
    raise ValueError("unsupported historical owner SQL; an exact validator is required")


def revision_metadata(config, revision):
    scripts = ScriptDirectory.from_config(config)
    current = scripts.get_revision(revision)
    if current is None:
        raise ValueError("unknown owner revision")
    chain = []
    while current is not None:
        chain.append(current)
        if current.down_revision is not None and not isinstance(current.down_revision, str):
            raise ValueError("branched revision schema requires an explicit reconciliation implementation")
        current = scripts.get_revision(current.down_revision) if current.down_revision else None
    metadata = sa.MetaData()
    sql = []
    for entry in reversed(chain):
        tree = ast.parse(Path(entry.path).read_text())
        function = next((node for node in tree.body
                         if isinstance(node, ast.FunctionDef) and node.name == "upgrade"), None)
        if function is None:
            raise ValueError("revision has no explicit upgrade")
        for node in function.body:
            if isinstance(node, ast.Pass) or isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
                continue
            if not (isinstance(node, ast.Expr) and isinstance(node.value, ast.Call)
                    and isinstance(node.value.func, ast.Attribute)
                    and isinstance(node.value.func.value, ast.Name)
                    and node.value.func.value.id == "op"):
                raise ValueError("dynamic revision cannot be verified as a frozen schema snapshot")
            call = node.value
            args = [_value(argument) for argument in call.args]
            kwargs = {keyword.arg: _value(keyword.value) for keyword in call.keywords}
            operation = call.func.attr
            if operation == "create_table":
                sa.Table(args[0], metadata, *args[1:], **kwargs)
            elif operation == "create_index":
                name, table, columns = args[:3]
                expressions = [metadata.tables[table].c[column] if isinstance(column, str) else column
                               for column in columns]
                sa.Index(name, *expressions, **kwargs)
            elif operation == "add_column":
                metadata.tables[args[0]].append_column(args[1])
            elif operation == "execute" and len(args) == 1 and isinstance(args[0], str):
                _schema_sql(metadata, args[0])
                sql.append(args[0])
            else:
                raise ValueError("unsupported historical owner DDL operation: " + operation)
    metadata.info["revision"] = revision
    metadata.info["revision_sql"] = tuple(sql)
    return metadata
