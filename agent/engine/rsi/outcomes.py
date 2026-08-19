"""决策结果 → ``OutcomeSummary`` 的聚合器（域无关）。

``propose.py`` 的约定是「OutcomeSummary 由调用方传入」；本模块补上从
原始结果行到摘要的那一步，让「试点批量运行 → 聚合 → 提案」成为一条
可以真正跑起来的链路。生产接线时把 ``OutcomeRecord`` 换成从
``decision_outcomes`` 表投影出来的行即可，聚合语义不变。

两条与生产口径对齐的纪律：

- 只统计 ``feeds_rsi=True`` 的样本——被判 confounded/inconclusive 的结算
  不得进入 RSI 的训练信号（宁可丢样本，不可喂噪声，见 SignalSpec 的
  noise 设计）。过滤后样本数照实报告，样本不足由 proposer 自己拒绝提案。
- 剧本没有登记当前阈值就直接报错——静默给 0 会让 proposer 拿着一个
  不存在的「当前参数」提议收紧，产出看似合理实则无的放矢的提案。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Iterable

from agent.engine.contracts import ContractError
from agent.engine.rsi.propose import OutcomeSummary


@dataclass(frozen=True)
class OutcomeRecord:
    """一次已结算决策的最小投影（对应 ``decision_outcomes`` 一行）。"""

    playbook_id: str
    hit: bool
    actual_delta: float
    expected_delta: float
    feeds_rsi: bool = True


def summarize(records: Iterable[OutcomeRecord],
              current_thresholds: dict[str, float]
              ) -> list[OutcomeSummary]:
    """按剧本聚合。输出按 playbook_id 排序（决定论）。"""
    grouped: dict[str, list[OutcomeRecord]] = {}
    for record in records:
        if not record.feeds_rsi:
            continue
        grouped.setdefault(record.playbook_id, []).append(record)

    summaries: list[OutcomeSummary] = []
    for playbook_id in sorted(grouped):
        rows = grouped[playbook_id]
        if playbook_id not in current_thresholds:
            raise ContractError(
                f"no current threshold registered for playbook "
                f"{playbook_id!r}; refusing to summarize — a proposer fed "
                "a made-up parameter would emit plausible nonsense")
        n = len(rows)
        summaries.append(OutcomeSummary(
            playbook_id=playbook_id,
            hit_rate=sum(1 for r in rows if r.hit) / n,
            sample_count=n,
            avg_actual_delta=sum(r.actual_delta for r in rows) / n,
            avg_expected_delta=sum(r.expected_delta for r in rows) / n,
            current_threshold=current_thresholds[playbook_id]))
    return summaries
