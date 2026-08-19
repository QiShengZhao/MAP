"""Workflow/Planning Optimizer 窄通路（三期批次 3C2-3，
docs/phase3/batch3C-plan.md §4）。

把 3C2-1 的**同一提案机制**（证据强制引用 + Critic 反向论证 + 「必须是
结构改动」的构造期判据）作用于 WorkflowDef——但产出**仅到「提案+人审」，
不自动 apply**。这是本模块与 ``structure_optimizer.py`` 的根本差异，也是
它存在的全部理由：剧本结构改动已有完整的窄通路（``structure_path.py``
的 限速→L-X→人审→gate_change），Workflow 编排改动**还没有**——
``change_gate.ChangeType`` 没有 WORKFLOW 一类，``gate_change`` 没有它的
车道。在闸门存在之前就提供 apply 路径，等于绕过「gate_change 唯一通路」
这条域规则；所以本模块刻意止步于人审记录，并把「有人试图 apply」做成
显式绊线（``apply_workflow_change`` 永远抛 ``RSIPermissionError``），
而不是靠「没提供这个函数」的沉默约定——沉默约定挡不住后来者顺手补一个。

**WorkflowDef 的域无关快照**：``app.domain.models.WorkflowDef`` 是 ORM
行（nodes/edges 两个 JSON 列），引擎层不 import 它。本模块定义
``WorkflowStructure`` 值对象——节点身份序列 + 有向连线对——由引擎外的
调用方（未来接线任务）从 WorkflowDef 行映射而来：``node_signature`` 的
每个元素是节点的结构身份（建议编码 ``f"{type}:{ref}"``，如
``"agent:collector"``/``"tool:x.y.z"``——节点的 prompt/args/position 等
参数级、展示级信息**不进入**签名，与剧本侧「param_space 不进结构签名」
同一判据），``edge_signature`` 是 ``(from, to)`` 节点身份对。

**结构判据**（与 ``structure_path.py`` 同一精神，多一维连线）：

- 节点多重集差异（增/删节点）；
- 节点集合不变但序列不同（编排次序变了）；
- 节点完全不变但连线集合不同（``edges_changed``——DAG 拓扑靠边定义，
  只改边同样是结构改动，剧本侧没有这一维是因为剧本是线性步骤序列）。

三者皆无 = 不是结构改动，构造期拒绝——WorkflowDef 上的文案/参数改动
不走本通路（对应剧本侧「纯参数改动指回 L-A」的同一语义）。

**人审记录**（``WorkflowReviewRecord``）：approved 必须携带
``HumanConfirmation`` 三要素值对象（转-4，裸布尔拒收）；rejected 必须给
原因——拒绝原因是 Preference 池的养料（回流接线属 3C2-2 同款机制，由
引擎外调用方持 ``proposal_id`` 落库）。批准的记录也只是「人同意了这份
提案」，不是执行授权——见 ``apply_workflow_change`` 的绊线语义。

引擎层、域无关：不 import ``agent.execution``/``app.packs``/``app.domain``
下任何东西。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from typing import Any, NoReturn

from agent.engine.contracts import ContractError
from agent.engine.loop.critic import CriticCaller, CriticPrompt, CriticVerdict
from agent.engine.rsi.guard import RSIPermissionError
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.optimization_job import HumanConfirmation
from agent.engine.rsi.structure_optimizer import (FailureClusterEvidence,
                                                FailureClusterSource,
                                                OutcomeStatsEvidence,
                                                OutcomeStatsSource)


# ============================================================== 域无关快照

@dataclass(frozen=True)
class WorkflowStructure:
    """一版 WorkflowDef 的结构快照（节点身份序列 + 有向连线对）。

    映射自 ORM 行的工作发生在引擎外；本类型只校验形状：至少一个节点、
    身份非空、连线两端必须引用已声明的节点（悬空边不是合法拓扑）。
    """

    workflow_id: str
    version: int
    node_signature: tuple[str, ...]
    edge_signature: tuple[tuple[str, str], ...] = ()

    def __post_init__(self) -> None:
        if not self.workflow_id:
            raise ContractError("workflow structure needs a workflow_id")
        if self.version < 1:
            raise ContractError(
                f"workflow version must be >= 1, got {self.version!r}")
        if not self.node_signature:
            raise ContractError(
                "workflow structure needs at least one node — an empty "
                "topology is not a workflow")
        if any(not n for n in self.node_signature):
            raise ContractError("workflow node identities must be non-empty")
        declared = set(self.node_signature)
        for src, dst in self.edge_signature:
            if src not in declared or dst not in declared:
                raise ContractError(
                    f"edge ({src!r} -> {dst!r}) references an undeclared "
                    "node — dangling edges are not a valid topology")


@dataclass(frozen=True)
class WorkflowStructureDiff:
    """人能读的编排结构差异。构造只由 ``_compute_diff`` 产生。"""

    added_nodes: tuple[str, ...]
    removed_nodes: tuple[str, ...]
    resequenced: bool
    edges_changed: bool

    @property
    def is_structural(self) -> bool:
        return bool(self.added_nodes or self.removed_nodes
                    or self.resequenced or self.edges_changed)

    def summary(self) -> str:
        parts: list[str] = []
        if self.added_nodes:
            parts.append(f"新增节点: {', '.join(self.added_nodes)}")
        if self.removed_nodes:
            parts.append(f"删除节点: {', '.join(self.removed_nodes)}")
        if self.resequenced:
            parts.append("节点集合不变，但编排次序改变了")
        if self.edges_changed:
            parts.append("连线拓扑改变了")
        if not parts:
            return "无结构改动"
        return "；".join(parts)


def _compute_diff(old: WorkflowStructure,
                  new: WorkflowStructure) -> WorkflowStructureDiff:
    old_counts = Counter(old.node_signature)
    new_counts = Counter(new.node_signature)

    added: list[str] = []
    for node, count in new_counts.items():
        extra = count - old_counts.get(node, 0)
        if extra > 0:
            added.extend([node] * extra)
    removed: list[str] = []
    for node, count in old_counts.items():
        extra = count - new_counts.get(node, 0)
        if extra > 0:
            removed.extend([node] * extra)

    resequenced = (not added and not removed
                   and old.node_signature != new.node_signature)
    edges_changed = set(old.edge_signature) != set(new.edge_signature)
    return WorkflowStructureDiff(
        added_nodes=tuple(added), removed_nodes=tuple(removed),
        resequenced=resequenced, edges_changed=edges_changed)


@dataclass(frozen=True)
class WorkflowStructureChange:
    """一次待人审的 Workflow 编排结构改动。

    构造期校验与剧本侧同形状：同一 workflow（换一条流程不是改结构）、
    版本谱系恰好 +1、且**必须真的是结构改动**（判据见模块 docstring）。
    """

    old_structure: WorkflowStructure
    new_structure: WorkflowStructure
    diff: WorkflowStructureDiff = field(init=False, compare=False)

    def __post_init__(self) -> None:
        if self.new_structure.workflow_id != self.old_structure.workflow_id:
            raise ContractError(
                f"a workflow structure change reshapes one workflow, not "
                f"swaps to a different workflow: old "
                f"{self.old_structure.workflow_id!r} -> new "
                f"{self.new_structure.workflow_id!r}")
        if self.new_structure.version != self.old_structure.version + 1:
            raise ContractError(
                f"workflow {self.old_structure.workflow_id!r} lineage "
                f"broken: version must bump by exactly one, "
                f"{self.old_structure.version} -> "
                f"{self.new_structure.version}")
        diff = _compute_diff(self.old_structure, self.new_structure)
        if not diff.is_structural:
            raise ContractError(
                f"workflow {self.old_structure.workflow_id!r} "
                f"v{self.old_structure.version}->"
                f"v{self.new_structure.version} has an unchanged topology "
                f"(same nodes, same sequence, same edges) — this is not a "
                f"structural change; text or parameter edits on a "
                f"WorkflowDef do not go through the planning optimizer")
        object.__setattr__(self, "diff", diff)


# ============================================================== 提案

@dataclass(frozen=True)
class WorkflowProposal:
    """一份止于人审的 Workflow 编排提案——与 ``StructureProposal`` 同一
    机制（证据强制 + Critic 三态），但**没有** guard_proposal 字段：这份
    提案永远走不到 ``assert_rsi_may_apply``，因为它根本没有 apply 通路
    （见 ``apply_workflow_change``）。"""

    change: WorkflowStructureChange
    failure_clusters: tuple[FailureClusterEvidence, ...]
    outcome_stats: tuple[OutcomeStatsEvidence, ...]
    critic: CriticVerdict
    rationale: str = ""
    proposal_id: str = field(init=False, compare=False)

    def __post_init__(self) -> None:
        if not isinstance(self.critic, CriticVerdict):
            raise ContractError(
                "workflow proposal requires a CriticVerdict — every "
                "proposal carries its own counter-argument state")
        if not self.critic.available and self.critic.objection is not None:
            raise ContractError(
                "critic unavailable and a recorded objection are mutually "
                "exclusive — an unavailable critic said nothing")
        if not self.failure_clusters and not self.outcome_stats:
            raise ContractError(
                "workflow proposal must cite evidence — at least one "
                "failure cluster (3B4) or one outcome-stats reference "
                "(3A0-5); an evidence-free proposal is refused at "
                "construction")
        object.__setattr__(
            self, "proposal_id",
            f"workflow_structure:{self.change.new_structure.workflow_id}"
            f":v{self.change.new_structure.version}")

    def evidence_citation(self) -> str:
        parts = [c.citation() for c in self.failure_clusters]
        parts.extend(s.citation() for s in self.outcome_stats)
        return "; ".join(parts)


async def propose_workflow_change(
        *, change: WorkflowStructureChange,
        failure_source: FailureClusterSource,
        outcome_source: OutcomeStatsSource,
        critic_caller: CriticCaller,
        rationale: str = "") -> WorkflowProposal:
    """从真实证据源生成一份 Workflow 编排提案——与
    ``propose_structure_change`` 同一流程：先问证据（皆空立即拒），再过
    Critic（失败降级成显式不可用态），最后冻结成提案。"""
    target = change.new_structure.workflow_id
    clusters = tuple(await failure_source.clusters_for_target(target))
    stats = tuple(await outcome_source.stats_for_target(target))
    if not clusters and not stats:
        raise ContractError(
            f"no evidence found for workflow {target!r}: neither failure "
            "clusters (3B4) nor outcome stats (3A0-5) — an evidence-free "
            "workflow proposal is refused at construction")

    prompt = CriticPrompt(
        action_name="rsi.workflow_structure_change",
        args={
            "target": target,
            "from_version": change.old_structure.version,
            "to_version": change.new_structure.version,
            "diff": change.diff.summary(),
            "evidence": [c.citation() for c in clusters]
                        + [s.citation() for s in stats],
        },
        risk_level=SelfImproveLevel.L_C.value)
    try:
        verdict = await critic_caller(prompt)
    except Exception:  # noqa: BLE001 —— 任何失败都折叠成显式不可用态
        verdict = CriticVerdict.unavailable()
    if not isinstance(verdict, CriticVerdict):
        verdict = CriticVerdict.unavailable()

    return WorkflowProposal(change=change, failure_clusters=clusters,
                            outcome_stats=stats, critic=verdict,
                            rationale=rationale)


# ============================================================== 人审记录

@dataclass(frozen=True)
class WorkflowReviewRecord:
    """人审结论。approved 强制 ``HumanConfirmation`` 三要素（转-4，裸
    布尔拒收）；rejected 强制给原因（Preference 池回流的养料）；两态
    互斥的冗余组合（拒了还带确认、批了还带拒绝理由）构造期拒绝。"""

    proposal: WorkflowProposal
    approved: bool
    confirmation: HumanConfirmation | None = None
    rejection_reason: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.proposal, WorkflowProposal):
            raise ContractError(
                "review record needs the WorkflowProposal it reviewed")
        if self.approved:
            if not isinstance(self.confirmation, HumanConfirmation):
                raise ContractError(
                    "an approval requires a HumanConfirmation value object "
                    "(who/when/role) — a bare bool or None carries no "
                    "audit trail (转-4)")
            if self.rejection_reason:
                raise ContractError(
                    "an approval must not carry a rejection reason — "
                    "the two verdicts are mutually exclusive")
        else:
            if not self.rejection_reason:
                raise ContractError(
                    "a rejection needs a reason — the reason is exactly "
                    "what flows back into the preference pool")
            if self.confirmation is not None:
                raise ContractError(
                    "a rejection must not carry a confirmation — "
                    "the two verdicts are mutually exclusive")


def review_workflow_proposal(
        proposal: WorkflowProposal, *, approved: bool,
        confirmation: Any = None,
        rejection_reason: str = "") -> WorkflowReviewRecord:
    """把一次人审结论冻结成记录。``confirmation`` 参数类型故意放宽到
    ``Any``：裸布尔（二期形态）要走到 ``WorkflowReviewRecord`` 的构造期
    校验被显式拒绝，而不是被类型检查静默挡在外面看不见错误语义。"""
    return WorkflowReviewRecord(
        proposal=proposal, approved=approved, confirmation=confirmation,
        rejection_reason=rejection_reason)


# ============================================================== 不可 apply

def apply_workflow_change(*_args: Any, **_kwargs: Any) -> NoReturn:
    """3C2-3 域规则的显式绊线：**永远抛异常**。

    Workflow/Planning Optimizer 的产出止于「提案+人审」。``gate_change``
    没有 WORKFLOW 车道（``ChangeType`` 四类里没有它），在闸门存在之前
    提供 apply 就是绕过「gate_change 唯一通路」；人审批准的记录是
    「人同意了这份提案」，不是执行授权。任何参数组合（包括拿着已批准的
    ``WorkflowReviewRecord``）都不放行——这根绊线的存在让「有人试图
    apply」必然响，而不是靠「没这个函数」的沉默约定。
    """
    raise RSIPermissionError(
        "workflow structure proposals stop at proposal + human review "
        "(3C2-3): there is no apply path. gate_change has no lane for "
        "workflow changes, and an approved review record is consent to "
        "the proposal, not authorization to execute it")
