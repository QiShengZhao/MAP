"""Commerce-local exact management-history trigger contract.

Migration preflight checks trigger safety independently of runtime grants.
Release hardening owns grants; explicit adoption requires SELECT/INSERT only.
"""
from sqlalchemy import text

from MAPstore.core.audit_storage import AUDIT_TABLES

AUDIT_BODY = "BEGIN RAISE EXCEPTION 'immutable Commerce audit'; END;"
AUDIT_PRIVILEGES = ("SELECT", "INSERT")


def audit_triggers(owner, table_names):
    return {table: {table + "_immutable": {
        "enabled": "O", "type": 27, "function_name": table + "_immutable",
        "function_schema": "public", "security_definer": False,
        "function_body": AUDIT_BODY}}
        for table in AUDIT_TABLES.get(owner, ()) if table in table_names}


def audit_trigger_issues_sync(connection, owner):
    issues = []
    for table in AUDIT_TABLES.get(owner, ()):
        expected = audit_triggers(owner, (table,))[table][table + "_immutable"]
        actual = connection.execute(text("""
            SELECT t.tgenabled::text AS enabled,t.tgtype AS type,
                   p.proname AS function_name,pn.nspname AS function_schema,
                   p.prosecdef AS security_definer,p.prosrc AS function_body
            FROM pg_trigger t JOIN pg_class c ON c.oid=t.tgrelid
            JOIN pg_namespace n ON n.oid=c.relnamespace
            JOIN pg_proc p ON p.oid=t.tgfoid JOIN pg_namespace pn ON pn.oid=p.pronamespace
            WHERE n.nspname='public' AND c.relname=:table AND t.tgname=:trigger
              AND NOT t.tgisinternal
        """), {"table": table, "trigger": table + "_immutable"}).mappings().one_or_none()
        actual = dict(actual) if actual else None
        if actual:
            actual["function_body"] = actual["function_body"].strip()
        if actual != expected:
            issues.append(table + " immutable audit trigger missing or unsafe")
    return issues
