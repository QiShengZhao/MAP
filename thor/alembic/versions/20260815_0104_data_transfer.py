"""二期批次 D · D6 数据迁入迁出与店铺站点绑定。"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect, text

from thor_platform.db import RLS_SQL

revision: str = "0104"
down_revision: Union[str, None] = "0103"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table(name: str) -> bool:
    return inspect(op.get_bind()).has_table(name)


def upgrade() -> None:
    bind = op.get_bind()
    if not _has_table("data_import_batches"):
        op.create_table(
            "data_import_batches",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("shop_id", sa.String(36), nullable=False, index=True,
                      server_default=""),
            sa.Column("source", sa.String(24), nullable=False,
                      server_default="csv"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="pending", index=True),
            sa.Column("total_rows", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("succeeded_rows", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("failed_rows", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("error_report", sa.JSON(), nullable=False),
            sa.Column("result_json", sa.JSON(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if not _has_table("product_import_refs"):
        op.create_table(
            "product_import_refs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("source", sa.String(24), nullable=False),
            sa.Column("external_id", sa.String(128), nullable=False),
            sa.Column("product_id", sa.String(36), nullable=False, index=True),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "source", "external_id",
                                name="uq_product_import_refs_tenant_source_external"),
        )
    if not _has_table("data_export_jobs"):
        op.create_table(
            "data_export_jobs",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("shop_id", sa.String(36), nullable=False, index=True,
                      server_default=""),
            sa.Column("entity_type", sa.String(16), nullable=False,
                      server_default="products"),
            sa.Column("format", sa.String(8), nullable=False,
                      server_default="json"),
            sa.Column("version", sa.String(16), nullable=False,
                      server_default="v1"),
            sa.Column("status", sa.String(24), nullable=False,
                      server_default="pending", index=True),
            sa.Column("file_key", sa.String(255), nullable=False,
                      server_default=""),
            sa.Column("row_count", sa.Integer(), nullable=False,
                      server_default="0"),
            sa.Column("result_json", sa.JSON(), nullable=False),
            sa.Column("error", sa.Text(), nullable=False, server_default=""),
            sa.Column("created_at", sa.DateTime(), nullable=False, index=True),
            sa.Column("updated_at", sa.DateTime(), nullable=False),
        )
    if not _has_table("shop_site_bindings"):
        op.create_table(
            "shop_site_bindings",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("tenant_id", sa.String(36), nullable=False, index=True),
            sa.Column("shop_id", sa.String(36), nullable=False, index=True),
            sa.Column("site_id", sa.String(36), nullable=False, index=True),
            sa.Column("is_default", sa.Boolean(), nullable=False,
                      server_default=sa.false()),
            sa.Column("created_at", sa.DateTime(), nullable=False),
            sa.UniqueConstraint("tenant_id", "shop_id", "site_id",
                                name="uq_shop_site_bindings_shop_site"),
        )
    if bind.dialect.name == "postgresql":
        op.execute(text(RLS_SQL))


def downgrade() -> None:
    bind = op.get_bind()
    for name in ("shop_site_bindings", "data_export_jobs",
                 "product_import_refs", "data_import_batches"):
        if inspect(bind).has_table(name):
            op.drop_table(name)
