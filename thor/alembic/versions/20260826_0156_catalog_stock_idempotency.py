"""Persist Catalog stock-adjustment idempotency in the owning database."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

from thor_platform.db import RLS_SQL


revision: str = "0156"
down_revision: Union[str, None] = "0155"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _has_table() -> bool:
    return sa.inspect(op.get_bind()).has_table(
        "stock_adjustment_idempotencies")


def upgrade() -> None:
    if _has_table():
        return
    op.create_table(
        "stock_adjustment_idempotencies",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=False),
        sa.Column("request_hash", sa.String(64), nullable=False),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.UniqueConstraint(
            "tenant_id", "idempotency_key",
            name="uq_stock_adjustment_idempotency_tenant_key"),
    )
    op.create_index("ix_stock_adjustment_idempotencies_tenant_id",
                    "stock_adjustment_idempotencies", ["tenant_id"])
    op.create_index("ix_stock_adjustment_idempotencies_created_at",
                    "stock_adjustment_idempotencies", ["created_at"])
    if op.get_bind().dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if not _has_table():
        return
    inspector = sa.inspect(op.get_bind())
    indexes = {index["name"] for index in inspector.get_indexes(
        "stock_adjustment_idempotencies")}
    for name in ("ix_stock_adjustment_idempotencies_created_at",
                 "ix_stock_adjustment_idempotencies_tenant_id"):
        if name in indexes:
            op.drop_index(name, table_name="stock_adjustment_idempotencies")
    op.drop_table("stock_adjustment_idempotencies")
