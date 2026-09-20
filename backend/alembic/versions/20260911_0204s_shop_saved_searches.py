"""Persist authenticated buyer saved searches in the Catalog database."""

from alembic import op
import sqlalchemy as sa


revision = "0204s"
down_revision = ("0203", "0203b")
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if "shop_saved_searches" in inspector.get_table_names():
        return
    op.create_table(
        "shop_saved_searches",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("user_id", sa.String(36), nullable=False),
        sa.Column("query", sa.String(300), nullable=False, server_default=""),
        sa.Column("search", sa.Text(), nullable=False, server_default=""),
        sa.Column("search_key", sa.String(512), nullable=False, server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False),
        sa.Column("updated_at", sa.DateTime(), nullable=False),
        sa.UniqueConstraint("tenant_id", "user_id", "search_key",
                            name="uq_shop_saved_search_user_key"),
    )
    op.create_index("ix_shop_saved_search_user_updated", "shop_saved_searches",
                    ["tenant_id", "user_id", "updated_at", "id"])
    op.create_index("ix_shop_saved_searches_tenant_id", "shop_saved_searches",
                    ["tenant_id"])
    op.create_index("ix_shop_saved_searches_user_id", "shop_saved_searches",
                    ["user_id"])
    if bind.dialect.name == "postgresql":
        bind.execute(sa.text("ALTER TABLE shop_saved_searches ENABLE ROW LEVEL SECURITY"))
        bind.execute(sa.text("ALTER TABLE shop_saved_searches FORCE ROW LEVEL SECURITY"))
        bind.execute(sa.text("DROP POLICY IF EXISTS tenant_isolation ON shop_saved_searches"))
        bind.execute(sa.text(
            "CREATE POLICY tenant_isolation ON shop_saved_searches USING "
            "(tenant_id = current_setting('app.tenant_id', true) OR "
            "current_setting('app.is_service', true) = 'true') WITH CHECK "
            "(tenant_id = current_setting('app.tenant_id', true) OR "
            "current_setting('app.is_service', true) = 'true')"))


def downgrade():
    op.drop_index("ix_shop_saved_searches_user_id", table_name="shop_saved_searches")
    op.drop_index("ix_shop_saved_searches_tenant_id", table_name="shop_saved_searches")
    op.drop_index("ix_shop_saved_search_user_updated", table_name="shop_saved_searches")
    op.drop_table("shop_saved_searches")
