"""Reject mutation or deletion of marketplace offer audit history."""

from alembic import op


revision = "0201"
down_revision = "0200"
branch_labels = None
depends_on = None

FUNCTION_NAME = "marketplace_offer_audit_immutable"
TRIGGER_NAME = "trg_marketplace_offer_audit_immutable"


def upgrade():
    if op.get_bind().dialect.name != "postgresql":
        return
    op.execute(f"""
        CREATE OR REPLACE FUNCTION {FUNCTION_NAME}()
        RETURNS trigger
        LANGUAGE plpgsql
        AS $$
        BEGIN
            RAISE EXCEPTION 'marketplace offer audit history is immutable';
        END;
        $$
    """)
    op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON marketplace_offer_audits")
    op.execute(f"""
        CREATE TRIGGER {TRIGGER_NAME}
        BEFORE UPDATE OR DELETE ON marketplace_offer_audits
        FOR EACH ROW EXECUTE FUNCTION {FUNCTION_NAME}();
    """)


def downgrade():
    if op.get_bind().dialect.name == "postgresql":
        op.execute(f"DROP TRIGGER IF EXISTS {TRIGGER_NAME} ON marketplace_offer_audits")
        op.execute(f"DROP FUNCTION IF EXISTS {FUNCTION_NAME}()")
