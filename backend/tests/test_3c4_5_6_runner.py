"""Contract coverage for the 3C4/3C5/3C6-2 narrow paths."""
from dataclasses import dataclass

import pytest

from agent.engine.failure.contracts import VersionQuadruple
from agent.engine.graph.dag import Graph, GraphExecutionError, GraphNode
from agent.engine.harness.context import (ContextMaterial, DefaultContextStrategy,
                                        MemoryItem)
from agent.engine.rsi.bandit_optimizer import ThresholdBandit
from agent.engine.rsi.context_optimizer import ContextOptimizer, ContextReplay
from agent.engine.rsi.cost_latency_optimizer import CostLatencyObjective
from agent.engine.rsi.memory_rag_optimizer import MemoryRAGOptimizer, RetrievalReplay
from agent.engine.rsi.model_router_optimizer import (ModelCallFact,
                                                   ModelRouterOfflineOptimizer)
from agent.execution.run_context import (EffectSignal, EffectSignalLedger,
                                       RunExecutionContext, RunIdentity)


def test_bandit_fact_has_tenant_env_run_and_observation_lineage():
    facts = []
    bandit = ThresholdBandit(
        playbook_id="pb", arms=(.2, .3), seed=3, tenant_id="tenant-a",
        env="sim", run_id="run-a", fact_sink=facts.append)
    decision = bandit.choose()
    bandit.observe(decision, .75)
    assert facts[0]["tenant_id"] == "tenant-a"
    assert facts[0]["env"] == "sim"
    assert facts[0]["run_id"] == "run-a"
    assert facts[1]["kind"] == "bandit.observation"
    assert facts[1]["reward"] == .75


def test_model_router_replay_scores_provider_mixture_and_rejects_unapproved_apply():
    rows = [
        ModelCallFact("cheap", "m", True, latency_ms=10, cost_usd=.01, reward=.8),
        ModelCallFact("slow", "m", True, latency_ms=200, cost_usd=.02, reward=.9),
    ]
    optimizer = ModelRouterOfflineOptimizer(latency_penalty=.01)
    candidate = optimizer.search(rows, candidate_weights=({"cheap": 1, "slow": 0},
                                                           {"cheap": 0, "slow": 1}))
    assert candidate.weights["cheap"] == 1.0
    with pytest.raises(PermissionError):
        optimizer.apply(candidate, gate_report=object())


def test_context_and_retrieval_optimizers_are_offline_only():
    material = ContextMaterial(
        system_prompt="sys", memory_items=(MemoryItem("m", "remember", .9),))
    context = ContextOptimizer().optimize(
        (ContextReplay(material, expected_memory_ids=("m",)),), budgets=(100,))
    assert context.max_tokens == 100
    retrieval = MemoryRAGOptimizer().optimize(
        (RetrievalReplay((.9, .1), frozenset({"a"}), ("a", "b")),),
        ks=(1, 2), thresholds=(.5,))
    assert retrieval.k == 1


def test_cost_latency_objective_penalizes_expensive_slow_candidate():
    objective = CostLatencyObjective(cost_penalty=2, latency_penalty=.01)
    assert objective.score(reward=1, cost_usd=.1, latency_ms=10) > \
           objective.score(reward=1, cost_usd=.2, latency_ms=20)


def test_run_context_effect_signal_is_declared_then_observed():
    ledger = EffectSignalLedger()
    ledger.declare("commerce.price.set", ("commerce.margin",))
    ledger.observe(EffectSignal("commerce.margin", "commerce.price.set", 12, True))
    context = RunExecutionContext(
        RunIdentity("tenant-a", "run-a"), VersionQuadruple(model_version="m1"), ledger)
    assert context.effect_signals.snapshot()["observations"][0]["observed"] is True
    assert context.event_context()["version_quadruple"]["model_version"] == "m1"


@pytest.mark.asyncio
async def test_agent_graph_emits_version_quadruple_and_saga_ledger():
    compensated = []

    async def agent(_):
        return {"ok": True}

    async def compensate(_):
        compensated.append(True)

    async def boom(_):
        raise RuntimeError("boom")

    graph = Graph([
        GraphNode(id="agent", fn=agent, node_type="agent", compensate=compensate,
                  version_quadruple=VersionQuadruple(prompt_version="p1",
                                                      model_version="m1",
                                                      playbook_version="pb1",
                                                      tool_version="t1")),
        GraphNode(id="fail", fn=boom, depends_on=("agent",)),
    ])
    with pytest.raises(GraphExecutionError) as exc:
        await graph.run()
    assert compensated == [True]
    done = next(e for e in exc.value.events if e["event_type"] == "graph.node.compensated")
    assert done["node_type"] == "agent"
    assert done["version_quadruple"]["prompt_version"] == "p1"
