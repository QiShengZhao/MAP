"""Storage-level L-X guard for optimization writes (3C6-3).

The PostgreSQL migration adds the authoritative CHECK/trigger constraints.  This
ORM listener is an early, dialect-independent failure for local SQLite/dev
and keeps the same invariant visible before a transaction reaches the driver.
It is intentionally outside ``domain/optimization_models.py`` so the model
contract remains owned by the OptimizationJob workstream.
"""
from __future__ import annotations

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from thor.domain.optimization_models import OptimizationCandidateRecord

LX_TARGETS = frozenset({
    "guardrails", "approval_rules", "budget_thresholds", "risk_dsl",
    "eval_gate_threshold", "level_table", "pacing_rules", "guard_metrics",
    "reward_spec",
})


def assert_candidate_storage_safe(row: OptimizationCandidateRecord) -> None:
    target = str(row.target or "").strip().lower()
    if target in LX_TARGETS:
        raise ValueError(
            "L-X storage isolation: protected optimization target "
            f"{row.target!r} cannot be persisted")
    if not row.applied:
        return
    fields = (row.human_confirmed_by, row.human_confirmed_at,
              row.human_confirmed_role)
    audit = row.apply_audit if isinstance(row.apply_audit, dict) else {}
    confirmation = audit.get("human_confirmation")
    gate = audit.get("gate")
    if (not all(str(value or "").strip() for value in fields)
            or not isinstance(confirmation, dict)
            or not isinstance(gate, dict) or not gate.get("approved")):
        raise ValueError(
            "human_confirmed audit chain is required for an applied "
            "optimization candidate")
    if (confirmation.get("confirmed_by") != row.human_confirmed_by
            or confirmation.get("confirmed_at") != row.human_confirmed_at
            or confirmation.get("actor_role") != row.human_confirmed_role):
        raise ValueError(
            "human_confirmed audit columns must match apply_audit")


def _before_flush(session: Session, *_args) -> None:
    rows = [obj for obj in session.new.union(session.dirty)
            if isinstance(obj, OptimizationCandidateRecord)]
    for row in rows:
        assert_candidate_storage_safe(row)
        state = inspect(row)
        if state.persistent and row.applied:
            for field in ("human_confirmed_by", "human_confirmed_at",
                          "human_confirmed_role", "apply_audit"):
                if state.attrs[field].history.has_changes():
                    raise ValueError(
                        "human_confirmed audit chain is immutable after apply")


event.listen(Session, "before_flush", _before_flush)
