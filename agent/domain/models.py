from datetime import datetime

from sqlalchemy import (String, JSON, Index, Integer, Boolean, DateTime,
                        UniqueConstraint, Text, Float)
from sqlalchemy.orm import Mapped, mapped_column

from map_platform.db_base import Base, now, uid

class AgentDecision(Base):
    """一次 agent 决策的假设/动作/预期效果/风险/回滚方案快照。

    ``env`` 贯穿本表与 DecisionOutcome/AgentTrajectory：sim 与 prod 的决策
    绝不可混合统计或训练（docs/phase2/plan.md §3.4）。
    ``snapshot_json`` 要求自包含（反序列化后不得触发外部读取），
    与 EvalCase.input_snapshot 的约束一致——这是它将来能被搬进 Eval 集的前提。
    """
    __tablename__ = "agent_decisions"
    __table_args__ = (
        Index("ix_agent_decisions_tenant_status", "tenant_id", "status",
              "created_at"),
        Index("ix_agent_decisions_tenant_env", "tenant_id", "env"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")   # sim | prod
    domain: Mapped[str] = mapped_column(String(32), default="")   # commerce | seo | ...
    agent_type: Mapped[str] = mapped_column(String(64), index=True, default="")
    source: Mapped[str] = mapped_column(String(32), default="")   # 产出方式，如 erp_dispatch/playbook
    playbook_id: Mapped[str] = mapped_column(String(128), default="")
    playbook_version: Mapped[int] = mapped_column(Integer, default=0)
    run_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    # 决策对象：sku / url / order 等 + 其 id（batch0-plan.md §2.1）
    entity_type: Mapped[str] = mapped_column(String(32), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    hypothesis: Mapped[str] = mapped_column(Text, default="")
    action: Mapped[str] = mapped_column(String(128), default="")
    params: Mapped[dict] = mapped_column(JSON, default=dict)
    expected_signal: Mapped[str] = mapped_column(String(128), default="")
    expected_direction: Mapped[str] = mapped_column(String(8), default="")
    expected_min_delta: Mapped[float] = mapped_column(Float, default=0.0)
    confidence: Mapped[float] = mapped_column(Float, default=0.0)
    risk_level: Mapped[str] = mapped_column(String(16), default="low")
    reversibility: Mapped[str] = mapped_column(String(16), default="reversible")
    cost_estimate_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 结算时间 = decided_at + activation_lag_sec + observation_window_sec。
    # 两者必须独立存：SEO 域发内容后要 1–4 周才被收录（lag），收录后排名爬升
    # 又是季度级的（window）。合并成一个字段会把「还没生效的那段」算进效果
    # 窗口，把真实有效的动作判成 miss（domain-pack-contracts.md §3.2）。
    # 电商侧 lag=0，此列退化为无害常量。
    activation_lag_sec: Mapped[int] = mapped_column(Integer, default=0)
    observation_window_sec: Mapped[int] = mapped_column(Integer, default=0)
    # holdout（单元独立，如电商 SKU）/ switchback（单元耦合，如 SEO 内链）/
    # synthetic_control（耦合且无法轮转）。结算器按此路由，不能靠猜。
    attribution_method: Mapped[str] = mapped_column(String(24), default="")
    rollback_plan: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="proposed",
                                        index=True)  # proposed/approved/executed/rejected/cancelled
    rejected_reason: Mapped[str] = mapped_column(Text, default="")
    snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    decided_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 结算时间 = acted_at + activation_lag_sec + observation_window_sec；
    # acted_at 是「真正生效起算」的那一刻，可能晚于 created_at（审批排队）。
    acted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
class DecisionOutcome(Base):
    """决策结算结果：观测窗口到期后的实际效果对比预期。

    ``verdict`` 的四态不是修辞：``inconclusive``（实际 Δ 落在信号噪声内）与
    ``confounded``（撞上外生冲击，如 Google 核心算法更新、支付通道故障）都
    **不构成证据**。把它们当成 miss 会让 RSI 学到「这个动作没用」的错误结论——
    宁可丢样本，不可喂噪声，所以有 ``feeds_rsi`` 这道显式闸门。
    """
    __tablename__ = "decision_outcomes"
    __table_args__ = (
        Index("ix_decision_outcomes_tenant_settle", "tenant_id", "settle_at"),
        # 3A0-5：多窗口留接口（7d/30d/90d 各自独立行），窄通路本次只写
        # window="primary"。Unique 是重入幂等的最后一道防线——settler 的
        # 查询已经用「无对应 outcome 行」做筛选，这里是并发/重试兜底。
        UniqueConstraint("decision_id", "window",
                         name="uq_decision_outcomes_decision_window"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    decision_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    # 3A0-5：结算窗口标识。默认 "primary" = playbook.observation_window
    # 那一行；7d/30d/90d 等额外窗口留接口，本任务不实现（batch3A-plan.md
    # §2.3 TASK 3A0-5「Failure Cases」）。
    window: Mapped[str] = mapped_column(String(16), default="primary")
    settle_at: Mapped[datetime] = mapped_column(DateTime, index=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    observed_signal: Mapped[str] = mapped_column(String(128), default="")
    observed_delta: Mapped[float | None] = mapped_column(Float, nullable=True)
    # 反事实基线与它的来源；来源要与决策的 attribution_method 对得上，
    # 否则「和什么比出来的」无从复核，结算结论不可审计。
    baseline_value: Mapped[float | None] = mapped_column(Float, nullable=True)
    baseline_source: Mapped[str] = mapped_column(String(24), default="")
    verdict: Mapped[str] = mapped_column(String(16), default="")  # hit/miss/inconclusive/confounded
    confounded_reason: Mapped[str] = mapped_column(String(64), default="")
    # RSI 训练信号的准入闸门。默认 False，由结算器显式置 True——
    # 默认开会让未结算/存疑的样本悄悄进训练集。
    feeds_rsi: Mapped[bool] = mapped_column(Boolean, default=False)
    actual_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 4F outcome correlation contract. Version 0/empty values preserve
    # legacy outcomes; only an exact Registry metric is written by settler.
    correlation_version: Mapped[int] = mapped_column(Integer, default=0)
    metric_name: Mapped[str] = mapped_column(String(64), default="")
    metric_version: Mapped[int] = mapped_column(Integer, default=0)
    # Optional exact ORDER AnalyticsEvent id. Empty means no signal was
    # durably linked; never infer it from a user, session, or timestamp.
    source_signal_id: Mapped[str] = mapped_column(String(36), default="")
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class DecisionOutcomeEventOutbox(Base):
    """Platform-owned reliable handoff of settled outcomes to ERP events.

    ``DecisionOutcome`` and this row are committed in the same PLATFORM
    transaction.  A retrying worker then sends the frozen event DTO to the ERP
    authority, whose own idempotent outbox publishes it.  Keeping this relay
    row on PLATFORM avoids writing an ERP ORM model through the wrong database
    session while also preventing the outcome/event split-brain that a plain
    post-commit RPC would create.
    """
    __tablename__ = "decision_outcome_event_outbox"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_decision_outcome_event_outbox_key"),
        Index("ix_decision_outcome_event_outbox_due",
              "status", "available_at", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    decision_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(64),
                                            default="decision.settled")
    aggregate_type: Mapped[str] = mapped_column(String(64),
                                                default="agent_decision")
    aggregate_id: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=12)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class AgentTrajectory(Base):
    """决策执行轨迹，按可蒸馏格式存（L-E 数据管道；批次 A 只建管道不训练）。

    ``turns`` 是 [{role, content, tool_calls, tool_results}, ...] 的原始对话
    回合序列；不在此做任何格式转换，蒸馏时需要什么格式再从这份原始记录派生——
    过早决定训练格式，两年后真要蒸馏时格式往往已经不对。
    """
    __tablename__ = "agent_trajectories"
    __table_args__ = (Index("ix_agent_trajectories_tenant_env",
                            "tenant_id", "env"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    decision_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    run_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    agent_type: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(64), default="")
    turns: Mapped[list] = mapped_column(JSON, default=list)
    outcome_verdict: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
