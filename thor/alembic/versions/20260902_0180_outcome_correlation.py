"""Persist exact DecisionOutcome -> Metric Registry correlation metadata.

No CommerceSignal is inferred.  ``source_signal_id`` remains empty unless a
trusted future producer supplies an exact ORDER authority id.
"""
from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy import inspect


revision: str = "0180"
down_revision: Union[str, None] = "0179"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


_COLUMNS = {
    "correlation_version": sa.Column(
        "correlation_version", sa.Integer(), nullable=False,
        server_default="0"),
    "metric_name": sa.Column("metric_name", sa.String(64), nullable=False,
                              server_default=""),
    "metric_version": sa.Column("metric_version", sa.Integer(), nullable=False,
                                 server_default="0"),
    "source_signal_id": sa.Column("source_signal_id", sa.String(36),
                                   nullable=False, server_default=""),
}


def upgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("decision_outcomes"):
        raise RuntimeError("decision_outcomes authority is missing")
    present = {col["name"] for col in inspect(bind).get_columns(
        "decision_outcomes")}
    with op.batch_alter_table("decision_outcomes") as batch:
        for name, column in _COLUMNS.items():
            if name not in present:
                batch.add_column(column)


def downgrade() -> None:
    bind = op.get_bind()
    if not inspect(bind).has_table("decision_outcomes"):
        return
    present = {col["name"] for col in inspect(bind).get_columns(
        "decision_outcomes")}
    with op.batch_alter_table("decision_outcomes") as batch:
        for name in reversed(tuple(_COLUMNS)):
            if name in present:
                batch.drop_column(name)
