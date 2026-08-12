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

from app.engine.rsi.guard import RSIChangeKind, RSIProposal, assert_rsi_may_apply
from app.engine.rsi.levels import SelfImproveLevel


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
