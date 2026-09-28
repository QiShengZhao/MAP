"""engine/rsi/workflow_path.py：Workflow/Planning Optimizer 窄通路（三期
批次 3C2-3，docs/phase3/batch3C-plan.md §4）。

域规则的测试落点：**同一提案机制**（证据强制 + Critic 反向论证 + 结构
判据）作用于 WorkflowDef 的域无关快照，但产出**仅到「提案+人审」**——
``apply_workflow_change`` 是永远抛 ``RSIPermissionError`` 的显式绊线，
连拿着已批准的人审记录也不放行；模块本身不 import 执行引擎
（``agent.execution``）。
"""
import ast
from pathlib import Path

import pytest

from thor.engine.contracts import ContractError
from thor.engine.harness.evidence import CriticObjection
from thor.engine.loop.critic import CriticVerdict
from thor.engine.rsi.guard import RSIPermissionError
from thor.engine.rsi.optimization_job import HumanConfirmation
from thor.engine.rsi.structure_optimizer import (FailureClusterEvidence,
                                                OutcomeStatsEvidence)
from thor.engine.rsi.workflow_path import (WorkflowProposal,
                                          WorkflowReviewRecord,
                                          WorkflowStructure,
                                          WorkflowStructureChange,
                                          apply_workflow_change,
                                          propose_workflow_change,
                                          review_workflow_proposal)

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------- 共享假件

def _structure(version: int = 1, nodes=None, edges=None) -> WorkflowStructure:
    nodes = nodes if nodes is not None else (
        "agent:collector", "condition:check", "tool:alpha.thing.notify")
    edges = edges if edges is not None else (
        ("agent:collector", "condition:check"),
        ("condition:check", "tool:alpha.thing.notify"))
    return WorkflowStructure(workflow_id="wf-alpha-1", version=version,
                             node_signature=tuple(nodes),
                             edge_signature=tuple(edges))


def _change(new_nodes=None, new_edges=None) -> WorkflowStructureChange:
    old = _structure(version=1)
    if new_nodes is None and new_edges is None:
        new_nodes = ("agent:collector", "condition:check",
                     "tool:alpha.thing.notify", "agent:summarizer")
        new_edges = old.edge_signature + (
            ("tool:alpha.thing.notify", "agent:summarizer"),)
    new = _structure(version=2,
                     nodes=new_nodes if new_nodes is not None
                     else old.node_signature,
                     edges=new_edges if new_edges is not None
                     else old.edge_signature)
    return WorkflowStructureChange(old_structure=old, new_structure=new)


def _cluster() -> FailureClusterEvidence:
    return FailureClusterEvidence(
        cluster_signature="node timeout#prompt=#model=m1#playbook=#tool=t2",
        count=4, failure_class="tool_failure", summary="node timeout")


def _stats() -> OutcomeStatsEvidence:
    return OutcomeStatsEvidence(stats_key="wf-alpha-1:primary",
                                target="wf-alpha-1", window="primary",
                                hits=1, misses=5)


class _ClusterSource:
    def __init__(self, items=()):
        self._items = tuple(items)

    async def clusters_for_target(self, target: str):
        return self._items


class _StatsSource:
    def __init__(self, items=()):
        self._items = tuple(items)

    async def stats_for_target(self, target: str):
        return self._items


def _critic(reason="the added summarizer node doubles latency on every run"):
    async def _caller(prompt):
        return CriticVerdict(
            objection=CriticObjection(reason=reason, confidence=0.7))
    return _caller


def _confirmation() -> HumanConfirmation:
    return HumanConfirmation(confirmed_by="reviewer-2",
                             confirmed_at="2026-01-02T00:00:00",
                             actor_role="ops_admin")


async def _proposal(clusters=None, stats=None) -> WorkflowProposal:
    return await propose_workflow_change(
        change=_change(),
        failure_source=_ClusterSource(
            clusters if clusters is not None else (_cluster(),)),
        outcome_source=_StatsSource(
            stats if stats is not None else (_stats(),)),
        critic_caller=_critic())


# ---------------------------------------------------------------- 快照不变量


def test_structure_requires_nodes():
    with pytest.raises(ContractError, match="node"):
        WorkflowStructure(workflow_id="wf", version=1,
                          node_signature=(), edge_signature=())


def test_edges_must_reference_declared_nodes():
    with pytest.raises(ContractError, match="undeclared"):
        WorkflowStructure(workflow_id="wf", version=1,
                          node_signature=("agent:a",),
                          edge_signature=(("agent:a", "agent:ghost"),))


# ---------------------------------------------------------------- 结构判据


