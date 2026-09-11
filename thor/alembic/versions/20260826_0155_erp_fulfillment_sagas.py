"""Add durable ERP fulfillment saga coordination state."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

from thor_platform.db import RLS_SQL


revision: str = "0155"
down_revision: Union[str, None] = "0154"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if inspect(bind).has_table("erp_fulfillment_sagas"):
        return
    op.create_table(
        "erp_fulfillment_sagas",
        sa.Column("id", sa.String(36), nullable=False),
        sa.Column("tenant_id", sa.String(36), nullable=False),
        sa.Column("batch_id", sa.String(36), nullable=False),
        sa.Column("order_id", sa.String(64), nullable=False),
        sa.Column("operation_key", sa.String(128), nullable=False),
        sa.Column("warehouse_id", sa.String(36), nullable=False,
                  server_default=""),
        sa.Column("carrier", sa.String(64), nullable=False,
                  server_default=""),
        sa.Column("tracking_no", sa.String(128), nullable=False,
                  server_default=""),
        sa.Column("items", sa.JSON(), nullable=False,
                  server_default=sa.text("'[]'")),
        sa.Column("status", sa.String(24), nullable=False,
                  server_default="pending"),
        sa.Column("stock_applied", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("order_shipment_applied", sa.Boolean(), nullable=False,
                  server_default=sa.false()),
        sa.Column("attempts", sa.Integer(), nullable=False,
                  server_default="0"),
        sa.Column("available_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("locked_at", sa.DateTime(), nullable=True),
        sa.Column("last_error", sa.Text(), nullable=False,
                  server_default=""),
        sa.Column("created_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.Column("updated_at", sa.DateTime(), nullable=False,
                  server_default=sa.text("CURRENT_TIMESTAMP")),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("operation_key",
                            name="uq_erp_fulfillment_saga_operation"),
        sa.UniqueConstraint("tenant_id", "batch_id", "order_id",
                            name="uq_erp_fulfillment_saga_order"),
    )
    op.create_index("ix_erp_fulfillment_saga_pending",
                    "erp_fulfillment_sagas", ["status", "available_at"])
    op.create_index("ix_erp_fulfillment_saga_batch",
                    "erp_fulfillment_sagas", ["tenant_id", "batch_id"])
    op.create_index("ix_erp_fulfillment_saga_tenant_id",
                    "erp_fulfillment_sagas", ["tenant_id"])
    op.create_index("ix_erp_fulfillment_saga_order_id",
                    "erp_fulfillment_sagas", ["order_id"])
    op.create_index("ix_erp_fulfillment_saga_status",
                    "erp_fulfillment_sagas", ["status"])
    op.create_index("ix_erp_fulfillment_saga_available_at",
                    "erp_fulfillment_sagas", ["available_at"])
    if bind.dialect.name == "postgresql":
        op.execute(RLS_SQL)


def downgrade() -> None:
    if inspect(op.get_bind()).has_table("erp_fulfillment_sagas"):
        op.drop_table("erp_fulfillment_sagas")
