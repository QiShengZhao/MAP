"""Owner-scoped PostgreSQL schema safeguards.

The platform-wide ``RLS_SQL`` helper deliberately discovers every tenant table
in a database.  That is appropriate while migrating the platform authority,
but it is unsafe for a vertically split commerce database which may still
contain unrelated legacy tables.  Release tooling must name the tables it is
allowed to alter and must never discover-and-rewrite a broader schema.

This module has no ORM/domain imports.  Callers supply the already validated
owned, tenant-bearing table names from their domain registry.
"""
from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import bindparam, text


_IDENTIFIER = re.compile(r"^[a-z_][a-z0-9_]*$")


def _names(table_names: Iterable[str]) -> tuple[str, ...]:
    """Return a deterministic, SQL-identifier-safe owner table set.

    Table names originate in the static ownership registry, but validate them
    anyway because DDL identifiers cannot be safely parameter-bound.
    """
    names = tuple(sorted({str(name) for name in table_names}))
    if not names:
        raise ValueError("owner-scoped RLS requires at least one table")
    invalid = [name for name in names if not _IDENTIFIER.fullmatch(name)]
    if invalid:
        raise ValueError(f"unsafe owner table names: {invalid}")
    return names


def _quoted(name: str) -> str:
    # ``_names`` has already constrained this to simple PostgreSQL identifiers.
    return f'"{name}"'


async def apply_owner_scoped_rls(conn, table_names: Iterable[str]) -> tuple[str, ...]:
    """Install tenant RLS on precisely ``table_names`` and nothing else.

    The caller must pass only tables that both belong to its logical database
    and contain ``tenant_id``.  In particular this function never scans
    ``information_schema`` to broaden its scope, so legacy Agent/platform
    tables in the same physical database retain their policy unchanged.
    """
    names = _names(table_names)
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return ()

    for name in names:
        table = _quoted(name)
        await conn.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        await conn.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        await conn.execute(text(
            f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
        await conn.execute(text(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true') "
            "WITH CHECK (tenant_id = current_setting('app.tenant_id', true) "
            "OR current_setting('app.is_service', true) = 'true')"))
    return names


async def owner_scoped_rls_issues(conn, table_names: Iterable[str]) -> list[str]:
    """Return owner tenant tables lacking enabled, forced RLS or its policy."""
    names = _names(table_names)
    if getattr(getattr(conn, "dialect", None), "name", None) != "postgresql":
        return []

    statement = text("""
        SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
               EXISTS (
                 SELECT 1 FROM pg_policies p
                 WHERE p.schemaname = n.nspname
                   AND p.tablename = c.relname
                   AND p.policyname = 'tenant_isolation'
               ) AS has_policy
        FROM pg_class c
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relkind = 'r'
          AND c.relname IN :table_names
    """).bindparams(bindparam("table_names", expanding=True))
    result = await conn.execute(statement, {"table_names": list(names)})
    rows = {str(row[0]): row for row in result}
    missing = [name for name in names if name not in rows]
    unsafe = [name for name, row in rows.items()
              if not row[1] or not row[2] or not row[3]]
    return sorted({*missing, *unsafe})
