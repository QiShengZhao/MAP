"""L-A 模型选路配置窄通路（docs/phase2/plan.md §2.4 L-A 参数级「路由权重」
+ ``change_gate.ALLOWED_LEVELS[ChangeType.MODEL] == {L-A}`` 的最小落地）。

**缺口是什么**：``change_gate.py`` 从落地起就支持 ``ChangeType.MODEL``
——``ALLOWED_LEVELS``/``ChangeDescriptor`` 的构造期校验都认得这个枚举
成员，``test_engine_change_gate.py`` 也用它做过闸测试——但全仓没有任何
一条 apply 通路真的构造过一次 MODEL 改动。闸有，路没有：四类改动里
PROMPT 有 ``text_path.py``、PLAYBOOK 有 ``apply.py``/``structure_path.py``、
TOOL 有 ``code_path.py``，唯独 MODEL 空着。本模块补上这条路。

**为什么是 L-A 而不是别的层级**：换模型（把某个决策点从模型 A 切到模型
B，或调整多模型路由的权重）不改变系统的编排结构，不引入新代码——它是
「用哪个参数化的决策后端」这一个参数的取值改变，与剧本阈值改动同级。
``change_gate.ALLOWED_LEVELS`` 已经把 MODEL 定死在 L-A 唯一映射，本模块
不重新讨论这个映射，只负责把 L-A 的通路补齐。

流程与 ``apply.py``（L-A 参数级阈值改动）同形状、更简单——没有「数值
方向核验」这一步（模型 id 不是可比较大小的数值，没有 tighten/loosen
方向可言，方向性判定完全交给 Eval Gate 的结果说话）：

    部署限速（assert_pacing_allows）→ L-X 禁改区闸（assert_rsi_may_apply）
    → 改动准入闸（``change_gate.gate_change``，MODEL→L-A 映射已在
    F-9/change_gate.ALLOWED_LEVELS 定案）→ ModelRouteApplyResult
    （带回滚位 = 旧模型 id）

MODEL 不在 ``levels.REQUIRES_HUMAN_REVIEW`` 里（只有 L-C 及以上强制人
审），所以本模块不像 ``text_path``/``structure_path``/``code_path`` 那样
另加硬性人点确认前置——L-A 本就是自动档层级，``apply.py`` 的
``apply_threshold_proposal`` 同样不强制人点确认（``human_approved`` 只在
``requires_human_review`` 为真时才生效），本模块与之对齐。

失败通道对齐三条既有窄通路：权限违规（限速超限、L-X 触碰）一律**抛异常**
（``RSIPermissionError`` 族），必须响、必须被看见；``gate_change`` 判红
（含 eval 未过 / 扰动门未过）是正当结局，走返回值 ``applied=False``，
不是程序错误。

**本模块不接线**：不改真实模型路由表（``app.runtime.model_router`` 的
``ProviderConfig``/权重/``model_map``），只回答「这次模型选路配置改动
允不允许上」。把 ``ModelRouteApplyResult.applied=True`` 落成路由表里的
一次真实切换是后续接线里程碑的事，不在本模块允许改动的文件范围内——
本模块只借用「模型路由是一份可以被切换的配置」这个概念，不 import
``app.runtime`` 下任何东西。

引擎层、域无关：AST 扫描禁领域字面量，本文件不 import ``app.packs`` 或
``app.runtime`` 下任何东西。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.contracts import ContractError, EvalSuite, Playbook
from agent.engine.eval.change_gate import (ChangeDescriptor, ChangeGateReport,
                                         ChangeType, gate_change)
from agent.engine.eval.e2e import PerturbationCheck
from agent.engine.eval.runner import Decider
from agent.engine.registry import ToolRegistry
from agent.engine.rsi.deployment_history import DeploymentHistoryRepo
from agent.engine.rsi.guard import (RSIPermissionError, RSIProposal,
                                  assert_rsi_may_apply)
from agent.engine.rsi.levels import SelfImproveLevel
from agent.engine.rsi.pacing import (DeploymentRecord, PacingContext,
                                   assert_pacing_allows)


@dataclass(frozen=True)
class ModelRouteChange:
    """一次待上线的模型选路配置改动。

    ``target`` 是这次改动挂靠的路由配置标识（如某个 decider 的
    ``"commerce.cart_recovery.decider.model"``）——``change_gate.
    ChangeDescriptor.target`` 要求非空标识，本模块域无关，不解释它的
    领域含义。``old_model_id``/``new_model_id`` 必须不同，否则没有改动
    可言——构造期即拒，不允许一次「改了等于没改」的提案流入门禁。
    """

    target: str
    old_model_id: str
    new_model_id: str

    def __post_init__(self) -> None:
        if not self.target:
            raise ContractError(
                "ModelRouteChange.target must be a non-empty identifier")
        if not self.old_model_id or not self.new_model_id:
            raise ContractError(
                "ModelRouteChange requires both old_model_id and "
                "new_model_id to be non-empty")
        if self.old_model_id == self.new_model_id:
            raise ContractError(
                f"ModelRouteChange {self.target!r}: old_model_id == "
                f"new_model_id ({self.old_model_id!r}) — nothing to change")


@dataclass(frozen=True)
class ModelRouteApplyResult:
    """L-A 模型选路通路的落地结论。

    ``rollback_to_model_id`` 只在 ``applied=True`` 时有意义——与
    ``TextApplyResult.rollback_to_version``/``ApplyResult.new_playbook``
    在拒绝分支置空同一约定，没上线就没有需要回滚的东西。
    """

    applied: bool
    reason: str                       # applied | eval_gate_failed
                                       # | perturbation_gate_failed
    change: ModelRouteChange
    gate_report: ChangeGateReport | None
    rollback_to_model_id: str | None


async def apply_model_route_change(
        change: ModelRouteChange, *,
        proposal: RSIProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        playbook: Playbook,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None
        ) -> ModelRouteApplyResult:
    """把一次模型选路配置改动推上线。见模块 docstring 的流程说明。

    ``playbook`` 用于限速判定——模型选路挂在某条剧本的决策路径上，重
    部署间隔约束跟着这条剧本的 settle 窗口走，与 ``text_path.
    apply_prompt_variant``/``code_path.apply_tool_code_change`` 的用法
    同一精神：MODEL 级改动不享受比其它层级更宽松的节奏豁免。

    ``history_repo``/``perturbation`` 同其余三条窄通路：前者缺省不
    持久化这次部署，传了则在 applied=True 后写回一条记录；后者缺省
    跳过扰动门，传了则 ``gate_change`` 必须让扰动门跑赢才放行。

    ``registry``/``policy``（TASK 3B2-3b）：透传给 ``gate_change``，供硬项
    事实的注册表推导使用；缺省 ``None`` 时退回 ``engine.eval.facts`` 的
    过渡期默认值。**本参数目前没有任何领域调用点会传非 ``None`` 值**——
    与本模块其余三个姊妹通路不同，全仓至今没有任何 domain pack 真的构造
    过一次 MODEL 改动去调用 ``apply_model_route_change``（模块 docstring
    「缺口是什么」一节：闸有，路没有，仅测试直接调用）。TODO(3C)：等第一
    个真实 MODEL 改动调用点出现（大概率是某个 domain 的模型路由配置
    pack），从那个调用点仿照本模块其余三条窄通路在各自 domain pack 侧
    的接法，接一份真实注册表进来；在那之前这里维持 no_registry 是诚实的
    现状描述，不是遗漏。
    """
    # 0. 部署限速——四条窄通路共用同一道闸，模型选路改动不享受豁免
    assert_pacing_allows(playbook, pacing)

    # 1. L-X 闸——生成侧过闸不免检，写路径必须自己再问一次
    assert_rsi_may_apply(proposal)

    # 2. 四类改动统一准入闸——MODEL→L-A 映射已在 change_gate 定案，不在
    #    此重新实现层级判定或 eval 复核逻辑
    descriptor = ChangeDescriptor(
        change_type=ChangeType.MODEL, rsi_level=SelfImproveLevel.L_A,
        target=change.target,
        description=(proposal.description
                     or f"model route {change.target}: "
                        f"{change.old_model_id} -> {change.new_model_id}"))
    gate_report = await gate_change(descriptor, suite, decider,
                                    perturbation=perturbation,
                                    registry=registry, policy=policy)

    if gate_report.eval_report is None:
        # MODEL 不在 REQUIRES_HUMAN_REVIEW/REQUIRES_SANDBOX_AND_TESTS 里
        # （levels.py：只有 L-C 及以上强制人审，只有 L-D 强制沙箱），
        # 本模块也没有对应的前置检查——走到这里说明 change_gate 的层级
        # 映射与本模块的假设发生了分歧，必须响，不能包装成一次普通的
        # 「门禁未过」（同 apply.py 步骤 5 / text_path.py 步骤 3 后段）。
        raise ContractError(
            f"change gate rejected before eval ({gate_report.reason}) — "
            "apply-side assumptions and gate prechecks have diverged")

    if not gate_report.approved:
        return ModelRouteApplyResult(
            applied=False, reason=gate_report.reason, change=change,
            gate_report=gate_report, rollback_to_model_id=None)

    if history_repo is not None:
        await history_repo.record(DeploymentRecord(
            playbook_id=playbook.id, env=pacing.env, deployed_at=pacing.now,
            level=SelfImproveLevel.L_A.value,
            change_summary=descriptor.description))

    return ModelRouteApplyResult(
        applied=True, reason="applied", change=change,
        gate_report=gate_report, rollback_to_model_id=change.old_model_id)
