"""RSI 提案生成的最小骨架（docs/phase2/plan.md §2.4 L-A 参数级）。

批次 A 的雏形范围明确写着：「L-A：已有 ε-greedy+EWMA 从模型选路推广到
剧本阈值，1 个剧本 1 个参数跑通」——不是通用参数搜索框架。这里给出的是
「决策结果 → 候选提案」这条链路的骨架：从一批 ``DecisionOutcome`` 汇总
统计特征，用可插拔的 proposer 函数把特征翻译成 ``RSIProposal``，每个
提案离开这里之前都要经 ``guard.assert_rsi_may_apply()`` 校验——生成侧
再怎么天马行空，校验侧的口子不会因为「这只是提案」而松半分。

不接线到任何真实数据源：``OutcomeSummary`` 由调用方传入（真实实现从
``decision_outcomes`` 表聚合出这份摘要是批次F 的事），proposer 函数同样
是注入的（可以是一次真实 LLM 调用，也可以用这里给的启发式默认实现）——
生成逻辑本身和「提案从哪来的数据」解耦，方便脱离生产单测。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable

from agent.engine.contracts import ContractError
from agent.engine.rsi.guard import RSIChangeKind, RSIProposal, assert_rsi_may_apply
from agent.engine.rsi.levels import SelfImproveLevel


@dataclass(frozen=True)
class OutcomeSummary:
    """一个剧本近期结算结果的汇总特征——不是原始 ``DecisionOutcome`` 行，
    是已经聚合过的统计量，保持这层与具体 ORM 模型解耦。"""

    playbook_id: str
    hit_rate: float           # verdict=hit 的比例（仅统计 feeds_rsi=True 的样本）
    sample_count: int
    avg_actual_delta: float
    avg_expected_delta: float
    current_threshold: float  # 当前剧本参数（业务阈值，不是 gate_threshold）


ProposerFn = Callable[[OutcomeSummary], "RSIProposal | None"]


def default_threshold_proposer(summary: OutcomeSummary) -> RSIProposal | None:
    """启发式默认实现：样本太少不提案（防止用噪声驱动改进）；实际效果
    持续不及预期时，只提议**收紧**（提高阈值、更保守），从不提议放松——
    L-A 的参数调整同样受「允许收紧、禁止放松」的不对称约束：即使这个
    业务阈值本身不在 L-X 受保护列表里，生成侧也不该主动生成一个会让
    agent 更激进的候选，那类候选的风险收益本就不对称，不该由启发式
    规则自动提出。
    """
    min_samples = 20
    if summary.sample_count < min_samples:
        return None
    if summary.hit_rate >= 0.6:
        return None  # 表现良好，没有提案的必要
    underperform = summary.avg_actual_delta < summary.avg_expected_delta * 0.5
    if not underperform:
        return None
    return RSIProposal(
        level=SelfImproveLevel.L_A.value, resource=None,
        change_kind=RSIChangeKind.TIGHTEN,
        description=(
            f"playbook {summary.playbook_id}: hit_rate={summary.hit_rate:.2f} "
            f"over {summary.sample_count} samples, actual delta "
            f"({summary.avg_actual_delta:.3f}) far below expected "
            f"({summary.avg_expected_delta:.3f}); propose raising the "
            f"trigger threshold (current={summary.current_threshold}) to "
            "act more conservatively"))


def generate_proposals(summaries: list[OutcomeSummary], *,
                       proposer: ProposerFn = default_threshold_proposer
                       ) -> list[RSIProposal]:
    """对每份摘要跑 proposer，产出的每个提案都先过 L-X 闸门再收进结果——
    闸门不通过的提案在这里就被拦下，不会流到「等人审」的下一步，因为它
    根本不该有下一步。"""
    proposals: list[RSIProposal] = []
    for summary in summaries:
        proposal = proposer(summary)
        if proposal is None:
            continue
        assert_rsi_may_apply(proposal)  # 不通过直接抛异常，不静默丢弃
        proposals.append(proposal)
    return proposals


# ============================================================== L-C 结构级
#
# plan.md §2.4.3 给 L-C 雏形下的定义：「Agent 能提出『这个剧本该加一步』
# 并给理由，交人审」——不是一个通用的图搜索/拓扑挖掘框架。下面这段是那句
# 话的最小实现：从一份「这条剧本结构级表现如何」的摘要，用确定性启发式
# 提出「加一步/删一步」的候选 + 理由文本，同 L-A 一样把 proposer 做成可
# 插拔的（``StructureProposerFn``），默认实现不接 LLM，但接口本身已经是
# LLM decider 能直接顶替的形状——未来换一次真实模型调用，不用碰
# ``generate_structure_proposals`` 一行。
#
# 「结构挖掘」（自动发现『这五步总是一起出现』这类模式）留三期——这里的
# 候选加/删步骤同 L-A 的 ``OutcomeSummary`` 一样，由调用方（真实实现是
# 批次 F 的聚合层）传入，生成侧不负责从原始轨迹里挖出候选，只负责「有了
# 候选之后怎么定夺、怎么表达成一份能过闸的提案」。


@dataclass(frozen=True)
class StructureSignal:
    """一条剧本近期表现的结构级信号——不是参数级的 ``OutcomeSummary``
    （改的是拓扑，不是数值），由调用方传入的聚合摘要，与 L-A 同一解耦
    方式：生成逻辑不关心这份摘要具体从哪张表算出来。

    ``candidate_add``/``candidate_remove`` 是本层与 L-A 不对称的地方——
    「要不要提案」L-A 只需要统计特征就能判定，但「加/删哪一步」不是引擎
    能凭空猜出来的，必须由领域侧基于试点观测（例如「带消息提醒的车转化
    率明显更高」）先算出候选工具名列表，交给这里的启发式挑一个最值得提
    的。两个列表都按调用方认定的优先级排序，proposer 只取第一个可用的。
    """

    playbook_id: str
    current_steps: tuple[str, ...]   # 当前步骤拓扑签名（工具名，按序）
    sample_count: int
    hit_rate: float
    candidate_add: tuple[str, ...] = ()
    candidate_remove: tuple[str, ...] = ()


@dataclass(frozen=True)
class StructureProposal:
    """L-C 结构级提案：不只是一句人话描述，还带着「加/删哪个工具」这份
    结构化意图——domain pack 拿这份意图去重建新版 ``Playbook``（引擎层
    不知道怎么重建剧本，与 L-A ``RebuildFn`` 由调用方提供同一精神），
    构造出 ``structure_path.PlaybookStructureChange`` 后再喂给
    ``apply_structure_change``。真正权威的 diff 由
    ``PlaybookStructureChange`` 在重建后从两版剧本重新算出（见
    ``structure_path`` 模块 docstring）——这里的 ``add_step``/
    ``remove_step`` 只是「提案阶段的意图」，不是最终 diff 本身，两者若
    不一致，权威的是重建后重算的那一份。

    ``add_step``/``remove_step`` 恰好一个非空——雏形阶段的启发式一次只
    提一步之差（plan.md §2.4.3 原话是「这个剧本该加一步」，不是「重排
    整个拓扑」），构造期强制这一点，防止调用方拼出一个两头都填、语义
    含糊的提案。
    """

    playbook_id: str
    add_step: str | None
    remove_step: str | None
    rationale: str
    proposal: RSIProposal

    def __post_init__(self) -> None:
        if (self.add_step is None) == (self.remove_step is None):
            raise ContractError(
                "StructureProposal must set exactly one of "
                "add_step/remove_step — a structural proposal is either "
                "'add this step' or 'remove this step', never both, "
                "never neither")


StructureProposerFn = Callable[[StructureSignal], "StructureProposal | None"]


def default_structure_proposer(signal: StructureSignal
                               ) -> StructureProposal | None:
    """确定性启发式默认实现（雏形口径，与 L-A 对称的「够不够数据、表现
    好不好」判据）：样本太少不提案；表现良好不提案（不为改而改）。表现
    不佳时，优先提议**新增**候选列表里第一个尚未出现在当前拓扑里的步骤
    （新增一步是 plan.md §2.4.3 举的原始例子）；没有可加的步骤时，退而
    提议删掉候选删除列表里第一个确实存在于当前拓扑的步骤；两边都没有
    可用候选则不提案——启发式不会无中生有一个工具名。

    ``change_kind`` 恒为 ``NEUTRAL``：新增/删除一个业务步骤本身不是「让
    约束更严/更松」（那是 tighten/loosen 该管的参数方向语义，属于 L-A），
    引擎层没有能力也不该替 domain 判断「多一步挽回消息算更保守还是更
    激进」——留 NEUTRAL 就始终能过 ``assert_rsi_may_apply`` 的第二道闸
    （该闸只拒绝 LOOSEN），不需要也不该替 domain 编一个方向出来。
    """
    min_samples = 20
    if signal.sample_count < min_samples:
        return None
    if signal.hit_rate >= 0.6:
        return None  # 表现良好，没有提案的必要（与 L-A 同一「不为改而改」纪律）

    current = set(signal.current_steps)
    for tool in signal.candidate_add:
        if tool not in current:
            return StructureProposal(
                playbook_id=signal.playbook_id, add_step=tool,
                remove_step=None,
                rationale=(
                    f"playbook {signal.playbook_id}: hit_rate="
                    f"{signal.hit_rate:.2f} over {signal.sample_count} "
                    f"samples is underperforming; pilot signal supports "
                    f"adding step {tool!r} to the playbook's action "
                    "sequence"),
                proposal=RSIProposal(
                    level=SelfImproveLevel.L_C.value, resource=None,
                    change_kind=RSIChangeKind.NEUTRAL,
                    description=(
                        f"playbook {signal.playbook_id}: propose adding "
                        f"step {tool!r} (hit_rate={signal.hit_rate:.2f} "
                        f"over {signal.sample_count} samples)")))

    for tool in signal.candidate_remove:
        if tool in current:
            return StructureProposal(
                playbook_id=signal.playbook_id, add_step=None,
                remove_step=tool,
                rationale=(
                    f"playbook {signal.playbook_id}: hit_rate="
                    f"{signal.hit_rate:.2f} over {signal.sample_count} "
                    f"samples is underperforming; step {tool!r} has not "
                    "been observed to contribute — propose removing it"),
                proposal=RSIProposal(
                    level=SelfImproveLevel.L_C.value, resource=None,
                    change_kind=RSIChangeKind.NEUTRAL,
                    description=(
                        f"playbook {signal.playbook_id}: propose removing "
                        f"step {tool!r} (hit_rate={signal.hit_rate:.2f} "
                        f"over {signal.sample_count} samples)")))
    return None


def generate_structure_proposals(
        signals: list[StructureSignal], *,
        proposer: StructureProposerFn = default_structure_proposer
        ) -> list[StructureProposal]:
    """对每份结构信号跑 proposer，产出的每个提案都先过 L-X 闸——同
    ``generate_proposals`` 的纪律：生成侧再怎么天马行空，闸门不因为「这
    只是提案」而松半分。"""
    proposals: list[StructureProposal] = []
    for signal in signals:
        proposal = proposer(signal)
        if proposal is None:
            continue
        assert_rsi_may_apply(proposal.proposal)  # 不通过直接抛异常，不静默丢弃
        proposals.append(proposal)
    return proposals
