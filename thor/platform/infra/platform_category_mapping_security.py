"""Dedicated PostgreSQL policy for platform-owned category mappings."""

from sqlalchemy import inspect, text


TABLE = "platform_category_mappings"
RUNTIME_ROLE = "catalog_runtime"
WRITER_ROLE = "catalog_platform_mapping_runtime"


def apply_platform_category_mapping_security(bind) -> None:
    """Keep mapping writes behind a role, never an application-settable GUC."""
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(TABLE):
        return
    bind.execute(text(f'ALTER TABLE "{TABLE}" ENABLE ROW LEVEL SECURITY'))
    bind.execute(text(f'ALTER TABLE "{TABLE}" FORCE ROW LEVEL SECURITY'))
    for policy in ("tenant_isolation", "platform_mapping_read", "platform_mapping_write"):
        bind.execute(text(f'DROP POLICY IF EXISTS {policy} ON "{TABLE}"'))
    tenant_match = "tenant_id = current_setting('app.tenant_id', true)"
    bind.execute(text(
        f"CREATE POLICY platform_mapping_read ON \"{TABLE}\" FOR SELECT USING "
        f"(current_user IN ('{RUNTIME_ROLE}', '{WRITER_ROLE}') AND {tenant_match})"))
    bind.execute(text(
        f"CREATE POLICY platform_mapping_write ON \"{TABLE}\" FOR ALL USING "
        f"(current_user = '{WRITER_ROLE}' AND {tenant_match}) "
        f"WITH CHECK (current_user = '{WRITER_ROLE}' AND {tenant_match})"))


def harden_platform_category_mapping_grants(bind) -> None:
    """Undo broad runtime grants if the deployment roles are present."""
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(TABLE):
        return
    roles = set(bind.execute(text("SELECT rolname FROM pg_roles WHERE rolname IN "
                                  "('catalog_runtime', 'catalog_platform_mapping_runtime')"))
                .scalars())
    if RUNTIME_ROLE in roles:
        bind.execute(text(f'REVOKE INSERT, UPDATE, DELETE ON "{TABLE}" FROM "{RUNTIME_ROLE}"'))
        bind.execute(text(f'GRANT SELECT ON "{TABLE}" TO "{RUNTIME_ROLE}"'))
    if WRITER_ROLE in roles:
        bind.execute(text(f'GRANT USAGE ON SCHEMA public TO "{WRITER_ROLE}"'))
        bind.execute(text(
            f'GRANT SELECT, INSERT, UPDATE, DELETE ON "{TABLE}" TO "{WRITER_ROLE}"'))


def platform_category_mapping_security_issues(bind) -> list[str]:
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(TABLE):
        return []
    row = bind.execute(text("""
        SELECT c.relrowsecurity, c.relforcerowsecurity,
               EXISTS (SELECT 1 FROM pg_policies p
                       WHERE p.schemaname = n.nspname AND p.tablename = c.relname
                         AND p.policyname = 'platform_mapping_read'),
               EXISTS (SELECT 1 FROM pg_policies p
                       WHERE p.schemaname = n.nspname AND p.tablename = c.relname
                         AND p.policyname = 'platform_mapping_write')
        FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = current_schema() AND c.relname = :table
    """), {"table": TABLE}).one_or_none()
    if row is None or not all(row):
        return [f"{TABLE}.platform_mapping_policy missing"]
    return []
