import hashlib
import uuid, enum
from datetime import datetime
from sqlalchemy import (String, ForeignKey, JSON, Enum, Index, Integer, Boolean,
                        DateTime, UniqueConstraint, Text, BigInteger, Float,
                        LargeBinary)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

def uid(): return str(uuid.uuid4())
def now(): return datetime.utcnow()


def tracking_event_fingerprint(occurred_at, location, description) -> str:
    """生成事件唯一指纹；空时间使用空字符串，避免 NULL 绕过唯一性。"""
    if isinstance(occurred_at, datetime):
        occurred_at = occurred_at.isoformat()
    parts = [
        str(occurred_at or "").strip(),
        str(location or "").strip(),
        str(description or "").strip(),
    ]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()

class Base(DeclarativeBase): pass

# ---------- 租户 / 用户 ----------
class Tenant(Base):
    __tablename__ = "tenants"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(128))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    plan: Mapped[str] = mapped_column(String(32), default="free")
    settings: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class User(Base):
    __tablename__ = "users"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # 邮箱与手机号二选一即可（验证码登录可仅手机号注册）；密码注册仍留邮箱
    email: Mapped[str | None] = mapped_column(String(255), unique=True, nullable=True)
    phone: Mapped[str | None] = mapped_column(String(32), unique=True, nullable=True)
    # OAuth 社交注册用户无密码（nullable）；密码注册仍走 bcrypt
    password_hash: Mapped[str | None] = mapped_column(String(255), nullable=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    is_platform_admin: Mapped[bool] = mapped_column(default=False)
    # 平台管理员可禁用用户（disabled_at 非空即禁用：登录与 API 均拒绝）
    disabled_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class TenantMember(Base):
    __tablename__ = "tenant_members"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(32), default="member")

class SellerShop(Base):
    """商家店铺：一商家租户一店（Shopify 式多商家）。

    - 平台自营 = 平台租户对应的默认店铺（status=active, 抽成 0）。
    - 商家入驻：apply(申请) → approved(审核通过) → active(营业) /
      suspended(冻结：商品不可售)。
    - 商品归属即卖家租户（Product.tenant_id），店铺只是对外门面与状态。
    """
    __tablename__ = "seller_shops"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), unique=True, index=True)
    store_name: Mapped[str] = mapped_column(String(128))
    store_slug: Mapped[str] = mapped_column(String(64), unique=True)
    store_logo: Mapped[str] = mapped_column(String(512), default="")
    # 多语言店铺名：names 存 {locale: 名}，缺省回退 store_name
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    # apply / approved / active / suspended
    status: Mapped[str] = mapped_column(String(24), default="apply",
                                        index=True)
    commission_rate_bps: Mapped[int] = mapped_column(Integer,
                                                     default=0)  # 平台抽成
    contact_email: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class SellerLedgerEntry(Base):
    """商家结算台账：不可变流水，余额恒等于 SUM(amount_cents)。

    entry_type / 金额方向（分，卖家视角）：
    - sale              +商品净额（subtotal - discount；运费与税费归平台）
    - commission        -平台抽成（按下单时 commission_rate_bps 快照）
    - refund            -退款冲回的商品净额（按退款占比）
    - commission_refund +随退款返还的抽成
    - payout            -提现冻结/出账
    - payout_reversal   +提现被驳回退回

    幂等：(ref_id, entry_type) 唯一——订单重复回调/重复计提直接冲突丢弃。
    """
    __tablename__ = "seller_ledger_entries"
    __table_args__ = (
        UniqueConstraint("ref_id", "entry_type",
                         name="uq_seller_ledger_ref_type"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 卖家租户
    entry_type: Mapped[str] = mapped_column(String(32), index=True)
    ref_id: Mapped[str] = mapped_column(String(36), index=True)     # 订单/提现 id
    order_no: Mapped[str] = mapped_column(String(32), default="")
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)   # 正入负出
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    # 跨币种汇总用的快照（B5-3）。取自订单下单时锁定的汇率，**不是记账当刻的**
    # ——否则同一笔订单的入账与冲回会用两个汇率，差额永远抹不平。
    # 0 = 无快照（0087 之前的存量流水），汇总时据此拒绝跨币种相加。
    fx_rate_to_usd: Mapped[float] = mapped_column(Float, default=0.0)
    usd_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    memo: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class SellerPayout(Base):
    """商家提现单：requested(申请) → paid(已打款) / rejected(驳回)。

    申请即在台账写 payout 负向流水冻结金额，驳回写 payout_reversal 退回，
    因此可提现余额 = SUM(台账) 恒成立，不会重复提现。
    """
    __tablename__ = "seller_payouts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(24), default="requested",
                                        index=True)
    method: Mapped[str] = mapped_column(String(32), default="bank")
    account_info: Mapped[str] = mapped_column(String(512), default="")
    seller_note: Mapped[str] = mapped_column(String(255), default="")
    admin_note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    external_ref: Mapped[str] = mapped_column(String(128), default="")  # 支付机构交易号


