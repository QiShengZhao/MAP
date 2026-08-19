"""3C6-3: make L-X and human-confirmation invariants database-enforced.

The RSI engine guard remains useful for early feedback, but it cannot protect a
direct SQL client.  PostgreSQL CHECK/trigger constraints below are therefore
the authoritative boundary.  SQLite/dev keeps the equivalent ORM early-fail
guard from ``app.infra.lx_storage_guard``.
"""
from typing import Sequence, Union

from alembic import op
from sqlalchemy import inspect, text

revision: str = "0126"
down_revision: Union[str, None] = "0125"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None

_LX_VALUES = (
    "guardrails", "approval_rules", "budget_thresholds", "risk_dsl",
    "eval_gate_threshold", "level_table", "pacing_rules", "guard_metrics",
    "reward_spec",
)


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(
            "optimization_candidates"):
        return

    values = ", ".join("'%s'" % value for value in _LX_VALUES)
    op.execute(text(
        "ALTER TABLE optimization_candidates "
        "ADD CONSTRAINT ck_optimization_candidate_not_lx "
        f"CHECK (lower(btrim(target)) NOT IN ({values}))"))
    op.execute(text(
        "ALTER TABLE optimization_candidates "
        "ADD CONSTRAINT ck_optimization_candidate_human_audit "
        "CHECK (NOT applied OR ("
        "btrim(human_confirmed_by) <> '' AND "
        "btrim(human_confirmed_at) <> '' AND "
        "btrim(human_confirmed_role) <> '' AND "
        "apply_audit IS NOT NULL AND "
        "(apply_audit::jsonb->'human_confirmation'->>'confirmed_by') "
        "= human_confirmed_by AND "
        "(apply_audit::jsonb->'human_confirmation'->>'confirmed_at') "
        "= human_confirmed_at AND "
        "(apply_audit::jsonb->'human_confirmation'->>'actor_role') "
        "= human_confirmed_role AND "
        "(apply_audit::jsonb->'gate'->>'approved')::boolean = true))"))
    op.execute(text("""
        CREATE OR REPLACE FUNCTION reject_applied_audit_rewrite()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
          IF OLD.applied AND (
            NEW.human_confirmed_by IS DISTINCT FROM OLD.human_confirmed_by OR
            NEW.human_confirmed_at IS DISTINCT FROM OLD.human_confirmed_at OR
            NEW.human_confirmed_role IS DISTINCT FROM OLD.human_confirmed_role OR
            NEW.apply_audit IS DISTINCT FROM OLD.apply_audit
          ) THEN
            RAISE EXCEPTION 'human_confirmed audit chain is immutable after apply';
          END IF;
          RETURN NEW;
        END;
        $$
    """))
    op.execute(text(
        "CREATE TRIGGER optimization_candidate_audit_immutable "
        "BEFORE UPDATE ON optimization_candidates "
        "FOR EACH ROW EXECUTE FUNCTION reject_applied_audit_rewrite()"))


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name != "postgresql" or not inspect(bind).has_table(
            "optimization_candidates"):
        return
    op.execute(text(
        "DROP TRIGGER IF EXISTS optimization_candidate_audit_immutable "
        "ON optimization_candidates"))
    op.execute(text("DROP FUNCTION IF EXISTS reject_applied_audit_rewrite()"))
    op.execute(text(
        "ALTER TABLE optimization_candidates "
        "DROP CONSTRAINT IF EXISTS ck_optimization_candidate_human_audit"))
    op.execute(text(
        "ALTER TABLE optimization_candidates "
        "DROP CONSTRAINT IF EXISTS ck_optimization_candidate_not_lx"))
