"""L-A 参数级提案的 apply 步骤（域无关）。

提案离开 ``propose.py`` 时已过一次 L-X 闸；本模块是它落地前的最后一段：

    再过一次闸（纵深防御）→ 层级门禁（L-C+ 无人审即拒）→ 数值方向核验
    （「收紧」必须真的更保守）→ 重建新版剧本（id 不变、version+1）→
    Eval Gate 复核（含 held-out）→ ApplyResult（携带回滚位 = 旧版剧本）

两类失败刻意用不同通道：**权限/方向违规抛异常**（必须响、必须被看见，
静默拒绝会让 RSI 以为改成功了）；**Eval Gate 红**返回 ``applied=False``
（门禁拦下是这条流程的正当结局之一，不是程序错误）。

引擎不知道「阈值往哪边动才算保守」——那取决于剧本语义（触发线抬高 =
更少行动 = 保守；预算上限调低 = 更少花钱 = 保守）。所以方向由 domain 侧
声明（``tighter_direction``），引擎只负责核验声明与数值一致。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Literal

from app.engine.contracts import ContractError, EvalSuite, Playbook
from app.engine.eval.runner import Decider, SuiteReport, run_suite
from app.engine.rsi.guard import (RSIChangeKind, RSIPermissionError,
                                  RSIProposal, assert_rsi_may_apply,
                                  requires_human_review)
from app.engine.rsi.pacing import PacingContext, assert_pacing_allows

# (新参数值, 新版本号) -> 新版剧本。由 domain pack 提供——引擎不知道
# 怎么用一个阈值重建出完整的领域剧本。
RebuildFn = Callable[[float, int], Playbook]


@dataclass(frozen=True)
class ApplyResult:
    applied: bool
    reason: str                      # applied | eval_gate_failed
    old_playbook: Playbook           # 回滚位：出问题时切回它即可
    new_playbook: Playbook | None
    eval_report: SuiteReport


async def apply_threshold_proposal(
        proposal: RSIProposal, *,
        old_playbook: Playbook,
        old_value: float, new_value: float,
        tighter_direction: Literal["up", "down"],
        rebuild: RebuildFn,
        eval_suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        human_approved: bool = False) -> ApplyResult:
    """把一个 TIGHTEN 提案落成新版剧本。见模块 docstring 的流程与失败通道。

    ``pacing`` 是必填的——限速是门禁不是选项，可选参数就是可绕过的门禁
    （plan.md §2.4.3：能力可以是雏形，门禁不能是雏形）。
    """
    if tighter_direction not in ("up", "down"):
        raise ContractError(
            f"tighter_direction must be 'up' or 'down', "
            f"got {tighter_direction!r}")

    # 0. 部署限速——快过环境反馈速率的改进复利的是噪声（D15）
    assert_pacing_allows(old_playbook, pacing)

    # 1. L-X 闸，第二次——生成侧过了闸不免检，写路径必须自己再问一次
    assert_rsi_may_apply(proposal)

    # 2. 层级门禁
    if requires_human_review(proposal.level) and not human_approved:
        raise RSIPermissionError(
            f"level {proposal.level} changes require human review; "
            f"refusing to apply without approval: {proposal.description}")

    # 3. 只应用收紧提案，且数值方向必须与领域声明一致
    if proposal.change_kind != RSIChangeKind.TIGHTEN:
        raise RSIPermissionError(
            f"apply_threshold_proposal only accepts TIGHTEN proposals, "
            f"got {proposal.change_kind.value}: {proposal.description}")
    if new_value == old_value:
        raise RSIPermissionError(
            "proposed value equals current value — nothing to tighten")
    moved_up = new_value > old_value
    if moved_up != (tighter_direction == "up"):
        raise RSIPermissionError(
            f"proposal claims TIGHTEN but moves the value the loosening way "
            f"({old_value} -> {new_value}, tighter is "
            f"{tighter_direction}); refusing")

    # 4. 重建新版剧本，身份必须连续（同 id、版本恰好 +1）
    new_playbook = rebuild(new_value, old_playbook.version + 1)
    if new_playbook.id != old_playbook.id:
        raise ContractError(
            f"rebuild changed playbook identity: {old_playbook.id!r} -> "
            f"{new_playbook.id!r}")
    if new_playbook.version != old_playbook.version + 1:
        raise ContractError(
            f"rebuild must bump version exactly once: "
            f"{old_playbook.version} -> {new_playbook.version}")

    # 5. Eval Gate 复核（含 held-out——最终门禁必须全量）
    report = await run_suite(eval_suite, decider, include_held_out=True)
    if not report.gate_passed:
        return ApplyResult(applied=False, reason="eval_gate_failed",
                           old_playbook=old_playbook, new_playbook=None,
                           eval_report=report)

    return ApplyResult(applied=True, reason="applied",
                       old_playbook=old_playbook, new_playbook=new_playbook,
                       eval_report=report)