class Workspace(Base):
    __tablename__ = "workspaces"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(ForeignKey("tenants.id"), index=True)
    name: Mapped[str] = mapped_column(String(128))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class WorkspaceMember(Base):
    __tablename__ = "workspace_members"
    __table_args__ = (UniqueConstraint("workspace_id", "user_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    role: Mapped[str] = mapped_column(String(32), default="member")

class SupportTicket(Base):
    """客服工单。

    对话内容放在 support_messages 表而不是本表的 JSON 列：JSON 列每追加一条
    都要整体读改写，客户和客服同时回复时后写的会覆盖先写的，消息直接丢失。
    """
    __tablename__ = "support_tickets"
    __table_args__ = (
        Index("ix_support_tickets_tenant_status", "tenant_id", "status"),
        Index("ix_support_tickets_order", "order_id"),
        Index("ix_support_tickets_sla_due", "sla_due_at"),
        Index("ix_support_tickets_assignee", "assignee_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    # 访客工单没有账号，凭订单令牌访问，因此可空
    user_id: Mapped[str | None] = mapped_column(String(36), index=True,
                                                nullable=True)
    order_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    guest_email: Mapped[str] = mapped_column(String(255), default="")
    subject: Mapped[str] = mapped_column(String(255))
    status: Mapped[str] = mapped_column(String(20), default="open", index=True)
    priority: Mapped[str] = mapped_column(String(16), default="normal")
    # 买家时区（IANA，如 Asia/Tokyo）：列表/详情按此时区展示，SLA 仍存 UTC
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    # 首响截止（UTC）；客服首次回复前若超时则 sla_breached=True
    sla_due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    first_reply_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                            nullable=True)
    sla_breached: Mapped[bool] = mapped_column(Boolean, default=False,
                                               nullable=False)
    # 分派给具体客服（users.id）；空=未认领
    assignee_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    # 保留旧列：0026 已上线的历史数据在迁移里搬进 support_messages，
    # 但列本身留着以便回滚时不丢内容。
    messages: Mapped[list] = mapped_column(JSON, default=list)
    message_count: Mapped[int] = mapped_column(Integer, default=0)
    last_reply_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    closed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class SupportMessage(Base):
    """工单里的一条消息；一条一行，追加不需要读改写。"""
    __tablename__ = "support_messages"
    __table_args__ = (
        Index("ix_support_messages_ticket_created", "ticket_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    ticket_id: Mapped[str] = mapped_column(String(36), index=True)
    # customer | agent —— 谁说的话决定前端气泡方向，也决定要不要发通知
    author_kind: Mapped[str] = mapped_column(String(16), default="customer")
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    author_name: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class SupportReplyTemplate(Base):
    """跨境客服话术模板：按语言 + 场景归类，回复时可一键插入。"""
    __tablename__ = "support_reply_templates"
    __table_args__ = (
        Index("ix_support_reply_templates_locale_cat", "locale", "category"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    locale: Mapped[str] = mapped_column(String(16), default="en")  # en/ja/de/fr/es
    # shipping | returns | invoice | compliance
    category: Mapped[str] = mapped_column(String(32), default="shipping")
    title: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    active: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class OAuthIdentity(Base):
    __tablename__ = "oauth_identities"
    __table_args__ = (
        UniqueConstraint("provider", "provider_user_id"),
        UniqueConstraint("provider", "user_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(32))          # github | google
    provider_user_id: Mapped[str] = mapped_column(String(128))
    user_id: Mapped[str] = mapped_column(ForeignKey("users.id"), index=True)
    email: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ---------- Session / Message / Run ----------
class Session(Base):
    __tablename__ = "sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workspace_id: Mapped[str] = mapped_column(ForeignKey("workspaces.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(36))
    title: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(32), default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class Message(Base):
    __tablename__ = "messages"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True)
    role: Mapped[str] = mapped_column(String(16))
    content: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class RunStatus(str, enum.Enum):
    queued = "queued"; running = "running"
    awaiting_approval = "awaiting_approval"
    paused = "paused"
    completed = "completed"; failed = "failed"; cancelled = "cancelled"

class Run(Base):
    __tablename__ = "runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(36))
    status: Mapped[RunStatus] = mapped_column(Enum(RunStatus), default=RunStatus.queued)
    status_reason: Mapped[str] = mapped_column(Text, default="")
    agent_config: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    usage: Mapped[dict] = mapped_column(JSON, default=dict)
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    paused_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

class RunEvent(Base):
    __tablename__ = "run_events"
    __table_args__ = (Index("ix_run_events_run_seq", "run_id", "seq", unique=True),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    seq: Mapped[int] = mapped_column(Integer)
    type: Mapped[str] = mapped_column(String(64))
    payload: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# ---------- Agent 决策 / 结果 / 轨迹（二期批次 A：N2+N3+N4，先落库不接引擎）----------
# 这三张表现在只是「表结构 + 落库通道」：真正产出结构化 AgentDecision 的
# LoopStrategy/Playbook 引擎是批次 F 的交付物。批次 A 提前建表是为了不丢数据——
# 决策/驳回/轨迹样本一旦跳过就永久流失，而表结构定错的代价远低于「回不去」。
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
    notes: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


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


class EvalCaseRecord(Base):
    """Eval 集样本落库（batch0-plan.md §3）。二期主来源是驳回样本自动捕获——
    商家点「驳回」的每一次都是带人类判断的高质量负样本，一期完全没利用，
    不捕获就永久丢失（docs/phase2/engine/eval-harness.md §5②）。

    与内存态的 ``agent.engine.contracts.EvalCase`` 是两回事：这张表是持久化
    落库通道，字段命名对应 ``docs/phase2/batch0-plan.md`` §3.1；批次 F 的
    Eval Harness 从这里读出样本、组装成 ``contracts.EvalCase`` 再跑。

    ``input_snapshot`` 必须自包含（反序列化后不得触发任何外部读取）——
    不同时间跑同一 case 得到不同结果，回归门禁就失去意义。
    """
    __tablename__ = "eval_cases"
    __table_args__ = (
        Index("ix_eval_cases_tenant_domain", "tenant_id", "domain"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    domain: Mapped[str] = mapped_column(String(32), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)   # 如 ["rejected"]
    input_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    decision_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    rejected_reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class Artifact(Base):
    __tablename__ = "artifacts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(255))
    storage_key: Mapped[str] = mapped_column(String(512))
    mime_type: Mapped[str] = mapped_column(String(128), default="application/octet-stream")
    size_bytes: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# ---------- 审批 ----------
class ApprovalStatus(str, enum.Enum):
    pending = "pending"; approved = "approved"
    rejected = "rejected"; expired = "expired"

class ApprovalRequest(Base):
    __tablename__ = "approval_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    tool_call_id: Mapped[str] = mapped_column(String(64))
    tool_name: Mapped[str] = mapped_column(String(128))
    tool_args: Mapped[dict] = mapped_column(JSON)
    status: Mapped[ApprovalStatus] = mapped_column(
        Enum(ApprovalStatus), default=ApprovalStatus.pending)
    requested_by: Mapped[str] = mapped_column(String(36))
    decided_by: Mapped[str] = mapped_column(String(36), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

# ---------- 计量 / 策略 / Skill ----------
class UsageRecord(Base):
    __tablename__ = "usage_records"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workspace_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32))
    detail: Mapped[dict] = mapped_column(JSON, default=dict)
    quantity: Mapped[int] = mapped_column(BigInteger, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class TenantPolicy(Base):
    __tablename__ = "tenant_policies"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), unique=True)
    allowed_tools: Mapped[list] = mapped_column(JSON, default=list)
    approval_required_tools: Mapped[list] = mapped_column(JSON, default=list)
    blocked_domains: Mapped[list] = mapped_column(JSON, default=list)
    max_concurrent_runs: Mapped[int] = mapped_column(Integer, default=5)
    max_tokens_per_day: Mapped[int] = mapped_column(BigInteger, default=1_000_000)
    max_cost_per_day_usd: Mapped[float] = mapped_column(default=50.0)
    max_cost_per_run_usd: Mapped[float] = mapped_column(default=2.0)
    # 三期批次 3A0-6（P3 不可追溯项，ADR-20）：某租户的 agent 数据是否允许
    # 训练共享模型必须是明确 Policy，不是默认行为——三态 none/own_models/
    # shared_models，默认 none。三期只判定 none/shared_models（consent 非
    # shared_models 一律拒绝进共享数据集）；own_models 枚举值先占位，判定
    # 逻辑留给后续「租户自有模型训练」批次（见 batch3A-plan.md §9「后续批次
    # 钩子」）。读取/硬闸函数见 agent.intelligence.governance.consent。
    training_consent: Mapped[str] = mapped_column(String(16), default="none")

class Skill(Base):
    __tablename__ = "skills"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(default=True)

# ---------- 多 Agent / 状态 / 沙箱会话 ----------
class AgentDef(Base):
    __tablename__ = "agent_defs"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="")
    instructions: Mapped[str] = mapped_column(Text, default="")
    model: Mapped[str] = mapped_column(String(64), default="gpt-4o")
    tools: Mapped[list] = mapped_column(JSON, default=list)
    handoffs: Mapped[list] = mapped_column(JSON, default=list)
    as_tool: Mapped[bool] = mapped_column(default=False)
    is_default: Mapped[bool] = mapped_column(default=False)
    enabled: Mapped[bool] = mapped_column(default=True)

class RunState(Base):
    __tablename__ = "run_states"
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    current_agent: Mapped[str] = mapped_column(String(64), default="default")
    turn: Mapped[int] = mapped_column(Integer, default=0)
    history: Mapped[list] = mapped_column(JSON, default=list)
    state: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=0)
    pending_tool_call: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

class SessionSummary(Base):
    __tablename__ = "session_summaries"
    session_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workspace_id: Mapped[str] = mapped_column(String(36), index=True)
    summary: Mapped[str] = mapped_column(Text, default="")
    last_message_id: Mapped[str] = mapped_column(String(36), default="")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

class MemoryItem(Base):
    __tablename__ = "memory_items"
    __table_args__ = (
        Index("ix_memory_scope", "tenant_id", "scope", "workspace_id", "user_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workspace_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    session_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    run_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    user_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    scope: Mapped[str] = mapped_column(String(16), default="workspace")
    kind: Mapped[str] = mapped_column(String(32), default="note")
    title: Mapped[str] = mapped_column(String(255), default="")
    content: Mapped[str] = mapped_column(Text, default="")
    source_type: Mapped[str] = mapped_column(String(32), default="system")
    source_id: Mapped[str] = mapped_column(String(64), default="")
    confidence: Mapped[float] = mapped_column(Float, default=0.6)
    pinned: Mapped[bool] = mapped_column(default=False)
    embedding: Mapped[list | None] = mapped_column(JSON, nullable=True)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

class SandboxSession(Base):
    __tablename__ = "sandbox_sessions"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(36), unique=True)
    namespace: Mapped[str] = mapped_column(String(64))
    pod_name: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(32), default="running")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_used_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# ---------- 计费 ----------
class BillingAccount(Base):
    __tablename__ = "billing_accounts"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    stripe_customer_id: Mapped[str] = mapped_column(String(64), default="")
    base_subscription_id: Mapped[str] = mapped_column(String(64), default="")
    usage_subscription_id: Mapped[str] = mapped_column(String(64), default="")
    si_tokens: Mapped[str] = mapped_column(String(64), default="")
    si_sandbox: Mapped[str] = mapped_column(String(64), default="")
    si_seats: Mapped[str] = mapped_column(String(64), default="")
    billing_interval: Mapped[str] = mapped_column(String(16), default="month")
    seats_purchased: Mapped[int] = mapped_column(Integer, default=0)
    # Waffo Pancake 订阅：waffo_order_id 为平台侧订阅订单号（ORD_xxx）
    waffo_order_id: Mapped[str] = mapped_column(String(64), default="")
    waffo_product_id: Mapped[str] = mapped_column(String(64), default="")
    plan: Mapped[str] = mapped_column(String(32), default="free")
    status: Mapped[str] = mapped_column(String(32), default="none")
    current_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # New-API 模型网关：租户调用令牌 + 月度 token 配额（0=不限量）
    newapi_token_id: Mapped[str] = mapped_column(String(64), default="")
    newapi_token_key: Mapped[str] = mapped_column(String(128), default="")
    monthly_token_quota: Mapped[int] = mapped_column(Integer, default=0)
    tokens_used: Mapped[int] = mapped_column(Integer, default=0)
    quota_period_end: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class ApiKey(Base):
    """平台/商户的 new-api 调用密钥（一个租户可有多个）。"""
    __tablename__ = "api_keys"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(64))
    newapi_token_id: Mapped[str] = mapped_column(String(64), default="")
    key: Mapped[str] = mapped_column(String(128), default="")
    monthly_token_quota: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class UsageReportCursor(Base):
    __tablename__ = "usage_report_cursors"
    tenant_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    kind: Mapped[str] = mapped_column(String(32), primary_key=True)
    last_reported_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# ---------- 风控 ----------
class RiskRule(Base):
    __tablename__ = "risk_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str | None] = mapped_column(String(36), index=True, nullable=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(default=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    condition: Mapped[str] = mapped_column(Text)
    action: Mapped[str] = mapped_column(String(32), default="flag")
    action_params: Mapped[dict] = mapped_column(JSON, default=dict)
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    cooldown_seconds: Mapped[int] = mapped_column(Integer, default=600)
    actions: Mapped[list] = mapped_column(JSON, default=list)
    version: Mapped[int] = mapped_column(Integer, default=1)
    updated_by: Mapped[str] = mapped_column(String(36), default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

    @property
    def expression(self) -> str:
        return self.condition

class RiskIncident(Base):
    __tablename__ = "risk_incidents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    rule_id: Mapped[str] = mapped_column(String(36), default="")
    rule_name: Mapped[str] = mapped_column(String(64))
    severity: Mapped[str] = mapped_column(String(16), default="warning")
    action: Mapped[str] = mapped_column(String(32), default="")
    action_executed: Mapped[bool] = mapped_column(default=False)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    metrics: Mapped[dict] = mapped_column(JSON, default=dict)
    actions_taken: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

# ---------- 跨境商城（平台自营） ----------
# 平台租户：承载自营商品与运费模板的专用租户（启动时 bootstrap，slug=platform）
PLATFORM_TENANT_SLUG = "platform"

class ShippingZone(Base):
    __tablename__ = "shipping_zones"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    countries: Mapped[list] = mapped_column(JSON, default=list)  # ISO 二字码列表
    base_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    addl_item_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 计重运费：首重克数内只收 base_fee，超出部分按每千克费率加收（0 = 不计重）
    per_kg_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    free_weight_g: Mapped[int] = mapped_column(Integer, default=0)
    # 市场币种 + 发货仓：同一商品可按 zone 展示本地价
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    warehouse: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        # (tenant_id, name)：覆盖等值/前缀查询与排序。
        # PG 搜索：0094 加 pg_trgm GIN + generated search_vector（不映射到 ORM，
        # SQLite 无此列；查询见 MAPstore.services.shop_catalog.search）
        Index("ix_products_tenant_name", "tenant_id", "name"),
        UniqueConstraint("tenant_id", "slug", name="uq_products_tenant_slug"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # URL 标识；同一租户唯一。空/NULL 仅留给未回填的存量行（多 NULL 不冲突）
    slug: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    description: Mapped[str] = mapped_column(Text, default="")
    # 多语言文案：names/descriptions 存 {locale: 文案}，缺省回退 name/description
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    descriptions: Mapped[dict] = mapped_column(JSON, default=dict)
    image_url: Mapped[str] = mapped_column(String(512), default="")
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    # stock is sellable inventory; reservations are tracked separately.
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=5)
    weight_g: Mapped[int] = mapped_column(Integer, default=0)
    # 规格维度名及顺序，如 ["Size", "Color"]；为空即无规格商品
    option_names: Mapped[list] = mapped_column(JSON, default=list)
    category_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    zone_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(default=True)
    compliance_required: Mapped[bool] = mapped_column(default=False)
    battery: Mapped[bool] = mapped_column(default=False)
    certifications: Mapped[list] = mapped_column(JSON, default=list)
    # 收款渠道：stripe（实体商品）/ waffo（数字商品动态定价）
    payment_provider: Mapped[str] = mapped_column(String(16), default="waffo")
    # Waffo 一次性商品 ID（PROD_xxx，仅 waffo 渠道需要）
    waffo_product_id: Mapped[str] = mapped_column(String(64), default="")
    # 划线价（原价）：> price_cents 时前台展示折扣并计入 on_sale 合集；0 表示不促销
    compare_at_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 运营标签（如 ["kits", "new"]）：合集 /collections/{handle} 按标签取货
    tags: Mapped[list] = mapped_column(JSON, default=list)
    # 商品类型：simple（普通）/ bundle（捆绑，子件在 product_bundle_items）
    product_kind: Mapped[str] = mapped_column(String(16), default="simple")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ProductZonePrice(Base):
    """商品在某市场 zone 的本地标价（优先于汇率折算）。"""
    __tablename__ = "product_zone_prices"
    __table_args__ = (
        UniqueConstraint("product_id", "zone_id"),
        Index("ix_product_zone_prices_zone", "zone_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    zone_id: Mapped[str] = mapped_column(String(36), index=True)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopCategory(Base):
    """商品分类：单层为主，parent_id 支持二级（够用且不至于让导航失控）。"""
    __tablename__ = "shop_categories"
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(64))       # URL 友好标识
    name: Mapped[str] = mapped_column(String(128))
    # 多语言名称：names 存 {locale: 名}，缺省回退 name
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    parent_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductReview(Base):
    """商品评价：仅已妥投订单的买家可评，一个订单行一条。

    status: pending（待审核）/ published（已发布）/ rejected（已拒绝）。
    审核默认开启，避免刷评与不当内容直接上线。
    """
    __tablename__ = "product_reviews"
    __table_args__ = (UniqueConstraint("order_item_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_sku: Mapped[str] = mapped_column(String(64), default="")
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36))
    rating: Mapped[int] = mapped_column(Integer, default=5)   # 1-5
    title: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    photos: Mapped[list] = mapped_column(JSON, default=list)  # 图评，最多 6 张 URL
    display_name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    reply: Mapped[str] = mapped_column(Text, default="")      # 商家回复
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductVariant(Base):
    """商品规格（SKU）：尺码 / 颜色等组合，库存与价格下沉到此层。

    商品可以没有任何 variant（无规格商品，库存与价格仍在 Product 上），
    一旦建了 variant，下单必须指定 variant_id，库存从 variant 扣减。
    price_cents / weight_g 为 0 表示继承商品主档，避免重复维护。
    """
    __tablename__ = "product_variants"
    __table_args__ = (UniqueConstraint("tenant_id", "sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"),
                                            index=True)
    sku: Mapped[str] = mapped_column(String(64))
    # 规格组合，如 {"Size": "M", "Color": "Black"}
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)  # 0=随主档
    stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=5)
    weight_g: Mapped[int] = mapped_column(Integer, default=0)     # 0=随主档
    image_url: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class PurchaseOrder(Base):
    """采购单（PO）：供应商补货 → 到仓后校准库存。

    状态：draft → ordered → partial / received；draft|ordered → cancelled。
    """
    __tablename__ = "purchase_orders"
    __table_args__ = (
        Index("ix_purchase_orders_status", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 平台租户
    po_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    supplier: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    expected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class PurchaseOrderLine(Base):
    """采购单行：挂商品或具体 SKU（variant）。"""
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        Index("ix_purchase_order_lines_po", "po_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class OpsAutomationRun(Base):
    """商城运营自动化执行记录（低库存巡检 / 补货预警 / 汇率调价）。

    与 AI Agent 的 Run 分开：不依赖 Session，专门给 overview / 运营审计用。
    """
    __tablename__ = "ops_automation_runs"
    __table_args__ = (
        Index("ix_ops_automation_runs_kind_created", "kind", "created_at"),
        Index("ix_ops_automation_runs_status", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # low_stock_patrol | fx_reprice
    status: Mapped[str] = mapped_column(String(16), default="running")
    actions: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class FxRate(Base):
    """兑美元汇率：1 外币 = rate_to_usd 美元（用于自动调价建议/折算）。

    这是**当前值**，更新即覆盖。旧值不销毁——写进 :class:`FxRateHistory`
    留档（B5-2），否则对账时无法回答「那天到底按什么汇率算的」。
    """
    __tablename__ = "fx_rates"
    currency: Mapped[str] = mapped_column(String(8), primary_key=True)
    rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(32), default="static")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class FxRateHistory(Base):
    """汇率生效期历史（B5-2）：每次改汇率留一段，旧值可回溯。

    ``effective_to`` 为空表示当前生效段。查某一时刻的汇率 =
    ``effective_from <= t AND (effective_to IS NULL OR t < effective_to)``。

    为什么必须留档：``fx_rates`` 更新即覆盖，而订单的资金结论（结算折算、
    对账差异）是事后才复核的。旧值一销毁，「这笔订单当时按什么汇率入的账」
    就永远回答不了——只能拿今天的汇率去解释昨天的账，差额无处可归。
    订单侧另有 ``Order.fx_rate_to_usd`` 快照（B5-1），两者互为印证。
    """
    __tablename__ = "fx_rate_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    currency: Mapped[str] = mapped_column(String(8), index=True)
    rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(32), default="static")
    effective_from: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    # 空 = 当前生效段
    effective_to: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class Order(Base):
    __tablename__ = "orders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 买家租户
    # 批次 D · 拆单/合单/补发：子单指向父单；original=普通订单。
    parent_order_id: Mapped[str] = mapped_column(String(36), default="",
                                                  index=True)
    order_kind: Mapped[str] = mapped_column(String(16), default="original")
    # original / split / merged / reshipment
    change_reason: Mapped[str] = mapped_column(Text, default="")
    # 卖家租户（多商家：单店结算，一单只属一个店铺；历史订单=平台自营）
    seller_tenant_id: Mapped[str] = mapped_column(String(36), default="",
                                                  index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True)   # SHOP- 前缀
    status: Mapped[str] = mapped_column(String(32), default="pending_payment", index=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    address: Mapped[dict] = mapped_column(JSON, default=dict)        # 收货地址快照
    # 访客下单：无账号时 user_id 为空，靠邮箱 + 查询令牌访问订单
    guest_email: Mapped[str] = mapped_column(String(255), default="",
                                             index=True)
    # 查询令牌的 SHA-256（明文只在下单响应里返回一次，不落库）
    guest_token_hash: Mapped[str] = mapped_column(String(64), default="",
                                                  index=True)
    waffo_session_id: Mapped[str] = mapped_column(String(64), default="")
    # 支付单号（Stripe 存 pi_*）：webhook 退款/争议按此反查，需索引
    waffo_order_id: Mapped[str] = mapped_column(String(64), default="",
                                                index=True)
    stripe_session_id: Mapped[str] = mapped_column(String(128), default="")
    # B6-2：通道无关的收单标识。此前只有上面三个通道专有列，退款只能靠
    # pi_ 前缀猜通道；接第二家收单后靠猜必然猜错。空值 = 存量旧单，
    # 退款侧按 pi_ 前缀兜底推断（见 _execute_order_refund）。
    payment_provider: Mapped[str] = mapped_column(String(16), default="")
    payment_ref: Mapped[str] = mapped_column(String(128), default="",
                                             index=True)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    coupon_code: Mapped[str] = mapped_column(String(64), default="")
    # 已退金额（分）：支持多次部分退款累计，等于 total_cents 即全额退完
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 已退金额里应冲减的销项税（分，累计）。退给买家的税要能在申报时冲掉，
    # 否则平台按原始销项缴、退出去的税就成了净损失（B-TAX1 §4 差距 3）。
    # 存量订单不回填：这里的 0 是「无记录」，refund_tax_ledger.py 据此排除。
    refunded_tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 税费快照：DDP 时已计入 total_cents；DDU 时仅记录预估，买家收货另付
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    duty_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    incoterm: Mapped[str] = mapped_column(String(8), default="DDP")
    # 汇率快照（B5-1）：下单当刻锁定，此后 FxRate 怎么改都不影响这笔订单。
    # base_amount_usd_cents 是**整数分**——折算完立即取整落库，不让浮点继续
    # 在资金链路里传递（FxRate.rate_to_usd 是 Float，累加会攒出误差）。
    fx_rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    base_amount_usd_cents: Mapped[int] = mapped_column(Integer, default=0)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 列表页排序 / 仪表盘趋势窗口过滤走此索引
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)

class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    product_name: Mapped[str] = mapped_column(String(255), default="")  # 快照
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)   # 快照
    qty: Mapped[int] = mapped_column(Integer, default=1)
    # 批次 D · 拆单/改品/补发：原始订购量与原始订单行，审计可回追。
    original_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_item_id: Mapped[str] = mapped_column(String(36), default="")
    # 批次 D · D1 拆单：原行已拆出数量（qty 保持原始订购量不变，用于资损回追）。
    allocated_qty: Mapped[int] = mapped_column(Integer, default=0)
    # 规格快照：variant 可能被改名或下架，订单必须留存下单时的样子
    variant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    variant_sku: Mapped[str] = mapped_column(String(64), default="")
    variant_label: Mapped[str] = mapped_column(String(255), default="")
    # ---- 行级履约/退款计数（二期批次 B · B1-3）----
    # 订单状态将由这几列**派生**（B1-4）：全发=shipped，部分发=partially_shipped。
    # 都默认 0；存量数据由迁移 0083 一次性回填，不留给运行时猜。
    shipped_qty: Mapped[int] = mapped_column(Integer, default=0)
    refunded_qty: Mapped[int] = mapped_column(Integer, default=0)
    returned_qty: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_qty: Mapped[int] = mapped_column(Integer, default=0)
    # ---- 行级金额分摊（B3-1 开始写入）----
    # 目前只有订单级 discount_cents / tax_cents 落库，行级分摊是下单时的内存
    # 临时计算（_stripe_items_with_discount），算完即弃。退款要按行推导金额就
    # 必须有这两列；先建列，B3-1 再让下单流程写进来。
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    # C4 bundle composition snapshot: child product ids and per-parent qty.
    bundle_components: Mapped[list] = mapped_column(JSON, default=list)


class OrderOperation(Base):
    """批次 D · 订单操作审计：拆单/合单/改址/改品/补发。"""
    __tablename__ = "order_operations"
    __table_args__ = (
        Index("ix_order_operations_order_created", "order_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36), default="")
    operation: Mapped[str] = mapped_column(String(24), index=True)
    # split / merge / address_change / item_replace / reshipment
    before_json: Mapped[dict] = mapped_column(JSON, default=dict)
    after_json: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    actor_kind: Mapped[str] = mapped_column(String(16), default="user")
    # user / agent
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class Shipment(Base):
    __tablename__ = "shipments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    # 二期批次 B · B2-1：唯一约束改普通索引。一单一运单是**结构性**阻塞——
    # 部分发货不是「没实现」而是 DB 层锁死，ship_batch 遇到已有 shipment 时是
    # 覆写 carrier/tracking（把上一个包裹的运单号抹掉），不是新建第二条。
    # 去掉唯一约束后，「这单发过货没有」不能再用「有没有 Shipment」判断，
    # 要看 OrderItem.shipped_qty；读取侧也不能再假定 scalar() 只有一条。
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    # 批次 D · D2 分仓路由：本运单从哪个仓发出。
    warehouse_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="", index=True)
    track17_num: Mapped[str] = mapped_column(String(64), default="")  # 17TRACK 注册号
    track17_registered: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(32), default="shipped", index=True)
    shipped_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)

class ShipmentItem(Base):
    """运单包含的订单行与数量（二期批次 B · B2-1）。

    一条 Shipment 对应一个包裹，ShipmentItem 说明这个包裹里装了哪几行、各几件。
    没有这张表，「部分发货」只能靠订单级状态猜，无法回答「哪几件已经在路上」。

    ``qty`` 与 ``OrderItem.shipped_qty`` 是**同一事实的两处记录**：前者是明细、
    后者是汇总。写入侧必须在同一事务里同时更新，否则会出现「运单里有 3 件、
    行上只记了 2 件」这类对不上的账。汇总列保留是因为绝大多数读取（列表页、
    状态派生）只要总数，每次去聚合明细表不划算。
    """

    __tablename__ = "shipment_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"),
                                             index=True)
    order_item_id: Mapped[str] = mapped_column(ForeignKey("order_items.id"),
                                               index=True)
    # 批次 D · D2 分仓路由：该行商品从哪个仓发出。
    warehouse_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None, server_default=None)
    qty: Mapped[int] = mapped_column(Integer, default=0)


class TrackingEvent(Base):
    __tablename__ = "tracking_events"
    __table_args__ = (
        Index("uq_tracking_events_event_fingerprint",
              "shipment_id", "event_fingerprint", unique=True),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"), index=True)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    location: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    event_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ShopFunnelEvent(Base):
    """商城转化漏斗埋点（与物流 tracking_events 无关）。

    前端关键节点（商品详情/加购/结算/支付跳转）上报；overview 聚合计数。
    """
    __tablename__ = "shop_funnel_events"
    # 每个查询都先按 env 过滤（sim 与 prod 绝不混算），所以 env 必须在复合索引
    # 里而不只是普通列——否则 sim 数据量起来后 prod 的漏斗聚合会被一起扫。
    __table_args__ = (Index("ix_shop_funnel_tenant_env_created",
                            "tenant_id", "env", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event: Mapped[str] = mapped_column(String(32), index=True)
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(36), default="")
    order_id: Mapped[str] = mapped_column(String(36), default="")
    path: Mapped[str] = mapped_column(String(255), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    # 二期批次 A · N1：归因字段扩展，agent 的 Signals 契约靠这些字段感知获客渠道
    # 与实验分组（docs/phase2/plan.md §5.0/§5.1）。全部有默认值，旧数据不受影响。
    env: Mapped[str] = mapped_column(String(8), default="prod")
    utm_source: Mapped[str] = mapped_column(String(128), default="")
    utm_medium: Mapped[str] = mapped_column(String(128), default="")
    utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    referrer: Mapped[str] = mapped_column(String(512), default="")
    device: Mapped[str] = mapped_column(String(16), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    placement: Mapped[str] = mapped_column(String(64), default="")
    variant_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class ShopSession(Base):
    """访客会话（漏斗事件的会话级归因聚合）。

    与 ``ShopFunnelEvent.session_id`` 同一空间；每个 session 落一行。
    首末次触点**分开存**（``first_*``/``last_*``）——两者归因结论常相反
    （docs/phase2/batch0-plan.md §1.2），只存一个会在事后丢掉另一半事实，
    且流量已经发生过，丢了就是永久丢失，不能靠以后回填。
    """
    __tablename__ = "shop_sessions"
    __table_args__ = (UniqueConstraint("tenant_id", "session_id",
                                       name="uq_shop_sessions_tenant_session"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    first_utm_source: Mapped[str] = mapped_column(String(64), default="")
    first_utm_medium: Mapped[str] = mapped_column(String(64), default="")
    first_utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    last_utm_source: Mapped[str] = mapped_column(String(64), default="")
    last_utm_medium: Mapped[str] = mapped_column(String(64), default="")
    last_utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    landing_path: Mapped[str] = mapped_column(String(255), default="")
    referrer: Mapped[str] = mapped_column(String(512), default="")
    device: Mapped[str] = mapped_column(String(16), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    locale: Mapped[str] = mapped_column(String(16), default="")
    # 登录后回填，打通匿名→登录的归因链路
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    converted_order_id: Mapped[str] = mapped_column(String(36), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                    onupdate=now)


class AnalyticsEvent(Base):
    """统一埋点事件：商城买家(source=shopfront) + ERP 商家(source=erp)。

    供 ERP 数据分析看板聚合；旧 shop_funnel_events 仅保留转化漏斗兼容。
    """
    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_events_source_event_created",
              "source", "event", "created_at"),
        Index("ix_analytics_events_tenant_created",
              "tenant_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    source: Mapped[str] = mapped_column(String(16), index=True)
    event: Mapped[str] = mapped_column(String(32), index=True)
    actor: Mapped[str] = mapped_column(String(128), default="")
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    path: Mapped[str] = mapped_column(String(255), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class ShopSearchQuery(Base):
    """站内搜索词（需求信号，不是行为日志）。

    与 ``analytics_events.meta.query`` 职责不同：那边是看板用的 JSON 埋点，
    这边是给选品 agent 用的「用户搜了什么、命中几条、点了哪件」。query 必须
    是独立列——零结果（``results_count=0``）要能按词扫，埋在 JSON 里扫不起。

    ``results_count=-1`` 表示未知（上报时结果还没回来），**不要用 0 表示未知**，
    0 是「搜了但目录没有」，那正是最值钱的信号（docs/phase2/batchC-plan.md §2）。
    """
    __tablename__ = "shop_search_queries"
    __table_args__ = (
        Index("ix_shop_search_queries_tenant_env_created",
              "tenant_id", "env", "created_at"),
        Index("ix_shop_search_queries_tenant_norm",
              "tenant_id", "query_norm"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    query: Mapped[str] = mapped_column(String(128), default="")
    query_norm: Mapped[str] = mapped_column(String(128), default="")
    results_count: Mapped[int] = mapped_column(Integer, default=-1)
    clicked_product_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class ShopCoupon(Base):
    __tablename__ = "shop_coupons"
    __table_args__ = (UniqueConstraint("tenant_id", "code",
                                       name="uq_shop_coupons_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    code: Mapped[str] = mapped_column(String(64), index=True)
    # percent: value 为 1-100 的折扣百分比；fixed: value 为固定减额（分）
    kind: Mapped[str] = mapped_column(String(16), default="percent")
    value: Mapped[int] = mapped_column(Integer, default=0)
    min_subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    max_uses: Mapped[int] = mapped_column(Integer, default=0)  # 0 = 不限次
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class BuyerAddress(Base):
    """买家地址簿（结算时可选用，下单时仍写订单地址快照）。"""
    __tablename__ = "buyer_addresses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    country: Mapped[str] = mapped_column(String(8), default="")
    state: Mapped[str] = mapped_column(String(64), default="")
    city: Mapped[str] = mapped_column(String(64), default="")
    line1: Mapped[str] = mapped_column(String(255), default="")
    line2: Mapped[str] = mapped_column(String(255), default="")
    zip: Mapped[str] = mapped_column(String(16), default="")
    is_default: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class RefundRequest(Base):
    """买家售后退款申请：管理端审批后走 Stripe 退款。"""
    __tablename__ = "refund_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    # 申请退款金额（分）；0 表示全额，审批时按订单总额处理
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    refund_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class TaxRule(Base):
    """目的国税规：增值税/GST 税率、关税率、起征点与贸易术语。

    country 为空串表示兜底规则（未单独配置的国家走它）。"""
    __tablename__ = "tax_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "country"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    country: Mapped[str] = mapped_column(String(2), default="")  # ISO，""=兜底
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="vat")  # vat|gst|sales_tax
    rate_bps: Mapped[int] = mapped_column(Integer, default=0)      # 2000 = 20%
    duty_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    de_minimis_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 低于起征点时是否连进口增值税一并免征（美国是，欧盟 2021 起不是）
    de_minimis_waives_tax: Mapped[bool] = mapped_column(default=False)
    incoterm: Mapped[str] = mapped_column(String(8), default="DDP")  # DDP|DDU
    # 标价是否已含税（欧盟 B2C 法定含税展示；美国习惯不含税）
    price_includes_tax: Mapped[bool] = mapped_column(default=False)
    shipping_taxable: Mapped[bool] = mapped_column(default=True)
    tax_id: Mapped[str] = mapped_column(String(64), default="")  # IOSS/VAT 号
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProcessedWebhookEvent(Base):
    """支付网关 webhook 事件级幂等：同一 (provider, event_id) 只处理一次。

    状态守卫（订单状态机）能挡住绝大多数重放，但并发重投仍有竞态窗口；
    这里用唯一主键把去重下沉到数据库。"""
    __tablename__ = "processed_webhook_events"
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class PaymentChannel(Base):
    """支付通道配置（二期批次 B · B6-4，batchB-plan §8.3）。

    此前「通道」= 代码里的硬编码分支 + env 里的密钥：加通道要改代码、
    换密钥要重新部署。这张表把通道变成数据；随之而来的纪律见
    ``app/security/secret_box.py`` 的三条硬规则——**密文入库、明文永不
    出库**：``secret_ciphertext`` 只在真正调用通道时解密，任何 API 响应
    只回 ``secret_masked``。

    - ``provider`` 与 ``Order.payment_provider`` 同宽（String(16)）：
      订单按这个名字路由退款，两边必须装得下同一个值。
    - ``countries`` / ``currencies``：ISO 大写列表，空 = 不限（B6-5 选路）。
    - ``priority``：同一国家命中多个通道时的次序，小者先。
    - ``key_version``：密文的信封版本（``secret_box.ENVELOPE_VERSION``），
      随掩码一起回显，轮换排查时能看出哪些行还压着旧信封。
    - ``last_error``：最近一次连通性自测/调用失败的摘要（B6-6 展示用）。
    """
    __tablename__ = "payment_channels"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(16), unique=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    countries: Mapped[list] = mapped_column(JSON, default=list)
    currencies: Mapped[list] = mapped_column(JSON, default=list)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    secret_ciphertext: Mapped[str] = mapped_column(Text, default="")
    secret_masked: Mapped[str] = mapped_column(String(64), default="")
    key_version: Mapped[str] = mapped_column(String(8), default="")
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ReturnRequestItem(Base):
    """退货单的行级质检记录（二期批次 B · B7-1）。

    ``ReturnRequest.items`` 那份 JSON **保留不删**——它是买家申请当刻的快照，
    回答「他说要退什么」。这张表回答的是另一个问题：「实际收到了什么、能不能
    再卖」。两者职责不同，合并会让快照被后续质检覆写，申请依据就没了。

    在这之前 ``receive_return`` 直接按**申请数量**回补库存：买家申请退 3 件、
    实际寄回 1 件，库存照样加 3。质检结论没有落脚处，所以只能假设申请即事实。

    - ``received_qty``：实收件数。0 且 ``disposition`` 为空 = 尚未质检。
    - ``condition``：品相（``new`` / ``opened`` / ``damaged``），空 = 未记录。
    - ``disposition``：处置（``resell`` 转售 / ``scrap`` 报废 /
      ``refurbish`` 翻新）。**只有 resell 回补可售库存**——报废件加回库存
      就是把卖不出去的货算成可卖，超卖由此而来。
    """
    __tablename__ = "return_request_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    return_request_id: Mapped[str] = mapped_column(
        ForeignKey("return_requests.id"), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36), index=True)
    requested_qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    condition: Mapped[str] = mapped_column(String(16), default="")
    disposition: Mapped[str] = mapped_column(String(16), default="")
    # 该行应退金额（含税，与 items 快照的口径一致）；0 = 未单独核定
    refund_cents: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ReturnRequest(Base):
    """退货单（RMA）：把"退款"与"退货"这两件事接起来。

    此前批准退款和收回货物之间是断开的——钱退了，货怎么回来没人管。
    状态机（单向推进，不回退）：
        requested  买家提交，等待审核
        approved   已批准，已下发 RMA 号与退货地址，等买家寄回
        shipped    买家已回寄并填了运单号
        received   仓库已收到（此时才回补库存）
        refunded   已完成退款
        rejected   审核不通过（终态）
        cancelled  买家在寄出前撤销（终态）
    """
    __tablename__ = "return_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    rma_no: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="requested",
                                        index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    # 退货明细快照：[{"order_item_id","product_name","variant_sku","qty"}]
    items: Mapped[list] = mapped_column(JSON, default=list)
    refund_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    restock: Mapped[bool] = mapped_column(default=True)  # 收货后是否回补库存
    return_address: Mapped[dict] = mapped_column(JSON, default=dict)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="")
    note: Mapped[str] = mapped_column(Text, default="")       # 管理端备注
    refund_id: Mapped[str] = mapped_column(String(64), default="")
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopImage(Base):
    """商品图片（存 DB：api 容器无持久卷，重建不丢图）。"""
    __tablename__ = "shop_images"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    mime: Mapped[str] = mapped_column(String(64), default="image/png")
    size: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary, default=b"")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ---------- 店铺内容与营销（前台 /v1/shop/* 直接消费） ----------
class ShopBlogPost(Base):
    """品牌志 / 博客文章：前台 /journal 列表与详情的数据源。

    正文存 Markdown 原文而非渲染后的 HTML —— 渲染策略（前台组件、
    SSR、llms.txt 纯文本）各不相同，存原文才能各取所需。
    """
    __tablename__ = "shop_blog_posts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "slug"),
        Index("ix_shop_blog_posts_tenant_pub", "tenant_id", "published_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(255))
    excerpt: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    cover_url: Mapped[str] = mapped_column(String(512), default="")
    author: Mapped[str] = mapped_column(String(64), default="")
    tag: Mapped[str] = mapped_column(String(64), default="", index=True)
    # 多语言标题/摘要/正文（与 Product.names 同套路，缺失回落主字段）
    titles: Mapped[dict] = mapped_column(JSON, default=dict)
    excerpts: Mapped[dict] = mapped_column(JSON, default=dict)
    bodies: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="draft",
                                        index=True)  # draft/published
    published_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopNewsletterSubscriber(Base):
    """邮件订阅名单。

    退订不删行而是置 status=unsubscribed：删掉之后同一邮箱再次订阅会
    重新进入发送池，等于把用户明确表达过的拒绝抹掉。
    """
    __tablename__ = "shop_newsletter_subscribers"
    __table_args__ = (UniqueConstraint("tenant_id", "email"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(255))
    lang: Mapped[str] = mapped_column(String(16), default="")
    source: Mapped[str] = mapped_column(String(32), default="shopfront")
    status: Mapped[str] = mapped_column(String(16), default="subscribed",
                                        index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopReferral(Base):
    """推荐有礼：邀请人邮箱 + 被邀请人邮箱 + 邀请码。

    邀请码按 (tenant, 邀请人) 稳定复用，同一个人反复邀请拿到同一个码，
    否则分享出去的旧码会失效。
    """
    __tablename__ = "shop_referrals"
    __table_args__ = (
        Index("ix_shop_referrals_tenant_email", "tenant_id", "email"),
        UniqueConstraint("tenant_id", "email", "friend_email"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(255))
    friend_email: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="invited",
                                        index=True)  # invited/registered/rewarded
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopWishlistItem(Base):
    """心愿单：登录用户的服务端收藏（未登录仍走前端 localStorage）。"""
    __tablename__ = "shop_wishlist_items"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "product_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


# ---------- Agent 编排（Workflow） ----------
class WorkflowDef(Base):
    """编排定义：节点 + 连线组成的 DAG，租户级可配置。

    nodes: [{"id","name","type","agent_name","prompt","skills",
             "tool_name","args","expression","max_turns","retry",
             "position"}]
    edges: [{"from","to","when"}]；when 仅在 condition 节点下游边使用。
    """
    __tablename__ = "workflow_defs"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(64))
    description: Mapped[str] = mapped_column(Text, default="")
    nodes: Mapped[list] = mapped_column(JSON, default=list)
    edges: Mapped[list] = mapped_column(JSON, default=list)
    enabled: Mapped[bool] = mapped_column(default=True)
    # 完成时联动：[{workflow_id, payload}]，本流程 completed 后自动触发
    on_complete: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class WorkflowRun(Base):
    """编排运行实例（节点执行记录在 workflow_node_runs）。"""
    __tablename__ = "workflow_runs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    workflow_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(20), default="queued",
                                        index=True)
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    trigger_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    requested_by: Mapped[str] = mapped_column(String(36), default="")
    # 子流程调用链：父 run / 父节点（workflow 节点同步等待时用于轮询）
    parent_run_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, index=True)
    parent_node_id: Mapped[str | None] = mapped_column(
        String(64), nullable=True)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class WorkflowNodeRun(Base):
    """编排节点运行记录（pending/running/awaiting_approval/completed/
    failed/skipped）。"""
    __tablename__ = "workflow_node_runs"
    __table_args__ = (Index("ix_wf_node_runs_run_node", "run_id",
                            "node_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True,
                                    default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    workflow_id: Mapped[str] = mapped_column(String(36), default="")
    node_id: Mapped[str] = mapped_column(String(64))
    node_name: Mapped[str] = mapped_column(String(128), default="")
    node_type: Mapped[str] = mapped_column(String(16), default="agent")
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    input: Mapped[dict] = mapped_column(JSON, default=dict)
    output: Mapped[dict] = mapped_column(JSON, default=dict)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    iter: Mapped[int] = mapped_column(Integer, default=0)  # 循环实例轮次（非循环节点=0）
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)


class McpServerDef(Base):
    """业务 MCP Server 配置：agent 通过 MCP 工具处理业务。

    url 支持 Streamable HTTP（如 http(s)://host/mcp）；headers 用于认证。
    """
    __tablename__ = "mcp_server_defs"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True,
                                    default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(64))
    url: Mapped[str] = mapped_column(String(255))
    headers: Mapped[dict] = mapped_column(JSON, default=dict)
    timeout_seconds: Mapped[int] = mapped_column(Integer, default=30)
    enabled: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class PlatformContent(Base):
    """平台前台内容实体：banner（首页轮播）/ announcement（顶部公告）/
    cms_page（落地页）。titles/bodies 为 {locale: 文案} 多语言。"""
    __tablename__ = "platform_contents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    content_type: Mapped[str] = mapped_column(String(24), index=True)
    handle: Mapped[str] = mapped_column(String(128), default="")
    titles: Mapped[dict] = mapped_column(JSON, default=dict)
    bodies: Mapped[dict] = mapped_column(JSON, default=dict)
    image_url: Mapped[str] = mapped_column(String(512), default="")
    link_url: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopSearchSynonym(Base):
    """站内搜索同义词（C1-4）。

    查询命中 ``term`` 或任一 alias（去首尾、大小写不敏感）时，展开为
    原文 + term + 全部 alias。按 ``tenant_id`` 隔离。
    """
    __tablename__ = "shop_search_synonyms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "term",
                         name="uq_shop_search_synonyms_tenant_term"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    term: Mapped[str] = mapped_column(String(128))
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ShopPromoRule(Base):
    """自动促销规则（C3-2 只落表；求值器是 C3-3）。

    kind ∈ {threshold, step, bogo, bundle, flash, member}。未知 kind 加载后
    跳过（0 折扣），不报错。payload 形状随 kind，本切片不解释。
    priority 小者先（与 payment_channels 相同）。
    """
    __tablename__ = "shop_promo_rules"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="threshold")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    stack_group: Mapped[str] = mapped_column(String(64), default="")
    exclusive: Mapped[bool] = mapped_column(default=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
