import hashlib
import enum
from datetime import datetime
from sqlalchemy import (String, ForeignKey, JSON, Enum, Index, Integer, Boolean,
                        DateTime, UniqueConstraint, Text, BigInteger, Float,
                        LargeBinary, CheckConstraint)
from sqlalchemy.orm import Mapped, mapped_column
from thor_platform.db_base import Base, now, uid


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

# ---------- 租户 / 用户 ----------
class Tenant(Base):
    __tablename__ = "tenants"
    __table_args__ = (
        CheckConstraint("commerce_kind IN ('merchant', 'self_operated')",
                        name="ck_tenants_commerce_kind"),
        Index("ix_tenants_commerce_kind", "commerce_kind"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    name: Mapped[str] = mapped_column(String(128))
    slug: Mapped[str] = mapped_column(String(64), unique=True)
    # Explicit commerce ownership.  The canonical ``platform`` slug is only
    # a migration seed; authorization must use this field thereafter.
    commerce_kind: Mapped[str] = mapped_column(
        String(24), nullable=False, default="merchant", server_default="merchant")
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
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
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
    waiting_children = "waiting_children"
    completed = "completed"; failed = "failed"; cancelled = "cancelled"


class RunExecutionMode(str, enum.Enum):
    interactive = "interactive"
    delegation = "delegation"


class Run(Base):
    __tablename__ = "runs"
    __table_args__ = (
        CheckConstraint(
            "execution_mode IN ('interactive', 'delegation')",
            name="ck_runs_execution_mode"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"), index=True)
    user_id: Mapped[str] = mapped_column(String(36))
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    # Invocation is an immutable call identity, not a second Run state.
    # Historical rows intentionally remain NULL after the additive migration.
    invocation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True)
    dispatch_generation: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0")
    execution_mode: Mapped[RunExecutionMode] = mapped_column(
        Enum(RunExecutionMode, native_enum=False), nullable=False,
        default=RunExecutionMode.interactive, server_default="interactive")
    input_payload: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict, server_default="{}")
    output_payload: Mapped[dict] = mapped_column(
        JSON, nullable=False, default=dict, server_default="{}")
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


class ExecutionInvocation(Base):
    """Immutable identity ledger for one local Agent/Workflow execution.

    Run and WorkflowRun keep their existing lifecycle/status authority. This
    table records only root/parent lineage and creation-time definition facts.
    """
    __tablename__ = "execution_invocations"
    __table_args__ = (
        CheckConstraint(
            "execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_invocations_execution_kind"),
        CheckConstraint(
            "target_kind IN ('agent', 'workflow')",
            name="ck_execution_invocations_target_kind"),
        Index("ix_execution_invocations_tenant_root",
              "tenant_id", "root_invocation_id"),
        Index("ix_execution_invocations_parent", "parent_invocation_id"),
        Index("ix_execution_invocations_execution",
              "tenant_id", "execution_kind", "execution_id", unique=True),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    root_invocation_id: Mapped[str] = mapped_column(String(36))
    parent_invocation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True)
    execution_kind: Mapped[str] = mapped_column(String(32))
    execution_id: Mapped[str] = mapped_column(String(36))
    application_id: Mapped[str] = mapped_column(String(128), default="")
    environment: Mapped[str] = mapped_column(String(64), default="")
    task_revision: Mapped[int] = mapped_column(Integer, default=0)
    target_kind: Mapped[str] = mapped_column(String(32))
    target_id: Mapped[str] = mapped_column(String(128))
    target_version: Mapped[str] = mapped_column(String(128), default="")
    definition_digest: Mapped[str] = mapped_column(String(128), default="")
    callsite_id: Mapped[str] = mapped_column(String(128), default="")
    iteration_path: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ExecutionDispatchOutbox(Base):
    """Durable queue-delivery intent; execution state stays on Run models."""

    __tablename__ = "execution_dispatch_outbox"
    __table_args__ = (
        CheckConstraint(
            "execution_kind IN ('run', 'workflow_run')",
            name="ck_execution_dispatch_outbox_kind"),
        CheckConstraint(
            "status IN ('pending', 'dispatching', 'dispatched', 'dead')",
            name="ck_execution_dispatch_outbox_status"),
        UniqueConstraint(
            "tenant_id", "execution_kind", "execution_id",
            "dispatch_generation",
            name="uq_execution_dispatch_outbox_generation"),
        Index("ix_execution_dispatch_outbox_due",
              "status", "available_at", "created_at"),
        Index("ix_execution_dispatch_outbox_tenant", "tenant_id", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36))
    invocation_id: Mapped[str] = mapped_column(String(36))
    execution_kind: Mapped[str] = mapped_column(String(32))
    execution_id: Mapped[str] = mapped_column(String(36))
    dispatch_generation: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0")
    application_id: Mapped[str] = mapped_column(String(128), default="")
    resume: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="pending")
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    lock_token: Mapped[str] = mapped_column(String(36), default="")
    dispatched_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                            nullable=True)
    last_error: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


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
    __table_args__ = (UniqueConstraint("tenant_id", "application_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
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
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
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


























































# ---------- 店铺内容与营销（前台 /v1/shop/* 直接消费） ----------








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
    # Initial delivery is generation 0; each durable child-wait suspension
    # advances this value before a resume intent can be published.
    dispatch_generation: Mapped[int] = mapped_column(
        Integer, default=0, server_default="0")
    trigger: Mapped[str] = mapped_column(String(16), default="manual")
    trigger_payload: Mapped[dict] = mapped_column(JSON, default=dict)
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    requested_by: Mapped[str] = mapped_column(String(36), default="")
    # See ExecutionInvocation: NULL preserves the truthful historical state.
    invocation_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True)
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

# --- Agent-specific intelligence models (merged from agent intelligence work) ---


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
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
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
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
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
    application_id: Mapped[str] = mapped_column(String(128), default="", index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    decision_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    run_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    agent_type: Mapped[str] = mapped_column(String(64), default="")
    model: Mapped[str] = mapped_column(String(64), default="")
    turns: Mapped[list] = mapped_column(JSON, default=list)
    outcome_verdict: Mapped[str] = mapped_column(String(16), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


__all__ = [name for name, value in globals().items()
           if isinstance(value, type) and issubclass(value, Base)]
