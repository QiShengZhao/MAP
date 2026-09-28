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
from thor.platform.infra.rsi_fact_source import AnalyticsFactToolCallSource
from thor.data.analytics.data_api import TenantContextRequired
from thor.engine.registry import ToolRegistry


def test_repeated_sequences_are_contiguous_and_run_scoped():
    facts = [
        ToolCallFact("tenant-a", "run-1", 0, "a.one.step"),
        ToolCallFact("tenant-a", "run-1", 1, "a.two.step"),
        ToolCallFact("tenant-a", "run-1", 2, "a.one.step"),
        ToolCallFact("tenant-a", "run-1", 3, "a.two.step"),
        # A gap must not connect two runs/segments.
        ToolCallFact("tenant-a", "run-1", 9, "a.one.step"),
        ToolCallFact("tenant-a", "run-1", 10, "a.two.step"),
    ]
    result = find_repeated_tool_sequences(facts, min_occurrences=2,
                                          min_length=2, max_length=2)
    assert result[0].tools == ("a.one.step", "a.two.step")
    assert result[0].occurrences == (("run-1", 0), ("run-1", 2),
                                     ("run-1", 9))


def test_composite_risk_inherits_highest_constituent_and_provenance():
    sequence = find_repeated_tool_sequences([
        {"tenant_id": "t", "run_id": "r", "seq": 0, "tool_name": "a.x.one"},
        {"tenant_id": "t", "run_id": "r", "seq": 1, "tool_name": "a.x.two"},
        {"tenant_id": "t", "run_id": "r2", "seq": 0, "tool_name": "a.x.one"},
        {"tenant_id": "t", "run_id": "r2", "seq": 1, "tool_name": "a.x.two"},
    ], max_length=2)[0]
    proposal = build_composite_proposal(
        sequence, name="a.x.composite", domain="a",
        risk_by_tool={"a.x.one": "low", "a.x.two": "critical"})
    assert proposal.generated_by == "rsi"
    assert proposal.spec.risk == "critical"
    assert proposal.spec.approval.always is True


@pytest.mark.asyncio
async def test_registration_requires_real_open_registry_and_handler():
    sequence = find_repeated_tool_sequences([
        {"tenant_id": "t", "run_id": "r1", "seq": 0, "name": "a.x.one"},
        {"tenant_id": "t", "run_id": "r1", "seq": 1, "name": "a.x.two"},
        {"tenant_id": "t", "run_id": "r2", "seq": 0, "name": "a.x.one"},
        {"tenant_id": "t", "run_id": "r2", "seq": 1, "name": "a.x.two"},
    ], max_length=2)[0]
    proposal = build_composite_proposal(sequence, name="a.x.composite",
                                        domain="a")
    registry = ToolRegistry()

    async def handler(**_kwargs):
        return {"ok": True}

    with pytest.raises(ContractError, match="applied"):
        # A proposal alone cannot bypass the sandbox/Eval/gate/job evidence.
        register_composite_tool(registry, proposal, handler)


@pytest.mark.asyncio
async def test_data_api_fact_reader_requires_context_and_feeds_detector():
    class FakeDataAPI:
        def __init__(self):
            self.calls = []

        async def query_async(self, metric, **kwargs):
            self.calls.append((metric, kwargs))
            return [
                {"run_id": "r1", "seq": 0, "tool_name": "a.x.one"},
                {"run_id": "r1", "seq": 1, "tool_name": "a.x.two"},
                {"run_id": "r2", "seq": 0, "tool_name": "a.x.one"},
                {"run_id": "r2", "seq": 1, "tool_name": "a.x.two"},
            ]

    fake = FakeDataAPI()
    source = AnalyticsFactToolCallSource(data_api=fake)
    result = await find_repeated_from_fact_source(
        source, tenant_id="tenant-a", env="sim", max_length=2)
    assert result[0].tools == ("a.x.one", "a.x.two")
    assert fake.calls[0][0] == "rsi_fact_tool_calls"
    assert fake.calls[0][1]["tenant_id"] == "tenant-a"
    assert fake.calls[0][1]["env"] == "sim"

    with pytest.raises(TenantContextRequired, match="tenant_id"):
        await source.fetch(tenant_id="", env="sim")
