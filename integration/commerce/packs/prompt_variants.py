"""commerce 侧 L-B 文本级窄通路的最小实例（docs/phase2/plan.md §2.4.3）。

场景沿用 ``cart_recovery``：弃购挽回消息的生成措辞。批次 F 的雏形范围
只要求「1 个 prompt 变体」跑通全链路，不要求真的接一个 LLM——这里给
``BASE_PROMPT``（v1，当前上线措辞）与一个确定性的 v2 变体
（``build_variant()``），以及一个让 Eval 能区分两版打分差异的
``build_variant_decider``（不调用真实 LLM，用变体语义做确定性推导）。

``run_lb_round`` 把 ``agent.engine.rsi.text_path.apply_prompt_variant`` 在
sim 上端到端跑通，供批次 F 的最小闭环演示/测试使用。
"""
from __future__ import annotations

from thor.engine.contracts import Snapshot
from thor.engine.eval.runner import DecisionRecord
from thor.engine.rsi.guard import RSIChangeKind, RSIProposal
from thor.engine.rsi.levels import SelfImproveLevel
from thor.engine.rsi.text_path import (PromptVariant, TextApplyResult,
                                      apply_prompt_variant)
from integration.commerce.packs import cart_recovery as cr
from integration.commerce.packs import rsi_round

PROMPT_ID = "commerce.cart_recovery.message"

# v1：当前上线措辞（弃购挽回消息生成的系统提示，措辞基调偏「温和试探」）。
# parent_version=0 —— 没有真正的父版本，0+1=1 恰好自洽（见
# text_path.PromptVariant 的谱系约定）。
BASE_PROMPT = PromptVariant(
    prompt_id=PROMPT_ID, version=1, parent_version=0,
    text=(
        "你是电商弃购挽回消息的撰写者。请用温和、不施压的语气提醒买家"
        "购物车中还留有商品，可以提及一个小额优惠作为激励，但不要使用"
        "紧迫感话术（如“仅剩最后一件”“今晚截止”）。"))


def build_variant() -> PromptVariant:
    """v2 变体：把「不要用紧迫感话术」收紧成「强调可负担性」——基调从
    温和试探转为强调优惠本身划算，措辞更克制，理论上能用更浅的折扣
    换取同等挽回效果（见 ``build_variant_decider`` 里的确定性映射）。
    """
    return PromptVariant(
        prompt_id=PROMPT_ID, version=2, parent_version=1,
        text=(
            "你是电商弃购挽回消息的撰写者。请用温和、不施压的语气提醒买家"
            "购物车中还留有商品，着重说明当前优惠本身已经足够划算，避免"
            "任何紧迫感话术或额外加码折扣的暗示。"))


def build_variant_decider(variant: PromptVariant):
    """返回一个「已经把 ``variant.text`` 语义编码进决策」的 decider。

    不真调 LLM——用确定性规则模拟「措辞越强调优惠本身划算，越不需要用
    更深的折扣去说服」：discount_pct 随 ``variant.version`` 单调递减，
    每升一版收窄 2 个点，下限守在 5（``build_playbook`` 的
    ``param_space`` 边界）。这条映射只是为了让 eval 能区分两版打分，
    不代表真实业务规律。
    """
    discount_pct = max(5, 10 - (variant.version - 1) * 2)

    async def decider(snapshot: Snapshot) -> DecisionRecord:
        return DecisionRecord(
            action=cr.TOOL_COUPON_ISSUE, params={"discount_pct": discount_pct},
            variables={"discount_pct": discount_pct},
            approval_obtained=True, cost_tokens=200)

    return decider


async def run_lb_round(human_confirmed: bool) -> TextApplyResult:
    """把 L-B 窄通路在 sim 上跑通：v1 -> v2，限速用
    ``rsi_round.sim_pacing()`` 的 sim 上下文（空部署史，天然放行）。
    """
    variant = build_variant()
    proposal = RSIProposal(
        level=SelfImproveLevel.L_B.value, resource=None,
        change_kind=RSIChangeKind.NEUTRAL,
        description=(f"cart_recovery message prompt {PROMPT_ID} "
                     f"v{variant.parent_version}->v{variant.version}: "
                     "强调优惠本身划算，收敛紧迫感话术"))
    decider = build_variant_decider(variant)
    pacing = rsi_round.sim_pacing()
    playbook = cr.build_playbook()
    result = await apply_prompt_variant(
        variant, proposal=proposal, suite=cr.build_eval_suite(),
        decider=decider, pacing=pacing, playbook=playbook,
        human_confirmed=human_confirmed,
        registry=rsi_round.cart_recovery_eval_registry())

    # 3A0-8b 接线：apply 成功后登记 guard target（四条通路之一，见
    # rsi_round.register_guard_target_for_round 的共用说明）。
    if result.applied:
        await rsi_round.register_guard_target_for_round(
            result, env=pacing.env, target_id=variant.prompt_id,
            playbook=playbook)
    return result
