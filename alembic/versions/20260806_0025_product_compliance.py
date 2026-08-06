"""add structured product compliance fields

Revision ID: 0025
Revises: 0024
Create Date: 2026-08-06
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0025"
down_revision: Union[str, None] = "0024"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("products")}
    additions = (
        ("compliance_required", sa.Boolean(), sa.false()),
        ("battery", sa.Boolean(), sa.false()),
        ("certifications", sa.JSON(), sa.text("'[]'")),
    )
    for name, type_, default in additions:
        if name not in columns:
            op.add_column(
                "products",
                sa.Column(name, type_, nullable=False, server_default=default),
            )


def downgrade() -> None:
    bind = op.get_bind()
    columns = {column["name"] for column in inspect(bind).get_columns("products")}
    for name in ("certifications", "battery", "compliance_required"):
        if name in columns:
            op.drop_column("products", name)
