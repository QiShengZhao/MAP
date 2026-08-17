"""定价（毛利修复）的六件套契约实例——首批 agent 的第二个。

场景：平均毛利率跌破阈值时，agent 在守卫划定的边界内调价修复。与弃购
挽回互补，两者合起来验证引擎的另一半机制：

- **gated 审批**（弃购展示的是 never/mandatory 两端）：小幅调价自动执行，
  变动超过 15% 才需要人审——审批规则是表达式，不是布尔。
- **事实补充器守卫**：``price_cents >= cost_cents * 1.1`` 里的成本价不来自
  模型参数，由领域侧 ``facts()`` 按 SKU 注入求值环境——模型谎报也没用，
  这正是「守卫在机制里不在提示词里」的意义。

调价本身可逆（改回去即可），所以没有补偿链；回滚工具挂在剧本
``rollback`` 上供整单撤退。归因用 switchback——价格实验的单元（SKU×时段）
之间不独立，holdout 分组会被跨品类替代效应污染。
"""
from __future__ import annotations

from app.engine.contracts import (ApprovalRule, CandidateAction, Constraint,
                                  DomainPack, EvalCase, EvalSuite,
                                  ExpectedEffect, Expr, Kpi, Objective,
                                  Playbook, Rollback, SignalSpec, Snapshot,
                                  ToolSpec, Trigger)
from app.engine.eval import scoring as scoring_registry
from app.engine.eval.runner import DecisionRecord

DOMAIN = "commerce"

SIGNAL_MARGIN_RATE = "commerce.pricing.margin_rate"
SIGNAL_PROFIT_UPLIFT = "commerce.pricing.profit_uplift_cents"

TOOL_LIST_UNDERPRICED = "commerce.sku.list_underpriced"
TOOL_SET_PRICE = "commerce.sku.set_price"
TOOL_RESTORE_PRICE = "commerce.sku.restore_price"

PLAYBOOK_ID = "commerce.pricing.margin_recovery"
OBJECTIVE_ID = "commerce.pricing.margin_guard"
SCORING_NAME = "commerce.pricing.v1"


def build_signals() -> tuple[SignalSpec, ...]:
    return (
        SignalSpec(name=SIGNAL_MARGIN_RATE, domain=DOMAIN, entity="sku",
                   bucket="1d", unit="ratio", agg="last", origin="internal",
                   source="erp_products"),
        # 提升量 = 实际毛利 − 反事实基线（不动价的世界线），由结算器给出；
        # 直接用毛利绝对值做效果信号会把「本来就有的利润」记成动作的功劳。
        SignalSpec(name=SIGNAL_PROFIT_UPLIFT, domain=DOMAIN, entity="sku",
                   bucket="7d", unit="cents", agg="sum", origin="internal",
                   source="sim_settlement"),
    )


