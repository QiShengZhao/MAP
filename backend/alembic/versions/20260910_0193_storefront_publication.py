"""Versioned storefront drafts, immutable releases, previews and publication schedules."""
from alembic import op
import sqlalchemy as sa
from sqlalchemy import inspect

revision = "0193"
down_revision = "0192"
branch_labels = None
depends_on = None


def _tables(bind):
    return set(inspect(bind).get_table_names())


def _columns(bind, table):
    return {column["name"] for column in inspect(bind).get_columns(table)}


def upgrade():
    bind = op.get_bind()
    if "erp_website_pages" in _tables(bind):
        existing = _columns(bind, "erp_website_pages")
        with op.batch_alter_table("erp_website_pages") as batch:
            for name in ("storefront_draft_revision", "storefront_published_revision",
                         "storefront_release_counter"):
                if name not in existing:
                    batch.add_column(sa.Column(name, sa.Integer(), nullable=False,
                                               server_default="0"))
    tables = _tables(bind)
    if "erp_storefront_page_drafts" not in tables:
        op.create_table("erp_storefront_page_drafts",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("page_id", sa.String(36), nullable=False, index=True),
            sa.Column("revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("template", sa.String(64), nullable=False, server_default="product_grid"),
            sa.Column("modules", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("updated_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "page_id", name="uq_erp_storefront_draft_page"))
    if "erp_storefront_page_releases" not in tables:
        op.create_table("erp_storefront_page_releases",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("page_id", sa.String(36), nullable=False, index=True),
            sa.Column("release_revision", sa.Integer(), nullable=False),
            sa.Column("source_draft_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("source_release_revision", sa.Integer(), nullable=True),
            sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("template", sa.String(64), nullable=False, server_default="product_grid"),
            sa.Column("modules", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("kind", sa.String(24), nullable=False, server_default="publish"),
            sa.Column("published_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "page_id", "release_revision",
                                name="uq_erp_storefront_release_page_revision"))
        op.create_index("ix_erp_storefront_release_tenant_page",
                        "erp_storefront_page_releases", ["tenant_id", "page_id"])
    if "erp_storefront_publication_schedules" not in tables:
        op.create_table("erp_storefront_publication_schedules",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("page_id", sa.String(36), nullable=False, index=True),
            sa.Column("release_revision", sa.Integer(), nullable=False),
            sa.Column("expected_published_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("publish_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("status", sa.String(24), nullable=False, server_default="scheduled", index=True),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("executed_at", sa.DateTime(), nullable=True),
            sa.Column("conflict_reason", sa.String(255), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False))
        op.create_index("ix_erp_storefront_schedule_due",
                        "erp_storefront_publication_schedules", ["status", "publish_at"])
        op.create_index("ix_erp_storefront_schedule_tenant_page",
                        "erp_storefront_publication_schedules", ["tenant_id", "page_id"])
    if "erp_storefront_previews" not in tables:
        op.create_table("erp_storefront_previews",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("page_id", sa.String(36), nullable=False, index=True),
            sa.Column("source_revision", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("schema_version", sa.Integer(), nullable=False, server_default="1"),
            sa.Column("template", sa.String(64), nullable=False, server_default="product_grid"),
            sa.Column("modules", sa.JSON(), nullable=False, server_default="[]"),
            sa.Column("token_hash", sa.String(64), nullable=False, index=True),
            sa.Column("expires_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("revoked_at", sa.DateTime(), nullable=True),
            sa.Column("created_by", sa.String(36), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("token_hash", name="uq_erp_storefront_preview_token"))


def downgrade():
    # Releases can be live. Application rollback must preserve customer-visible history.
    raise RuntimeError("storefront publication schema is additive; roll back application images only")
