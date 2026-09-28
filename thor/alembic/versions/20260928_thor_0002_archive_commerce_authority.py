"""Retire Thor's Commerce authority without deleting legacy business data.

Existing deployments must copy and reconcile Commerce Identity (including
tenant commerce kinds) before applying this revision. The migration role
retains the archives for review and the Commerce-owned shop migration tool;
runtime roles receive no archive access. No automatic downgrade restores an
old authority after Commerce has begun accepting writes.
"""
from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "thor_0002"
down_revision = "thor_0001"
branch_labels = None
depends_on = None


_REVOKE_ARCHIVE_ACCESS = """
DO $$
DECLARE
  recipient text;
  archive record;
  columns_sql text;
BEGIN
  -- Include grants copied with the moved table, global default privileges,
  -- column ACLs and PUBLIC. Identifiers always originate in pg_catalog.
  FOR recipient IN
    SELECT quote_ident(r.rolname) FROM pg_roles r
    WHERE r.rolname <> current_user AND r.oid IN (
      SELECT a.grantee FROM pg_namespace n
      CROSS JOIN LATERAL aclexplode(n.nspacl) a
      WHERE n.nspname = 'legacy_commerce'
      UNION
      SELECT a.grantee FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      CROSS JOIN LATERAL aclexplode(c.relacl) a
      WHERE n.nspname = 'legacy_commerce'
      UNION
      SELECT a.grantee FROM pg_attribute attr
      JOIN pg_class c ON c.oid = attr.attrelid
      JOIN pg_namespace n ON n.oid = c.relnamespace
      CROSS JOIN LATERAL aclexplode(attr.attacl) a
      WHERE n.nspname = 'legacy_commerce'
    )
    UNION ALL SELECT 'PUBLIC'
  LOOP
    EXECUTE format('REVOKE ALL ON SCHEMA legacy_commerce FROM %s CASCADE', recipient);
    EXECUTE format('REVOKE ALL ON ALL TABLES IN SCHEMA legacy_commerce FROM %s CASCADE', recipient);
    EXECUTE format('REVOKE ALL ON ALL SEQUENCES IN SCHEMA legacy_commerce FROM %s CASCADE', recipient);
    FOR archive IN
      SELECT c.oid, c.relname FROM pg_class c
      JOIN pg_namespace n ON n.oid = c.relnamespace
      WHERE n.nspname = 'legacy_commerce' AND c.relkind IN ('r', 'p')
    LOOP
      SELECT string_agg(quote_ident(attname), ', ' ORDER BY attnum)
      INTO columns_sql FROM pg_attribute
      WHERE attrelid = archive.oid AND attnum > 0
        AND NOT attisdropped AND attacl IS NOT NULL;
      IF columns_sql IS NOT NULL THEN
        EXECUTE format('REVOKE ALL (%s) ON TABLE legacy_commerce.%I FROM %s CASCADE',
                       columns_sql, archive.relname, recipient);
      END IF;
    END LOOP;
  END LOOP;
END $$;
"""


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql":
        raise RuntimeError("Commerce authority archives require PostgreSQL")
    if not bind.in_transaction():
        raise RuntimeError("Commerce authority archives require a transaction")
    inspector = sa.inspect(bind)
    if inspector.has_schema("legacy_commerce"):
        raise RuntimeError("Commerce archive schema conflict; refusing to overwrite legacy_commerce")
    if not {"tenants", "seller_shops"} <= set(inspector.get_table_names(schema="public")):
        raise RuntimeError("Commerce authority archive requires the thor_0001 source tables")
    if "commerce_kind" not in {column["name"] for column in inspector.get_columns("tenants", schema="public")}:
        raise RuntimeError("Commerce authority archive requires the thor_0001 tenant classification")
    # An application inheriting the archive owner's role could bypass every
    # object REVOKE. Refuse that role configuration without mutating it.
    inherited_owner = bind.execute(sa.text("""
        SELECT rolname FROM pg_roles
        WHERE rolname <> current_user AND NOT rolsuper
          AND pg_has_role(oid, current_user, 'MEMBER')
        ORDER BY rolname
    """)).scalars().all()
    if inherited_owner:
        raise RuntimeError("Archive owner is inherited by other roles; use an isolated migration role")

    op.execute("LOCK TABLE public.tenants, public.seller_shops IN ACCESS EXCLUSIVE MODE")
    op.execute("CREATE SCHEMA legacy_commerce AUTHORIZATION CURRENT_USER")
    op.create_table(
        "tenant_commerce_kinds",
        sa.Column("tenant_id", sa.String(36), primary_key=True),
        sa.Column("commerce_kind", sa.String(24), nullable=False),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        schema="legacy_commerce",
    )
    op.execute("""
        INSERT INTO legacy_commerce.tenant_commerce_kinds (tenant_id, commerce_kind)
        SELECT id, commerce_kind FROM public.tenants
    """)
    # Moving the table preserves rows, JSON, timestamps, indexes, constraints
    # and RLS. Transfer ownership so a former runtime owner cannot retain it.
    op.execute("ALTER TABLE public.seller_shops SET SCHEMA legacy_commerce")
    op.execute("ALTER TABLE legacy_commerce.seller_shops OWNER TO CURRENT_USER")
    op.execute(_REVOKE_ARCHIVE_ACCESS)
    op.drop_constraint("ck_tenants_commerce_kind", "tenants", schema="public", type_="check")
    op.drop_index("ix_tenants_commerce_kind", table_name="tenants", schema="public")
    op.drop_column("tenants", "commerce_kind", schema="public")


def downgrade() -> None:
    raise RuntimeError(
        "Refusing to restore retired Commerce authority; use a reconciled recovery plan")
