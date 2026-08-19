"""L-C 结构级窄通路（docs/phase2/plan.md §2.4「剧本图（增删步骤）、工具
组合、编排拓扑」）。

四层级窄通路的最后一条，与 ``apply.py``（L-A 参数级）、``text_path.py``
（L-B 文本级）、``code_path.py``（L-D 代码级）同形状：

    结构改动是否成立（构造期已校验）→ 部署限速（assert_pacing_allows）→
    L-X 禁改区闸（assert_rsi_may_apply）→ 人点确认（human_confirmed，
    硬性，复用 apply.py 先例）→ 改动准入闸（``change_gate.gate_change``，
    PLAYBOOK→L-C 映射已在 F-9/change_gate.ALLOWED_LEVELS 定案）→
    StructureApplyResult（带回滚位 = 旧版剧本）

**本模块要回答的核心问题——「结构是否相同」怎么判定**：

``contracts.Playbook`` 没有显式的图/拓扑字段，剧本的编排结构落在
``candidate_actions: tuple[CandidateAction, ...]`` 这一个字段上——它既
装着「这一步调用哪个工具」（结构），也装着「这一步用什么参数范围」
（``param_space``，参数）。两者混在同一个字段里，判定「结构是否相同」
就不能用「整个剧本序列化后字符串相等」这种粗暴判法——那样连
``param_space`` 里一个数值的改动都会被算成「结构变了」，而这类改动
读 ``apply.py`` 的领域即知，本该走 L-A（``rebuild`` 重建剧本、只动
数值）而不是需要人审的 L-C。

判据是：**只看 ``candidate_actions`` 里每一步的 ``tool`` 名字序列
（忽略 ``version``/``param_space``），把它当作这条剧本的「步骤拓扑
签名」**。理由：

- ``tool`` 名字序列回答的是「这条剧本由哪些步骤组成、按什么顺序编排」
  ——这正是 plan.md §2.4 给 L-C 下的定义（「新增/删除步骤、改编排
  拓扑」）。
- ``CandidateAction.version`` 只是「这一步在用哪个版本的工具实现」，
  换版本是 L-D（工具代码）或该工具自身升版的事，不是这条剧本「换了
  哪些步骤」；``param_space`` 更纯粹是参数，动它是 L-A 的事。两者都
  排除在签名之外。
- 若两版剧本的步骤拓扑签名相同（步骤集合、顺序都一样），无论
  ``trigger``/``guards``/``expected_effect``/``param_space`` 怎么变，
  这都只是参数级改动，构造期直接拒绝并提示改走 ``apply.py``
  （L-A）——不允许一次纯参数改动借 L-C 的壳绕开 L-A 通路自己该走的
  数值方向核验。

**判定不是「非黑即白」的一句「相不相等」**——步骤拓扑之间存在三种可
观测差异，``StructureDiff`` 把它们都记下来，这是给 L-C 人审用的诊断
面：

- ``added_steps``：新序列里比旧序列多出来的工具（重复步骤按多重集
  差集计）。
- ``removed_steps``：旧序列里比新序列少掉的工具（同上）。
- ``reordered``：步骤集合完全一样（多重集相等）但顺序不同——编排
  拓扑变了，但既没加步骤也没删步骤，这也是结构改动的一种，不能被
  「集合相同就不算结构变了」这种更粗的判法漏掉。

三者只要有一项非空/为真，就判定为结构改动；三者都为空/假，就是纯
参数改动，构造期拒绝。

**为什么人审必须能看到 diff 而不是「有个结构改动」这五个字**：L-C 在
``levels.py`` 里本就在 ``REQUIRES_HUMAN_REVIEW``——人要在
``human_confirmed=True`` 之前看懂这次到底改了什么。``StructureDiff.
summary()`` 生成的可读文本会塞进 ``ChangeDescriptor.description``，
让 ``gate_change`` 门禁记录里能看见具体的步骤增删，不是一句空洞的
「结构变了」。

**门禁次序与失败通道对齐三条既有窄通路**：限速/L-X/人审缺失一律
**抛异常**（``RSIPermissionError`` 族），必须响、必须被看见；
``gate_change`` 判红是正当结局，走返回值 ``applied=False``。人审在此
硬性前置（即使 ``levels.py`` 已经把 L-C 划进 ``REQUIRES_HUMAN_REVIEW``），
是复用 ``apply.py``（``apply_threshold_proposal`` 步骤 2）与
``code_path.py``（步骤 3）已经确立的先例——凡是「不满足就必然被
``gate_change`` 判红」的前置条件，宁可在调用 ``gate_change`` 之前自己
问一次并抛异常，也不留给对方的返回值去说明「没通过」，省一次 eval
成本。``gate_change`` 若仍给出前置拒绝（``eval_report is None``），说明
本模块的前置检查与 ``change_gate``/``levels.py`` 的层级映射出现了分歧，
这是需要立刻暴露的 bug，照抄 ``apply.py``/``code_path.py`` 的做法抛
``ContractError``，不允许包装成一次普通的「门禁未过」。

**本模块不接线**：不改真实剧本表、不执行任何编排改动，只回答「这次
剧本结构改动允不允许上」。

引擎层、域无关：AST 扫描禁领域字面量，本文件不 import ``app.packs``
或 ``app.runtime`` 下任何东西。
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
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


def _step_signature(playbook: Playbook) -> tuple[str, ...]:
    """一条剧本的「步骤拓扑签名」——只取每一步的工具名，按序排列。

    刻意丢弃 ``CandidateAction.version``/``param_space``：见模块
    docstring 的判据说明，两者都是参数级信息，不属于「结构」。
    """
    return tuple(action.tool for action in playbook.candidate_actions)


@dataclass(frozen=True)
class StructureDiff:
    """人能读的结构差异摘要。构造只由 ``_compute_diff`` 产生，不对外暴露
    构造函数之外的拼装方式——差异必须是「从两版剧本算出来的」，不能被
    调用方手填几个字符串假装成一份 diff。
    """

    added_steps: tuple[str, ...]
    removed_steps: tuple[str, ...]
    reordered: bool

    @property
    def is_structural(self) -> bool:
        return bool(self.added_steps or self.removed_steps or self.reordered)

    def summary(self) -> str:
        """人审用的可读摘要。空 diff 返回明确的「无结构改动」而不是空
        字符串——空字符串在 UI 上容易被误读成「摘要缺失」而非「确实没
        有结构差异」。
        """
        parts: list[str] = []
        if self.added_steps:
            parts.append(f"新增步骤: {', '.join(self.added_steps)}")
        if self.removed_steps:
            parts.append(f"删除步骤: {', '.join(self.removed_steps)}")
        if self.reordered:
            parts.append("步骤集合不变，但编排顺序改变了")
        if not parts:
            return "无结构改动"
        return "；".join(parts)


def _compute_diff(old_playbook: Playbook, new_playbook: Playbook) -> StructureDiff:
    old_seq = _step_signature(old_playbook)
    new_seq = _step_signature(new_playbook)
    old_counts = Counter(old_seq)
    new_counts = Counter(new_seq)

    added: list[str] = []
    for tool, count in new_counts.items():
        extra = count - old_counts.get(tool, 0)
        if extra > 0:
            added.extend([tool] * extra)

    removed: list[str] = []
    for tool, count in old_counts.items():
        extra = count - new_counts.get(tool, 0)
        if extra > 0:
            removed.extend([tool] * extra)

    reordered = not added and not removed and old_seq != new_seq
    return StructureDiff(added_steps=tuple(added), removed_steps=tuple(removed),
                         reordered=reordered)


@dataclass(frozen=True)
class PlaybookStructureChange:
    """一次待上线的剧本结构改动。

    构造期校验三件事：

    1. 谱系身份——``old_playbook.id == new_playbook.id``（同 ``apply.py``
       重建剧本、``code_path.ToolCodeChange`` 替换既有工具时的身份约束：
       这是「升级同一条剧本」不是「换一条剧本」）。
    2. 谱系连续性——``new_playbook.version`` 必须恰好等于
       ``old_playbook.version + 1``（与三条既有窄通路同一精神，回放
       历史轨迹时唯一能解释「当时这条剧本长什么样」的锚点）。
    3. **必须真的是结构改动**——见模块 docstring 的判据说明。若两版
       剧本的步骤拓扑签名相同，构造期拒绝并提示改走 L-A
       （``apply.py``），不允许纯参数改动冒充结构改动混进 L-C 通路。

    ``diff`` 在构造期算好并冻结——它是这份改动「结构上到底变了什么」
    的唯一权威来源，调用方（apply 函数、人审 UI）都读这一份，不会出现
    「diff 算两次结果不一致」的问题。
    """

    old_playbook: Playbook
    new_playbook: Playbook
    diff: StructureDiff = field(init=False, compare=False)

    def __post_init__(self) -> None:
        if self.new_playbook.id != self.old_playbook.id:
            raise ContractError(
                f"a playbook structure change replaces one playbook's "
                f"steps, not swaps to a different playbook: old "
                f"{self.old_playbook.id!r} -> new {self.new_playbook.id!r}")
        if self.new_playbook.version != self.old_playbook.version + 1:
            raise ContractError(
                f"playbook {self.old_playbook.id!r} lineage broken: version "
                f"must bump by exactly one, "
                f"{self.old_playbook.version} -> {self.new_playbook.version}")

        diff = _compute_diff(self.old_playbook, self.new_playbook)
        if not diff.is_structural:
            raise ContractError(
                f"playbook {self.old_playbook.id!r} v{self.old_playbook.version}"
                f"->v{self.new_playbook.version} has an unchanged step "
                f"topology (same tools, same sequence) — this is a "
                f"parameter-only change, not a structural one; use the L-A "
                f"path (apply_threshold_proposal in apply.py) instead")
        object.__setattr__(self, "diff", diff)


@dataclass(frozen=True)
class StructureApplyResult:
    """L-C 通路的落地结论。

    ``rollback`` 只在 ``applied=True`` 时有意义——同三条既有窄通路的
    约定，没上线就没有需要回滚的东西。剧本级回滚天然就是「切回旧版
    剧本整体」（不像 ``ToolRollback`` 需要区分替换/注销两种语义——旧版
    剧本本身就是完整、可直接生效的回滚目标）。
    """

    applied: bool
    reason: str                        # applied | eval_gate_failed
    change: PlaybookStructureChange
    gate_report: ChangeGateReport | None
    rollback: Playbook | None


async def apply_structure_change(
        change: PlaybookStructureChange, *,
        proposal: RSIProposal,
        suite: EvalSuite, decider: Decider,
        pacing: PacingContext,
        human_confirmed: bool,
        history_repo: DeploymentHistoryRepo | None = None,
        perturbation: PerturbationCheck | None = None,
        registry: ToolRegistry | None = None,
        policy: Any = None) -> StructureApplyResult:
    """把一次剧本结构改动推上线。见模块 docstring 的流程与判据说明。

    ``pacing`` 按旧版剧本判定——与 ``apply.py``/``text_path.py``/
    ``code_path.py`` 同一用法：限速约束跟着旧版剧本的 settle 窗口走，
    结构改动不享受比其它层级更宽松的节奏豁免（改的是编排拓扑，风险不
    会比参数改动更低）。

    ``history_repo``/``perturbation`` 同 ``apply.py``：前者缺省不持久化
    这次部署，传了则在 applied=True 后写回一条记录；后者缺省跳过扰动
    门，传了则 ``gate_change`` 必须让扰动门跑赢才放行。

    ``registry``/``policy``（TASK 3B2-3b）：透传给 ``gate_change``，供硬项
    事实的注册表推导使用；缺省 ``None`` 时退回 ``engine.eval.facts`` 的
    过渡期默认值。本模块域无关，注册表实例由调用方（domain pack）提供，
    通常是那份已经为同一 ``suite`` 装配好的注册表，直接复用即可。
    """
    # 0. 部署限速——四条窄通路共用同一道闸，结构级改动不享受豁免
    assert_pacing_allows(change.old_playbook, pacing)

    # 1. L-X 闸——生成侧过闸不免检，写路径必须自己再问一次
    assert_rsi_may_apply(proposal)

    # 2. 人点确认——L-C 本就在 levels.py 的 REQUIRES_HUMAN_REVIEW 里，
    #    这里的硬性检查不是重新收紧层级表，而是复用 apply.py 步骤 2 /
    #    code_path.py 步骤 3 的先例：把「不满足就必然被 gate_change 判
    #    红」的前置条件提前变成一次显式抛出，省一次 eval 成本，也让调用
    #    方在门禁之前就看见问题。
    if not human_confirmed:
        raise RSIPermissionError(
            f"L-C structure-path apply requires an explicit human "
            f"click-to-confirm before going live (playbook structure "
            f"changes require human review per levels.py); refusing "
            f"playbook {change.new_playbook.id!r} "
            f"v{change.old_playbook.version}->v{change.new_playbook.version} "
            f"without it. Structure diff: {change.diff.summary()}")

    # 3. 四类改动统一准入闸——PLAYBOOK→L-C 映射已在 change_gate 定案。
    #    结构 diff 摘要塞进 description，是 L-C 人审唯一能看到「具体改
    #    了什么」的地方——只报「有个结构改动」等于没审。
    descriptor = ChangeDescriptor(
        change_type=ChangeType.PLAYBOOK, rsi_level=SelfImproveLevel.L_C,
        target=change.new_playbook.id,
        description=(
            f"{proposal.description or ('playbook ' + change.new_playbook.id + ' structure change')}"
            f" | structure diff: {change.diff.summary()}"))
    gate_report = await gate_change(
        descriptor, suite, decider, human_approved=human_confirmed,
        perturbation=perturbation, registry=registry, policy=policy)

    if gate_report.eval_report is None:
        # 步骤 2 已经核验过人审；走到这里说明本模块的前置检查与
        # gate_change 内部的层级判定发生了分歧，必须响，不能包装成一次
        # 普通的「门禁未过」（同 apply.py 步骤 5 / code_path.py 步骤 4）。
        raise ContractError(
            f"change gate rejected before eval ({gate_report.reason}) — "
            "apply-side prechecks and gate prechecks have diverged")

    if not gate_report.approved:
        return StructureApplyResult(
            applied=False, reason=gate_report.reason, change=change,
            gate_report=gate_report, rollback=None)

    if history_repo is not None:
        await history_repo.record(DeploymentRecord(
            playbook_id=change.new_playbook.id, env=pacing.env,
            deployed_at=pacing.now, level=SelfImproveLevel.L_C.value,
            change_summary=descriptor.description))

    return StructureApplyResult(
        applied=True, reason="applied", change=change,
        gate_report=gate_report, rollback=change.old_playbook)
