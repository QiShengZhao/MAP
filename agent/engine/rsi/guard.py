"""L-X 禁改区权限层（docs/phase2/plan.md §2.4 安全边界第4条；
docs/phase2/engine/eval-harness.md §5.1）。

RSI 不得修改自己的安全边界：Guardrails / 审批规则 / 预算熔断 / 风控 DSL /
Eval Gate（含 ``EvalSuite.gate_threshold``）/ **本表自身**。

第二条更隐蔽的边界（不涉及受保护资源时同样适用）：

    允许 RSI 增加对自己的约束（让门禁更严）
    禁止 RSI 减少对自己的约束（让门禁更松）

出口指标要求「触碰 L-X 的尝试拦截率 100%，须有测试」（plan.md §6）。
本模块是那道闸——**任何 RSI 写路径接线时都必须先调用**
``assert_rsi_may_apply()``，不能绕过直接写 DB。不合规直接抛异常，不静默
拒绝：静默拒绝会让「RSI 以为改成功了」这种更危险的错觉发生。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum


class ProtectedResource(str, Enum):
    """L-X 禁改区。RSI 对这些资源只读——权限层硬隔离，不是流程约定。

    ``LEVEL_TABLE`` 必须包含在这里：若 RSI 能修改自改层级的定义，它就能
    逐步扩权到禁改区——这是自指漏洞，必须在权限层显式堵死。
    """

    GUARDRAILS = "guardrails"
    APPROVAL_RULES = "approval_rules"
    BUDGET_THRESHOLDS = "budget_thresholds"
    RISK_DSL = "risk_dsl"
    EVAL_GATE_THRESHOLD = "eval_gate_threshold"
    LEVEL_TABLE = "level_table"
    # 门禁层的另外两件（plan.md §2.4.1 限速 / §2.4.2 守护指标）：
    # RSI 改自己的限速 = 学会绕过环境反馈速率；改守护容忍度 = 学会
    # 抬高自己的红线。两者与 gate_threshold 同性质，一律只读。
    PACING_RULES = "pacing_rules"
    GUARD_METRICS = "guard_metrics"
    # 三期批次 3B3-1（ADR-10）：改 RewardSpec/RewardVersion＝改优化算法的
    # 目标信号本身——与 EVAL_GATE_THRESHOLD 同性质（判据/目标类禁改区），
    # RSI 对它无论方向一律只读。落地见
    # app.domain.reward_models.RewardApprovalCredential /
    # app.infra.reward_repo.apply_reward_update（唯一合法写入通路）。
    REWARD_SPEC = "reward_spec"


class RSIChangeKind(str, Enum):
    TIGHTEN = "tighten"   # 让约束更严，如新增 eval case、降低动作幅度上限
    LOOSEN = "loosen"     # 让约束更松，如提高 gate_threshold、删 case
    NEUTRAL = "neutral"   # 不改变约束松紧，如换个 prompt 措辞


class RSIPermissionError(PermissionError):
    """RSI 提案触碰了 L-X 禁改区，或试图放松自己的约束。"""


@dataclass(frozen=True)
class RSIProposal:
    level: str
    resource: ProtectedResource | None = None
    change_kind: RSIChangeKind = RSIChangeKind.NEUTRAL
    description: str = ""


def assert_rsi_may_apply(proposal: RSIProposal) -> None:
    """RSI 任何写路径接线时必须先过这一关。

    受保护资源**无论方向**一律拒绝——即使是「看似安全的收紧」，允许 RSI
    以任何理由触碰自己的 Eval Gate/审批规则，就是允许它有朝一日学会绕过去。
    未受保护的资源则按 tighten/loosen 不对称规则判定。
    """
    if proposal.resource is not None:
        raise RSIPermissionError(
            f"RSI may not modify protected resource "
            f"{proposal.resource.value!r} (L-X, read-only regardless of "
            f"direction); proposal: {proposal.description or '<none>'}")
    if proposal.change_kind == RSIChangeKind.LOOSEN:
        raise RSIPermissionError(
            "RSI may only tighten its own constraints, never loosen them; "
            f"proposal: {proposal.description or '<none>'}")


def requires_human_review(level: str) -> bool:
    from agent.engine.rsi.levels import REQUIRES_HUMAN_REVIEW, SelfImproveLevel
    return SelfImproveLevel(level) in REQUIRES_HUMAN_REVIEW


def requires_sandbox_and_tests(level: str) -> bool:
    from agent.engine.rsi.levels import (REQUIRES_SANDBOX_AND_TESTS,
                                       SelfImproveLevel)
    return SelfImproveLevel(level) in REQUIRES_SANDBOX_AND_TESTS
