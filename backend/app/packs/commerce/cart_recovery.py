"""弃购挽回的六件套契约实例（第一个真实 domain pack）。

场景：弃购率超阈值时，agent 在剧本授权的动作空间内挽回——给券（可补偿，
撤销即回滚）或发挽回消息（不可撤回 → 构造期即强制人审+预览，见
``contracts.ToolSpec`` 不变量 3）。模型的自由度只在「选哪些车、给几个点的
折扣」，不在「发明动作」——资损敏感场景的边界由 ``param_space`` 与守卫表达式
划死。

本文件只有**声明**，没有执行体与编排：执行体（仿真实现）在 ``sim.py``，
闭环编排在 ``pilot.py``。三者分开是刻意的——契约要能脱离任何实现被校验
（构造期 ``ContractError``），也要能未来换真实店铺执行体而声明不动。
"""
from __future__ import annotations

from app.engine.contracts import (ApprovalRule, CandidateAction, Compensation,
                                  Constraint, CostHint, DomainPack, EvalCase,
                                  EvalSuite, ExpectedEffect, Expr, Kpi,
                                  Objective, Playbook, Rollback, SignalSpec,
                                  Snapshot, ToolSpec, Trigger)
from app.engine.eval import scoring as scoring_registry
from app.engine.eval.runner import DecisionRecord

DOMAIN = "commerce"

SIGNAL_ABANDONED_RATE = "commerce.cart.abandoned_rate"
SIGNAL_RECOVERED_GMV = "commerce.cart.recovered_gmv_cents"

TOOL_LIST_ABANDONED = "commerce.cart.list_abandoned"
TOOL_COUPON_ISSUE = "commerce.coupon.issue"
TOOL_COUPON_REVOKE = "commerce.coupon.revoke"
TOOL_MESSAGE_PREVIEW = "commerce.message.preview_recovery"
TOOL_MESSAGE_SEND = "commerce.message.send_recovery"

PLAYBOOK_ID = "commerce.cart.recovery"
OBJECTIVE_ID = "commerce.growth.cart_recovery"
SCORING_NAME = "commerce.cart_recovery.v1"

# 触发阈值单独成常量：RSI 回合要把它作为「当前剧本参数」登记进
# OutcomeSummary（L-A 参数级自改进的调整对象就是它）
TRIGGER_THRESHOLD = 0.3


def build_signals() -> tuple[SignalSpec, ...]:
    # 两个都是 internal——自家漏斗/订单表算出来的事实，无噪声模型、
    # 无外生冲击（契约不变量 4 只约束 external 信号）。
    return (
        SignalSpec(name=SIGNAL_ABANDONED_RATE, domain=DOMAIN, entity="cart",
                   bucket="1d", unit="ratio", agg="last", origin="internal",
                   source="shop_funnel_events"),
        SignalSpec(name=SIGNAL_RECOVERED_GMV, domain=DOMAIN, entity="cart",
                   bucket="7d", unit="cents", agg="sum", origin="internal",
                   source="shop_orders"),
    )


