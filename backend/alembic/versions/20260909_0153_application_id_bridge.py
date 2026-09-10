"""0153 application_id bridge: thread application_id through AgentDef/Run/Session."""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa

revision: str = "0153"
down_revision: Union[str, None] = "0152"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def _col_exists(bind, table: str, col: str) -> bool:
    insp = sa.inspect(bind)
    if not insp.has_table(table):
        return False
    return col in {c["name"] for c in insp.get_columns(table)}


def upgrade() -> None:
    bind = op.get_bind()

    # agent_defs: add application_id, widen unique constraint
    if not _col_exists(bind, "agent_defs", "application_id"):
        op.add_column("agent_defs",
                      sa.Column("application_id", sa.String(128),
                                nullable=False, server_default=""))
    op.create_index("ix_agent_defs_application_id", "agent_defs",
                    ["application_id"], unique=False)
    # Drop old constraint (tenant_id, name) and add (tenant_id, application_id, name).
    # Constraint names vary by PG version / migration history; attempt both
    # common forms and tolerate already-absent.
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

    # runs: add application_id
    if not _col_exists(bind, "runs", "application_id"):
        op.add_column("runs",
                      sa.Column("application_id", sa.String(128),
                                nullable=False, server_default=""))
    op.create_index("ix_runs_application_id", "runs",
                    ["application_id"], unique=False)

    # sessions: add application_id
    if not _col_exists(bind, "sessions", "application_id"):
        op.add_column("sessions",
                      sa.Column("application_id", sa.String(128),
                                nullable=False, server_default=""))
    op.create_index("ix_sessions_application_id", "sessions",
                    ["application_id"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_sessions_application_id", table_name="sessions")
    op.drop_column("sessions", "application_id")

    op.drop_index("ix_runs_application_id", table_name="runs")
    op.drop_column("runs", "application_id")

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
