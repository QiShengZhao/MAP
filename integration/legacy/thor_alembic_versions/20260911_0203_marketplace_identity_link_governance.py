"""Add explicit evidence and optimistic concurrency to Offer identity links."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect, text

from MAPstore.backend.domain.catalog_models import MarketplaceIdentityLinkAudit

revision = "0203"
down_revision = "0202"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    columns = {item["name"] for item in inspect(bind).get_columns("marketplace_offers")}
    if "match_basis" not in columns:
        op.add_column("marketplace_offers", sa.Column("match_basis", sa.String(24), nullable=False, server_default=""))
    if "match_evidence" not in columns:
        op.add_column("marketplace_offers", sa.Column("match_evidence", sa.JSON(), nullable=False, server_default=text("'{}'")))
    if "version" not in columns:
        op.add_column("marketplace_offers", sa.Column("version", sa.Integer(), nullable=False, server_default="1"))
    for name in ("match_basis", "match_evidence", "version"):
        op.alter_column("marketplace_offers", name, server_default=None)
    MarketplaceIdentityLinkAudit.__table__.create(bind, checkfirst=True)
    if bind.dialect.name == "postgresql":
        table = MarketplaceIdentityLinkAudit.__tablename__
        bind.execute(text(f"ALTER TABLE {table} ENABLE ROW LEVEL SECURITY"))
        bind.execute(text(f"ALTER TABLE {table} FORCE ROW LEVEL SECURITY"))
        bind.execute(text(f"DROP POLICY IF EXISTS tenant_isolation ON {table}"))
        bind.execute(text(
            f"CREATE POLICY tenant_isolation ON {table} USING "
            "(tenant_id = current_setting('app.tenant_id', true) OR "
            "current_setting('app.is_service', true) = 'true')"))
        bind.execute(text("""
            CREATE OR REPLACE FUNCTION marketplace_identity_link_audit_immutable()
            RETURNS trigger LANGUAGE plpgsql AS $$
            BEGIN
                RAISE EXCEPTION 'marketplace identity link audit history is immutable';
            END;
            $$
        """))
        bind.execute(text("DROP TRIGGER IF EXISTS trg_marketplace_identity_link_audit_immutable ON marketplace_identity_link_audits"))
        bind.execute(text("""
            CREATE TRIGGER trg_marketplace_identity_link_audit_immutable
            BEFORE UPDATE OR DELETE ON marketplace_identity_link_audits
            FOR EACH ROW EXECUTE FUNCTION marketplace_identity_link_audit_immutable()
        """))


def downgrade():
    raise RuntimeError("Identity-link audit and versioning are concurrency safety boundaries; roll back application code only")
