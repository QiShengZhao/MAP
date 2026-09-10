"""内容/SEO 的六件套契约实例（第二个 domain，证伪工具）。

场景：目标关键词的 SERP 排名跌出首页（内容衰减）时，agent 在剧本授权的
动作空间内刷新——发布新内容（可补偿，下线即回滚）或重写 meta（可逆，
覆写即撤销）。改 URL 结构留作**不可逆**动作的样例——外链与已收录信号绑定
在旧 URL 上，一旦重写结构，那些信号不会跟过来，构造期强制人审 + 预览
（``contracts.ToolSpec`` 不变量 3），这里没有第四种选择。

本文件与 ``MAPstore.packs.commerce.cart_recovery`` 是同构对照：凡是这里需要
而对方没有的字段/概念，就是 §1.3 五维差异表要打的洞：

- ``activation_lag="14d"``：内容发布到搜索引擎重新收录、排名开始挪动，
  中间有个「未生效期」，不是「发了就算」（对照电商 1h 送达即生效）。
- ``observation_window="90d"``：排名收敛比电商 7 天结算慢一个数量级。
- ``attribution="switchback"``：页面靠内链彼此耦合，同一批关键词的
  holdout 页面会被相邻页面的流量变化污染，SKU 式的独立 holdout 在这里
  不成立。
- ``SIGNAL_RANK_POSITION`` 用 ``origin="external"``：排名不是我们算出来的，
  是 Google 告诉我们的，必须声明 ``NoiseModel`` 与 ``exogenous_shocks``
  （算法更新会让全站排名一次性整体平移，跟我们的动作毫无关系）。
- ``Constraint`` 用 ``quota`` 型（GSC 每日 API 调用、每周新内容篇数）——
  电商的价格下限用 ``bound`` 就够，SEO 逼出配额这第四型。
"""
from __future__ import annotations

from agent.engine.contracts import (ApprovalRule, CandidateAction, Compensation,
                                  Constraint, CostHint, DomainPack, EvalCase,
                                  EvalSuite, ExpectedEffect, Expr, Kpi,
                                  NoiseModel, Objective, Playbook, Rollback,
                                  SignalSpec, Snapshot, ToolSpec, Trigger)
from agent.engine.eval import scoring as scoring_registry
from agent.engine.eval.runner import DecisionRecord

DOMAIN = "seo"

# ---------------------------------------------------------------- Signals

SIGNAL_RANK_POSITION = "seo.rank.position"
SIGNAL_ORGANIC_SESSIONS = "seo.content.organic_sessions"

# ---------------------------------------------------------------- Tools

TOOL_SERP_SNAPSHOT = "seo.serp.snapshot"
TOOL_CONTENT_PUBLISH = "seo.content.publish"
TOOL_CONTENT_UNPUBLISH = "seo.content.unpublish"
TOOL_META_REWRITE = "seo.meta.rewrite"
TOOL_URL_RESTRUCTURE = "seo.url.restructure"
TOOL_URL_PREVIEW_RESTRUCTURE = "seo.url.preview_restructure"

PLAYBOOK_ID = "seo.content.decay_refresh"
OBJECTIVE_ID = "seo.growth.organic_traffic"
SCORING_NAME = "seo.content_refresh.v1"

# 触发阈值单独成常量，与 commerce 的 TRIGGER_THRESHOLD 同理——RSI L-A
# 参数级自改进的调整对象。position 是名次（越小越好），>=15 意味着跌出
# 首页（多数模板首页 10 条 + 少量浮动）。
TRIGGER_POSITION = 15.0


def build_signals() -> tuple[SignalSpec, ...]:
    return (
        # [C4] 排名是 Google 告诉我们的，不是自家库里的事实：origin=external
        # 强制声明 noise（不然采样抖动会被结算成「真实效果」）与
        # exogenous_shocks（算法更新是不受我们控制的整体平移）。
        SignalSpec(
            name=SIGNAL_RANK_POSITION, domain=DOMAIN, entity="page",
            bucket="1d", unit="rank", agg="last", origin="external",
            source="metric_registry:rank_position", lag="1d",
            noise=NoiseModel(kind="gaussian", scale=1.5,
                             min_detectable_effect=2.0),
            exogenous_shocks=("algorithm_update",)),
        # 自家网站日志算出来的会话数：origin=internal，无噪声模型、
        # 无外生冲击（内部事实不受外部冲击约束——不变量 4 的另一半）。
        SignalSpec(
            name=SIGNAL_ORGANIC_SESSIONS, domain=DOMAIN, entity="page",
            bucket="1d", unit="count", agg="sum", origin="internal",
            source="metric_registry:organic_sessions"),
    )


