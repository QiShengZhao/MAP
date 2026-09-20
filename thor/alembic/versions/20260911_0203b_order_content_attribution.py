"""Persist server-verified journal source on checkout orders."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0203b"
down_revision: Union[str, None] = "0202"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("orders"):
        return
    columns = {column["name"] for column in inspector.get_columns("orders")}
    if "marketing_content_source_id" not in columns:
        op.add_column(
            "orders",
            sa.Column("marketing_content_source_id", sa.String(128),
                      nullable=False, server_default=""),
        )
    indexes = {index["name"] for index in inspector.get_indexes("orders")}
    if "ix_orders_marketing_content_source_id" not in indexes:
        op.create_index("ix_orders_marketing_content_source_id", "orders",
                        ["marketing_content_source_id"])


def downgrade() -> None:
    bind = op.get_bind()
    inspector = sa.inspect(bind)
    if not inspector.has_table("orders"):
        return
    indexes = {index["name"] for index in inspector.get_indexes("orders")}
    if "ix_orders_marketing_content_source_id" in indexes:
        op.drop_index("ix_orders_marketing_content_source_id", table_name="orders")
    columns = {column["name"] for column in sa.inspect(bind).get_columns("orders")}
    if "marketing_content_source_id" in columns:
        op.drop_column("orders", "marketing_content_source_id")
