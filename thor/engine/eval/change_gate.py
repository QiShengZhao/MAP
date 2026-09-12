"""改动准入闸：改 prompt / 换模型 / 上新剧本 / 上新工具，四类改动统一过
回归门禁（docs/phase2/plan.md §2.3 交付第 3 条 + §6 出口指标）。

**现状缺口**：``engine/rsi/apply.py`` 目前只有一条通路——``apply_threshold_
proposal`` 只服务 L-A 剧本阈值这一种改动（数值方向核验 + 重建剧本 +
``run_suite``）。改 prompt（文本级）、换模型（参数级但语义不同）、上新
剧本（可能是结构级）、上新工具（代码级）都没有对应闸口，出口指标要求的
「四类改动全部过回归门禁」目前只覆盖了四分之一。

**本模块的边界**（读者务必先看这条，否则会以为这里该接线）：

- 只回答一个问题——「这个改动允不允许上」，返回 ``ChangeGateReport``。
- 不接线到 ``rsi/apply.py``。把哪类改动路由到哪个 apply 函数、怎么把
  ``ChangeGateReport.approved`` 落成实际的 prompt/模型/剧本/工具切换，
  是验收人接线时做的事——那部分需要碰 ``rsi/apply.py`` 与各 domain 的
  实际改动执行逻辑，均不在本模块允许改动的文件范围内。
- 不执行任何改动本身。不写 prompt 文件、不切模型路由、不注册新工具、
  不改剧本 DB 记录。纯判定，不写库（与 ``runner.py``/``e2e.py`` 同一
  层次约束）。
- 引擎层、域无关：不知道「这个 prompt 是什么」「这个模型叫什么名字」，
  只知道 ``ChangeDescriptor`` 里申报的 change_type/rsi_level/target。

**四类改动 → RSI 层级的映射依据**（``ALLOWED_LEVELS``，docs/phase2/plan.md
§2.4 L-A~L-E 定义）：

- ``PROMPT``   → L-B  唯一。Prompt 措辞属于「文本级」，L-B 的定义原文
  就包含 Prompt——没有第二种合理层级。
- ``MODEL``    → L-A  唯一。换模型是「参数级」路由选择（路由权重的一种），
  不改变系统的结构或引入新代码，落在 L-A。
- ``PLAYBOOK`` → L-A 或 L-C。剧本改动分两种：只调参数（触发阈值、动作
  幅度）落 L-A，与 ``apply.py`` 现有的阈值通路同级；新增/删除步骤、改
  编排拓扑是「结构级」，落 L-C（须人审）。同一 change_type 允许两个层级
  是剧本改动本身的两种形态，不是模糊地带——调用方必须显式声明是哪一种，
  构造期会校验声明的 rsi_level 落在允许集合内。
- ``TOOL``     → L-D  唯一。新工具意味着新源码，是「代码级」，且
  ``levels.py`` 里 L-D 是唯一强制沙箱+单测的层级——上新工具不跑沙箱是
  RSI 改动里风险最高的场景之一。

**门禁流程**（``gate_change``）：

1. 先查层级门禁，不跑 eval（省成本，L-C+ 没人审基本不可能通过后续 eval
   也无意义跑）：
   - ``rsi_level`` 在 ``REQUIRES_HUMAN_REVIEW`` 里且 ``human_approved``
     不为真 → 拒绝，``reason="human_review_required"``。
   - ``rsi_level`` 在 ``REQUIRES_SANDBOX_AND_TESTS`` 里且 ``sandbox_passed``
     不严格等于 ``True`` → 拒绝，``reason="sandbox_tests_required"``。
     （``None`` 与 ``False`` 同等对待——「没告诉我跑没跑」不能当「跑过了」。）
2. 过闸后，``run_suite(suite, decider, include_held_out=True)``——最终
   门禁必须全量含 held-out（docs/phase2/engine/eval-harness.md §6：
   held-out 只在最终 gate 用）。``gate_passed`` 为假 →
   ``reason="eval_gate_failed"``。
3. B 层过闸后，若调用方传入了 ``perturbation``（``e2e.
   PerturbationCheck``），再跑一次 ``e2e.run_perturbation_gate``（±50%
   参数扰动，plan.md §3.4 硬规则 2）——不通过 →
   ``reason="perturbation_gate_failed"``。不传 ``perturbation`` 则跳过
   这一步，退回只看 B 层的旧行为（兼容尚未接上仿真 Environment 的改动
   类型）。「不跑扰动门就过不了闸」精确的含义在此：**一旦传了
   ``perturbation``，approval 就不可能绕开它**，没有半路放行的分支。
4. 全过 → ``approved=True``，``reason="approved"``。

拒绝一律走返回值，不抛异常——与 ``apply.py`` 的约定一致：「门禁拦下是
正当结局，不是程序错误」。唯一的例外是 ``ChangeDescriptor`` 自身构造
非法（未知 change_type、rsi_level 不在该 change_type 的允许集合内、
目标标识为空）——那是调用方的编程错误，必须在构造期就响，不能悄悄放过
去在门禁里才发现。
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Any

from thor.engine.contracts import ContractError, EvalSuite
from thor.engine.eval.e2e import PerturbationCheck, run_perturbation_gate
from thor.engine.eval.runner import Decider, SuiteReport, run_suite
from thor.engine.registry import ToolRegistry
from thor.engine.rsi.levels import (REQUIRES_HUMAN_REVIEW,
                                   REQUIRES_SANDBOX_AND_TESTS,
                                   SelfImproveLevel)


class ChangeType(str, Enum):
    PROMPT = "prompt"
    MODEL = "model"
    PLAYBOOK = "playbook"
    TOOL = "tool"
    RETRIEVAL_STRATEGY = "retrieval_strategy"


# 五类改动 → 允许的 RSI 层级集合。见模块 docstring 的映射依据。
# ``ALLOWED_LEVELS`` 本身覆盖 ``ChangeType`` 的全部成员——测试用
# ``set(ChangeType) == set(ALLOWED_LEVELS)`` 断言这一点，防止新增
# change_type 时漏配映射,导致该类型悄悄绕过层级校验。
ALLOWED_LEVELS: dict[ChangeType, frozenset[SelfImproveLevel]] = {
    ChangeType.PROMPT: frozenset({SelfImproveLevel.L_B}),
    ChangeType.MODEL: frozenset({SelfImproveLevel.L_A}),
    ChangeType.PLAYBOOK: frozenset({SelfImproveLevel.L_A, SelfImproveLevel.L_C}),
    ChangeType.TOOL: frozenset({SelfImproveLevel.L_D}),
    # Semantica 集成 Phase 4：检索策略替换（lexical→semantica）走 L-C
    # （独立人审必选），与 k/阈值/budget 调参的 PLAYBOOK L-C 同级别
    # 但不同 change_type——策略替换的影响面更大（换了数据来源，
    # 不只是调参数），因此单独归类以便审计区分。
    ChangeType.RETRIEVAL_STRATEGY: frozenset({SelfImproveLevel.L_C}),
}


@dataclass(frozen=True)
class ChangeDescriptor:
    """一个待过闸的改动。

    ``target`` 是目标标识——按 ``change_type`` 分别是 prompt_id / model_id /
    playbook_id / tool_name。本模块域无关，不解释这个字符串的领域含义，
    只要求它非空（空标识说明调用方没有真的指出改的是哪个对象）。
    """

    change_type: ChangeType
    rsi_level: SelfImproveLevel
    target: str
    description: str = ""

    def __post_init__(self) -> None:
        if not isinstance(self.change_type, ChangeType):
            raise ContractError(
                f"unknown change_type: {self.change_type!r}")
        if not isinstance(self.rsi_level, SelfImproveLevel):
            raise ContractError(f"unknown rsi_level: {self.rsi_level!r}")
        allowed = ALLOWED_LEVELS[self.change_type]
        if self.rsi_level not in allowed:
            raise ContractError(
                f"change_type {self.change_type.value!r} may only use "
                f"rsi_level in {sorted(lvl.value for lvl in allowed)}, "
                f"got {self.rsi_level.value!r}")
        if not self.target:
            raise ContractError(
                "ChangeDescriptor.target must be a non-empty identifier "
                "(prompt_id/model_id/playbook_id/tool_name)")


@dataclass(frozen=True)
class ChangeGateReport:
    """门禁结论。``eval_report`` 在前置拒绝（人审/沙箱未过）时为 ``None``——
    那两种拒绝根本没跑到 eval 那一步，装一个假的空 SuiteReport 反而误导。
    """

    approved: bool
    reason: str  # approved | human_review_required | sandbox_tests_required
                 # | eval_gate_failed | perturbation_gate_failed
    descriptor: ChangeDescriptor
    eval_report: SuiteReport | None


async def gate_change(
        descriptor: ChangeDescriptor, suite: EvalSuite, decider: Decider, *,
        human_approved: bool = False,
        sandbox_passed: bool | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None) -> ChangeGateReport:
    """四类改动共用的准入闸。见模块 docstring 的流程说明。

    ``registry``/``policy``（TASK 3B2-3）：透传给 ``run_suite``，供硬项
    事实的注册表推导使用（``registry=None`` 时退回 ``engine.eval.facts``
    文档的过渡期默认值，不影响本函数既有的判定流程）。
    """
    if descriptor.rsi_level in REQUIRES_HUMAN_REVIEW and not human_approved:
        return ChangeGateReport(
            approved=False, reason="human_review_required",
            descriptor=descriptor, eval_report=None)

    if (descriptor.rsi_level in REQUIRES_SANDBOX_AND_TESTS
            and sandbox_passed is not True):
        return ChangeGateReport(
            approved=False, reason="sandbox_tests_required",
            descriptor=descriptor, eval_report=None)

    report = await run_suite(suite, decider, include_held_out=True,
                             registry=registry, policy=policy)
    if not report.gate_passed:
        return ChangeGateReport(
            approved=False, reason="eval_gate_failed",
            descriptor=descriptor, eval_report=report)

    if perturbation is not None:
        pert_report = await run_perturbation_gate(
            perturbation.case, perturbation.environment_factory,
            perturbation.episode, perturb_params=perturbation.perturb_params,
            seed=perturbation.seed, factors=perturbation.factors, suite=suite)
        if not pert_report.passed:
            return ChangeGateReport(
                approved=False, reason="perturbation_gate_failed",
                descriptor=descriptor, eval_report=report)

    return ChangeGateReport(
        approved=True, reason="approved", descriptor=descriptor,
        eval_report=report)
