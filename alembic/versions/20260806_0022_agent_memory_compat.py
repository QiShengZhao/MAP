"""compatibility view for legacy agent memory diagnostics

Revision ID: 0022
Revises: 0021
Create Date: 2026-08-06
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import text


revision: str = "0022"
down_revision: Union[str, None] = "0021"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(text(
            "CREATE OR REPLACE VIEW agent_memory AS "
            "SELECT * FROM memory_items"
        ))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute(text("DROP VIEW IF EXISTS agent_memory"))
