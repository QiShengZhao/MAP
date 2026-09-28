"""Commerce integration cases retained after Thor owner-test migration."""
import pytest
from pathlib import Path
from thor.engine.contracts import ContractError
from thor.engine.rsi.code_optimizer import (
    ToolCallFact,
    build_composite_proposal,
    find_repeated_from_fact_source,
    find_repeated_tool_sequences,
    register_composite_tool,
)
from thor.engine.rsi.code_path import ToolCodeChange
from thor.engine.rsi.guard import RSIChangeKind, RSIProposal
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.optimization_adapters import run_code_job
from thor.engine.rsi.optimization_job import HumanConfirmation
from thor.engine.rsi.sandbox_bridge import run_pytest_in_sandbox
from thor.engine.rsi.pacing import PacingContext, PacingPolicy
from thor.engine.contracts import ApprovalRule, ToolSpec
from integration.commerce.packs import cart_recovery
from integration.commerce.packs.sandbox_bridge_round import _READINESS_TEST_SOURCE
from thor.platform.infra.rsi_fact_source import AnalyticsFactToolCallSource
from thor.data.analytics.data_api import TenantContextRequired
from thor.engine.registry import ToolRegistry


@pytest.mark.asyncio
async def test_fact_to_sandbox_gate_job_then_registry_registration(monkeypatch):
    """The L-D acceptance chain is one connected flow, not isolated helpers."""
    facts = [
        {"tenant_id": "tenant-a", "run_id": run, "seq": seq,
         "tool_name": tool}
        for run in ("run-1", "run-2")
        for seq, tool in enumerate(("commerce.cart.list_abandoned",
                                    "commerce.inventory.get_available"))
    ]
    repeated = find_repeated_tool_sequences(facts, max_length=2)[0]
    proposal_meta = build_composite_proposal(
        repeated, name="commerce.cart.recovery_readiness",
        domain="commerce",
        risk_by_tool={tool: "low" for tool in repeated.tools})

    source_path = Path(cart_recovery.__file__).with_name("composite_tools.py")
    source = source_path.read_text(encoding="utf-8")
    # On developer Macs the configured local backend may invoke the system
    # ``python3`` (without pytest) while this suite runs in .venv-test.  The
    # bridge's subprocess path is still a real isolated pytest execution and
    # keeps this contract test deterministic.
    monkeypatch.setattr("thor.engine.rsi.sandbox_bridge._probe_backend",
                        lambda: None)
    sandbox = await run_pytest_in_sandbox(
        "commerce.cart.recovery_readiness",
        source_files={"composite_tools.py": source},
        test_files={"test_composite_tools.py": _READINESS_TEST_SOURCE})
    assert sandbox.passed and sandbox.tests_run >= 1

    tool = proposal_meta.spec
    change = ToolCodeChange(new_tool=tool)
    rsi_proposal = RSIProposal(
        level=SelfImproveLevel.L_D.value, resource=None,
        change_kind=RSIChangeKind.NEUTRAL,
        description="ship fact-derived commerce recovery composite")
    pacing = PacingContext(policy=PacingPolicy(weekly_cap=10),
                           now=__import__("datetime").datetime(2026, 1, 1),
                           env="sim")
    confirmation = HumanConfirmation(
        confirmed_by="operator-1", confirmed_at="2026-01-01T00:00:00Z",
        actor_role="tenant_admin")
    job, result = await run_code_job(
        job_id="ld-fact-e2e", change=change, sandbox=sandbox,
        proposal=rsi_proposal, suite=cart_recovery.build_eval_suite(),
        decider=cart_recovery.default_decider, pacing=pacing,
        playbook=cart_recovery.build_playbook(), human_confirmed=True,
        confirmation=confirmation)
    assert result.applied is True
    assert job.status.value == "closed"
    assert job.applied_record(job.candidates[0].candidate_id) is not None

    registry = ToolRegistry()

    async def handler(**_kwargs):
        return {"ok": True}

    register_composite_tool(registry, proposal_meta, handler,
                            apply_result=result, job=job, sandbox=sandbox)
    assert registry.get("commerce.cart.recovery_readiness").handler is handler

    with pytest.raises(ContractError, match="closed OptimizationJob"):
        register_composite_tool(
            ToolRegistry(), proposal_meta, handler,
            apply_result=result, job=object(), sandbox=sandbox)
