"""L-B 文本级窄通路（docs/phase2/plan.md §2.4.3）。

批次 F 的雏形范围明确写死：「生成 1 个 prompt 变体 → Eval 打分 → 人点
确认上线」的最小闭环——**不做自动 prompt 优化器**。这里只提供把这条
闭环跑起来所需的域无关编排；「怎么生成变体」「变体文本怎么写」是
domain pack 的事（见 ``MAPstore.packs.commerce.prompt_variants``），不在本
模块范围内。

流程与 ``apply.py``（L-A 参数级 apply）同形状但不同闸：

    限速（assert_pacing_allows）→ L-X 闸（assert_rsi_may_apply）→
    人点确认（human_confirmed，本模块独有的强制项）→
    改动准入闸（``change_gate.gate_change``，PROMPT→L-B 映射已在
    ``change_gate.ALLOWED_LEVELS`` 定案）→ TextApplyResult（带回滚位）

**与 L-A apply 通路的关键差异**：

- L-A 用 ``run_suite`` 直接复核 Eval Gate；L-B 用 ``change_gate.
  gate_change``——四类改动统一门禁已经在 F-9 落地，L-B 没有理由绕开它
  另起一套判定逻辑。本模块只负责在调用 ``gate_change`` 之前把 L-B 特有
  的前置条件（人点确认）过掉，不重复 ``gate_change`` 内部已经做的层级
  判定。
- ``levels.py`` 里 L-B 并不在 ``REQUIRES_HUMAN_REVIEW`` 里（那张表只
  卡 L-C 及以上）——但 §2.4.3 给 L-B 雏形下的定义原文就是「人点确认
  上线」。本模块把这条写死为硬性前置条件，比层级表本身更严格。这是
  刻意收紧，不是对层级表的重新解释：允许 RSI 通路比层级表更保守，不
  允许更松（``guard.py`` 的 tighten-only 精神在部署流程这一层的延伸）。
  未来若层级表也把 L-B 划入人审范围，本模块的检查是多余但无害的重复；
  若本模块的检查被去掉，则退化为「雏形阶段没有人审」，与规划定义相悖。
- 失败通道对齐 ``apply.py``：权限/确认类缺失（限速违规、L-X 触碰、
  未经人点确认）一律**抛异常**（``RSIPermissionError`` 族），必须响、
  必须被看见；``gate_change`` 判红是正当结局，走返回值
  ``applied=False``，不是程序错误。

**decider 边界**（调用方必须知道的事）：本模块收的 ``decider`` 参数
必须是「已经把 ``variant.text`` 编码进决策逻辑的 decider」——引擎不
知道、也不应该知道 prompt 文本怎么嵌入到一次决策调用里（那可能是
system prompt 拼接、few-shot 示例替换，或者压根不调真实 LLM 只是确定
性打分桩）。调用方（domain pack）负责构造这个 decider；本模块只负责
把它套进限速 → L-X → 人审 → 门禁 这条编排里。

引擎层、域无关：AST 扫描禁领域字面量，本文件不 import ``app.packs``
下任何东西。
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
class PromptVariant:
    """一个待上线的 prompt 文本变体。

    ``parent_version`` 是谱系字段——回滚要知道回到哪一版，不能只知道
    「当前版本」。谱系必须连续：``version`` 必须恰好等于
    ``parent_version + 1``（与 ``apply.py`` 里剧本 version 必须 +1 的
    连续性要求同精神），否则说明调用方跳过了某个版本或伪造了谱系，
    构造期即拒——不允许一个谱系断裂的变体流入门禁。

    基础版本（没有真正的父版本）用 ``parent_version=0``：``version=1``
    时 ``0 + 1 == 1`` 恰好自洽，不需要给「没有父版本」开一个特殊值。
    """

    prompt_id: str
    version: int
    text: str
    parent_version: int

    def __post_init__(self) -> None:
        if not self.prompt_id:
            raise ContractError("PromptVariant.prompt_id must be non-empty")
        if not self.text:
            raise ContractError("PromptVariant.text must be non-empty")
        if self.version < 1:
            raise ContractError(
                f"PromptVariant {self.prompt_id!r}: version must be >= 1")
        if self.parent_version < 0:
            raise ContractError(
                f"PromptVariant {self.prompt_id!r}: parent_version must "
                "be >= 0")
        if self.version != self.parent_version + 1:
            raise ContractError(
                f"PromptVariant {self.prompt_id!r} lineage broken: version "
                f"{self.version} must equal parent_version "
                f"({self.parent_version}) + 1")


@dataclass(frozen=True)
class TextApplyResult:
    """L-B 通路的落地结果。

    ``rollback_to_version`` 只在 ``applied=True`` 时有意义（回滚位是
    「已经上线的这版」的父版本；没上线就没有需要回滚的东西）——与
    ``apply.py`` 的 ``ApplyResult.new_playbook`` 在拒绝分支为 ``None``
    同一约定。
    """

    applied: bool
    reason: str                      # applied | eval_gate_failed
    variant: PromptVariant
    gate_report: ChangeGateReport | None
    rollback_to_version: int | None


async def apply_prompt_variant(
        variant: PromptVariant, *,
        proposal: RSIProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        playbook: Playbook,
        human_confirmed: bool,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None) -> TextApplyResult:
    """把一个 prompt 变体推上线。见模块 docstring 的流程与差异说明。

    ``playbook`` 用于限速判定——prompt 变体依附在某个剧本的执行路径
    上，重部署间隔约束跟着这个剧本的 settle 窗口走（与 ``apply.py``
    的 ``assert_pacing_allows(old_playbook, pacing)`` 同一用法）。

    ``human_confirmed`` 为假直接抛 ``RSIPermissionError``——这是 L-B
    雏形定义本身要求的，不是可选项，也不通过默认参数悄悄放行。

    ``history_repo``/``perturbation`` 同 ``apply.py``：前者缺省不持久化
    这次部署（向后兼容），传了则在 applied=True 后写回一条记录；后者
    缺省跳过扰动门，传了则 ``gate_change`` 必须让扰动门跑赢才放行。

    ``registry``/``policy``（TASK 3B2-3b）：透传给 ``gate_change``，供硬项
    事实的注册表推导使用；缺省 ``None`` 时退回 ``engine.eval.facts`` 的
    过渡期默认值。本模块域无关，注册表实例由调用方（domain pack）提供，
    通常是那份已经为同一 ``suite`` 装配好的注册表，直接复用即可。
    """
    # 0. 部署限速——与 L-A 通路同一道闸，文本级改动不享受豁免
    assert_pacing_allows(playbook, pacing)

    # 1. L-X 闸——生成侧过闸不免检，写路径必须自己再问一次
    assert_rsi_may_apply(proposal)

    # 2. 人点确认——L-B 雏形定义的核心约束，比 levels.py 更严格是刻意的
    if not human_confirmed:
        raise RSIPermissionError(
            f"L-B text-path apply requires an explicit human click-to-"
            f"confirm before going live (plan.md §2.4.3 minimal-loop "
            f"definition); refusing prompt {variant.prompt_id!r} "
            f"v{variant.parent_version}->v{variant.version} without it")

    # 3. 四类改动统一准入闸——PROMPT→L-B 映射已在 change_gate 定案，不
    #    在此重新实现层级判定或 eval 复核逻辑
    descriptor = ChangeDescriptor(
        change_type=ChangeType.PROMPT, rsi_level=SelfImproveLevel.L_B,
        target=variant.prompt_id,
        description=(proposal.description
                     or f"prompt {variant.prompt_id} v{variant.parent_version}"
                        f"->v{variant.version}"))
    report = await gate_change(descriptor, suite, decider,
                               perturbation=perturbation,
                               registry=registry, policy=policy)

    if not report.approved:
        return TextApplyResult(
            applied=False, reason=report.reason, variant=variant,
            gate_report=report, rollback_to_version=None)

    if history_repo is not None:
        await history_repo.record(DeploymentRecord(
            playbook_id=playbook.id, env=pacing.env, deployed_at=pacing.now,
            level=SelfImproveLevel.L_B.value,
            change_summary=descriptor.description))

    return TextApplyResult(
        applied=True, reason="applied", variant=variant,
        gate_report=report, rollback_to_version=variant.parent_version)
