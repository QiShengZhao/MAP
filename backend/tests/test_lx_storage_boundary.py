"""3C6-3 storage-layer invariants for protected RSI resources."""

import pytest

from thor.domain.optimization_models import OptimizationCandidateRecord


async def test_protected_target_is_rejected_before_insert(db_session):
    row = OptimizationCandidateRecord(
        tenant_id="t1", job_id="j1", candidate_key="c1",
        change_type="playbook", rsi_level="L-A", target="guardrails",
        params={}, payload={}, status="generated")
    db_session.add(row)
    with pytest.raises(ValueError, match="L-X storage isolation"):
        await db_session.flush()


def test_audit_boundary_contract_is_documented():
    """Keep the boundary's public fields discoverable for migration tooling."""
    assert {"human_confirmed_by", "human_confirmed_at",
            "human_confirmed_role", "apply_audit"}.issubset(
                OptimizationCandidateRecord.__table__.columns.keys())
