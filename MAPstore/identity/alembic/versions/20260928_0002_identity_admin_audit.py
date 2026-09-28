"""Identity-owned atomic Commerce administration audit."""
from alembic import op
import sqlalchemy as sa


revision = "commerce_identity_0002"
down_revision = "commerce_identity_0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "identity_admin_audit",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("actor_user_id", sa.String(36), nullable=False),
        sa.Column("actor_tenant_id", sa.String(36), nullable=False),
        sa.Column("action", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(36), nullable=False),
        sa.Column("details", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_identity_admin_audit_actor_created", "identity_admin_audit",
                    ["actor_user_id", "created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(
            "CREATE FUNCTION identity_admin_audit_immutable() RETURNS trigger "
            "LANGUAGE plpgsql AS $$ BEGIN "
            "RAISE EXCEPTION 'immutable Commerce identity audit'; END; $$"
        )
        # Statement scope rejects even zero-row mutations; TRUNCATE cannot use
        # a row trigger. The runtime role must not own the table/function.
        op.execute(
            "CREATE TRIGGER identity_admin_audit_immutable "
            "BEFORE UPDATE OR DELETE OR TRUNCATE ON identity_admin_audit "
            "FOR EACH STATEMENT EXECUTE FUNCTION identity_admin_audit_immutable()"
        )
        op.execute("ALTER TABLE identity_admin_audit ENABLE ALWAYS TRIGGER identity_admin_audit_immutable")
        # Bootstrap owns role creation. New tables may inherit broad default
        # privileges, so narrow this table explicitly without granting ownership.
        op.execute(
            "DO $$ BEGIN "
            "IF EXISTS (SELECT 1 FROM pg_catalog.pg_roles "
            "WHERE rolname = 'commerce_identity_runtime') THEN "
            "REVOKE UPDATE, DELETE, TRUNCATE, REFERENCES, TRIGGER "
            "ON TABLE identity_admin_audit FROM commerce_identity_runtime; "
            "GRANT SELECT, INSERT ON TABLE identity_admin_audit TO commerce_identity_runtime; "
            "END IF; END; $$"
        )


def downgrade() -> None:
    raise RuntimeError("Identity audit rollback would discard history; restore a verified backup")
