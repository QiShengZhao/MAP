"""Database guarantees for immutable owner-local management history."""
from sqlalchemy import text


AUDIT_TABLES = {"catalog": ("seller_shop_events", "catalog_management_audits"),
                "order": ("order_management_audits",)}


async def harden_audit_grants(connection, owner: str) -> None:
    role = f"{owner}_runtime"
    for table in AUDIT_TABLES.get(owner, ()):
        await connection.execute(text(f'REVOKE UPDATE, DELETE, TRUNCATE ON "{table}" FROM "{role}"'))
        await connection.execute(text(f'GRANT SELECT, INSERT ON "{table}" TO "{role}"'))


async def audit_storage_issues(connection, owner: str) -> list[str]:
    if connection.dialect.name != "postgresql":
        return []
    issues = []
    for table in AUDIT_TABLES.get(owner, ()):
        trigger = f"{table}_immutable"
        row = (await connection.execute(text("""
            SELECT t.tgenabled::text, p.prosecdef, t.tgtype,
                   p.proname, pn.nspname, p.prosrc
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace JOIN pg_proc p ON p.oid=t.tgfoid
            JOIN pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname='public' AND c.relname=:table AND t.tgname=:trigger
        """), {"table":table, "trigger":trigger})).one_or_none()
        if (row is None or tuple(row[:5]) != ("O", False, 27, trigger, "public")
                or row[5].strip() != "BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END;"):
            issues.append(f"{table} immutable audit trigger missing or unsafe")
        unsafe = await connection.scalar(text("""
            SELECT has_table_privilege(:role, :table, 'UPDATE')
                OR has_table_privilege(:role, :table, 'DELETE')
                OR has_table_privilege(:role, :table, 'TRUNCATE')
        """), {"role":f"{owner}_runtime", "table":table})
        if unsafe:
            issues.append(f"{table} runtime audit mutation privilege present")
        if not await connection.scalar(text("""
            SELECT has_table_privilege(:role, :table, 'SELECT')
                AND has_table_privilege(:role, :table, 'INSERT')
        """), {"role":f"{owner}_runtime", "table":table}):
            issues.append(f"{table} runtime audit read/append privilege missing")
    return issues
