"""Owner-scoped PostgreSQL RLS for Commerce schema releases.

Only the explicitly supplied, validated Commerce table names may be altered.
The historical Thor split tool keeps its own implementation until retired.
"""
from __future__ import annotations

import re
from collections.abc import Iterable, Mapping

from sqlalchemy import bindparam, text


_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")
_TENANT_EXPRESSION = (
    "tenant_id = current_setting('app.tenant_id', true) "
    "OR current_setting('app.is_service', true) = 'true'"
)


async def runtime_role_issues(conn, role_names: Iterable[str]) -> list[str]:
    """Check explicit runtime identities, including roles with no table grants."""
    names = _names(role_names)
    if conn.dialect.name != "postgresql":
        return []
    result = await conn.execute(text(
        "SELECT rolname, rolsuper, rolbypassrls FROM pg_roles WHERE rolname IN :names"
    ).bindparams(bindparam("names", expanding=True)), {"names": list(names)})
    roles = {row[0]: row for row in result}
    return [f"missing runtime role {name}" if name not in roles
            else f"runtime role {name} has elevated superuser/BYPASSRLS flags"
            for name in names if name not in roles or roles[name][1] or roles[name][2]]


async def _expected_policy_expression(conn, expression, columns: Mapping[str, str]):
    """Deparse trusted frozen SQL, never plan an installed/untrusted policy.

    A typed built-in record source supplies column types without referring to
    the real table. EXPLAIN on that table could otherwise evaluate malicious
    IMMUTABLE functions in its RLS policy, even without ANALYZE.
    """
    if expression is None:
        return None
    # Ignore literals when identifying the columns of the trusted expression.
    identifiers = set(re.findall(r"\b[a-z_][a-z0-9_]*\b", re.sub(
        r"'(?:[^']|'')*'", "", expression)))
    declarations = []
    for name, datatype in columns.items():
        if name in identifiers:
            _names((name,))
            declarations.append(f'{_quoted(name)} {datatype}')
    if not declarations:
        declarations.append('"unused" boolean')
    key = (expression, tuple(declarations))
    cache = conn.info.setdefault("commerce_policy_expression_cache", {})
    if key not in cache:
        result = await conn.exec_driver_sql(
            "EXPLAIN (VERBOSE, FORMAT JSON, COSTS OFF) SELECT (" + expression + ") "
            "FROM pg_catalog.jsonb_to_record('{}'::jsonb) AS expected_policy("
            + ", ".join(declarations) + ")")
        value = result.scalar_one()[0]["Plan"]["Output"][0]
        # Planning folds a literal name ARRAY in IN/ANY into a name[] constant;
        # pg_get_expr retains ARRAY. Expand only this trusted, identifier-only
        # constant; do not normalize arbitrary actual SQL, grouping or literals.
        value = re.sub(
            r"'\{([a-z_][a-z0-9_]*(?:,[a-z_][a-z0-9_]*)*)\}'::name\[\]",
            lambda match: "ARRAY[" + ", ".join(
                f"'{name}'::name" for name in match[1].split(",")) + "]", value)
        cache[key] = value
    return cache[key]


def _names(table_names: Iterable[str]) -> tuple[str, ...]:
    names = tuple(sorted({str(name) for name in table_names}))
    if not names:
        raise ValueError("owner-scoped RLS requires at least one table")
    invalid = [name for name in names if not _IDENTIFIER.fullmatch(name)]
    if invalid:
        raise ValueError(f"unsafe owner table names: {invalid}")
    return names


def _quoted(name: str) -> str:
    return f'"{name}"'


async def apply_owner_scoped_rls(conn, table_names: Iterable[str]) -> tuple[str, ...]:
    """Install tenant RLS on exactly the caller-selected owner tables."""
    names = _names(table_names)
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return ()
    for name in names:
        table = _quoted(name)
        await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        await conn.execute(text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
        await conn.execute(text(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true') "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true')"))
    return names


async def owner_scoped_rls_issues(
        conn, table_names: Iterable[str], *, expected_policies: Mapping | None = None,
        expected_columns: Mapping | None = None, allow_missing_tables: bool = False,
) -> list[str]:
    """Compare the complete RLS contract, not merely a tenant policy name.

    Expectations and column SQL types must come from trusted frozen metadata.
    The default is the ordinary varchar tenant contract. Missing tables may be
    allowed only by an additive apply preflight; existing tables never receive
    that exception, including ones with missing/extra/restrictive policies.
    """
    names = _names(table_names)
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return []
    statement = text("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind IN ('r', 'p')
          AND c.relname IN :table_names
    """).bindparams(bindparam("table_names", expanding=True))
    result = await conn.execute(statement, {"table_names": list(names)})
    rows = {str(row[0]): row for row in result}
    result = await conn.execute(text("""
        SELECT tablename, policyname, permissive, roles, cmd, qual, with_check
        FROM pg_policies WHERE schemaname = 'public' AND tablename IN :names
    """).bindparams(bindparam("names", expanding=True)), {"names": list(names)})
    actual = {name: {} for name in names}
    for row in result:
        actual[row[0]][row[1]] = {
            "permissive": row[2] == "PERMISSIVE", "roles": sorted(row[3]),
            "command": row[4], "using": row[5], "check": row[6],
        }
    if expected_policies is None:
        expected_policies = {name: {"tenant_isolation": {
            "permissive": True, "roles": ["public"], "command": "ALL",
            "using": _TENANT_EXPRESSION, "check": _TENANT_EXPRESSION,
        }} for name in names}
    if set(expected_policies) != set(names):
        raise ValueError("complete owner policy expectations required")
    issues = []
    for name in names:
        if name not in rows:
            if not allow_missing_tables:
                issues.append(f"{name}: missing RLS table")
            continue
        policies = expected_policies[name]
        if tuple(bool(value) for value in rows[name][1:]) != (bool(policies), bool(policies)):
            issues.append(f"{name}: RLS enable/force flags differ from frozen contract")
        if set(actual[name]) != set(policies):
            issues.append(f"{name}: policy set differs from frozen contract "
                          f"(expected {sorted(policies)}, actual {sorted(actual[name])})")
            continue
        columns = (expected_columns[name] if expected_columns is not None
                   else {"tenant_id": "character varying"})
        for policy_name, spec in policies.items():
            expected = dict(spec, roles=sorted(spec["roles"]))
            for field in ("using", "check"):
                expected[field] = await _expected_policy_expression(conn, spec[field], columns)
            if actual[name][policy_name] != expected:
                fields = [field for field in expected
                          if actual[name][policy_name].get(field) != expected[field]]
                issues.append(f"{name}.{policy_name}: policy definition differs "
                              f"from frozen contract ({', '.join(fields)})")
    return sorted(set(issues))
