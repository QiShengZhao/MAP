"""Persist auditable Order-owned after-sales decision facts."""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op


revision: str = "0206"
down_revision: Union[str, None] = "0205"
branch_labels: Union[str, Sequence[str], None] = None
depends_on = None


_TABLES = ("refund_requests", "return_requests")


def upgrade() -> None:
    bind = op.get_bind()
    for table in _TABLES:
        inspector = sa.inspect(bind)
        if not inspector.has_table(table):
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "decision_reason" not in columns:
            op.add_column(table, sa.Column("decision_reason", sa.String(1000),
                                           nullable=False, server_default=""))
        if "decision_operation_key" not in columns:
            op.add_column(table, sa.Column("decision_operation_key",
                                           sa.String(128), nullable=False,
                                           server_default=""))


def downgrade() -> None:
    bind = op.get_bind()
    for table in reversed(_TABLES):
        inspector = sa.inspect(bind)
        if not inspector.has_table(table):
            continue
        columns = {column["name"] for column in inspector.get_columns(table)}
        if "decision_operation_key" in columns:
            op.drop_column(table, "decision_operation_key")
        if "decision_reason" in columns:
            op.drop_column(table, "decision_reason")
