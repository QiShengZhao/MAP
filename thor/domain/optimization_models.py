"""OptimizationJob / Candidate 持久化模型（三期批次 3C0-1，迁移 0124）。

契约层真相在 ``agent.engine.rsi.optimization_job``（引擎不写库）；这两张表
是它的持久化投影，唯一合法写入通路是 ``app.infra.optimization_repo.
persist_job``。表归属 PLATFORM（``app.infra.db_bindings``）——与
``rsi_deployment_records`` / ``reward_records`` 同性质：引擎/平台级治理
概念，不属于任何单一业务域。

列语义要点：

- ``OptimizationCandidateRecord`` 是**统一候选实体**的落点：prompt 变体/
  剧本版本/工具/路由策略共用本表，``change_type``（prompt/model/playbook/
  tool，对齐 ``change_gate.ChangeType``）+ ``target`` 表达「改的是哪类
  什么」，不为每类改动开平行表。
- ``experiment_id`` **可空**（3D 钩子）：NULL = 未关联实验；3D 实验平台
  落地后由实验侧填入。不留此列，届时实验关联断链——这是 batch3C-plan
  「后续批次钩子」表的第一行。
- ``human_confirmed_by`` / ``human_confirmed_at`` / ``human_confirmed_role``
  是转-4 审计三要素（谁/何时/什么身份）的逐列投影，供直接查询；完整
  EvidenceRecord 形态的留痕（含 gate 批文摘要）在 ``apply_audit`` JSON。
  ``human_confirmed_at`` 存 ISO 字符串不存 DateTime——它来自
  ``HumanConfirmation.confirmed_at``（调用方显式传入的确认时刻，可能是
  回填），解析成 DateTime 再存是有损转换且引入一个新的失败面；ISO 串
  字典序即时间序，检索不受影响。
- ``status``：candidate 级为 generated/evaluated/failed（``failed`` 行
  必带 ``failure_reason``——失败不静默丢弃）；job 级为状态机五值
  created/searching/evaluated/ranked/closed。
"""
from datetime import datetime

from sqlalchemy import (JSON, Boolean, DateTime, Float, Index, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid


class OptimizationJobRecord(Base):
    """一次优化任务（统一接口 §16）的持久化行。``id`` 就是引擎侧
    ``OptimizationJob.job_id``（调用方给定的业务标识，非代理键）。"""

    __tablename__ = "optimization_jobs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    kind: Mapped[str] = mapped_column(String(64))
    status: Mapped[str] = mapped_column(String(16), index=True)
    objective_metric: Mapped[str] = mapped_column(String(128))
    objective_direction: Mapped[str] = mapped_column(String(16))
    objective_description: Mapped[str] = mapped_column(Text, default="")
    search_space: Mapped[dict] = mapped_column(JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class OptimizationCandidateRecord(Base):
    """统一候选实体的持久化行。``candidate_key`` 是引擎侧 candidate_id
    （如 ``alpha.play.one:v2``），同一 Job 内唯一；``id`` 是代理主键。"""

    __tablename__ = "optimization_candidates"
    __table_args__ = (
        UniqueConstraint("job_id", "candidate_key",
                         name="uq_optimization_candidates_job_key"),
        Index("ix_optimization_candidates_tenant_job",
              "tenant_id", "job_id"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    job_id: Mapped[str] = mapped_column(String(64), index=True)
    candidate_key: Mapped[str] = mapped_column(String(200))
    change_type: Mapped[str] = mapped_column(String(16))
    rsi_level: Mapped[str] = mapped_column(String(8))
    target: Mapped[str] = mapped_column(String(200))
    params: Mapped[dict] = mapped_column(JSON)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    # 3D 钩子：NULL = 未关联实验。空串在契约层（OptimizationCandidate
    # 构造期）已被拒绝，不会流到这里。
    experiment_id: Mapped[str | None] = mapped_column(String(36),
                                                      nullable=True,
                                                      index=True)
    status: Mapped[str] = mapped_column(String(16))
    score: Mapped[float | None] = mapped_column(Float, nullable=True)
    reward: Mapped[float | None] = mapped_column(Float, nullable=True)
    rank: Mapped[int | None] = mapped_column(Integer, nullable=True)
    failure_reason: Mapped[str] = mapped_column(Text, default="")
    applied: Mapped[bool] = mapped_column(Boolean, default=False)
    # 转-4 审计三要素（谁/何时/什么身份）；无人工确认的 apply（L-A 自动
    # 通路）三列为空串。完整留痕见 apply_audit。
    human_confirmed_by: Mapped[str] = mapped_column(String(200), default="")
    human_confirmed_at: Mapped[str] = mapped_column(String(64), default="")
    human_confirmed_role: Mapped[str] = mapped_column(String(64), default="")
    apply_audit: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
