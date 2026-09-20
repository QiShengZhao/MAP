"""shop round4: shop images table

Revision ID: 0013
Revises: 0012
Create Date: 2026-08-04
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect

revision: str = "0013"
down_revision: Union[str, None] = "0012"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    tables = inspect(bind).get_table_names()

    if "shop_images" not in tables:
        op.create_table(
            "shop_images",
            sa.Column("id", sa.String(36), primary_key=True),
            sa.Column("mime", sa.String(64), nullable=False,
                      server_default="image/png"),
            sa.Column("size", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("data", sa.LargeBinary(), nullable=False),
            sa.Column("created_at", sa.DateTime(), nullable=False,
                      server_default=sa.func.now()),
        )


def downgrade() -> None:
    op.drop_table("shop_images")
