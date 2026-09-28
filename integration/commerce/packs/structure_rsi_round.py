"""packs/commerce：RSI 第一次结构级（L-C）试跑。

与 L-A 的 ``rsi_round.py`` 同精神、同边界：把 ``engine/rsi/propose.py``
新增的结构提案器（``StructureSignal``/``default_structure_proposer``）接上
一条真实剧本，验证「提案生成 → 结构 diff 摘要进人审描述 → human_confirmed
→ apply_structure_change → 回滚位真实」这条链路在 commerce 领域里能真的
跑通——不是引擎测试里那种域无关假剧本。

**场景**：弃购挽回剧本的一个更早期版本 ``build_single_step_playbook()``
只有「发券」一步，没有「发挽回消息」这一步。试点观测（这里同 L-A 一样是
手工构造的 ``StructureSignal``，真实数据源接线是批次 F 的事，
``propose.py`` 的文档早写明这份摘要由调用方提供）显示：只发券这一步命中
率不够，带消息提醒的挽回历史上表现明显更好——``default_structure_
proposer`` 据此提议新增 ``TOOL_MESSAGE_SEND`` 这一步。

**不自动应用**——同 L-A 的纪律：``propose_structure_change`` 只产出过闸
的提案；真正把它落成新版剧本、走 ``apply_structure_change`` 全流程（含
硬性人审）是 ``apply_structure_round`` 的事，且 ``human_confirmed`` 必须
由调用方显式传入，不能有默认值悄悄免检。
"""
from __future__ import annotations

from dataclasses import dataclass, replace

from thor.engine.contracts import CandidateAction, Playbook
from thor.engine.rsi.pacing import PacingContext
from thor.engine.rsi.propose import (StructureProposal, StructureSignal,
                                    default_structure_proposer)
from thor.engine.rsi.structure_path import (PlaybookStructureChange,
                                           StructureApplyResult,
                                           apply_structure_change)
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs.rsi_round import (cart_recovery_eval_registry,
                                          register_guard_target_for_round,
                                          sim_pacing)


def build_single_step_playbook(version: int = 1) -> Playbook:
    """弃购挽回剧本的一个更早期变体：只有「发券」这一步，没有「发挽回
    消息」——用于演示 L-C「给剧本加一步」这条最小场景。与
    ``cart_recovery.build_playbook()``（当前生产形态，两步）是两个独立的
    构造函数，互不影响：这里不改动、不依赖那份既有定义，只是同一剧本谱系
    下一个假设的更早版本，专供本模块的结构提案演示使用。"""
    return Playbook(
        id=cr.PLAYBOOK_ID, version=version, domain=cr.DOMAIN,
        trigger=cr.build_playbook().trigger,
        activation_lag="1h", observation_window="7d", attribution="holdout",
        candidate_actions=(
            CandidateAction(tool=cr.TOOL_COUPON_ISSUE, param_space={
                "cart_id": {}, "discount_pct": {"min": 5, "max": 20}}),),
        expected_effect=cr.build_playbook().expected_effect,
        guards=cr.build_playbook().guards)


def build_structure_signal(playbook: Playbook, *, sample_count: int = 24,
                           hit_rate: float = 0.25) -> StructureSignal:
    """按当前剧本的步骤拓扑构造一份结构级信号。``candidate_add`` 里的
    ``TOOL_MESSAGE_SEND`` 是领域侧基于试点观测算好的候选（历史上「发券+
    消息」组合的命中率明显高于「只发券」），交给 proposer 挑选。"""
    current_steps = tuple(a.tool for a in playbook.candidate_actions)
    return StructureSignal(
        playbook_id=playbook.id, current_steps=current_steps,
        sample_count=sample_count, hit_rate=hit_rate,
        candidate_add=(cr.TOOL_MESSAGE_SEND,))


def propose_structure_change(playbook: Playbook, *, sample_count: int = 24,
                             hit_rate: float = 0.25
                             ) -> StructureProposal | None:
    """跑一次结构提案（内含 L-X 闸——``default_structure_proposer`` 产出
    的提案由调用方自行决定是否要过闸；这里直接复用引擎侧默认 proposer，
    闸校验发生在 ``apply_structure_change`` 内部，同 L-A 的两道闸设计）。
    """
    signal = build_structure_signal(playbook, sample_count=sample_count,
                                    hit_rate=hit_rate)
    return default_structure_proposer(signal)


def _add_message_step(old_playbook: Playbook) -> Playbook:
    """按提案意图重建新版剧本：在既有候选动作末尾追加「发挽回消息」这
    一步，version+1、id 不变——谱系连续性由 ``PlaybookStructureChange``
    构造期核验，这里只负责按 domain 语义拼出新版本。"""
    new_step = CandidateAction(tool=cr.TOOL_MESSAGE_SEND, param_space={
        "cart_id": {}, "tone": ["gentle", "urgent"]})
    return replace(old_playbook, version=old_playbook.version + 1,
                  candidate_actions=old_playbook.candidate_actions
                  + (new_step,))


@dataclass(frozen=True)
class StructureRoundReport:
    playbook: Playbook
    structure_proposal: StructureProposal | None


def run_structure_round(*, sample_count: int = 24, hit_rate: float = 0.25
                        ) -> StructureRoundReport:
    """跑一轮：构造早期单步剧本 → 生成结构提案（可能为 None）。不落地，
    只产出「过闸的提案」，与 L-A 的 ``run_first_rsi_round`` 同一分工。"""
    playbook = build_single_step_playbook()
    proposal = propose_structure_change(playbook, sample_count=sample_count,
                                        hit_rate=hit_rate)
    return StructureRoundReport(playbook=playbook,
                                structure_proposal=proposal)


async def apply_structure_round(
        report: StructureRoundReport, *, human_confirmed: bool,
        pacing: PacingContext | None = None) -> StructureApplyResult | None:
    """把一轮的结构提案落成新版剧本（L-C，需人审）。没有可应用的提案
    返回 ``None``；有则重建新版剧本、构造 ``PlaybookStructureChange``，走
    引擎 ``apply_structure_change`` 全流程（限速 → 二次 L-X 闸 → 人审硬性
    前置 → 改动准入闸，diff 摘要由 ``apply_structure_change`` 自动塞进人
    审描述），返回带回滚位（= 旧版剧本）的结果。"""
    if report.structure_proposal is None:
        return None
    old_playbook = report.playbook
    new_playbook = _add_message_step(old_playbook)
    change = PlaybookStructureChange(old_playbook=old_playbook,
                                     new_playbook=new_playbook)
    resolved_pacing = pacing or sim_pacing()
    result = await apply_structure_change(
        change, proposal=report.structure_proposal.proposal,
        suite=cr.build_eval_suite(), decider=cr.default_decider,
        pacing=resolved_pacing, human_confirmed=human_confirmed,
        registry=cart_recovery_eval_registry())

    # 3A0-8b 接线：apply 成功后登记 guard target（四条通路之一，见
    # rsi_round.register_guard_target_for_round 的共用说明）。
    if result.applied:
        await register_guard_target_for_round(
            result, env=resolved_pacing.env, target_id=new_playbook.id,
            playbook=new_playbook)
    return result