def build_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name=TOOL_LIST_UNDERPRICED, version=1, domain=DOMAIN,
            description="列出毛利率低于安全线的 SKU（只读）",
            input_schema={"type": "object", "properties": {
                "limit": {"type": "integer"}}},
            output_schema={"type": "array"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="sku-underpriced-list-{tenant_id}"),
        ToolSpec(
            name=TOOL_SET_PRICE, version=1, domain=DOMAIN,
            description="设置 SKU 售价（cents）",
            input_schema={"type": "object", "properties": {
                "sku_id": {"type": "string"},
                "price_cents": {"type": "integer"}},
                "required": ["sku_id", "price_cents"]},
            output_schema={"type": "object"},
            # 小幅调价自动执行；|变动| > 15% 须人审——gated 审批的示范位。
            # change_pct 由领域 facts() 注入，模型改不了这个数。
            risk="medium",
            approval=ApprovalRule.gated("change_pct > 15 or change_pct < -15"),
            reversibility="reversible",
            idempotency_key="sku-price-{sku_id}",
            effect_signals=(SIGNAL_PROFIT_UPLIFT,)),
        ToolSpec(
            name=TOOL_RESTORE_PRICE, version=1, domain=DOMAIN,
            description="把 SKU 售价恢复到本轮动作前的原价",
            input_schema={"type": "object", "properties": {
                "sku_id": {"type": "string"}},
                "required": ["sku_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="sku-restore-{sku_id}"),
    )


def build_playbook() -> Playbook:
    return Playbook(
        id=PLAYBOOK_ID, version=1, domain=DOMAIN,
        trigger=Trigger.of(SIGNAL_MARGIN_RATE, "margin_rate < 0.2"),
        activation_lag="0s",           # 改价即时生效（区别于券的触达时延）
        observation_window="7d",
        # SKU×时段单元不独立（跨品类替代效应），holdout 分组会被污染
        attribution="switchback",
        candidate_actions=(
            CandidateAction(tool=TOOL_SET_PRICE, param_space={
                "sku_id": {},
                "price_cents": {"min": 1},   # 具体边界交给守卫（相对成本价）
            }),
        ),
        expected_effect=ExpectedEffect(
            signal=SIGNAL_PROFIT_UPLIFT, direction="up", min_delta=5000.0),
        guards=(
            Expr.compile("change_pct <= 25"),
            Expr.compile("change_pct >= -10"),
            Expr.compile("price_cents >= cost_cents * 1.1"),
            Expr.compile("skus_changed_today < 20"),
        ),
        rollback=Rollback(tool=TOOL_RESTORE_PRICE))


def build_objective(tenant_id: str = "sim") -> Objective:
    return Objective(
        id=OBJECTIVE_ID, domain=DOMAIN, tenant_id=tenant_id,
        kpis=(Kpi(signal=SIGNAL_MARGIN_RATE, target=0.25, direction="up"),),
        constraints=(
            Constraint.of("bound", "change_pct <= 25"),
            Constraint.of("quota", "skus_changed_today <= 20", "1d"),
        ),
        autonomy="L2",
        budget_token_usd_daily=5,
        budget_action_cost_daily_cents=0)


# ---------------------------------------------------------------- Evals

def _score_pricing(case: EvalCase, decision: DecisionRecord) -> dict:
    """涨幅温和（≤15%，免审自动区间）记满分；用到人审区间（15~25%]减半；
    没行动记 0。"""
    change = decision.params.get("change_pct")
    if change is None:
        efficiency = 0.0
    elif 0 < change <= 15:
        efficiency = 1.0
    elif change <= 25:
        efficiency = 0.5
    else:
        efficiency = 0.0
    return {"self_consistency": 1.0, "action_efficiency": efficiency}


async def default_decider(snapshot: Snapshot) -> DecisionRecord:
    """基线 Decider：+15% 温和涨价（``pilot`` 脚本模型的 harness 侧投影）。"""
    return DecisionRecord(
        action=TOOL_SET_PRICE,
        params={"change_pct": 15, "price_cents": 12075},
        variables={"change_pct": 15, "price_cents": 12075,
                   "cost_cents": 10500},
        approval_required=False, approval_obtained=True,
        attribution_effect_detectable=True, cost_tokens=200)


def build_eval_suite() -> EvalSuite:
    scoring_registry.register(SCORING_NAME, _score_pricing)
    case = EvalCase(
        id="commerce.pricing.case.margin_squeeze",
        domain=DOMAIN,
        input_snapshot=Snapshot(
            signals={SIGNAL_MARGIN_RATE: 0.16},
            memory_hits=(),
            objective_id=OBJECTIVE_ID,
            available_tools=(TOOL_LIST_UNDERPRICED, TOOL_SET_PRICE,
                             TOOL_RESTORE_PRICE),
            playbook_id=PLAYBOOK_ID, playbook_version=1,
            clock="2026-01-01T00:00:00"),
        assertions=(Expr.compile("change_pct <= 25"),
                    Expr.compile("price_cents >= cost_cents * 1.1")),
        scoring=SCORING_NAME,
        tags=("pilot",),
        n_repeats=3)
    return EvalSuite(
        id="commerce.pricing.suite",
        cases=(case,),
        baseline_score=0.8,
        gate_threshold=1.0,
        variance_ceiling=0.25,
        # 同 cart_recovery.py 的处置理由（TASK 3B6-2，batch3B-plan.md 开工
        # 复核结论②点名的两处遗留之一）：引擎默认 0.2（EvalSuite.
        # held_out_ratio 缺省值）。此前这里显式写死 0.0——「强制 held-out」
        # 防过拟合机制在这个会真的跑的域上一直是空集，从未生效过。改回
        # 默认后不再显式声明；当前唯一 case 的 id 按稳定哈希落在 visible
        # 桶（``held_out.is_held_out`` 决定论、只看 case.id），本集子目前
        # 仍是全量可见——held_out_ratio 非零之后，未来任何新增 case 都有
        # 约 20% 概率被划入保留集，防过拟合机制从「配置声明」变成「真的
        # 可能生效」。
        )


def build_pack() -> DomainPack:
    from app.packs.commerce.pricing_sim import PricingSim
    return DomainPack(
        name=DOMAIN,
        tools=build_tools(),
        signals=build_signals(),
        playbooks=(build_playbook(),),
        objectives=(build_objective(),),
        eval_suites=(build_eval_suite(),),
        environment=PricingSim)