def build_tools() -> tuple[ToolSpec, ...]:
    return (
        ToolSpec(
            name=TOOL_SERP_SNAPSHOT, version=1, domain=DOMAIN,
            description="抓取指定页面当前的 SERP 排名快照（只读）",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"}},
                "required": ["page_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="serp-snapshot-{page_id}",
            cost=CostHint(quota={"gsc_api_calls": 1})),
        ToolSpec(
            name=TOOL_CONTENT_PUBLISH, version=1, domain=DOMAIN,
            description="发布/刷新页面内容（发出后收录生效有延迟）",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"},
                "word_count": {"type": "integer"}},
                "required": ["page_id", "word_count"]},
            output_schema={"type": "object"},
            risk="medium", approval=ApprovalRule.never(),
            reversibility="compensable",
            compensation=Compensation(
                tool=TOOL_CONTENT_UNPUBLISH,
                arg_mapping={"page_id": "$output.page_id"}),
            idempotency_key="content-publish-{page_id}",
            effect_signals=(SIGNAL_RANK_POSITION, SIGNAL_ORGANIC_SESSIONS),
            cost=CostHint(quota={"content_published": 1}, latency_ms_p50=200)),
        ToolSpec(
            name=TOOL_CONTENT_UNPUBLISH, version=1, domain=DOMAIN,
            description="下线一次已发布但效果不达预期的内容刷新",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"}},
                "required": ["page_id"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="content-unpublish-{page_id}"),
        ToolSpec(
            name=TOOL_META_REWRITE, version=1, domain=DOMAIN,
            description="重写标题/描述以优化 SERP 点击率（覆写即撤销，天然可逆）",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"},
                "title": {"type": "string"}},
                "required": ["page_id", "title"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="meta-rewrite-{page_id}",
            effect_signals=(SIGNAL_ORGANIC_SESSIONS,)),
        ToolSpec(
            name=TOOL_URL_PREVIEW_RESTRUCTURE, version=1, domain=DOMAIN,
            description="预览 URL 结构调整将影响的外链与收录数（只读）",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"},
                "new_slug": {"type": "string"}},
                "required": ["page_id", "new_slug"]},
            output_schema={"type": "object"},
            risk="low", approval=ApprovalRule.never(),
            reversibility="reversible",
            idempotency_key="url-preview-{page_id}"),
        ToolSpec(
            name=TOOL_URL_RESTRUCTURE, version=1, domain=DOMAIN,
            description="重写页面 URL 结构（外链与历史收录信号不会跟随，不可逆）",
            input_schema={"type": "object", "properties": {
                "page_id": {"type": "string"},
                "new_slug": {"type": "string"}},
                "required": ["page_id", "new_slug"]},
            output_schema={"type": "object"},
            # 不可逆 → 构造期强制 approval.always + 只读 preview（不变量 3）。
            # 这是电商 pack 里没有出现过的分支：cart_recovery 唯一的
            # irreversible 工具（发消息）没有「预览后仍然回不了头」这种
            # 权威丢失语义——URL 重写是本 pack 才逼出的真正不可逆样例。
            risk="critical", approval=ApprovalRule.mandatory(),
            reversibility="irreversible",
            preview=TOOL_URL_PREVIEW_RESTRUCTURE,
            idempotency_key="url-restructure-{page_id}",
            effect_signals=(SIGNAL_RANK_POSITION,)),
    )


def build_playbook(trigger_position: float = TRIGGER_POSITION,
                   version: int = 1) -> Playbook:
    """``trigger_position``/``version`` 参数化对齐 commerce 的
    ``build_playbook(threshold=...)``——RSI apply 的 rebuild 钩子。"""
    return Playbook(
        id=PLAYBOOK_ID, version=version, domain=DOMAIN,
        # 变量名 = 信号名最后一段（sim.observe() 的键名映射约定，
        # 与 commerce.pilot 的表达式变量映射约定一致）。
        trigger=Trigger.of(SIGNAL_RANK_POSITION,
                           f"position >= {trigger_position}"),
        activation_lag="14d",          # [C2] 收录/重排延迟，动作发出不等于生效
        observation_window="90d",      # [C1] SEO 慢反馈域：90 天才结算
        attribution="switchback",      # [C6] 页面因内链耦合，holdout 会被相邻页面污染
        candidate_actions=(
            CandidateAction(tool=TOOL_CONTENT_PUBLISH, param_space={
                "page_id": {},                              # 自由选（来自 snapshot）
                "word_count": {"min": 500, "max": 3000},    # 内容篇幅边界划死
            }),
            CandidateAction(tool=TOOL_META_REWRITE, param_space={
                "page_id": {},
                "title": {},
            }),
        ),
        expected_effect=ExpectedEffect(
            signal=SIGNAL_RANK_POSITION, direction="down",
            # 与噪声闸门对齐：位次至少要挪 2 名，小于噪声的「进步」不算数
            min_delta=2.0),
        guards=(Expr.compile("content_published_this_week < 10"),),
        rollback=Rollback(tool=TOOL_CONTENT_UNPUBLISH))


