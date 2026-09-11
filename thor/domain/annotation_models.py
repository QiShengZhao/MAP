"""标注任务持久化模型层（三期批次 3B5-1，docs/phase3/batch3B-plan.md §7）。

Human Feedback 是 §0 现状表点名的空白域（"驳回样本捕获唯一通路（N3）；
无标注/评分"）——本文件补的是「标注任务怎么分发/领取/提交」这条持久化
通道，风格与既定先例 ``app.domain.eval_models``/``app.domain.rsi_models``
一致：纯 ORM 定义，不掺业务逻辑；需要会话的持久化操作（原子领取的 CAS
更新、提交时的载荷校验、成功提交后回写 ``EvalRegistryResult``）放在配套
的 ``app.infra.annotation_repo``。

## 与 EvalRegistry 的关系（本任务的落点边界）

标注任务本身**不是**评测判定的第二条路径——``score``/``label`` 两类任务
提交后走 ``app.infra.eval_registry_repo.persist_result``（3B0-1 既有的
幂等落库函数）落一行 ``EvalRegistryResult``，``evaluator_id`` 指向一个
``kind="human"`` 的 ``EvalRegistryEvaluator`` 行（人工标注是 Evaluator 的
一种，见该模型 docstring「``kind`` 区分评测器类型」一节）——判定权威
（``Score.gate()``）完全不变，人工标注只是给 Registry 添一种"打分来源"，
不新开一套门禁。``preference_pair`` 类任务不落 ``EvalRegistryResult``
（偏好对不是通过/不通过判定），只落本表的 ``submission_payload``，留给
3B5-3（驳回样本/偏好对入 Preference 池）接手，见模块内「钩子」一节。

## 待标对象引用（可空组合）

``target_run_id``/``target_case_id``/``target_decision_id`` 三列全部可空，
组合语义由服务层（``annotation_repo.create_task``）在构造期校验，不是列级
``NOT NULL``：

- ``score``/``label`` 类必须同时带 ``target_run_id`` + ``target_case_id``
  ——提交时要能精确定位 ``eval_registry_results`` 的 ``(run_id, case_id)``
  唯一键，否则无法调用 ``persist_result``。
- ``preference_pair`` 类至少带一项即可（典型是两侧各一个
  ``target_decision_id``，但两侧决策 id 目前放在 ``submission_payload``
  里而不是列——本表只有一个 ``target_decision_id`` 列，偏好对"谁是
  chosen/谁是rejected"是提交内容，不是任务派发时就能确定的静态引用）。

``target_run_id``/``target_case_id`` 指向的 ``eval_registry_runs``/
``eval_registry_cases`` 与本表同随 PLATFORM 库，物理外键安全；
``target_decision_id`` 指向 ``agent_decisions.id``（CATALOG 库）——跨逻辑库，
不能建物理外键（与 ``EvalRegistryRun.candidate_id`` 同样理由，见
``app.domain.eval_models`` 模块 docstring「钩子」一节），这里只存裸字符串,
不做数据库级引用完整性校验。

## 状态机

``pending -> claimed -> submitted``（正常路径）；``claimed -> expired``
（领取后超时未提交，由 ``annotation_repo.reclaim_expired`` 的定期/手动
巡检把它收回，见该函数文档）。没有 ``expired -> pending`` 的自动复活
路径——过期是一个需要人工/上层重新决定"要不要重新派发"的终态标记，不是
静默重新进入待领取池（悄悄重新排队等于把"这条任务卡住过"的事实抹掉）。

## 治理字段钩子（§34 精神，docs/phase3/plan.md §15.2）

``consent_scope``/``source`` 两列是 §34 训练样本治理十二字段
（``sample_id / tenant_id / source / consent_scope / trajectory_id /
dataset_id / privacy_class / redaction_version / label_source /
quality_score / created_at / retention``）里与"这条标注数据能不能被用于
训练、从哪来"直接相关的两项，先在本表占位：3E Dataset Registry 落地时，
标注结果转 ``Sample`` 行需要 ``source``（对齐 ``Sample.source``，本表默认
``"human_annotation"``——标注产出的样本来源就是人工标注,不是种子/仿真/
RSI提议)与 ``consent_scope``（对齐 ``TenantPolicy.training_consent`` 三态
``none/own_models/shared_models``，本表默认最严格的 ``"none"``——没有明确
同意就不能被训练消费,与 plan.md §15.1"默认 none"的裁决同一原则)两列的
现成取值，不需要事后从别处推导。其余十项（``sample_id`` 等）留给 3E
Dataset Registry 构建 Sample 行时另行生成/关联，本表不预先造这些列——
``id``/``tenant_id``/``created_at`` 已经是本表原生列，直接复用即可,不需要
重复的影子列。

本文件不实现 consent 校验闸（"某租户数据是否允许训练共享模型必须是明确
Policy 而不是默认行为"的构建期硬闸是 ``TenantPolicy.training_consent`` +
Dataset 构建期的事，见 plan.md §15.1）——这里只保证列存在、有保守默认值,
不重新发明那道闸。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, JSON, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid

TASK_TYPES: tuple[str, ...] = ("score", "label", "preference_pair")
TASK_STATUSES: tuple[str, ...] = ("pending", "claimed", "submitted", "expired")

# 领取后多久算"超时未提交"——领取时按此值算出的截止时间不落单独列，
# ``annotation_repo.reclaim_expired`` 用 ``claimed_at + claim_ttl_seconds``
# 现算，任务可以在创建时按需覆盖这个默认值（比如复杂 preference_pair
# 任务给更长的审阅窗口）。
DEFAULT_CLAIM_TTL_SECONDS = 3600

# 人工标注在 EvalRegistry 里的 Evaluator kind 取值（对齐
# ``EvalRegistryEvaluator.kind`` "区分评测器类型"的既有分类：A 层断言 /
# B 层打分函数 / LLM Judge / Pairwise Judge / 人工标注），score/label 提交
# 落 ``EvalRegistryResult`` 时统一挂靠这一个 evaluator_key,见
# ``app.infra.annotation_repo.get_or_create_human_evaluator``。
HUMAN_EVALUATOR_KIND = "human"
HUMAN_EVALUATOR_KEY = "human-annotator"


class AnnotationTaskError(Exception):
    """标注任务构造期契约违反（task_type 非法 / 待标对象引用组合不合法）。

    与 ``app.domain.eval_models.EvalRegistryError`` 同一分工：这里只是
    "形状不对"这一类在写入前就能判定的错误，不是运行期状态机冲突
    （那是 ``AnnotationConflictError``,定义在 ``app.infra.annotation_repo``,
    因为它依赖当前已落库的行状态,是会话查询层面的错误,不是构造期的
    静态契约）。
    """


class AnnotationTask(Base):
    """标注任务：一次"待标对象 -> 标注结果"的分发/领取/提交生命周期。

    ``(status, claimed_by, claimed_at)`` 三列联合是状态机的物理落点；
    ``annotation_repo.claim_task``/``submit_task`` 用 CAS 式
    ``UPDATE ... WHERE status = ...`` 保证并发领取只有一人成功（第二次
    ``rowcount == 0`` 时上层转 409），与 ``agent.execution.run_statemachine.
    transition`` 的乐观锁写法同一模式——本表状态机比 Run 简单（没有分支
    转移表），没有必要另起一个通用状态机模块，直接在 repo 函数里各自
    实现一次 CAS 更新。
    """

    __tablename__ = "annotation_tasks"
    __table_args__ = (
        Index("ix_annotation_tasks_tenant_status", "tenant_id", "status"),
        Index("ix_annotation_tasks_tenant_type", "tenant_id", "task_type"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    task_type: Mapped[str] = mapped_column(String(24), default="score")
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)

    # ---- 待标对象引用（可空组合，见模块 docstring）----
    target_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_registry_runs.id"), nullable=True, default=None,
        index=True)
    target_case_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_registry_cases.id"), nullable=True, default=None,
        index=True)
    # 跨逻辑库（CATALOG），刻意不建物理外键，见模块 docstring。
    target_decision_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None, index=True)

    instructions: Mapped[str] = mapped_column(Text, default="")

    # ---- 领取 ----
    claimed_by: Mapped[str] = mapped_column(String(36), default="")
    claimed_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    claim_ttl_seconds: Mapped[int] = mapped_column(
        default=DEFAULT_CLAIM_TTL_SECONDS)

    # ---- 提交 ----
    submitted_by: Mapped[str] = mapped_column(String(36), default="")
    submitted_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)
    submission_payload: Mapped[dict] = mapped_column(JSON, default=dict)

    # ---- 过期回收 ----
    expired_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True, default=None)

    # 提交联动落点：score/label 提交成功后回写的 EvalRegistryResult 行
    # id（供反查/审计）；preference_pair 恒为 None——那类任务只落
    # submission_payload，接 Preference 池是 3B5-3 的事，见模块 docstring。
    eval_result_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_registry_results.id"), nullable=True, default=None)

    # ---- 治理字段钩子（§34 精神，见模块 docstring）----
    consent_scope: Mapped[str] = mapped_column(String(24), default="none")
    source: Mapped[str] = mapped_column(String(32),
                                        default="human_annotation")

    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
