"""Preference Pool 持久化模型层（三期批次 3B5-3，docs/phase3/batch3B-plan.md §7）。

批次计划「后续批次钩子」表点名的债务——「Preference 池表含 §34 治理字段」
（3B5-3 落，不留 3E 迁 Dataset Registry 返工）——本文件是那笔债的还款处。
风格与既定先例 ``app.domain.eval_models``/``app.domain.annotation_models``
一致：纯 ORM 定义 + 构造期形状校验，不掺会话相关的编排逻辑（幂等落库/
从上游形态生成记录是 ``agent.intelligence.preference.ingest`` 的事）。

## 两条入池通路（N3 通路升级 + 3B5-1 标注通道）

批次计划 §7 3B5-3 原话：「驳回样本自动入 Preference 池（N3 通路升级：
rejected 决策 = chosen/rejected 对的 rejected 侧）」——旧 N3 通路（二期
批次 A，``MAPstore/services/shop_erp/api.py`` 的驳回捕获，3B0-2 已双写进
``app.domain.eval_models.EvalRegistryCase``）只产出「一个被驳回的决策」，
本表把它升级成 Preference Pair 概念里的**一侧**：

- ``auto_rejection``：一次真实驳回 = 一行 **single-sided**
  （``status="rejected_only"``，chosen 侧留空）——配对（找一个对应的
  chosen 决策）是后续人工标注或自动配对routine的事，不是本任务的范围
  （批次计划 §7 3B5-1/3B5-3 分工原话："配对是后续标注/自动配对的事"）。
- ``human_annotation``：``app.domain.annotation_models.AnnotationTask``
  的 ``task_type="preference_pair"`` 任务一旦 ``submitted``，
  ``submission_payload`` 已经同时带 chosen/rejected 两侧引用——这条通路
  产出的是 **完整对**（``status="paired"``），不会有 single-sided 的
  human_annotation 行。

两条通路各自独立生成、各自幂等，互不覆写彼此的行（各自的 ``pair_key``
命名空间不同，见 ``agent.intelligence.preference.ingest`` 模块 docstring）；
本任务不实现"给一个 rejected_only 行事后配上 chosen 侧"的自动配对逻辑
——那正是批次计划点名留给后续批次的事,本表只保证"先进池"这一步的形状
正确。

## 列设计：chosen/rejected 两侧各三列 + §34 治理三列 + 溯源两列

- ``{chosen,rejected}_decision_id``：决策引用（``AgentDecision.id``，
  CATALOG 库）。与 ``AnnotationTask.target_decision_id`` 同样理由，跨
  逻辑库不建物理外键，这里只存裸字符串。
- ``{chosen,rejected}_snapshot``：该侧的不透明快照 JSON——遵循
  ``EvalRegistryCase``/``AnnotationTask`` 已确立的口径「不是 Dataset/Case
  生命周期本身要求的字段，一律折进不透明快照，不为单一来源新增列」。
- ``{chosen,rejected}_source``：该侧数据的**来源分类**（不是本表整行的
  §34 ``source``！两者刻意分开，见下）——当前两条通路里，这一列在同一
  行内 chosen/rejected 两侧总是与整行 ``source`` 同值（因为两侧总是
  同一次调用一起写入），但列独立于整行 ``source`` 存在是有意为之：
  未来自动配对 routine 给一个 ``auto_rejection`` 产生的 rejected_only
  行事后补上 chosen 侧时，那个 chosen 侧的来源分类大概率不是
  ``auto_rejection``（可能是另一条历史决策/合成数据），整行 ``source``
  届时该怎么定义是配对逻辑自己的判断，不该被"两侧来源必须相同"这条
  现在还不存在的强约束卡死——现在就把列分开，是不留将来改列的债。

rejected 侧三列**必填**（``rejected_decision_id``/``rejected_source`` 非
空字符串列，``rejected_snapshot`` 非空 JSON 列，均无默认值，构造时必须
显式传——DB 级 NOT NULL + ``validate_pair_shape`` 构造前二次把关）；chosen
侧三列**可空**（``rejected_only`` 状态下三列皆 ``None``/``""``），但不允许
"半填"（只填 decision_id 不填 snapshot 之类）——``validate_pair_shape`` 强制
chosen 侧要么三列同时有值要么同时为空，防止半吊子形状悄悄流入下游。

## §34 治理字段：consent_scope / source / tenant_id

批次计划「后续批次钩子」表原话——不是十二字段全落（那是 3E Dataset
Registry 建 ``Sample`` 表时的事，见 ``agent.intelligence.governance.
sample_meta.SampleMeta`` 契约），是先落与"这条数据能不能被用于训练、
从哪来"直接相关的两项 + 表本身天然自带的 ``tenant_id``，与
``app.domain.annotation_models.AnnotationTask`` 3B5-1 已确立的同一治理
钩子口径一致（该模型模块 docstring「治理字段钩子」一节）：

- ``consent_scope``：默认 ``"none"``——与 ``TenantPolicy.training_consent``
  三态（``none``/``own_models``/``shared_models``，见
  ``agent.intelligence.governance.consent``）对齐，没有明确同意就不能被
  训练消费（plan.md §15.1 默认 none 的裁决）。``ingest.ingest_rejection``
  要求调用方显式传（EvalRegistryCase 没有 consent 概念可继承）；
  ``ingest.ingest_annotation_pair`` 默认直接继承对应
  ``AnnotationTask.consent_scope``（那一列在任务创建时已经算过一次，不
  重复计算，见该函数文档）。
- ``source``：**整行**的 §34 ``Sample.source`` 对齐字段，取值就是本文件
  顶部说的两条通路名——``"auto_rejection"``/``"human_annotation"``（与
  ``AnnotationTask.source`` 默认 ``"human_annotation"`` 同一词表，
  3E 迁移时这一列直接映射 ``Sample.source``，不需要转译）。
- ``tenant_id``：本表原生列（每张三期新表都有），3E 迁移时直接映射
  ``Sample.tenant_id``。

3E Dataset Registry 落地时,这一行转 ``Sample`` 行需要的其余九项治理字段
（``sample_id``/``trajectory_id``/``dataset_id``/``privacy_class``/
``redaction_version``/``label_source``/``quality_score``/``created_at``/
``retention``）留给 3E 另行生成/关联——``id``/``created_at`` 已经是本表
原生列可直接复用,不重复造影子列,与 ``AnnotationTask`` 同一分工。本文件
不实现 consent 校验闸（构建期硬闸是 ``TenantPolicy.training_consent`` +
Dataset 构建期的事,见 plan.md §15.1）——这里只保证列存在、有保守默认值。

## origin_case_id / origin_task_id：溯源 + 幂等辅助（不是新钩子）

分别指向 ``EvalRegistryCase``（``auto_rejection`` 通路的上游 case 行）与
``AnnotationTask``（``human_annotation`` 通路的上游任务行），两列都可空
（一行只可能来自其中一条通路，另一列恒为 ``None``）。物理外键：两张
表都随 PLATFORM 库，与本表同库，安全建外键（与
``AnnotationTask.target_run_id``/``target_case_id`` 同样理由）。这两列
不是 §34 治理字段的一部分,是审计可追溯性 + ``ingest`` 模块幂等查找的
辅助信息（比如运维想知道某一行 preference pair 具体是哪个 EvalRegistryCase
双写触发的）。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Index, JSON, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from thor.domain.models import Base, now, uid

PAIR_STATUSES: tuple[str, ...] = ("rejected_only", "paired")

# 与 AnnotationTask.source 同一词表（"human_annotation"）+ 本表新增的
# "auto_rejection"（N3 驳回捕获通路）。见模块 docstring「两条入池通路」。
PAIR_SOURCE_AUTO_REJECTION = "auto_rejection"
PAIR_SOURCE_HUMAN_ANNOTATION = "human_annotation"
PAIR_SOURCES: tuple[str, ...] = (
    PAIR_SOURCE_AUTO_REJECTION, PAIR_SOURCE_HUMAN_ANNOTATION)


class PreferencePairError(Exception):
    """Preference pair 构造期契约违反：rejected 侧缺失/不完整、chosen 侧
    半填（只有引用没有快照或反之）、``source``/``status`` 不在已知枚举。

    与 ``app.domain.eval_models.EvalRegistryError``/``app.domain.
    annotation_models.AnnotationTaskError`` 同一分工：这里只是"形状不对"
    这一类在写入前就能判定的错误,不是运行期状态冲突。
    """


def validate_pair_shape(
        *, rejected_decision_id: str | None, rejected_snapshot: dict | None,
        rejected_source: str | None = None,
        chosen_decision_id: str | None = None,
        chosen_snapshot: dict | None = None,
        chosen_source: str | None = None) -> None:
    """构造一行 ``PreferencePair`` 前的形状校验，纯函数，不碰会话。

    规则（见模块 docstring「列设计」一节）：

    1. rejected 侧必填——``rejected_decision_id``/``rejected_source`` 必须
       是非空字符串，``rejected_snapshot`` 必须是非空 dict。三者任一缺失
       都判定为「rejected-only 的必要条件都不满足」，直接拒绝——这不是
       "chosen-only 非法"这条规则的特例，是更基础的一条：**没有合法的
       rejected 侧，这一行根本不构成一个 preference pair 的候选**（哪怕
       chosen 侧填得很完整）。
    2. chosen 侧要么三列同时有值（``paired``），要么三列同时为空/None
       （``rejected_only``）——不允许半填。用"三列是否全部为真值"两两
       比较，任何不一致都拒绝。
    """
    if (not isinstance(rejected_decision_id, str) or not rejected_decision_id
            or not isinstance(rejected_snapshot, dict) or not rejected_snapshot
            or not isinstance(rejected_source, str) or not rejected_source):
        raise PreferencePairError(
            "preference pair requires a fully populated rejected side "
            "(non-empty rejected_decision_id, rejected_snapshot, "
            "rejected_source) — rejected is the mandatory side, chosen "
            "may be absent but rejected never can be")

    has_chosen_id = bool(chosen_decision_id)
    has_chosen_snapshot = bool(chosen_snapshot)
    has_chosen_source = bool(chosen_source)
    if not (has_chosen_id == has_chosen_snapshot == has_chosen_source):
        raise PreferencePairError(
            "preference pair chosen side must be fully present "
            "(decision_id + snapshot + source) or fully absent — "
            f"got decision_id={chosen_decision_id!r} "
            f"snapshot={'<set>' if chosen_snapshot else chosen_snapshot!r} "
            f"source={chosen_source!r}")


class PreferencePair(Base):
    """Preference Pair：chosen/rejected 两侧各一份决策引用 + 快照 + 来源。

    ``rejected`` 侧必填、``chosen`` 侧可空（single-sided 入池，见模块
    docstring）；``pair_key`` 是幂等键，设计与命名空间见
    ``agent.intelligence.preference.ingest`` 模块 docstring——两条通路各自
    派生互不冲突的 key，同一底层事件（同一次驳回 / 同一个已提交标注任务）
    重复摄入只原地更新，不产生第二行。
    """

    __tablename__ = "preference_pairs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "pair_key",
                         name="uq_preference_pairs_tenant_key"),
        Index("ix_preference_pairs_tenant_status", "tenant_id", "status"),
        Index("ix_preference_pairs_tenant_source", "tenant_id", "source"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    pair_key: Mapped[str] = mapped_column(String(160), default="")
    status: Mapped[str] = mapped_column(String(16), default="rejected_only")

    # ---- chosen 侧（可空，见模块 docstring）----
    chosen_decision_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None, index=True)
    chosen_snapshot: Mapped[dict | None] = mapped_column(
        JSON, nullable=True, default=None)
    chosen_source: Mapped[str] = mapped_column(String(32), default="")

    # ---- rejected 侧（必填，见模块 docstring）----
    rejected_decision_id: Mapped[str] = mapped_column(String(36), index=True)
    rejected_snapshot: Mapped[dict] = mapped_column(JSON)
    rejected_source: Mapped[str] = mapped_column(String(32), default="")

    # ---- §34 治理字段（consent_scope/source；tenant_id 是上面的原生列）----
    consent_scope: Mapped[str] = mapped_column(String(24), default="none")
    source: Mapped[str] = mapped_column(String(32), default="")

    # ---- 溯源（可空，两条通路各自填一列，见模块 docstring）----
    origin_case_id: Mapped[str | None] = mapped_column(
        ForeignKey("eval_registry_cases.id"), nullable=True, default=None)
    origin_task_id: Mapped[str | None] = mapped_column(
        ForeignKey("annotation_tasks.id"), nullable=True, default=None)

    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now)