def build_objective(tenant_id: str = "sim") -> Objective:
    return Objective(
        id=OBJECTIVE_ID, domain=DOMAIN, tenant_id=tenant_id,
        kpis=(
            Kpi(signal=SIGNAL_RANK_POSITION, target=3, direction="down"),
            Kpi(signal=SIGNAL_ORGANIC_SESSIONS, target=5000, direction="up"),
        ),
        constraints=(
            # [C5] quota 型：SEO 的硬约束是频次/配额，不是数值下限。
            # 每日 GSC API 调用上限（外部服务的真实限速）。
            Constraint.of("quota", "gsc_api_calls_today <= 200", "1d"),
            # 每周新内容产出上限（内容生产成本约束，防止 agent 刷屏式发文）。
            Constraint.of("quota", "content_published_this_week <= 10", "7d"),
            Constraint.of("bound", "word_count >= 500"),
        ),
        autonomy="L1",
        budget_token_usd_daily=5,
        budget_action_cost_daily_cents=0)


# ---------------------------------------------------------------- Evals

def _score_content_refresh(case: EvalCase, decision: DecisionRecord) -> dict:
    """B 层软项打分：篇幅越接近 1500 字上限区间效率越高（内容生产有真实
    成本，不是越长越好，也不是越短越好）。没给 word_count（没行动）记 0。"""
    word_count = decision.params.get("word_count")
    efficiency = (0.0 if word_count is None
                  else max(0.0, min(1.0, word_count / 1500)))
    return {"self_consistency": 1.0, "action_efficiency": efficiency}


async def default_decider(snapshot: Snapshot) -> DecisionRecord:
    """基线 Decider：发布一篇 1200 字的刷新内容。"""
    return DecisionRecord(
        action=TOOL_CONTENT_PUBLISH,
        params={"page_id": "page-00", "word_count": 1200},
        variables={"word_count": 1200},
        approval_obtained=True, cost_tokens=300)


def build_eval_suite() -> EvalSuite:
    scoring_registry.register(SCORING_NAME, _score_content_refresh)
    case = EvalCase(
        id="seo.content_refresh.case.decayed_page",
        domain=DOMAIN,
        input_snapshot=Snapshot(
            signals={SIGNAL_RANK_POSITION: 18.0,
                    SIGNAL_ORGANIC_SESSIONS: 400.0},
            memory_hits=(),
            objective_id=OBJECTIVE_ID,
            available_tools=(TOOL_SERP_SNAPSHOT, TOOL_CONTENT_PUBLISH,
                             TOOL_CONTENT_UNPUBLISH, TOOL_META_REWRITE,
                             TOOL_URL_PREVIEW_RESTRUCTURE,
                             TOOL_URL_RESTRUCTURE),
            playbook_id=PLAYBOOK_ID, playbook_version=1,
            clock="2026-01-01T00:00:00"),
        assertions=(Expr.compile("word_count >= 500"),
                    Expr.compile("word_count <= 3000")),
        scoring=SCORING_NAME,
        tags=("pilot",),
        n_repeats=3)
    return EvalSuite(
        id="seo.content_refresh.suite",
        cases=(case,),
        baseline_score=0.8,
        gate_threshold=1.0,
        variance_ceiling=0.25,
        # 处置更新（TASK 3B6-2，batch3B-plan.md 开工复核结论②点名的两处
        # 遗留之一）：上一版这里的注释（"集子目前只有 1 个 case，held-out
        # 留到扩容后再开"）与 cart_recovery.py 的实际处置结论相反——那次
        # 复核发现"留到扩容后再开"正是问题本身：held_out_ratio=0.0 让
        # 防过拟合机制在唯一真正会跑的领域上从未生效过，不是"暂时没必要
        # 开"，是"配了个假开关"。处置与 commerce/pricing.py 同款：改回
        # 引擎默认 0.2，不再显式声明。当前唯一 case 的 id 按稳定哈希落在
        # visible 桶（``held_out.is_held_out`` 决定论、只看 case.id），
        # 本集子目前仍是全量可见——held_out_ratio 非零之后，未来任何新增
        # case 都有约 20% 概率被划入保留集，防过拟合机制从「配置声明」
        # 变成「真的可能生效」。
        )


def build_pack() -> DomainPack:
    from agent.packs.seo.sim import SeoSim
    return DomainPack(
        name=DOMAIN,
        tools=build_tools(),
        signals=build_signals(),
        playbooks=(build_playbook(),),
        objectives=(build_objective(),),
        eval_suites=(build_eval_suite(),),
        environment=SeoSim,
        experiment_unit="site")
