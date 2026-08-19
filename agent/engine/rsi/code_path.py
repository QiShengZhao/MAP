"""L-D 代码级窄通路（docs/phase2/plan.md §2.4「上新工具/新代码」）。

流程与 ``apply.py``（L-A 参数级）、``text_path.py``（L-B 文本级）同形状，
但 L-D 是四个层级里唯一「新源码要跑起来」的一档——``levels.py`` 把它标
成唯一强制沙箱+单测的层级不是没有理由的：文本变体读错了顶多是措辞怪，
代码错了是会执行的。所以这条通路比 L-B 多一道证据关：

    沙箱证据（构造期已校验）→ 部署限速（assert_pacing_allows）→
    L-X 禁改区闸（assert_rsi_may_apply）→ 人点确认（human_confirmed，
    硬性）→ 改动准入闸（``change_gate.gate_change``，TOOL→L-D 映射已
    在 F-9 定案）→ ToolCodeApplyResult（带回滚位）

**沙箱证据是值对象，不是本模块跑出来的**：引擎层不 import
``app.runtime`` 下任何东西——沙箱怎么起、怎么跑、怎么收日志是 runtime
层的事（见 ``app.runtime.sandbox_base``/``sandbox_factory``，仅供理解
接口形状，本模块不引用）。``SandboxReport`` 是调用方（接线层）跑完沙箱
之后交给引擎的一份证词，引擎只核验这份证词本身站不站得住——「跑过沙箱
但一个测试都没跑」不能算过，所以 ``passed=True`` 而 ``tests_run=0`` 在
``SandboxReport`` 构造期就被拒绝，不留到运行时才发现。

**人审为什么在这里也是硬性前置，即便 levels.py 本身已经把 L-D 划进
``REQUIRES_HUMAN_REVIEW``**：这不是像 L-B 那样对层级表的重新收紧
（L-D 的人审要求层级表原本就有），而是复用 ``apply.py``
（``apply_threshold_proposal`` 步骤 2）已经确立的先例——凡是「不满足
就必然被 ``gate_change`` 判红」的前置条件，宁可在调用 ``gate_change``
之前自己问一次并**抛异常**，也不依赖对方用返回值告诉你「没通过」。
理由同上：这类缺失是「调用方没走完流程」，必须响，不能悄悄退化成一次
普通的门禁未过。沙箱证据的硬性前置检查同理——``sandbox.passed`` 不为
真直接抛 ``RSIPermissionError``，不留给 ``gate_change`` 的
``sandbox_tests_required`` 分支去处理。

**因此本模块调用 ``gate_change`` 时传入的 ``human_approved``/
``sandbox_passed`` 理论上永远满足对方的前置条件**——它们在到达
``gate_change`` 之前已经被本模块自己的硬性检查拦过一遍。如果
``gate_change`` 仍然给出前置拒绝（``eval_report is None``），说明两处
判定出现了分歧（例如未来 ``levels.py``/``change_gate.py`` 改了映射而
本模块没跟着改），这是需要立刻暴露的 bug，抛 ``ContractError``——照抄
``apply.py`` 步骤 5 的做法，不允许包装成一次普通的「门禁未过」。

失败通道对齐 ``apply.py``/``text_path.py``：权限/方向/证据违规
（限速超限、L-X 触碰、未人审、沙箱证据不达标）一律**抛异常**
（``RSIPermissionError`` 族）；``gate_change`` 判红是正当结局，走返回值
``applied=False``，不是程序错误。

**本模块不接线**：不注册工具、不触碰真实工具表、不调用任何沙箱执行
接口。只回答「这次上新工具/代码改动允不允许上」。注册落地是后续接线
里程碑的事——把 ``ToolCodeApplyResult.applied=True`` 落成工具表里真的
多了一条记录，需要碰 domain pack 的工具注册逻辑，不在本模块允许改动的
文件范围内。

引擎层、域无关：AST 扫描禁领域字面量，本文件不 import ``app.packs``
或 ``app.runtime`` 下任何东西。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from agent.engine.contracts import ContractError, EvalSuite, Playbook, ToolSpec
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
class SandboxReport:
    """一次沙箱执行的证词（值对象，本模块不产生它，只核验它）。

    ``sandbox_backend`` 只记录来源（如 ``"k8s"``/``"local"``），本模块
    不对具体后端做任何分支判断——它是域/环境细节，判定逻辑不该关心
    「哪个沙箱」，只关心「这份证词能不能被信」。

    ``passed=True`` 但 ``tests_run=0``：没有任何测试执行过，谈不上
    「通过」，只是「没有失败」——两者天差地别。构造期即拒，不允许这种
    自相矛盾的证词流入门禁。
    """

    passed: bool
    tests_run: int
    log_excerpt: str
    sandbox_backend: str

    def __post_init__(self) -> None:
        if self.tests_run < 0:
            raise ContractError(
                "SandboxReport.tests_run must be >= 0")
        if self.passed and self.tests_run < 1:
            raise ContractError(
                "SandboxReport claims passed=True with tests_run=0 — "
                "a sandbox run that executed zero tests is not evidence "
                "that anything passed; refusing to construct a "
                "self-contradictory report")


@dataclass(frozen=True)
class ToolCodeChange:
    """一次待上线的工具代码改动。

    两种形态：

    - 全新工具（``old_tool=None``）：``new_tool.version`` 必须恰好为
      ``1``——一个刚出生的工具没有历史版本可言。
    - 替换既有工具（``old_tool`` 非空）：``new_tool`` 必须与
      ``old_tool`` 同名（这是「升级实现」不是「换一个工具」），且
      ``new_tool.version`` 必须恰好等于 ``old_tool.version + 1``——与
      ``text_path.PromptVariant`` 的谱系连续性要求、``apply.py`` 重建
      剧本时 version 必须 +1 同一精神：版本号是历史轨迹回放时唯一能
      解释「当时这个工具是什么语义」的锚点，断裂或跳跃都会让回放失真。
    """

    new_tool: ToolSpec
    old_tool: ToolSpec | None = None

    def __post_init__(self) -> None:
        if self.old_tool is None:
            if self.new_tool.version != 1:
                raise ContractError(
                    f"tool {self.new_tool.name!r} has no old_tool (this is "
                    f"a brand-new registration), so its first version must "
                    f"be 1, got {self.new_tool.version}")
            return
        if self.new_tool.name != self.old_tool.name:
            raise ContractError(
                f"a tool-code change replaces one tool's implementation, "
                f"not swaps to a different tool: old_tool "
                f"{self.old_tool.name!r} -> new_tool {self.new_tool.name!r}")
        if self.new_tool.version != self.old_tool.version + 1:
            raise ContractError(
                f"tool {self.new_tool.name!r} lineage broken: version must "
                f"bump by exactly one on replacement, "
                f"{self.old_tool.version} -> {self.new_tool.version}")


@dataclass(frozen=True)
class ToolRollback:
    """回滚位。两种语义二选一，构造期强制诚实表达是哪一种。

    替换场景（``old_tool`` 非空）：回滚 = 把工具表里这个名字重新指回
    旧实现，语义清晰。

    全新工具场景（没有旧版本可回退）：唯一诚实的「回滚」是把这个新工具
    整个注销掉——``deregister_tool`` 记录它的名字，不是假装还有一个
    「更旧的版本」可以退回去（根本没有）。
    """

    old_tool: ToolSpec | None
    deregister_tool: str | None

    def __post_init__(self) -> None:
        if (self.old_tool is None) == (self.deregister_tool is None):
            raise ContractError(
                "ToolRollback must set exactly one of old_tool/"
                "deregister_tool — a rollback position is either "
                "'restore this old version' or 'deregister this new tool', "
                "never both, never neither")

    @staticmethod
    def restore(old_tool: ToolSpec) -> "ToolRollback":
        return ToolRollback(old_tool=old_tool, deregister_tool=None)

    @staticmethod
    def deregister(tool_name: str) -> "ToolRollback":
        return ToolRollback(old_tool=None, deregister_tool=tool_name)


@dataclass(frozen=True)
class ToolCodeApplyResult:
    """L-D 通路的落地结论。

    ``rollback`` 只在 ``applied=True`` 时有意义，与 ``TextApplyResult.
    rollback_to_version``/``ApplyResult.new_playbook`` 在拒绝分支置空
    同一约定——没上线就没有需要回滚的东西。
    """

    applied: bool
    reason: str                       # applied | eval_gate_failed
    change: ToolCodeChange
    gate_report: ChangeGateReport | None
    rollback: ToolRollback | None


async def apply_tool_code_change(
        change: ToolCodeChange, *,
        sandbox: SandboxReport | None,
        proposal: RSIProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        playbook: Playbook,
        human_confirmed: bool,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None) -> ToolCodeApplyResult:
    """把一次工具代码改动推上线。见模块 docstring 的流程与差异说明。

    ``history_repo``/``perturbation`` 同 ``apply.py``：前者缺省不持久化
    这次部署，传了则在 applied=True 后写回一条记录；后者缺省跳过扰动
    门，传了则 ``gate_change`` 必须让扰动门跑赢才放行。

    ``registry``/``policy``（TASK 3B2-3b）：透传给 ``gate_change``（继而
    透传给 ``run_suite``），供 ``suite``/``decider`` 产出的决策做硬项事实
    的注册表推导；缺省 ``None`` 时退回 ``engine.eval.facts`` 的过渡期默认
    值。本模块域无关，注册表实例由调用方（domain pack）提供——通常是那
    份已经为同一 ``suite`` 装配好的注册表，直接复用即可。

    ``playbook`` 用于限速判定——与 ``text_path.apply_prompt_variant`` 同
    一用法：新工具依附在某条剧本的候选动作里，重部署间隔约束跟着这条
    剧本的 settle 窗口走，L-D 不享受比 L-A/L-B 更宽松的节奏豁免（改的
    是代码，风险只会更高，不会更低）。

    ``sandbox`` 允许为 ``None``——表示调用方压根没跑过沙箱就来申请上线，
    这与「跑了但没过」（``passed=False``）都属于证据不达标，同一硬性
    拒绝，抛 ``RSIPermissionError``。
    """
    # 0. 沙箱证据——L-D 独有的一道关，L-B/L-A 没有。证据本身的自洽性
    #    （passed=True 时 tests_run>=1）已经在 SandboxReport 构造期核验
    #    过，这里只问「这份证词够不够格」，不重新核验它的内部一致性。
    if sandbox is None or not sandbox.passed:
        raise RSIPermissionError(
            f"L-D code-path apply requires a passing sandbox run before "
            f"going live (levels.py: L-D is the only level that mandates "
            f"sandbox + unit tests); refusing tool "
            f"{change.new_tool.name!r} without it "
            f"(sandbox={'missing' if sandbox is None else 'not passed'})")

    # 1. 部署限速——与 L-A/L-B 通路同一道闸，代码级改动不享受豁免
    assert_pacing_allows(playbook, pacing)

    # 2. L-X 闸——生成侧过闸不免检，写路径必须自己再问一次
    assert_rsi_may_apply(proposal)

    # 3. 人点确认——L-D 本身就是 levels.py 里 REQUIRES_HUMAN_REVIEW 的
    #    一员，这里的硬性检查不是重新收紧层级表（不同于 text_path 对
    #    L-B 的收紧），而是复用 apply.py 的先例：把「不满足就必然被
    #    gate_change 判红」的前置条件提前变成一次显式抛出，好让调用方
    #    在花掉一次 eval 成本之前就看见问题。
    if not human_confirmed:
        raise RSIPermissionError(
            f"L-D code-path apply requires an explicit human click-to-"
            f"confirm before going live (new tool code is the highest-risk "
            f"RSI change kind); refusing tool {change.new_tool.name!r} "
            f"v{change.new_tool.version} without it")

    # 4. 四类改动统一准入闸——TOOL→L-D 映射已在 change_gate 定案，不在
    #    此重新实现层级判定或沙箱/eval 复核逻辑。human_approved/
    #    sandbox_passed 在到达这里之前已经被步骤 0/3 拦过一遍，理论上
    #    不会再触发 gate_change 内部的前置拒绝分支。
    descriptor = ChangeDescriptor(
        change_type=ChangeType.TOOL, rsi_level=SelfImproveLevel.L_D,
        target=change.new_tool.name,
        description=(proposal.description
                     or f"tool {change.new_tool.name} code change"))
    gate_report = await gate_change(
        descriptor, suite, decider,
        human_approved=human_confirmed, sandbox_passed=sandbox.passed,
        perturbation=perturbation, registry=registry, policy=policy)

    if gate_report.eval_report is None:
        # 步骤 0/3 已经核验过沙箱证据与人审；走到这里说明本模块的前置
        # 检查与 gate_change 内部的层级判定发生了分歧，必须响，不能
        # 包装成一次普通的「门禁未过」（同 apply.py 步骤 5）。
        raise ContractError(
            f"change gate rejected before eval ({gate_report.reason}) — "
            "apply-side prechecks and gate prechecks have diverged")

    if not gate_report.approved:
        return ToolCodeApplyResult(
            applied=False, reason=gate_report.reason, change=change,
            gate_report=gate_report, rollback=None)

    if history_repo is not None:
        await history_repo.record(DeploymentRecord(
            playbook_id=playbook.id, env=pacing.env, deployed_at=pacing.now,
            level=SelfImproveLevel.L_D.value,
            change_summary=descriptor.description))

    rollback = (ToolRollback.restore(change.old_tool)
                if change.old_tool is not None
                else ToolRollback.deregister(change.new_tool.name))
    return ToolCodeApplyResult(
        applied=True, reason="applied", change=change,
        gate_report=gate_report, rollback=rollback)
