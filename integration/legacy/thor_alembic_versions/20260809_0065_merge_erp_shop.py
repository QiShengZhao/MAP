"""Merge concurrent ERP and shop migration branches.

Revision ID: 0065_merge_erp_shop
Revises: 0064, 0064_erp_due_date
Create Date: 2026-08-09
"""
from typing import Sequence, Union


revision: str = "0065_merge_erp_shop"
down_revision: Union[str, tuple[str, str], None] = (
    "0064", "0064_erp_due_date")
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    pass


def downgrade() -> None:
    pass