def test_change_must_target_the_same_workflow():
    old = _structure(version=1)
    new = WorkflowStructure(workflow_id="wf-other", version=2,
                            node_signature=old.node_signature
                            + ("agent:extra",),
                            edge_signature=old.edge_signature)
    with pytest.raises(ContractError, match="different workflow"):
        WorkflowStructureChange(old_structure=old, new_structure=new)


def test_version_must_bump_by_exactly_one():
    old = _structure(version=1)
    new = _structure(version=3,
                     nodes=old.node_signature + ("agent:extra",))
    with pytest.raises(ContractError, match="lineage"):
        WorkflowStructureChange(old_structure=old, new_structure=new)


def test_identical_topology_is_rejected_at_construction():
    """节点序列与连线都没变——这不是结构改动，不走本通路（对应剧本侧
    「纯参数改动指回 L-A」的同一语义）。"""
    with pytest.raises(ContractError, match="not a structural"):
        _change(new_nodes=_structure().node_signature,
                new_edges=_structure().edge_signature)


def test_added_node_is_structural():
    change = _change()
    assert change.diff.added_nodes == ("agent:summarizer",)
    assert change.diff.is_structural is True
    assert "agent:summarizer" in change.diff.summary()


def test_edge_only_change_is_structural():
    """节点集合不变、只改连线——编排拓扑变了，同样是结构改动。"""
    old = _structure()
    change = _change(
        new_nodes=old.node_signature,
        new_edges=(("agent:collector", "tool:alpha.thing.notify"),
                   ("condition:check", "tool:alpha.thing.notify")))
    assert change.diff.added_nodes == ()
    assert change.diff.removed_nodes == ()
    assert change.diff.edges_changed is True
    assert change.diff.is_structural is True


# ---------------------------------------------------------------- 提案机制


async def test_no_evidence_workflow_proposal_rejected():
    with pytest.raises(ContractError, match="evidence"):
        await _proposal(clusters=(), stats=())


def test_direct_construction_without_evidence_rejected():
    with pytest.raises(ContractError, match="evidence"):
        WorkflowProposal(change=_change(), failure_clusters=(),
                         outcome_stats=(),
                         critic=CriticVerdict(objection=None, available=True))


async def test_proposal_carries_evidence_and_objection():
    proposal = await _proposal()
    assert proposal.failure_clusters[0].count == 4
    assert proposal.outcome_stats[0].misses == 5
    assert proposal.critic.objection is not None
    assert "summarizer" in proposal.critic.objection.reason
    assert proposal.proposal_id == "workflow_structure:wf-alpha-1:v2"


# ---------------------------------------------------------------- 人审记录


async def test_approval_requires_human_confirmation_value_object():
    proposal = await _proposal()
    with pytest.raises(ContractError, match="HumanConfirmation"):
        review_workflow_proposal(proposal, approved=True, confirmation=None)
    with pytest.raises(ContractError, match="HumanConfirmation"):
        review_workflow_proposal(proposal, approved=True, confirmation=True)


async def test_rejection_requires_a_reason():
    proposal = await _proposal()
    with pytest.raises(ContractError, match="reason"):
        review_workflow_proposal(proposal, approved=False)


async def test_review_record_round_trip():
    proposal = await _proposal()
    approved = review_workflow_proposal(
        proposal, approved=True, confirmation=_confirmation())
    assert approved.approved is True
    assert approved.confirmation.confirmed_by == "reviewer-2"

    rejected = review_workflow_proposal(
        proposal, approved=False,
        rejection_reason="latency cost outweighs the benefit")
    assert rejected.approved is False
    assert rejected.confirmation is None


# ---------------------------------------------------------------- 不可 apply


async def test_apply_is_a_tripwire_even_with_an_approved_review():
    proposal = await _proposal()
    record = review_workflow_proposal(
        proposal, approved=True, confirmation=_confirmation())
    with pytest.raises(RSIPermissionError, match="no apply path"):
        apply_workflow_change(record)
    with pytest.raises(RSIPermissionError, match="no apply path"):
        apply_workflow_change()
    with pytest.raises(RSIPermissionError, match="no apply path"):
        apply_workflow_change(proposal, human_confirmed=True, force=True)


def test_module_does_not_import_the_execution_engine():
    src = (Path(__file__).resolve().parents[2] / "engine/rsi/workflow_path.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    banned = ("thor.execution", "thor.packs", "thor.runtime", "thor.domain",
              "thor.intelligence", "thor.platform.infra", "services")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                assert not alias.name.startswith(banned), alias.name
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            assert not module.startswith(banned), module
