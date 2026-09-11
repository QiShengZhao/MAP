"""0196 application_id bridge: thread application_id through agent tables.

Adds application_id (String(128), default '', indexed) to:
  - agent_defs  (+ widen unique constraint to tenant_id, application_id, name)
  - runs
  - sessions
  - memory_items
  - agent_decisions
  - decision_outcomes
  - agent_trajectories

application_id is the control-plane key that lets an AgentDef bind to a
registered Application.  Empty string preserves backward compatibility for
agents that are not bound to any application.

Revision 0153 was a duplicate of shop_checkout_idempotency; this migration
supersedes it with a unique id chained onto head 0195.
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0196"
down_revision: Union[str, None] = "0195"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _col_exists(bind, table: str, col: str) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(table):
        return False
    return col in {c["name"] for c in insp.get_columns(table)}


def _idx_exists(bind, table: str, index_name: str) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(table):
        return False
    return index_name in {i["name"] for i in insp.get_indexes(table)}


_SIMPLE_TABLES = [
    ("runs", "ix_runs_application_id"),
    ("sessions", "ix_sessions_application_id"),
    ("memory_items", "ix_memory_items_application_id"),
    ("agent_decisions", "ix_agent_decisions_application_id"),
    ("decision_outcomes", "ix_decision_outcomes_application_id"),
    ("agent_trajectories", "ix_agent_trajectories_application_id"),
]


def upgrade() -> None:
    bind = op.get_bind()

    # agent_defs: add application_id, widen unique constraint
    if not _col_exists(bind, "agent_defs", "application_id"):
        op.add_column("agent_defs",
                      sa.Column("application_id", sa.String(128),
                                nullable=False, server_default=""))
    if not _idx_exists(bind, "agent_defs", "ix_agent_defs_application_id"):
        op.create_index("ix_agent_defs_application_id", "agent_defs",
                        ["application_id"], unique=False)
    for old_name in ("uq_agent_defs_tenant_name",
                     "agent_defs_tenant_id_name_key"):
        try:
            op.drop_constraint(old_name, "agent_defs", type_="unique")
        except Exception:
            pass
    try:
        op.create_constraint(
            "uq_agent_defs_tenant_app_name", "agent_defs", type_="unique",
            columns=["tenant_id", "application_id", "name"])
    except Exception:
        pass

    # Simple tables: add column + index
    for table, index_name in _SIMPLE_TABLES:
        if not _col_exists(bind, table, "application_id"):
            op.add_column(table,
                          sa.Column("application_id", sa.String(128),
                                    nullable=False, server_default=""))
        if not _idx_exists(bind, table, index_name):
            op.create_index(index_name, table, ["application_id"], unique=False)


def downgrade() -> None:
    for table, index_name in _SIMPLE_TABLES:
        op.drop_index(index_name, table_name=table)
        op.drop_column(table, "application_id")

    try:
        op.drop_constraint("uq_agent_defs_tenant_app_name", "agent_defs",
                           type_="unique")
    except Exception:
        pass
    try:
        op.create_constraint(
            "uq_agent_defs_tenant_name", "agent_defs", type_="unique",
            columns=["tenant_id", "name"])
    except Exception:
        pass
    op.drop_index("ix_agent_defs_application_id", table_name="agent_defs")
    op.drop_column("agent_defs", "application_id")