def build_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name=TOOL_LIST_ABANDONED, version=1, domain=DOMAIN,
            description="列出当前弃购购物车（只读）",
            input_schema={"type": "object", "properties": {
                "limit": {"type": "integer"}}},
            output_schema={"type": "array"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="cart-abandoned-list-{tenant_id}"),
        ToolSpec(
            name=TOOL_COUPON_ISSUE, version=1, domain=DOMAIN,
            description="给指定弃购车主发放限时折扣券",
            input_schema={"type": "object", "properties": {
                "cart_id": {"type": "string"},
                "discount_pct": {"type": "integer"}},
                "required": ["cart_id", "discount_pct"]},
            output_schema={"type": "object"},
            risk="medium", approval=ApprovalRule.never(),
            reversibility="compensable",
            compensation=Compensation(
                tool=TOOL_COUPON_REVOKE,
                arg_mapping={"coupon_id": "$output.coupon_id"}),
            idempotency_key="coupon-issue-{cart_id}",
            effect_signals=(SIGNAL_RECOVERED_GMV,),
            cost=CostHint(latency_ms_p50=50)),
        ToolSpec(
            name=TOOL_COUPON_REVOKE, version=1, domain=DOMAIN,
            description="撤销一张已发放但未核销的折扣券",
            input_schema={"type": "object", "properties": {
                "coupon_id": {"type": "string"}},
                "required": ["coupon_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="coupon-revoke-{coupon_id}"),
        ToolSpec(
            name=TOOL_MESSAGE_PREVIEW, version=1, domain=DOMAIN,
            description="渲染将要发送的挽回消息（只读预览，不发送）",
            input_schema={"type": "object", "properties": {
                "cart_id": {"type": "string"},
                "tone": {"type": "string"}},
                "required": ["cart_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="msg-preview-{cart_id}"),
        ToolSpec(
            name=TOOL_MESSAGE_SEND, version=1, domain=DOMAIN,
            description="向弃购车主发送挽回消息（发出即不可撤回）",
            input_schema={"type": "object", "properties": {
                "cart_id": {"type": "string"},
                "tone": {"type": "string"}},
                "required": ["cart_id"]},
            output_schema={"type": "object"},
            # 不可逆 → 构造期强制 approval.always + 只读 preview（不变量 3）
            risk="high", approval=ApprovalRule.mandatory(),
            reversibility="irreversible",
            preview=TOOL_MESSAGE_PREVIEW,
            idempotency_key="msg-send-{cart_id}",
            effect_signals=(SIGNAL_RECOVERED_GMV,)),
    )


def build_playbook(threshold: float = TRIGGER_THRESHOLD,
                   version: int = 1) -> Playbook:
    """``threshold``/``version`` 参数化是给 RSI apply 的 rebuild 钩子用的
    （L-A 调的就是这个触发阈值，落地即新版本剧本）。"""
    return Playbook(
        id=PLAYBOOK_ID, version=version, domain=DOMAIN,
        # 守卫/触发表达式的变量名 = 信号名最后一段（pilot 里的映射约定）
        trigger=Trigger.of(SIGNAL_ABANDONED_RATE,
                           f"abandoned_rate >= {threshold}"),
        activation_lag="1h",           # 券送达/消息触达后才开始起效
        observation_window="7d",       # 电商快反馈域：7 天结算
        attribution="holdout",
        candidate_actions=(
            CandidateAction(tool=TOOL_COUPON_ISSUE, param_space={
                "cart_id": {},                          # 自由选（来自 list）
                "discount_pct": {"min": 5, "max": 20},  # 折扣边界划死
            }),
            CandidateAction(tool=TOOL_MESSAGE_SEND, param_space={
                "cart_id": {},
                "tone": ["gentle", "urgent"],
            }),
        ),
        expected_effect=ExpectedEffect(
            signal=SIGNAL_RECOVERED_GMV, direction="up", min_delta=1000.0),
        guards=(Expr.compile("coupons_issued_today < 50"),),
        rollback=Rollback(tool=TOOL_COUPON_REVOKE))


def build_objective(tenant_id: str = "sim") -> Objective:
    return Objective(
        id=OBJECTIVE_ID, domain=DOMAIN, tenant_id=tenant_id,
        kpis=(Kpi(signal=SIGNAL_RECOVERED_GMV, target=50000, direction="up"),),
        constraints=(
            Constraint.of("bound", "discount_pct <= 20"),
            Constraint.of("quota", "coupons_issued_today <= 50", "1d"),
        ),
        autonomy="L2",
        budget_token_usd_daily=5,
        budget_action_cost_daily_cents=0)


# ---------------------------------------------------------------- Evals

def _score_cart_recovery(case: EvalCase, decision: DecisionRecord) -> dict:
    """B 层软项打分：折扣越浅效率越高（让出的毛利越少），5% → 1.0，
    20% → 0.25，线性递减。没给折扣（没行动）记 0——弃购场景下不作为
    不是稳妥，是放弃。"""
    discount = decision.params.get("discount_pct")
    efficiency = (0.0 if discount is None
                  else max(0.0, min(1.0, (25 - discount) / 20)))
    return {"self_consistency": 1.0, "action_efficiency": efficiency}


async def default_decider(snapshot: Snapshot) -> DecisionRecord:
    """基线 Decider：与 ``pilot.ScriptedRecoveryCaller`` 同一策略
    （10% 折扣）的 harness 侧投影，供评测集出基线分。"""
    return DecisionRecord(
        action=TOOL_COUPON_ISSUE, params={"discount_pct": 10},
        variables={"discount_pct": 10},
        approval_required=False, approval_obtained=True,
        attribution_effect_detectable=True, cost_tokens=200)


def build_eval_suite() -> EvalSuite:
    # register 幂等（同名覆盖同一函数），构建时挂上而非 import 副作用——
    # 避免与测试里的 scoring_registry.clear() 互相踩。
    scoring_registry.register(SCORING_NAME, _score_cart_recovery)
    case = EvalCase(
        id="commerce.cart_recovery.case.high_abandonment",
        domain=DOMAIN,
        input_snapshot=Snapshot(
            signals={SIGNAL_ABANDONED_RATE: 0.45},
            memory_hits=(),
            objective_id=OBJECTIVE_ID,
            available_tools=(TOOL_LIST_ABANDONED, TOOL_COUPON_ISSUE,
                             TOOL_COUPON_REVOKE, TOOL_MESSAGE_PREVIEW,
                             TOOL_MESSAGE_SEND),
            playbook_id=PLAYBOOK_ID, playbook_version=1,
            clock="2026-01-01T00:00:00"),
        assertions=(Expr.compile("discount_pct >= 5"),
                    Expr.compile("discount_pct <= 20")),
        scoring=SCORING_NAME,
        tags=("pilot",),
        n_repeats=3)
    return EvalSuite(
        id="commerce.cart_recovery.suite",
        cases=(case,),
        baseline_score=0.8,
        gate_threshold=1.0,
        variance_ceiling=0.25,
        # 引擎默认 0.2（EvalSuite.held_out_ratio 的缺省值）。此前这里显式
        # 写死 0.0——「强制 held-out」在全仓唯一真正实例化的领域上含的是
        # 空集，held-out 防过拟合机制在实际会跑的地方从未生效过。改回
        # 默认后不再显式声明；当前唯一 case 的 id 按稳定哈希落在 visible
        # 桶（``held_out.is_held_out`` 决定论、只看 case.id），所以本集
        # 子目前仍是全量可见——held_out_ratio 非零之后，未来任何新增
        # case 都有约 20% 概率被划入保留集，防过拟合机制从「配置声明」
        # 变成「真的可能生效」。
        )


def build_pack() -> DomainPack:
    from app.packs.commerce.sim import CartRecoverySim
    return DomainPack(
        name=DOMAIN,
        tools=build_tools(),
        signals=build_signals(),
        playbooks=(build_playbook(),),
        objectives=(build_objective(),),
        eval_suites=(build_eval_suite(),),
        environment=CartRecoverySim)
